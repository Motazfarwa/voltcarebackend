"""Knowledge retrieval (RAG) for the AI assistant: the right facts from OUR database, for each question.

Pipeline, for every customer message:

  1. Knowledge base: every active product (price, stock, warranty, compatible cars), vehicle model,
     symptom, fault code, guide section (split by heading) and the garage's own facts (services,
     prices, warranty, hours) becomes one short, self-contained "card". Rebuilt automatically when
     the data changes (a fingerprint of the cards is checked on each question: a new product is
     searchable on the next message).
  2. Query: the last customer messages (so "et pour une Yaris ?" still knows we talk about batteries).
  3. Hybrid search: BM25 keyword search (exact references, fault codes such as P0A80, model names)
     + semantic search with a multilingual embedding model (synonyms, paraphrases, French/English),
     merged with Reciprocal Rank Fusion.
  4. Reranking: a multilingual cross-encoder (jina-reranker-v2-base-multilingual) reads the question with each
     candidate and scores how well it answers it. Cards close to the best one (and above a floor) are kept.
  5. The kept cards are written into the system prompt, numbered and grouped, with the rule
     "answer from these facts, never invent a price, stock or compatibility".

Everything runs locally on the server (fastembed + ONNX, free, no API quota). If the models cannot
be loaded, the search falls back to keyword search only, and the assistant keeps working.
"""
import hashlib
import logging
import math
import re
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import Brand, FaultCode, Guide, Product, Symptom, VehicleModel

log = logging.getLogger("voltcare.rag")

CATEGORY = {
    "hv_pack_reconditioned": "Batterie haute tension reconditionnée",
    "hv_pack_new": "Batterie haute tension neuve",
    "hv_module": "Module de batterie",
    "battery_12v": "Batterie 12 V (batterie auxiliaire, de servitude)",
    "charger": "Recharge : chargeur, borne, wallbox, câble (charger, charging)",
    "accessory": "Accessoire",
}
POWERTRAIN = {"HEV": "hybride", "PHEV": "hybride rechargeable", "EV": "100 % électrique", "MHEV": "micro-hybride"}
KIND_LABEL = {"garage": "Garage", "product": "Produit", "vehicle": "Véhicule", "symptom": "Symptôme",
              "fault_code": "Code défaut", "guide": "Guide"}

# The garage's own facts (same as the website pages: Services, Footer, checkout).
GARAGE_FACTS = [
    ("Diagnostic batterie gratuit",
     "Diagnostic de la batterie hybride ou électrique : GRATUIT, sans engagement, environ 2 minutes en atelier. "
     "Lecture des codes défaut, mesure de chaque module, rapport envoyé par email. "
     "Réservation en ligne (page Diagnostic) ou par téléphone."),
    ("Équilibrage des modules",
     "Équilibrage de la batterie : dès 149 €. Charge et décharge contrôlées de chaque module, récupère de "
     "l'autonomie. Conseillé quand la batterie faiblit (autonomie en baisse, moteur thermique qui tourne plus)."),
    ("Réparation de batterie hybride",
     "Réparation : environ 400 à 1 200 €, seuls les modules faibles sont changés, modules testés avant montage. "
     "En moyenne 3 à 5 fois moins cher qu'un remplacement constructeur. Garantie de 12 à 24 mois. "
     "Prix exact donné après le diagnostic gratuit, sans surprise."),
    ("Remplacement de batterie",
     "Remplacement par une batterie reconditionnée ou neuve : dès 990 €. Ancienne batterie recyclée. "
     "Pose en atelier ou à domicile. Véhicule 100 % électrique : sur devis après diagnostic."),
    ("Garantie",
     "Garantie : 24 mois sur les batteries reconditionnées et les réparations (12 à 24 mois selon l'intervention). "
     "La garantie de chaque produit est indiquée sur sa fiche."),
    ("Horaires, déplacement et contact",
     "Ouvert 7 jours sur 7, réponse rapide. Techniciens habilités haute tension, intervention à domicile possible "
     "selon la zone. Téléphone : {phone}."),
    ("Commande, pose et paiement",
     "Boutique en ligne : livraison, retrait en atelier, ou pose par nos techniciens (forfait pose 89 €, "
     "en atelier ou à domicile). Paiement sur place ou par virement. Suivi de commande avec la référence "
     "de commande sur la page Suivi de commande."),
    ("Déroulement d'un rendez-vous",
     "1. Vous réservez en ligne ou par téléphone. 2. On teste la batterie devant vous. "
     "3. On vous donne un prix clair, sans surprise. 4. On répare ou on remplace, puis essai sur route."),
]

