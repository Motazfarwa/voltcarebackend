"""After a call: transcribe the recording, analyse the discussion, save a report, email it.

Phone calls are between the customer and an employee; the AI only listens
(through the dual-channel recording). Web chats are between a visitor and the
website AI assistant. Both end up as a CallReport emailed to MANAGER_EMAIL.

Everything here runs as a FastAPI BackgroundTask with its own DB session.
"""
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import CallMessage, CallReport, CallSession
from app.services import transcriber
from app.services.email_service import EmailNotConfigured, build_report_email, send_email
from app.services.llm import LLMError, extract_json, get_llm

log = logging.getLogger("voltcare.analyzer")
settings = get_settings()

INTENTS = [
    "diagnostic", "reparation", "remplacement", "achat_batterie", "devis",
    "rendez_vous", "suivi_commande", "reclamation", "information", "autre",
]
OUTCOMES = [
    "rdv_pris", "devis_a_envoyer", "a_rappeler", "vente", "information_donnee", "perdu",
    "message_vocal", "appel_manque",
]
SPEAKER = {"caller": "CLIENT", "employee": "CONSEILLER", "agent": "ASSISTANT IA"}

ANALYSIS_PROMPT = """Tu es l'analyste qualité et commercial de {app}, atelier de batteries hybrides et électriques.
Voici la transcription d'un {kind}. Analyse-la et réponds UNIQUEMENT avec un objet JSON valide,
sans texte autour, avec exactement ces clés :

{{
  "summary": "résumé factuel en 3 à 5 phrases, en {lang}",
  "caller_intent": "une valeur parmi {intents}",
  "outcome": "une valeur parmi {outcomes}",
  "sentiment": "positive | neutral | negative  (ressenti du client)",
  "urgency": "low | medium | high  (high = véhicule immobilisé, sécurité, client mécontent)",
  "lead_score": entier 0-100 (probabilité de vente ou de rendez-vous),
  "customer_name": "nom du client si mentionné, sinon chaîne vide",
  "callback_number": "numéro de rappel mentionné, sinon chaîne vide",
  "vehicle": "marque modèle année kilométrage si mentionnés, sinon chaîne vide",
  "symptoms": ["symptômes, voyants ou codes défaut cités"],
  "commitments": ["engagements pris envers le client : prix annoncé, rappel promis, date de RDV..."],
  "action_items": ["actions concrètes pour le gérant ou l'équipe"],
  "employee_score": {employee_score_rule},
  "employee_strengths": ["points forts du conseiller (vide si pas de conseiller)"],
  "employee_improvements": ["axes d'amélioration concrets pour le conseiller (vide si pas de conseiller)"]
}}

Pour évaluer le conseiller : accueil, écoute, questions posées (véhicule, symptômes, codes),
clarté des explications et des prix, proposition du diagnostic gratuit, prise de rendez-vous
ou de coordonnées, conclusion avec une prochaine étape claire.
La transcription peut être en français, en arabe ou en dialecte tunisien (derja), souvent mélangés :
comprends-la telle quelle et rédige tout le rapport en {lang}.
La transcription est automatique : elle contient des mots mal reconnus (noms, modèles de véhicules,
numéros). Reconstitue le sens probable à partir du contexte d'un garage de batteries hybrides
(ex. « Toyota M3 » peut être une Toyota Auris/Yaris/Prius ; un numéro dicté peut être découpé) et
signale entre parenthèses « (à confirmer) » ce qui reste incertain. Prends en compte TOUTE la conversation,
du début à la fin : chaque demande, question, information donnée (nom, véhicule, numéro, problème) doit
apparaître dans le résumé ou les listes. N'invente rien qui ne figure pas dans la transcription.
Numéro appelant : {caller}
"""


def _caller_label(call: CallSession) -> str:
    # garage mobile recordings of a saved contact carry the contact name instead of the number
    rid = call.recording_sid or ""
    contact = rid.removeprefix("contact:") if rid.startswith("contact:") else ""
    if contact:
        return f"{call.from_number or 'numéro inconnu'} (contact « {contact} » dans le téléphone du garage)"
    return call.from_number or "inconnu"


