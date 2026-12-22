"""Back-office API (admin only): overview, analytics, leads, quotes & invoices, calendar,
mailbox, website chats, finances, vehicles catalog, company settings."""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, true
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.database import get_db
from app.models import (
    Appointment, Brand, CallReport, CallSession, ContactRequest, DiagnosticRequest, Document, Expense, Lead,
    LeadEvent, MailMessage, Order, VehicleModel,
)
from app.security import require_admin_or_sync
from app.services import crm

router = APIRouter(prefix="/api/admin", tags=["back-office"], dependencies=[Depends(require_admin_or_sync)])
UTC = timezone.utc


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def now() -> datetime:
    return datetime.now(UTC)


def day_start(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=UTC)


# =================================================================== schemas
class EventOut(ORM):
    id: int
    kind: str
    title: str
    detail: str
    ref_type: str
    ref_id: int | None
    created_at: datetime


class LeadOut(ORM):
    site: str = "voltcare"
    id: int
    name: str
    email: str
    phone: str
    city: str
    vehicle: str
    source: str
    status: str
    value_estimate: float
    tags: list[str]
    notes: str
    created_at: datetime
    updated_at: datetime


class LeadIn(BaseModel):
    name: str = Field(min_length=1)
    site: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    vehicle: str = ""
    source: str = "autre"
    value_estimate: float = 0
    notes: str = ""


class LeadPatch(BaseModel):
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    vehicle: str | None = None
    status: str | None = None
    value_estimate: float | None = None
    tags: list[str] | None = None
    notes: str | None = None


class NoteIn(BaseModel):
    text: str = Field(min_length=1)


class DocLine(BaseModel):
    label: str
    qty: float = 1
    unit_price: float = 0
    vat: float = 20


class DocIn(BaseModel):
    kind: str = "devis"
    lead_id: int | None = None
    client_name: str = ""
    client_email: str = ""
    client_phone: str = ""
    client_address: str = ""
    vehicle: str = ""
    lines: list[DocLine] = []
    notes: str = ""
    # set by the offline invoicing program (facturation/): its own number series and the issue date
    number: str = Field("", max_length=40)
    issued_at: datetime | None = None
    status: str = ""  # "envoye" for an invoice already issued (handed to the client) by the offline program


class DocOut(ORM):
    site: str = "voltcare"
    id: int
    kind: str
    number: str
    lead_id: int | None
    quote_id: int | None
    client_name: str
    client_email: str
    client_phone: str
    client_address: str
    vehicle: str
    lines: list[dict]
    subtotal: float
    vat_total: float
    total: float
    status: str
    notes: str
    issued_at: datetime
    valid_until: datetime | None
    sent_at: datetime | None
    accepted_at: datetime | None
    paid_at: datetime | None


class DocDetail(DocOut):
    html: str = ""


class SendIn(BaseModel):
    to: str | None = None
    message: str = ""


class AcceptIn(BaseModel):
    create_invoice: bool = True


class ApptIn(BaseModel):
    lead_id: int | None = None
    title: str
    kind: str = "diagnostic"
    start: datetime
    end: datetime
    location: str = "Atelier"
    notes: str = ""


class ApptPatch(BaseModel):
    title: str | None = None
    kind: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    location: str | None = None
    notes: str | None = None
    done: bool | None = None


class ApptOut(ORM):
    id: int
    site: str = "voltcare"
    lead_id: int | None
    title: str
    kind: str
    start: datetime
    end: datetime
    location: str
    notes: str
    done: bool


class MailOut(ORM):
    id: int
    site: str = "voltcare"
    direction: str
    lead_id: int | None
    from_addr: str
    to_addr: str
    subject: str
    body_html: str
    body_text: str
    read: bool
    error: str | None
    created_at: datetime


class MailIn(BaseModel):
    to: str
    subject: str
    body: str
    lead_id: int | None = None


class ExpenseIn(BaseModel):
    label: str
    site: str | None = None  # None = site selected in the back-office; "" = shared
    category: str = "pieces"
    amount: float = Field(gt=0)
    date: datetime | None = None


class ExpenseOut(ORM):
    id: int
    site: str = ""
    label: str
    category: str
    amount: float
    date: datetime


class ToggleIn(BaseModel):
    is_active: bool


# =================================================================== overview
def _site(model, site: str | None):
    """WHERE clause restricting to one website (or nothing when all sites are shown)."""
    return model.site == site if site else true()


def _target_site(site: str | None, lead: "Lead | None" = None) -> str:
    """Website a record created in the back-office belongs to: the client's site, else the site selected
    in the back-office, else the main site."""
    from app.sites import normalize

    if lead is not None:
        return lead.site
    return normalize(site)