STOPWORDS = set("""a ai au aux avec ce ces c ca cela cet cette d dans de des du elle en est et etre eu il ils
j je l la le les leur lui m ma mais me meme mes moi mon n ne nos notre nous on ou par pas pour qu que qui s sa
se ses si son sur t ta te tes toi ton tu un une vos votre vous y bonjour merci svp s'il plait est-ce quel quelle
quels quelles combien comment est ont avoir fait faire peux peut pouvez voudrais veux besoin the is are of and to oui non ok daccord salut bonsoir hello hi thanks yes no
for in on my i do does have has what how""".split())
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8"}


@dataclass
class Card:
    id: str
    kind: str
    title: str
    text: str
    tokens: list[str] = field(default_factory=list)


@dataclass
class Hit:
    card: Card
    score: float      # reranker probability (0..1), or fused score when the reranker is off
    lexical: int      # rank in the keyword search (0 = not found)
    semantic: int     # rank in the semantic search (0 = not found)


# ---------------------------------------------------------------- text helpers
def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def tokenize(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z0-9]+", _fold(text)):
        if t in STOPWORDS or (len(t) < 2 and not t.isdigit()):
            continue
        if len(t) > 4 and t.endswith(("s", "x")) and not t[-2].isdigit():
            t = t[:-1]  # batteries -> batterie, hybrides -> hybride
        out.append(ROMAN.get(t, t))  # "Prius III" == "Prius 3"
    return out


def _money(value) -> str:
    return f"{float(value):,.0f} €".replace(",", " ")


def _years(m: VehicleModel) -> str:
    return f"{m.year_start}–{m.year_end}" if m.year_end else f"depuis {m.year_start}"


def _split_markdown(content: str, size: int) -> list[tuple[str, str]]:
    """Guide markdown -> [(section heading, text)], each piece at most ~size characters."""
    parts, heading, buf = [], "", []
    for line in content.splitlines():
        if line.startswith("#"):
            if "".join(buf).strip():
                parts.append((heading, "\n".join(buf).strip()))
            heading, buf = line.lstrip("# ").strip(), []
        else:
            buf.append(line)
    if "".join(buf).strip():
        parts.append((heading, "\n".join(buf).strip()))
    out = []
    for head, text in parts:
        text = re.sub(r"\*\*|__|`", "", text)
        while len(text) > size:
            cut = text.rfind("\n", 0, size)
            cut = cut if cut > size // 2 else text.rfind(". ", 0, size) + 1 or size
            out.append((head, text[:cut].strip()))
            text = text[cut:].strip()
        if text:
            out.append((head, text))
    return out