def _transcript(call: CallSession) -> str:
    def ts(m):
        if m.offset_seconds is None:
            return ""
        return f"[{int(m.offset_seconds // 60):02d}:{int(m.offset_seconds % 60):02d}] "
    return "\n".join(f"{ts(m)}{SPEAKER.get(m.role, m.role.upper())}: {m.content}" for m in call.messages)


def _heuristic_analysis(call: CallSession) -> dict:
    """Offline fallback (no LLM key or LLM error): simple keyword analysis."""
    text = " ".join(m.content for m in call.messages if m.role == "caller").lower()
    n_caller = sum(1 for m in call.messages if m.role == "caller")
    has_employee = any(m.role == "employee" for m in call.messages)
    if call.status == "missed" or n_caller == 0:
        return {
            "summary": "Appel manqué : le client a appelé mais personne n'a décroché et aucun message n'a été laissé.",
            "caller_intent": "autre", "outcome": "appel_manque", "sentiment": "neutral", "urgency": "medium",
            "lead_score": 30, "customer_name": "", "callback_number": call.from_number, "vehicle": "",
            "symptoms": [], "commitments": [], "action_items": [f"Rappeler le {call.from_number} rapidement."],
            "employee_score": None, "employee_strengths": [], "employee_improvements": [],
        }
    intent = "information"
    for kw, val in [
        ("rendez", "rendez_vous"), ("devis", "devis"), ("prix", "devis"), ("acheter", "achat_batterie"),
        ("commande", "suivi_commande"), ("remplac", "remplacement"), ("répar", "reparation"),
        ("repar", "reparation"), ("diagnost", "diagnostic"), ("voyant", "diagnostic"), ("plainte", "reclamation"),
    ]:
        if kw in text:
            intent = val
            break
    urgent = any(k in text for k in ("rouge", "fumée", "brûl", "bloqué", "immobilis", "ne démarre"))
    negative = any(k in text for k in ("inadmissible", "furieux", "pas content", "arnaque", "plainte"))
    symptoms = [k for k in ("voyant", "autonomie", "perte de puissance", "ventilateur", "ne démarre pas", "charge") if k in text]
    phone = re.search(r"(\+?\d[\d .-]{7,}\d)", text)
    return {
        "summary": f"Échange de {n_caller} intervention(s) du client. Intention détectée : {intent}. "
                   f"Propos du client : « {text[:240]} ».",
        "caller_intent": intent,
        "outcome": "message_vocal" if call.status == "voicemail" else "a_rappeler",
        "sentiment": "negative" if negative else "neutral",
        "urgency": "high" if urgent else "medium",
        "lead_score": min(95, 20 + n_caller * 10 + (15 if intent in ("rendez_vous", "devis", "achat_batterie") else 0)),
        "customer_name": "", "callback_number": phone.group(1) if phone else call.from_number,
        "vehicle": "", "symptoms": symptoms, "commitments": [],
        "action_items": ["Rappeler le client pour qualifier le besoin et proposer le diagnostic gratuit."],
        "employee_score": None if not has_employee else 60,
        "employee_strengths": [], "employee_improvements": [],
    }