def _sum_paid(db: Session, start: datetime, end: datetime, site: str | None = None) -> float:
    inv = db.scalar(select(func.coalesce(func.sum(Document.total), 0)).where(
        Document.kind == "facture", Document.status == "payee", Document.paid_at >= start, Document.paid_at < end, _site(Document, site)))
    orders = db.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(
        Order.status == "completed", Order.created_at >= start, Order.created_at < end, _site(Order, site)))
    return float(inv or 0) + float(orders or 0)


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _delta(cur: float, prev: float) -> float | None:
    if not prev:
        return None
    return round((cur - prev) / prev * 100, 1)


@router.get("/overview")
def overview(site: str | None = None, db: Session = Depends(get_db)):
    company = crm.get_company(db, site)
    t = now()
    p30, p60 = t - timedelta(days=30), t - timedelta(days=60)
    rev, rev_prev = _sum_paid(db, p30, t, site), _sum_paid(db, p60, p30, site)
    leads = db.scalar(select(func.count(Lead.id)).where(Lead.created_at >= p30, _site(Lead, site)))
    leads_prev = db.scalar(select(func.count(Lead.id)).where(Lead.created_at >= p60, Lead.created_at < p30, _site(Lead, site)))
    pending = db.scalars(select(Document).where(Document.kind == "devis", Document.status == "envoye", _site(Document, site))).all()
    sent30 = db.scalar(select(func.count(Document.id)).where(Document.kind == "devis", Document.sent_at >= p30, _site(Document, site)))
    acc30 = db.scalar(select(func.count(Document.id)).where(Document.kind == "devis", Document.accepted_at >= p30, _site(Document, site)))
    calls30 = db.scalar(select(func.count(CallSession.id)).where(CallSession.channel == "phone", CallSession.started_at >= p30, _site(CallSession, site)))

    # weekly revenue (12 weeks) + daily leads sparkline (30 days)
    weeks = []
    for k in range(11, -1, -1):
        s = day_start((t - timedelta(weeks=k + 1)).date())
        e = day_start((t - timedelta(weeks=k)).date())
        weeks.append({"label": e.strftime("%d/%m"), "value": round(_sum_paid(db, s, e, site), 2)})
    lead_days = defaultdict(int)
    for (c,) in db.execute(select(Lead.created_at).where(Lead.created_at >= p30, _site(Lead, site))).all():
        lead_days[c.date().isoformat()] += 1
    spark = [lead_days.get((t - timedelta(days=i)).date().isoformat(), 0) for i in range(29, -1, -1)]

    today0 = day_start(t.date())
    agenda_q = select(Appointment).where(Appointment.start >= today0, Appointment.start < today0 + timedelta(days=1), _site(Appointment, site))
    agenda = db.scalars(agenda_q.order_by(Appointment.start)).all()
    recent_calls = db.scalars(select(CallSession).options(selectinload(CallSession.report))
                              .where(CallSession.channel == "phone", _site(CallSession, site)).order_by(CallSession.started_at.desc()).limit(5)).all()

    tasks = []
    for c in recent_calls:
        if c.report and c.report.action_items:
            tasks.append({"kind": "appel", "title": c.report.action_items[0], "detail": f"Suite à l'appel de {c.report.customer_name or c.from_number}", "link": f"/admin/appels/{c.id}"})
    for doc in sorted(pending, key=lambda d: d.sent_at or t, reverse=True):
        if doc.sent_at and 3 <= (t - doc.sent_at).days <= 30:
            tasks.append({"kind": "relance", "title": f"Relancer {doc.client_name}", "detail": f"Devis {doc.number} · {crm.fmt_eur(doc.total)} · envoyé il y a {(t - doc.sent_at).days} jours", "link": f"/admin/documents/{doc.id}"})
    for lead in db.scalars(select(Lead).where(Lead.status == "nouveau", Lead.created_at < t - timedelta(hours=24), _site(Lead, site)).order_by(Lead.created_at.desc()).limit(3)).all():
        tasks.append({"kind": "lead", "title": f"Contacter {lead.name}", "detail": "Nouveau lead sans réponse depuis plus de 24 h", "link": f"/admin/leads/{lead.id}"})
    sources = Counter(s for (s,) in db.execute(select(Lead.source).where(Lead.created_at >= p30, _site(Lead, site))).all())
    by_site = Counter(s for (s,) in db.execute(select(Lead.site).where(Lead.created_at >= p30)).all())

    return {
        "manager": company.get("manager_name", "Responsable"),
        "kpis": [
            {"key": "revenue", "label": "Chiffre d'affaires (30 j)", "value": round(rev, 2), "format": "eur", "delta": _delta(rev, rev_prev)},
            {"key": "leads", "label": "Nouveaux leads (30 j)", "value": leads, "format": "int", "delta": _delta(leads, leads_prev), "spark": spark},
            {"key": "pending", "label": "Devis en attente", "value": round(sum(float(d.total) for d in pending), 2), "format": "eur", "sub": f"{len(pending)} devis"},
            {"key": "conversion", "label": "Taux d'acceptation", "value": round(acc30 / sent30 * 100, 1) if sent30 else 0, "format": "pct", "sub": f"{acc30} / {sent30} devis"},
            {"key": "calls", "label": "Appels traités (30 j)", "value": calls30, "format": "int"},
        ],
        "revenue_weeks": weeks,
        "sources": [{"source": k, "label": _cap(crm.SOURCE_LABELS.get(k, k)), "value": v} for k, v in sources.most_common()],
        "agenda": [ApptOut.model_validate(a).model_dump() for a in agenda],
        "recent_calls": [{"id": c.id, "name": (c.report.customer_name if c.report else "") or c.from_number, "status": c.status,
                          "started_at": c.started_at, "duration": c.duration_seconds,
                          "summary": c.report.summary if c.report else "", "lead_score": c.report.lead_score if c.report else None,
                          "employee_score": c.report.employee_score if c.report else None,
                          "outcome": c.report.outcome if c.report else ""} for c in recent_calls],
        "tasks": tasks[:7],
        "sites": [{"site": k, "label": get_settings().sites.get(k, k), "value": by_site.get(k, 0)} for k in get_settings().sites],
    }


