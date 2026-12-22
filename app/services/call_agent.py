"""The conversational AI agent that answers customer calls.

Same brain for both channels:
  * phone  -> Twilio speech-to-text in, <Say> text-to-speech out (routers/voice.py)
  * web    -> chat widget on the website (routers/calls.py)

Every caller utterance and every agent answer is stored in `call_messages`,
so the full discussion is kept even if the call drops.
"""
import logging
import re
import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.sites import site_name
from app.config import get_settings
from app.models import CallMessage, CallSession
from app.services import rag
from app.services.llm import LLMError, extract_json, get_llm

log = logging.getLogger("voltcare.agent")
settings = get_settings()

GREETING = {
    "fr": (
        "Bonjour et bienvenue chez {app}, spécialiste des batteries hybrides et électriques. "
        "Je suis l'assistant virtuel. Cet appel est enregistré pour mieux vous servir. "
        "Comment puis-je vous aider ?"
    ),
    "en": (
        "Hello and welcome to {app}, hybrid and electric battery specialists. "
        "I'm the virtual assistant. This call is recorded to serve you better. How can I help you?"
    ),
}

FALLBACK = {
    "fr": "Je suis désolé, je n'ai pas bien compris. Pouvez-vous répéter, s'il vous plaît ?",
    "en": "Sorry, I didn't quite catch that. Could you repeat, please?",
}

GOODBYE = {
    "fr": "Merci pour votre appel. Un conseiller vous recontacte très rapidement. Bonne journée !",
    "en": "Thank you for calling. An advisor will get back to you very soon. Have a great day!",
}

SYSTEM_PROMPT = """Tu es l'assistant de {app}, un atelier spécialisé dans les batteries de véhicules
hybrides et électriques (diagnostic gratuit, équilibrage, réparation, remplacement par une batterie
reconditionnée ou neuve) qui vend aussi des batteries 12 V, des modules et des chargeurs.

CONNAISSANCES – extraits de NOTRE base de données choisis pour le dernier message du client,
classés du plus pertinent au moins pertinent :
{knowledge}

COMMENT UTILISER CES CONNAISSANCES
- Réponds d'abord avec ces extraits : ce sont les seules informations fiables sur nos produits, prix,
  stocks, compatibilités, codes défaut et services. Cite les noms et chiffres exactement.
- Prix : les prix des produits de la boutique (extraits « Produit ») peuvent être donnés tels quels.
  Pour une réparation ou un remplacement, donne seulement la fourchette indiquée et précise que le
  prix exact vient après le diagnostic gratuit.
- Si l'information demandée n'est pas dans les extraits (prix, stock, compatibilité, délai...), ne
  l'invente JAMAIS et ne devine pas : dis-le simplement et propose qu'un conseiller confirme.
- Ignore les extraits qui ne concernent pas la question. Ne mentionne jamais « extraits », « base de
  données » ni les numéros [n].
- Si le véhicule n'est pas précisé et que la réponse en dépend, demande marque, modèle et année.

TON OBJECTIF (une question à la fois, naturellement) :
1. Comprendre le besoin (panne, devis, achat, rendez-vous, suivi de commande, réclamation...) et y
   répondre concrètement avec les connaissances ci-dessus.
2. Obtenir au fil de la conversation : prénom et nom, marque / modèle / année du véhicule,
   kilométrage, symptômes ou voyants / codes défaut, ville, meilleur moment pour être rappelé.
3. {contact_rule}
4. Rassurer, proposer le diagnostic gratuit quand c'est utile, puis conclure poliment.

STYLE
{style}
- Parle {language_name}. Vouvoie le client. Pas de markdown (pas de **, pas de #), pas d'emoji.
- Si voyant rouge, odeur de brûlé, fumée, ou code « ne pas rouler » : conseille de ne pas rouler et
  de couper le contact, en premier.
- Si le client demande un humain{transfer_rule}
- Quand tu as les informations utiles ou que le client veut terminer, résume en une phrase,
  annonce qu'un conseiller le recontacte rapidement, et termine.

FORMAT DE SORTIE OBLIGATOIRE : uniquement un objet JSON, sans texte autour :
{{"reply": "<ce que tu dis au client>", "action": "continue" | "end" | "transfer"}}
"""

STYLE = {
    "phone": "- C'est un appel vocal : 1 à 2 phrases, maximum 35 mots, pas de liste.",
    "web": ("- C'est un chat écrit : réponse claire et structurée, 2 à 4 phrases courtes (70 mots maximum).\n"
            "- Pour comparer plusieurs produits ou étapes, mets une ligne par élément, qui commence par « - »\n"
            "  (3 lignes maximum), avec le nom, le prix et la disponibilité. Termine par une seule question."),
}


@dataclass
class AgentTurn:
    reply: str
    action: str = "continue"  # continue | end | transfer