# ---------------------------------------------------------------- database -> cards
def build_cards(db: Session) -> list[Card]:
    s = get_settings()
    cards: list[Card] = []

    for i, (title, text) in enumerate(GARAGE_FACTS):
        cards.append(Card(f"garage:{i}", "garage", title, text.format(phone=s.PHONE_NUMBER or "voir le site")))

    products = db.scalars(select(Product).where(Product.is_active.is_(True))
                          .options(selectinload(Product.compatible_models).selectinload(VehicleModel.brand))).all()
    for p in products:
        compat = ", ".join(sorted(f"{m.brand.name} {m.name} ({_years(m)})" for m in p.compatible_models))
        stock = f"en stock ({p.stock})" if p.stock > 0 else "en rupture de stock (délai à confirmer par un conseiller)"
        price = _money(p.price) + (f" au lieu de {_money(p.compare_at_price)}" if p.compare_at_price else "")
        specs = ", ".join(x for x in (p.capacity, p.voltage) if x)
        text = (f"{p.name} (réf. {p.sku}). Catégorie : {CATEGORY.get(p.category, p.category)}. "
                f"Prix : {price}. Disponibilité : {stock}. Garantie : {p.warranty_months} mois."
                + (f" Caractéristiques : {specs}." if specs else "")
                + (f" {p.short_description}" if p.short_description
                   and not (p.description or "").startswith(p.short_description) else "")
                + (" " + re.sub(r"\s+", " ", p.description)[:600] if p.description else "")
                + (f" Compatible avec : {compat}." if compat else ""))
        cards.append(Card(f"product:{p.id}", "product", p.name, text))

    models = db.scalars(select(VehicleModel).join(Brand).where(VehicleModel.is_active.is_(True), Brand.is_active.is_(True))
                        .options(selectinload(VehicleModel.brand), selectinload(VehicleModel.products))).all()
    for m in models:
        prods = [p for p in m.products if p.is_active]
        offer = ("; ".join(f"{p.name} à {_money(p.price)}" for p in prods[:4])
                 if prods else "aucune batterie en boutique pour ce modèle : devis sur demande")
        battery = ", ".join(x for x in (f"{m.battery_kwh:g} kWh" if m.battery_kwh else "",
                                        f"{m.battery_voltage} V" if m.battery_voltage else "", m.battery_chemistry) if x)
        text = (f"{m.brand.name} {m.name} ({_years(m)}), {POWERTRAIN.get(m.powertrain, m.powertrain)}"
                + (f", {m.body_type}" if m.body_type else "") + f". Batterie : {battery}. "
                f"Pris en charge par l'atelier (diagnostic, équilibrage, réparation, remplacement). "
                f"Batteries disponibles : {offer}.")
        cards.append(Card(f"vehicle:{m.id}", "vehicle", f"{m.brand.name} {m.name}", text))

    brands = db.scalars(select(Brand.name).where(Brand.is_active.is_(True)).order_by(Brand.name)).all()
    if brands:
        cards.append(Card("garage:brands", "garage", "Marques prises en charge",
                          "Marques de véhicules hybrides et électriques prises en charge : " + ", ".join(brands) + "."))

    for sy in db.scalars(select(Symptom)).all():
        text = (f"{sy.title}. {sy.description} Gravité : {sy.severity}/5."
                + (f" Conseil : {sy.advice}" if sy.advice else ""))
        cards.append(Card(f"symptom:{sy.id}", "symptom", sy.title, text))

    for fc in db.scalars(select(FaultCode)).all():
        causes = "; ".join(fc.possible_causes or [])
        text = (f"Code défaut {fc.code} : {fc.title}. {fc.description}"
                + (f" Causes possibles : {causes}." if causes else "")
                + (f" Action recommandée : {fc.recommended_action}" if fc.recommended_action else "")
                + (" On peut rouler prudemment jusqu'à l'atelier." if fc.can_drive
                   else " NE PAS ROULER : faire remorquer ou intervenir à domicile.")
                + f" Gravité : {fc.severity}/5.")
        cards.append(Card(f"fault_code:{fc.code}", "fault_code", f"{fc.code} – {fc.title}", text))

    for g in db.scalars(select(Guide)).all():
        for i, (head, text) in enumerate(_split_markdown(g.content or "", s.RAG_CHUNK_CHARS)):
            title = f"{g.title} – {head}" if head else g.title
            cards.append(Card(f"guide:{g.id}:{i}", "guide", title, f"{title}. {text}"))
        if g.excerpt:
            cards.append(Card(f"guide:{g.id}:intro", "guide", g.title, f"{g.title}. {g.excerpt}"))

    for c in cards:
        c.tokens = tokenize(f"{c.title} {c.text}")
    return cards


# ---------------------------------------------------------------- keyword search (BM25)
class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75):
        self.docs = [Counter(d) for d in docs]
        self.lens = [len(d) for d in docs]
        self.avg = sum(self.lens) / max(len(docs), 1)
        df = Counter(t for d in self.docs for t in d)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: list[str]) -> list[float]:
        out = []
        for d, ln in zip(self.docs, self.lens):
            sc = 0.0
            for t in set(query):
                f = d.get(t)
                if f:
                    sc += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * ln / self.avg))
            out.append(sc)
        return out