@router.get("/analytics")
def analytics(days: int = 30, site: str | None = None, db: Session = Depends(get_db)):
    t = now()
    since = t - timedelta(days=days)
    leads = db.scalars(select(Lead).where(Lead.created_at >= since, _site(Lead, site))).all()
    per_day = defaultdict(int)
    for l in leads:
        per_day[l.created_at.date().isoformat()] += 1
    series = [{"date": (t - timedelta(days=i)).strftime("%d/%m"), "leads": per_day.get((t - timedelta(days=i)).date().isoformat(), 0)}
              for i in range(days - 1, -1, -1)]
    calls = db.scalars(select(CallSession).options(selectinload(CallSession.report))
                       .where(CallSession.channel == "phone", CallSession.started_at >= since, _site(CallSession, site))).all()
    call_days = defaultdict(lambda: {"repondus": 0, "manques": 0})
    for c in calls:
        k = c.started_at.date().isoformat()
        call_days[k]["manques" if c.status in ("missed", "voicemail") else "repondus"] += 1
    for row in series:
        d = datetime.strptime(row["date"] + f"/{t.year}", "%d/%m/%Y").date().isoformat()
        row.update(call_days.get(d, {"repondus": 0, "manques": 0}))
    quotes = db.scalars(select(Document).where(Document.kind == "devis", Document.issued_at >= since, _site(Document, site))).all()
    invoices_paid = db.scalar(select(func.count(Document.id)).where(Document.kind == "facture", Document.status == "payee", Document.paid_at >= since, _site(Document, site)))
    emp = [c.report.employee_score for c in calls if c.report and c.report.employee_score is not None]
    diag = Counter(v for (v,) in db.execute(select(DiagnosticRequest.verdict).where(DiagnosticRequest.created_at >= since, _site(DiagnosticRequest, site))).all())
    vehicles = Counter(l.vehicle.split(" · ")[0] for l in leads if l.vehicle)
    return {
        "series": series,
        "sources": [{"label": _cap(crm.SOURCE_LABELS.get(k, k)), "value": v} for k, v in Counter(l.source for l in leads).most_common()],
        "funnel": [
            {"label": "Leads", "value": len(leads)},
            {"label": "Contactés", "value": sum(1 for l in leads if l.status != "nouveau")},
            {"label": "Devis envoyés", "value": sum(1 for q in quotes if q.status in ("envoye", "accepte", "refuse"))},
            {"label": "Devis acceptés", "value": sum(1 for q in quotes if q.status == "accepte")},
            {"label": "Factures payées", "value": invoices_paid},
        ],
        "calls": {"total": len(calls), "answered": sum(1 for c in calls if c.status == "completed"),
                  "missed": sum(1 for c in calls if c.status in ("missed", "voicemail")),
                  "avg_employee": round(sum(emp) / len(emp), 1) if emp else None,
                  "avg_lead": round(sum(c.report.lead_score for c in calls if c.report) / max(1, sum(1 for c in calls if c.report)), 1)},
        "quotes_value": round(sum(float(q.total) for q in quotes), 2),
        "verdicts": [{"label": k, "value": v} for k, v in diag.items()],
        "top_vehicles": [{"label": k, "value": v} for k, v in vehicles.most_common(6)],
    }