def _clean(data: dict, call: CallSession) -> dict:
    def as_list(v):
        if isinstance(v, list):
            return [str(x) for x in v if str(x).strip()][:12]
        return [str(v)] if v else []

    def as_int(v, default=0):
        try:
            return max(0, min(100, int(v)))
        except (TypeError, ValueError):
            return default

    has_employee = any(m.role == "employee" for m in call.messages)
    return {
        "summary": str(data.get("summary", ""))[:4000],
        "caller_intent": data.get("caller_intent") if data.get("caller_intent") in INTENTS else "autre",
        "outcome": data.get("outcome") if data.get("outcome") in OUTCOMES else "",
        "sentiment": data.get("sentiment") if data.get("sentiment") in ("positive", "neutral", "negative") else "neutral",
        "urgency": data.get("urgency") if data.get("urgency") in ("low", "medium", "high") else "medium",
        "lead_score": as_int(data.get("lead_score")),
        "customer_name": str(data.get("customer_name", ""))[:255],
        "callback_number": str(data.get("callback_number", "") or (call.from_number if call.channel == "phone" else ""))[:50],
        "vehicle": str(data.get("vehicle", ""))[:255],
        "symptoms": as_list(data.get("symptoms")),
        "commitments": as_list(data.get("commitments")),
        "action_items": as_list(data.get("action_items")),
        "employee_score": as_int(data.get("employee_score"), None) if has_employee and data.get("employee_score") is not None else None,
        "employee_strengths": as_list(data.get("employee_strengths")) if has_employee else [],
        "employee_improvements": as_list(data.get("employee_improvements")) if has_employee else [],
    }


def analyze_call(db: Session, call: CallSession) -> CallReport:
    llm = get_llm()
    has_dialogue = any(m.role == "caller" for m in call.messages)
    has_employee = any(m.role == "employee" for m in call.messages)
    kind = ("appel téléphonique entre un client et un conseiller de l'atelier" if has_employee
            else "message vocal laissé par un client" if call.status == "voicemail"
            else "échange écrit entre un visiteur du site et l'assistant IA")
    data = None
    if has_dialogue and not llm.is_mock:
        try:
            prompt = ANALYSIS_PROMPT.format(
                app=settings.APP_NAME,
                kind=kind,
                lang="français" if settings.AGENT_LANGUAGE == "fr" else "anglais",
                intents=" | ".join(INTENTS),
                outcomes=" | ".join(OUTCOMES),
                employee_score_rule="entier 0-100 (qualité de la prise en charge par le conseiller)" if has_employee else "null",
                caller=_caller_label(call),
            )
            raw = llm.complete(prompt, [{"role": "user", "content": _transcript(call)}], kind="analysis", max_tokens=1500)
            data = extract_json(raw)
        except LLMError:
            data = None
    if not data:
        data = _heuristic_analysis(call)

    fields = _clean(data, call)
    report = call.report or CallReport(call_id=call.id)
    for k, v in fields.items():
        setattr(report, k, v)
    report.raw = data
    db.add(report)
    db.commit()
    db.refresh(report)
    db.refresh(call)
    return report


def email_report(db: Session, call: CallSession, report: CallReport) -> CallReport:
    subject, html_body, text_body = build_report_email(call, report)
    try:
        send_email(settings.MANAGER_EMAIL, subject, html_body, text_body)
        report.email_sent = True
        report.email_sent_at = datetime.now(timezone.utc)
        report.email_error = None
    except EmailNotConfigured as exc:
        report.email_sent = False
        report.email_error = str(exc)
    except Exception as exc:  # SMTP auth error, network...
        log.exception("Could not send report email")
        report.email_sent = False
        report.email_error = f"{type(exc).__name__}: {exc}"[:1000]
    db.commit()
    return report


SPEAKERS_PROMPT = """Voici, phrase par phrase, la transcription automatique d'un appel téléphonique entre
un CLIENT et un CONSEILLER de {app} (atelier de batteries hybrides et électriques). Les deux voix sont
sur la même piste : décide qui parle à chaque ligne d'après le sens (le conseiller accueille au nom du
garage, propose diagnostic, prix, rendez-vous ; le client décrit son véhicule, son problème, pose des
questions). Une ligne ambiguë suit en général la logique question / réponse.
Réponds UNIQUEMENT avec un objet JSON : {{"roles": ["C" ou "G" pour chaque ligne, dans l'ordre]}}
(C = client, G = conseiller du garage), exactement {n} valeurs."""