# ---------------------------------------------------------------- local models (loaded once)
class _Models:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.embedder = None
        self.reranker = None
        self.tried = False

    def load(self) -> None:
        with self.lock:
            if self.tried:
                return
            self.tried = True
            s = get_settings()
            try:
                from fastembed import TextEmbedding  # noqa: PLC0415

                t = time.time()
                self.embedder = TextEmbedding(s.RAG_EMBED_MODEL, cache_dir=s.RAG_MODELS_DIR)
                log.info("RAG embedding model %s loaded in %.1fs", s.RAG_EMBED_MODEL, time.time() - t)
            except Exception:
                log.exception("RAG: embedding model unavailable, keyword search only")
            if s.RAG_RERANK_MODEL:
                try:
                    from fastembed.rerank.cross_encoder import TextCrossEncoder  # noqa: PLC0415

                    t = time.time()
                    self.reranker = TextCrossEncoder(s.RAG_RERANK_MODEL, cache_dir=s.RAG_MODELS_DIR)
                    log.info("RAG reranker %s loaded in %.1fs", s.RAG_RERANK_MODEL, time.time() - t)
                except Exception:
                    log.exception("RAG: reranker unavailable, results ordered by hybrid search")


_models = _Models()


class _Index:
    """Cards + BM25 + embeddings. Embeddings are cached by card text: only changed cards are re-embedded."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.fingerprint = ""
        self.cards: list[Card] = []
        self.bm25: BM25 | None = None
        self.vectors = None          # numpy matrix, one normalized row per card
        self.cache: dict[str, object] = {}

    def refresh(self, db: Session) -> None:
        cards = build_cards(db)
        fp = hashlib.sha1("\n".join(c.id + c.text for c in cards).encode()).hexdigest()
        if fp == self.fingerprint:
            return
        with self.lock:
            if fp == self.fingerprint:
                return
            vectors = None
            if _models.embedder is not None:
                import numpy as np  # noqa: PLC0415

                keys = [hashlib.sha1(c.text.encode()).hexdigest() for c in cards]
                todo = [(k, c.text) for k, c in zip(keys, cards) if k not in self.cache]
                if todo:
                    for (k, _), v in zip(todo, _models.embedder.embed([t for _, t in todo], batch_size=32)):
                        self.cache[k] = v / (np.linalg.norm(v) or 1.0)
                vectors = np.vstack([self.cache[k] for k in keys]) if keys else None
                self.cache = {k: self.cache[k] for k in keys}
            self.cards, self.vectors = cards, vectors
            self.bm25 = BM25([c.tokens for c in cards])
            self.fingerprint = fp
            log.info("RAG index: %s cards (%s)", len(cards), dict(Counter(c.kind for c in cards)))


_index = _Index()


# ---------------------------------------------------------------- search
def build_query(messages: list[str], max_messages: int = 3) -> tuple[str, str]:
    """(latest customer message, the previous ones as context)."""
    msgs = [m.strip() for m in messages if m and m.strip()][-max_messages:]
    if not msgs:
        return "", ""
    return msgs[-1][-400:], " ".join(msgs[:-1])[-400:]


def _rankings(query: str, n: int) -> tuple[list[int], list[int]]:
    """Keyword (BM25) ranking and semantic (embedding) ranking of the cards for one query."""
    cards = _index.cards
    tokens = tokenize(query)
    lex = _index.bm25.scores(tokens) if tokens else [0.0] * len(cards)
    lex_rank = [i for i in sorted(range(len(cards)), key=lambda i: -lex[i]) if lex[i] > 0][:n]
    sem_rank: list[int] = []
    if _models.embedder is not None and _index.vectors is not None:
        import numpy as np  # noqa: PLC0415

        qv = next(iter(_models.embedder.query_embed([query])))
        sims = _index.vectors @ (qv / (np.linalg.norm(qv) or 1.0))
        sem_rank = [int(i) for i in np.argsort(-sims)[:n]]
    return lex_rank, sem_rank


def search(db: Session, query: str, context: str = "", top_k: int | None = None) -> list[Hit]:
    """`query` = the customer's latest message, `context` = what they said just before (optional)."""
    s = get_settings()
    top_k = top_k or s.RAG_TOP_K
    query, context = (query or "").strip(), (context or "").strip()
    if not s.RAG_ENABLED or not query:
        return []
    _models.load()
    _index.refresh(db)
    cards, n_cand = _index.cards, s.RAG_CANDIDATES
    if not cards:
        return []
    q_tokens = tokenize(query)
    if not q_tokens:  # "bonjour", "merci", "oui"...: nothing to look up
        return []

    # 1-2) keyword + semantic rankings for the latest message, and (weaker) for message + context,
    #      so "et pour elle ?" still finds the car mentioned before, without drowning a new topic
    lex_rank, sem_rank = _rankings(query, n_cand)
    rankings = [(lex_rank, 1.0), (sem_rank, 1.0)]
    if context:
        rankings += [(r, 0.5) for r in _rankings(f"{context} {query}", n_cand)]

    # 3) Reciprocal Rank Fusion; an exact fault code (P0A80...) is always a candidate
    fused: dict[int, float] = {}
    for ranking, weight in rankings:
        for r, i in enumerate(ranking):
            fused[i] = fused.get(i, 0.0) + weight / (60 + r + 1)
    exact = {t.upper() for t in re.findall(r"\b[PBCU][0-9][0-9A-F]{3}\b", query, re.I)}  # OBD codes: P0A80, U0100
    for i, c in enumerate(cards):
        if c.kind == "fault_code" and c.id.split(":", 1)[1].upper() in exact:
            fused[i] = fused.get(i, 0.0) + 1.0
    cand = sorted(fused, key=lambda i: -fused[i])[:n_cand]
    if not cand:
        return []
    # the reranker reads the latest message; a short follow-up ("c'est combien ?") gets its context
    rerank_query = query if len(q_tokens) >= 3 or not context else f"{context} {query}"[-500:]
    lex_pos = {i: r + 1 for r, i in enumerate(lex_rank)}
    sem_pos = {i: r + 1 for r, i in enumerate(sem_rank)}

    # 4) reranking with the cross-encoder
    if _models.reranker is not None:
        try:
            raw = list(_models.reranker.rerank(rerank_query, [cards[i].text[:s.RAG_RERANK_CHARS] for i in cand], batch_size=16))
            probs = [1 / (1 + math.exp(-x)) for x in raw]
            # final score: mostly the reranker, plus the hybrid rank as a tie-breaker when the reranker
            # hesitates (scores are not calibrated, e.g. a question in English about French cards)
            p_max, f_max = max(probs) or 1.0, max(min(fused[i], 1.0) for i in cand) or 1.0
            hits = []
            for i, p in zip(cand, probs):
                if p < s.RAG_MIN_SCORE:
                    continue
                score = 0.75 * p / p_max + 0.25 * min(fused[i], 1.0) / f_max
                if cards[i].kind == "fault_code" and cards[i].id.split(":", 1)[1].upper() in exact:
                    score = 2.0  # the customer gave this exact code
                hits.append(Hit(cards[i], score, lex_pos.get(i, 0), sem_pos.get(i, 0)))
            hits.sort(key=lambda h: -h.score)
            best = min(hits[0].score, 1.0) if hits else 0
            return [h for h in hits if h.score >= best * s.RAG_RELATIVE_SCORE][:top_k]
        except Exception:
            log.exception("RAG rerank failed, using hybrid order")
    top = fused[cand[0]]
    return [Hit(cards[i], fused[i] / top, lex_pos.get(i, 0), sem_pos.get(i, 0))
            for i in cand[:top_k] if fused[i] >= top * 0.5]


def format_context(hits: list[Hit]) -> str:
    """Numbered cards for the system prompt, most relevant first."""
    if not hits:
        return ("(Aucune information de notre base ne correspond précisément à ce message : n'invente rien, "
                "pose une question pour préciser ou propose qu'un conseiller rappelle.)")
    return "\n".join(f"[{n}] {KIND_LABEL.get(h.card.kind, h.card.kind)} – {h.card.text}" for n, h in enumerate(hits, 1))


def warm_up() -> None:
    """Load the models and build the index in the background at startup (first answer stays fast)."""
    from app.database import SessionLocal  # noqa: PLC0415

    def run():
        if not get_settings().RAG_ENABLED:
            return
        db = SessionLocal()
        try:
            t = time.time()
            search(db, "batterie hybride Toyota Prius diagnostic")
            log.info("RAG ready in %.1fs", time.time() - t)
        except Exception:
            log.exception("RAG warm-up failed")
        finally:
            db.close()

    threading.Thread(target=run, name="rag-warmup", daemon=True).start()