# =================================================================== leads
@router.get("/leads", response_model=list[LeadOut])
def list_leads(status: str | None = None, source: str | None = None, q: str | None = None, site: str | None = None,
               db: Session = Depends(get_db)):
    stmt = select(Lead).where(_site(Lead, site)).order_by(Lead.updated_at.desc())
    if status:
        stmt = stmt.where(Lead.status == status)
    if source:
        stmt = stmt.where(Lead.source == source)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Lead.name.ilike(like), Lead.email.ilike(like), Lead.phone.ilike(like), Lead.vehicle.ilike(like), Lead.city.ilike(like)))
    return db.scalars(stmt.limit(500)).all()


@router.post("/leads", response_model=LeadOut, status_code=201)
def create_lead(payload: LeadIn, site: str | None = None, db: Session = Depends(get_db)):
    lead = crm.upsert_lead(db, name=payload.name, email=payload.email, phone=payload.phone, city=payload.city,
                           vehicle=payload.vehicle, source=payload.source, value=payload.value_estimate,
                           site=payload.site or _target_site(site))
    if payload.notes:
        lead.notes = payload.notes
        db.commit()
    return lead


def _calls_for(db: Session, lead: Lead) -> list[CallSession]:
    digits = "".join(c for c in lead.phone if c.isdigit())[-9:]
    if not digits:
        return []
    return db.scalars(select(CallSession).options(selectinload(CallSession.report))
                      .where(CallSession.from_number.like(f"%{digits}")).order_by(CallSession.started_at.desc())).all()


@router.get("/leads/{lead_id}")
def lead_detail(lead_id: int, db: Session = Depends(get_db)):
    lead = db.scalar(select(Lead).options(selectinload(Lead.events)).where(Lead.id == lead_id))
    if not lead:
        raise HTTPException(404, "Lead introuvable")
    docs = db.scalars(select(Document).where(Document.lead_id == lead.id).order_by(Document.issued_at.desc())).all()
    appts = db.scalars(select(Appointment).where(Appointment.lead_id == lead.id).order_by(Appointment.start.desc())).all()
    return {
        "lead": LeadOut.model_validate(lead),
        "events": [EventOut.model_validate(e) for e in lead.events],
        "documents": [DocOut.model_validate(d) for d in docs],
        "appointments": [ApptOut.model_validate(a) for a in appts],
        "calls": [{"id": c.id, "started_at": c.started_at, "status": c.status, "duration": c.duration_seconds,
                   "summary": c.report.summary if c.report else "", "employee_score": c.report.employee_score if c.report else None,
                   "lead_score": c.report.lead_score if c.report else None} for c in _calls_for(db, lead)],
    }


@router.patch("/leads/{lead_id}", response_model=LeadOut)
def patch_lead(lead_id: int, payload: LeadPatch, db: Session = Depends(get_db)):
    lead = db.get(Lead, lead_id)
    if not lead:
        raise HTTPException(404)
    data = payload.model_dump(exclude_unset=True)
    if "status" in data:
        crm.set_status(db, lead, data.pop("status"))
    for k, v in data.items():
        setattr(lead, k, v)
    db.commit()
    db.refresh(lead)
    return lead


@router.post("/leads/{lead_id}/notes", response_model=EventOut, status_code=201)
def add_note(lead_id: int, payload: NoteIn, db: Session = Depends(get_db)):
    lead = db.get(Lead, lead_id)
    if not lead:
        raise HTTPException(404)
    ev = crm.add_event(db, lead, "note", "Note interne", payload.text)
    db.commit()
    db.refresh(ev)
    return ev


# =================================================================== documents
def _doc_detail(db: Session, doc: Document) -> DocDetail:
    out = DocDetail.model_validate(doc)
    out.html = crm.render_document_html(doc, crm.get_company(db, doc.site))
    return out


@router.get("/documents", response_model=list[DocOut])
def list_documents(kind: str | None = None, status: str | None = None, q: str | None = None, site: str | None = None,
                   db: Session = Depends(get_db)):
    stmt = select(Document).where(_site(Document, site)).order_by(Document.issued_at.desc())
    if kind:
        stmt = stmt.where(Document.kind == kind)
    if status:
        stmt = stmt.where(Document.status == status)
    if q:
        stmt = stmt.where(or_(Document.number.ilike(f"%{q}%"), Document.client_name.ilike(f"%{q}%")))
    return db.scalars(stmt.limit(500)).all()