def assign_speakers(segments: list) -> list:
    """Label each sentence of a one-track recording as client / employee with the LLM, then merge.
    Without an LLM (or if it fails) everything stays attributed to the client."""
    llm = get_llm()
    if len(segments) > 1 and not llm.is_mock:
        lines = "\n".join(f"{i + 1}. {s.text}" for i, s in enumerate(segments))
        try:
            raw = llm.complete(SPEAKERS_PROMPT.format(app=settings.APP_NAME, n=len(segments)),
                               [{"role": "user", "content": lines}], kind="analysis", max_tokens=20 + 8 * len(segments))
            roles = (extract_json(raw) or {}).get("roles") or []
            if len(roles) == len(segments):
                for seg, r in zip(segments, roles):
                    seg.role = "employee" if str(r).strip().upper().startswith("G") else "caller"
            else:
                log.warning("Speaker split: %s labels for %s lines, kept as client", len(roles), len(segments))
        except LLMError:
            log.warning("Speaker split failed, transcript kept as client")
    return transcriber._merge_close(segments)


def transcribe_call(db: Session, call: CallSession) -> None:
    """Download the recording, transcribe each speaker, replace the stored transcript."""
    call.transcript_status = "pending"
    db.commit()
    try:
        if call.status == "voicemail":
            segments = transcriber.transcribe_recording(call.recording_url, customer_only=True)
        elif call.call_sid.startswith("mobile-"):
            segments = assign_speakers(transcriber.transcribe_recording(call.recording_url, merge=False))
        else:
            segments = transcriber.transcribe_recording(call.recording_url)
    except transcriber.TranscriptionError as exc:
        call.transcript_status, call.transcript_error = "failed", str(exc)
        db.commit()
        log.warning("Transcription failed for call %s: %s", call.id, exc)
        return
    db.execute(delete(CallMessage).where(CallMessage.call_id == call.id))
    for seg in segments:
        db.add(CallMessage(call_id=call.id, role=seg.role, content=seg.text, offset_seconds=seg.start))
    call.transcript_status, call.transcript_error = "done", None
    if call.status == "voicemail" and not segments:
        call.status = "missed"  # nobody spoke after the greeting: a plain missed call
    db.commit()
    db.refresh(call)


def _link_lead(db: Session, call: CallSession, report: CallReport) -> None:
    """Attach phone calls to the customer's lead (created if needed) with a timeline entry."""
    if call.channel != "phone":
        return
    from app.services import crm

    lead = crm.upsert_lead(db, name=report.customer_name, phone=report.callback_number or call.from_number,
                           vehicle=report.vehicle, source="appel", commit=False, site=call.site)
    if call.status in ("missed",):
        crm.add_event(db, lead, "missed_call", "Appel manqué", "", "call", call.id)
    else:
        crm.add_event(db, lead, "call", "Appel " + ("(message vocal)" if call.status == "voicemail" else "avec un conseiller"),
                      report.summary, "call", call.id)
        if lead.status == "nouveau":
            crm.set_status(db, lead, "contacte")
    db.commit()


def process_finished_call(call_id: int, transcribe: bool = False) -> None:
    """Background entry point: (transcribe) + analyse + store + email. Safe to call more than once."""
    db = SessionLocal()
    try:
        call = db.get(CallSession, call_id)
        if not call:
            return
        answered = call.status == "completed"
        if call.report and (call.report.email_sent or not answered) and not transcribe:
            return  # already done (Twilio can send several callbacks)
        if transcribe and call.recording_url:
            transcribe_call(db, call)
        report = analyze_call(db, call)
        _link_lead(db, call, report)
        # The manager gets an email only for calls somebody answered, once the call is over and the
        # AI report is ready. Missed calls stay visible in "Appels IA".
        if call.status == "completed":
            email_report(db, call, report)
        log.info("Call %s processed (lead %s, employee %s, email sent=%s)",
                 call.id, report.lead_score, report.employee_score, report.email_sent)
    except Exception:
        log.exception("Failed to process call %s", call_id)
    finally:
        db.close()