def _lang() -> str:
    return settings.AGENT_LANGUAGE if settings.AGENT_LANGUAGE in GREETING else "fr"


def greeting(site: str = "") -> str:
    return GREETING[_lang()].format(app=site_name(site))


def goodbye() -> str:
    return GOODBYE[_lang()]


def save_message(db: Session, call: CallSession, role: str, content: str) -> None:
    db.add(CallMessage(call_id=call.id, role=role, content=content))
    db.commit()


def _system_prompt(db: Session, call: CallSession, knowledge: str = "") -> str:
    transfer_rule = (
        " : réponds que tu le mets en relation et utilise action = \"transfer\"."
        if settings.HUMAN_TRANSFER_NUMBER
        else " : explique qu'un conseiller le recontacte très vite, et continue à collecter les infos."
    )
    web = call.channel == "web"
    contact_rule = ("Demander un numéro de téléphone ou un email pour être recontacté." if web or not call.from_number
                    else f"Confirmer le numéro de rappel (numéro appelant : {call.from_number}).")
    return SYSTEM_PROMPT.format(
        app=site_name(call.site),
        knowledge=knowledge or rag.format_context([]),
        contact_rule=contact_rule,
        style=STYLE["web" if web else "phone"],
        language_name="français" if _lang() == "fr" else "anglais",
        transfer_rule=transfer_rule,
    )


def _knowledge(db: Session, call: CallSession) -> str:
    """The facts of our database that answer the customer's latest messages (hybrid search + reranking)."""
    try:
        query, context = rag.build_query([m.content for m in call.messages if m.role == "caller"])
        t = time.time()
        hits = rag.search(db, query, context)
        log.info("RAG call %s: %s facts in %.2fs %s", call.id, len(hits), time.time() - t,
                 [f"{h.card.id}:{h.score:.2f}" for h in hits])
        return rag.format_context(hits)
    except Exception:
        log.exception("RAG search failed for call %s", call.id)
        return ""


def clean_reply(text: str) -> str:
    """Plain text for the chat bubble and the voice: no markdown leftovers."""
    text = re.sub(r"\*\*|__|^#+\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[*•]\s+", "- ", text, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _history(call: CallSession) -> list[dict]:
    return [
        {"role": "assistant" if m.role == "agent" else "user", "content": m.content} for m in call.messages
    ]


# --- offline mock: a small slot-filling script so the whole flow works without an API key
_MOCK_SCRIPT_FR = [
    "Je comprends. Pour bien vous orienter, quelle est la marque, le modèle et l'année de votre véhicule ?",
    "Merci. Quel est le kilométrage approximatif, et avez-vous un voyant allumé ou un code défaut ?",
    "D'accord. Puis-je avoir votre nom et prénom, ainsi que votre ville ?",
    "Parfait. Quel est le meilleur moment pour qu'un conseiller vous rappelle sur ce numéro ?",
]


def _mock_turn(call: CallSession, caller_text: str) -> AgentTurn:
    low = caller_text.lower()
    if any(w in low for w in ("au revoir", "merci c'est tout", "bye", "c'est tout")):
        return AgentTurn(goodbye(), "end")
    idx = max(0, call.turns - 1)
    if idx < len(_MOCK_SCRIPT_FR):
        return AgentTurn(_MOCK_SCRIPT_FR[idx])
    return AgentTurn(
        "Merci, j'ai noté toutes vos informations. Un conseiller vous rappelle très rapidement "
        "pour planifier votre diagnostic gratuit. Bonne journée !",
        "end",
    )


def next_turn(db: Session, call: CallSession, caller_text: str) -> AgentTurn:
    """Store what the caller said, ask the LLM what to answer, store the answer."""
    caller_text = (caller_text or "").strip()
    if caller_text:
        save_message(db, call, "caller", caller_text)
    call.turns += 1
    db.commit()
    db.refresh(call)

    if call.turns >= settings.AGENT_MAX_TURNS:
        turn = AgentTurn(goodbye(), "end")
    else:
        llm = get_llm()
        if llm.is_mock:
            turn = _mock_turn(call, caller_text)
        else:
            try:
                system = _system_prompt(db, call, _knowledge(db, call))
                raw = llm.complete(system, _history(call), kind="chat", max_tokens=350)
                data = extract_json(raw)
                if data and data.get("reply"):
                    action = data.get("action", "continue")
                    if action not in ("continue", "end", "transfer"):
                        action = "continue"
                    if action == "transfer" and not settings.HUMAN_TRANSFER_NUMBER:
                        action = "continue"
                    turn = AgentTurn(clean_reply(str(data["reply"])), action)
                else:
                    turn = AgentTurn(clean_reply(raw) or FALLBACK[_lang()])
            except LLMError:
                turn = AgentTurn(FALLBACK[_lang()])

    save_message(db, call, "agent", turn.reply)
    return turn