@router.post("/documents", response_model=DocDetail, status_code=201)
def create_document(payload: DocIn, site: str | None = None, db: Session = Depends(get_db)):
    if payload.kind not in ("devis", "facture"):
        raise HTTPException(400, "Type invalide")
    number = payload.number.strip()
    if number:
        if number.startswith(("VC-DEV-", "VC-FAC-")):
            raise HTTPException(400, "Ce préfixe est réservé à la numérotation du back-office")
        existing = db.scalar(select(Document).where(Document.number == number))
        if existing:
            _, _, _, sent_total = crm.compute_totals([l.model_dump() for l in payload.lines])
            same = (existing.client_name or "").strip().lower() == (payload.client_name or "").strip().lower() \
                and abs(float(existing.total or 0) - float(sent_total)) < 0.01
            if same:  # the offline program sent it again (network cut after saving): no duplicate
                return _doc_detail(db, existing)
            # another PC used the same number while both were offline: never merge two different invoices
            raise HTTPException(409, f"Le numéro {number} est déjà utilisé par une autre facture "
                                     f"({existing.client_name}, {crm.fmt_eur(existing.total)})")
    lead = db.get(Lead, payload.lead_id) if payload.lead_id else None
    if not lead and (payload.client_email or payload.client_phone or payload.client_name):
        lead = crm.upsert_lead(db, name=payload.client_name, email=payload.client_email, phone=payload.client_phone,
                               vehicle=payload.vehicle, source="autre", commit=False, site=_target_site(site))
    lines, sub, vat, total = crm.compute_totals([l.model_dump() for l in payload.lines])
    doc = Document(
        kind=payload.kind, number=number or crm.next_number(db, payload.kind), lead_id=lead.id if lead else None,
        **({"issued_at": payload.issued_at} if payload.issued_at else {}),
        **({"status": "envoye", "sent_at": now()} if payload.status == "envoye" else {}),
        site=_target_site(site, lead),
        client_name=payload.client_name or (lead.name if lead else ""), client_email=payload.client_email or (lead.email if lead else ""),
        client_phone=payload.client_phone or (lead.phone if lead else ""), client_address=payload.client_address or (lead.city if lead else ""),
        vehicle=payload.vehicle or (lead.vehicle if lead else ""), lines=lines, subtotal=sub, vat_total=vat, total=total,
        notes=payload.notes, valid_until=crm.quote_validity(db) if payload.kind == "devis" else None,
    )
    db.add(doc)
    db.flush()
    if lead:
        crm.add_event(db, lead, "quote_created" if doc.kind == "devis" else "invoice",
                      f"{'Devis' if doc.kind == 'devis' else 'Facture'} {doc.number} créé", crm.fmt_eur(total), "document", doc.id)
        if float(lead.value_estimate or 0) == 0:
            lead.value_estimate = total
    db.commit()
    db.refresh(doc)
    return _doc_detail(db, doc)


@router.get("/documents/{doc_id}", response_model=DocDetail)
def get_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(404, "Document introuvable")
    return _doc_detail(db, doc)


@router.put("/documents/{doc_id}", response_model=DocDetail)
def update_document(doc_id: int, payload: DocIn, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(404)
    if doc.status not in ("brouillon", "envoye"):
        raise HTTPException(409, "Un document accepté ou payé ne peut plus être modifié")
    lines, sub, vat, total = crm.compute_totals([l.model_dump() for l in payload.lines])
    for k in ("client_name", "client_email", "client_phone", "client_address", "vehicle", "notes"):
        setattr(doc, k, getattr(payload, k))
    doc.lines, doc.subtotal, doc.vat_total, doc.total = lines, sub, vat, total
    db.commit()
    db.refresh(doc)
    return _doc_detail(db, doc)


@router.post("/documents/{doc_id}/send", response_model=DocDetail)
def send_document(doc_id: int, payload: SendIn, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(404)
    to = payload.to or doc.client_email
    if not to:
        raise HTTPException(400, "Aucune adresse email pour ce client")
    company = crm.get_company(db, doc.site)
    label = "devis" if doc.kind == "devis" else "facture"
    intro = (payload.message or f"Bonjour {doc.client_name},\n\nVeuillez trouver ci-dessous votre {label} n° {doc.number}.\n\nCordialement,\nL'équipe {company['company_name']}")
    intro_html = "<br>".join(crm.html.escape(x) for x in intro.split("\n"))
    body_html = (f"<div style='font-family:Arial,sans-serif;font-size:15px;color:#0F1729;max-width:800px;margin:auto;padding:20px'>{intro_html}</div>"
                 + crm.render_document_html(doc, company, for_email=True))
    lead = db.get(Lead, doc.lead_id) if doc.lead_id else None
    crm.send_customer_email(db, to=to, subject=f"Votre {label} {doc.number} – {crm.fmt_eur(doc.total)}", body_html=body_html,
                            body_text=intro + f"\n\nMontant : {crm.fmt_eur(doc.total)}", lead=lead, site=doc.site)
    if doc.status == "brouillon":
        doc.status = "envoye"
    doc.sent_at = now()
    if lead:
        crm.add_event(db, lead, "quote_sent" if doc.kind == "devis" else "invoice",
                      f"{label.capitalize()} {doc.number} envoyé", f"{crm.fmt_eur(doc.total)} à {to}", "document", doc.id)
        if doc.kind == "devis" and lead.status in ("nouveau", "contacte"):
            crm.set_status(db, lead, "devis_envoye")
    db.commit()
    db.refresh(doc)
    return _doc_detail(db, doc)


@router.post("/documents/{doc_id}/accept")
def accept_quote(doc_id: int, payload: AcceptIn, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc or doc.kind != "devis":
        raise HTTPException(404, "Devis introuvable")
    doc.status, doc.accepted_at = "accepte", now()
    lead = db.get(Lead, doc.lead_id) if doc.lead_id else None
    if lead:
        crm.add_event(db, lead, "quote_accepted", f"Devis {doc.number} accepté", crm.fmt_eur(doc.total), "document", doc.id)
        crm.set_status(db, lead, "gagne")
    invoice = None
    if payload.create_invoice:
        invoice = Document(kind="facture", number=crm.next_number(db, "facture"), lead_id=doc.lead_id, quote_id=doc.id, site=doc.site,
                           client_name=doc.client_name, client_email=doc.client_email, client_phone=doc.client_phone,
                           client_address=doc.client_address, vehicle=doc.vehicle, lines=doc.lines, subtotal=doc.subtotal,
                           vat_total=doc.vat_total, total=doc.total, notes=f"Suite au devis {doc.number}.")
        db.add(invoice)
        db.flush()
        if lead:
            crm.add_event(db, lead, "invoice", f"Facture {invoice.number} créée", crm.fmt_eur(invoice.total), "document", invoice.id)
    db.commit()
    return {"quote": _doc_detail(db, doc), "invoice": _doc_detail(db, invoice) if invoice else None}


@router.post("/documents/{doc_id}/refuse", response_model=DocDetail)
def refuse_quote(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc or doc.kind != "devis":
        raise HTTPException(404)
    doc.status = "refuse"
    lead = db.get(Lead, doc.lead_id) if doc.lead_id else None
    if lead:
        crm.add_event(db, lead, "status", f"Devis {doc.number} refusé", "", "document", doc.id)
    db.commit()
    return _doc_detail(db, doc)


@router.post("/documents/{doc_id}/pay", response_model=DocDetail)
def pay_invoice(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc or doc.kind != "facture":
        raise HTTPException(404, "Facture introuvable")
    doc.status, doc.paid_at = "payee", now()
    lead = db.get(Lead, doc.lead_id) if doc.lead_id else None
    if lead:
        crm.add_event(db, lead, "payment", f"Facture {doc.number} payée", crm.fmt_eur(doc.total), "document", doc.id)
        crm.set_status(db, lead, "gagne")
    db.commit()
    return _doc_detail(db, doc)


# =================================================================== calendar
@router.get("/appointments", response_model=list[ApptOut])
def list_appointments(start: datetime | None = None, end: datetime | None = None, site: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Appointment).where(_site(Appointment, site)).order_by(Appointment.start)
    if start:
        stmt = stmt.where(Appointment.start >= start)
    if end:
        stmt = stmt.where(Appointment.start < end)
    return db.scalars(stmt).all()


@router.post("/appointments", response_model=ApptOut, status_code=201)
def create_appointment(payload: ApptIn, site: str | None = None, db: Session = Depends(get_db)):
    if payload.end <= payload.start:
        raise HTTPException(400, "L'heure de fin doit suivre l'heure de début")
    lead = db.get(Lead, payload.lead_id) if payload.lead_id else None
    a = Appointment(**payload.model_dump(), site=_target_site(site, lead))
    db.add(a)
    db.flush()
    if lead:
        crm.add_event(db, lead, "appointment", f"Rendez-vous : {payload.title}",
                      payload.start.astimezone().strftime("%d/%m/%Y à %H:%M"), "appointment", a.id)
        if lead.status == "nouveau":
            crm.set_status(db, lead, "contacte")
    db.commit()
    db.refresh(a)
    return a


@router.patch("/appointments/{appt_id}", response_model=ApptOut)
def patch_appointment(appt_id: int, payload: ApptPatch, db: Session = Depends(get_db)):
    a = db.get(Appointment, appt_id)
    if not a:
        raise HTTPException(404)
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(a, k, v)
    db.commit()
    db.refresh(a)
    return a


@router.delete("/appointments/{appt_id}", status_code=204)
def delete_appointment(appt_id: int, db: Session = Depends(get_db)):
    a = db.get(Appointment, appt_id)
    if a:
        db.delete(a)
        db.commit()


# =================================================================== mailbox
@router.get("/mail", response_model=list[MailOut])
def list_mail(folder: str = "in", q: str | None = None, site: str | None = None, db: Session = Depends(get_db)):
    stmt = select(MailMessage).where(MailMessage.direction == ("in" if folder == "in" else "out"), _site(MailMessage, site)).order_by(MailMessage.created_at.desc())
    if q:
        stmt = stmt.where(or_(MailMessage.subject.ilike(f"%{q}%"), MailMessage.from_addr.ilike(f"%{q}%"), MailMessage.to_addr.ilike(f"%{q}%")))
    return db.scalars(stmt.limit(300)).all()


@router.get("/mail/{mail_id}", response_model=MailOut)
def read_mail(mail_id: int, db: Session = Depends(get_db)):
    m = db.get(MailMessage, mail_id)
    if not m:
        raise HTTPException(404)
    m.read = True
    db.commit()
    return m


@router.post("/mail", response_model=MailOut, status_code=201)
def send_mail(payload: MailIn, site: str | None = None, db: Session = Depends(get_db)):
    lead = db.get(Lead, payload.lead_id) if payload.lead_id else crm.upsert_lead(db, email=payload.to, name=payload.to, source="autre", commit=False, site=_target_site(site))
    body_html = "<div style='font-family:Arial,sans-serif;font-size:15px;color:#0F1729'>" + "<br>".join(crm.html.escape(x) for x in payload.body.split("\n")) + "</div>"
    return crm.send_customer_email(db, to=payload.to, subject=payload.subject, body_html=body_html, body_text=payload.body, lead=lead, site=lead.site)


# =================================================================== website chats
@router.get("/chats")
def list_chats(site: str | None = None, db: Session = Depends(get_db)):
    chats = db.scalars(select(CallSession).options(selectinload(CallSession.messages), selectinload(CallSession.report))
                       .where(CallSession.channel == "web", _site(CallSession, site)).order_by(CallSession.started_at.desc()).limit(200)).all()
    return [{"id": c.id, "site": c.site, "started_at": c.started_at, "status": c.status, "messages": len(c.messages),
             "last": c.messages[-1].content if c.messages else "", "intent": c.report.caller_intent if c.report else "",
             "lead_score": c.report.lead_score if c.report else None} for c in chats]


# =================================================================== finances
@router.get("/finances")
def finances(months: int = 12, site: str | None = None, db: Session = Depends(get_db)):
    """Revenue and invoices are filtered by website; expenses = that website's own costs + the shared ones."""
    t = now()
    exp_site = (Expense.site.in_([site, ""])) if site else true()
    first = date(t.year, t.month, 1)
    buckets = []
    for k in range(months - 1, -1, -1):
        y, m = first.year, first.month - k
        while m <= 0:
            m += 12
            y -= 1
        s = datetime(y, m, 1, tzinfo=UTC)
        e = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=UTC)
        exp = float(db.scalar(select(func.coalesce(func.sum(Expense.amount), 0)).where(Expense.date >= s, Expense.date < e, exp_site)) or 0)
        rev = _sum_paid(db, s, e, site)
        buckets.append({"month": s.strftime("%m/%y"), "label": ["janv", "févr", "mars", "avr", "mai", "juin", "juil", "août", "sept", "oct", "nov", "déc"][m - 1],
                        "revenue": round(rev, 2), "expenses": round(exp, 2), "margin": round(rev - exp, 2)})
    year0 = datetime(t.year, 1, 1, tzinfo=UTC)
    invoiced = float(db.scalar(select(func.coalesce(func.sum(Document.total), 0)).where(Document.kind == "facture", Document.issued_at >= year0, _site(Document, site))) or 0)
    paid = _sum_paid(db, year0, t + timedelta(days=1), site)
    outstanding = float(db.scalar(select(func.coalesce(func.sum(Document.total), 0)).where(Document.kind == "facture", Document.status != "payee", _site(Document, site))) or 0)
    expenses_y = float(db.scalar(select(func.coalesce(func.sum(Expense.amount), 0)).where(Expense.date >= year0, exp_site)) or 0)
    by_cat = Counter()
    for e in db.scalars(select(Expense).where(Expense.date >= year0, exp_site)).all():
        by_cat[e.category] += float(e.amount)
    unpaid = db.scalars(select(Document).where(Document.kind == "facture", Document.status != "payee", _site(Document, site)).order_by(Document.issued_at)).all()
    exps = db.scalars(select(Expense).where(exp_site).order_by(Expense.date.desc()).limit(30)).all()
    return {
        "kpis": {"paid": round(paid, 2), "invoiced": round(invoiced, 2), "outstanding": round(outstanding, 2),
                 "expenses": round(expenses_y, 2), "margin": round(paid - expenses_y, 2)},
        "months": buckets,
        "expenses_by_category": [{"label": k, "value": round(v, 2)} for k, v in by_cat.most_common()],
        "unpaid": [DocOut.model_validate(d) for d in unpaid],
        "expenses": [ExpenseOut.model_validate(e) for e in exps],
    }


@router.post("/expenses", response_model=ExpenseOut, status_code=201)
def add_expense(payload: ExpenseIn, site: str | None = None, db: Session = Depends(get_db)):
    from app.sites import normalize

    target = payload.site if payload.site is not None else (site or "")
    e = Expense(label=payload.label, category=payload.category, amount=payload.amount, date=payload.date or now(),
                site=normalize(target) if target else "")
    db.add(e)
    db.commit()
    db.refresh(e)
    return e


@router.delete("/expenses/{exp_id}", status_code=204)
def delete_expense(exp_id: int, db: Session = Depends(get_db)):
    e = db.get(Expense, exp_id)
    if e:
        db.delete(e)
        db.commit()


# =================================================================== vehicles
@router.get("/vehicles")
def vehicles(db: Session = Depends(get_db)):
    brands = db.scalars(select(Brand).options(selectinload(Brand.models)).order_by(Brand.name)).all()
    return [{"id": b.id, "name": b.name, "is_active": b.is_active,
             "models": [{"id": m.id, "name": m.name, "powertrain": m.powertrain, "year_start": m.year_start, "year_end": m.year_end,
                         "battery_kwh": m.battery_kwh, "is_active": m.is_active} for m in sorted(b.models, key=lambda x: x.name)]}
            for b in brands]


@router.patch("/vehicles/brands/{brand_id}")
def toggle_brand(brand_id: int, payload: ToggleIn, db: Session = Depends(get_db)):
    b = db.get(Brand, brand_id)
    if not b:
        raise HTTPException(404)
    b.is_active = payload.is_active
    db.commit()
    return {"id": b.id, "is_active": b.is_active}


@router.patch("/vehicles/models/{model_id}")
def toggle_model(model_id: int, payload: ToggleIn, db: Session = Depends(get_db)):
    m = db.get(VehicleModel, model_id)
    if not m:
        raise HTTPException(404)
    m.is_active = payload.is_active
    db.commit()
    return {"id": m.id, "is_active": m.is_active}


# =================================================================== settings
@router.get("/settings")
def get_settings_(site: str | None = None, db: Session = Depends(get_db)):
    return crm.get_company(db, site)


@router.put("/settings")
def put_settings(payload: dict, site: str | None = None, db: Session = Depends(get_db)):
    return crm.set_company(db, payload, site)


# =================================================================== search
@router.get("/search")
def search(q: str, site: str | None = None, db: Session = Depends(get_db)):
    like = f"%{q}%"
    leads = db.scalars(select(Lead).where(or_(Lead.name.ilike(like), Lead.phone.ilike(like), Lead.email.ilike(like)), _site(Lead, site)).limit(6)).all()
    docs = db.scalars(select(Document).where(or_(Document.number.ilike(like), Document.client_name.ilike(like)), _site(Document, site)).limit(6)).all()
    return {"leads": [{"id": l.id, "name": l.name, "sub": l.vehicle or l.phone} for l in leads],
            "documents": [{"id": d.id, "name": d.number, "sub": f"{d.client_name} · {crm.fmt_eur(d.total)}"} for d in docs]}
