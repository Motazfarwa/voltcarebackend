"""CRM helpers: leads & timeline, company settings, quote/invoice numbering, rendering and sending."""
import html
import logging
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import CompanySetting, Document, Lead, LeadEvent, MailMessage
from app.services.email_service import EmailNotConfigured, send_email

log = logging.getLogger("voltcare.crm")
settings = get_settings()

DEFAULT_COMPANY = {
    "company_name": "VoltCare",
    "legal_name": "VoltCare SAS",
    "address": "12 rue de l'Innovation, 69007 Lyon",
    "phone": "+33 1 23 45 67 89",
    "email": "contact@voltcare.fr",
    "siret": "000 000 000 00000",
    "vat_number": "FR00 000000000",
    "iban": "FR76 0000 0000 0000 0000 0000 000",
    "vat_rate": "20",
    "quote_validity_days": "30",
    "payment_terms": "Paiement à réception de facture, par virement ou carte bancaire à l'atelier.",
    "manager_name": "Responsable",
}


# ------------------------------------------------------------------ settings
# Each website can have its own company details (name, address, email, phone, bank details…).
# They are stored as "site.<slug>.<key>"; a value left empty falls back to the shared one.
SITE_KEYS = ("company_name", "legal_name", "address", "phone", "email", "siret", "vat_number", "iban", "payment_terms", "manager_name")


def get_company(db: Session, site: str | None = None) -> dict:
    from app.sites import normalize

    rows = {r.key: r.value for r in db.scalars(select(CompanySetting)).all()}
    data = dict(DEFAULT_COMPANY)
    data.update({k: v for k, v in rows.items() if not k.startswith("site.")})
    if site:
        site = normalize(site)
        if site != settings.default_site:
            data["company_name"] = settings.sites.get(site, data["company_name"])  # sensible default for a new site
        for k in SITE_KEYS:
            v = rows.get(f"site.{site}.{k}")
            if v:
                data[k] = v
        data["site"] = site
    return data


def set_company(db: Session, values: dict, site: str | None = None) -> dict:
    from app.sites import normalize

    site = normalize(site) if site else None
    for k, v in values.items():
        if k not in DEFAULT_COMPANY:
            continue
        key = f"site.{site}.{k}" if site and k in SITE_KEYS else k
        row = db.get(CompanySetting, key) or CompanySetting(key=key)
        row.value = str(v)
        db.add(row)
    db.commit()
    return get_company(db, site)


# ------------------------------------------------------------------ leads
def add_event(db: Session, lead: Lead, kind: str, title: str, detail: str = "", ref_type: str = "",
              ref_id: int | None = None, at: datetime | None = None) -> LeadEvent:
    ev = LeadEvent(lead_id=lead.id, kind=kind, title=title, detail=detail, ref_type=ref_type, ref_id=ref_id,
                   created_at=at or datetime.now(timezone.utc))
    db.add(ev)
    lead.updated_at = datetime.now(timezone.utc)
    return ev


def upsert_lead(db: Session, *, name: str = "", email: str = "", phone: str = "", city: str = "", vehicle: str = "",
                source: str = "autre", value: float = 0, commit: bool = True, site: str = "") -> Lead:
    """Find a lead by phone or email, or create it. Fills empty fields with new information."""
    email = (email or "").strip().lower()
    # last 8 digits: a Tunisian national number (+216 XX XXX XXX) and a French one both match
    # whether they were typed with or without the country code
    phone_digits = "".join(c for c in (phone or "") if c.isdigit())[-8:]
    from app.sites import normalize

    site = normalize(site)
    lead = None
    conds = []
    if email:
        conds.append(func.lower(Lead.email) == email)
    if phone_digits:
        conds.append(func.replace(func.replace(Lead.phone, " ", ""), ".", "").like(f"%{phone_digits}"))
    if conds:
        # the same person may be a customer of several websites: match within this website only
        lead = db.scalar(select(Lead).where(or_(*conds), Lead.site == site).order_by(Lead.id))
    if not lead:
        from app.sites import site_name

        lead = Lead(name=name or phone or email or "Client", email=email, phone=phone or "", city=city or "",
                    vehicle=vehicle or "", source=source, value_estimate=value or 0, site=site)
        db.add(lead)
        db.flush()
        add_event(db, lead, "created", f"Lead créé ({SOURCE_LABELS.get(source, source)} · site {site_name(site)})")
    else:
        for field, val in (("email", email), ("phone", phone), ("city", city), ("vehicle", vehicle)):
            if val and not getattr(lead, field):
                setattr(lead, field, val)
        if name and (not lead.name or lead.name == lead.phone):
            lead.name = name
        if value and not float(lead.value_estimate or 0):
            lead.value_estimate = value
    if commit:
        db.commit()
        db.refresh(lead)
    return lead


SOURCE_LABELS = {
    "site_diagnostic": "diagnostic en ligne", "contact": "formulaire de contact", "appel": "appel entrant",
    "chat": "assistant du site", "boutique": "boutique", "google_ads": "Google Ads",
    "recommandation": "recommandation", "autre": "autre",
}


def set_status(db: Session, lead: Lead, status: str, why: str = "") -> None:
    labels = {"nouveau": "Nouveau", "contacte": "Contacté", "devis_envoye": "Devis envoyé", "gagne": "Gagné", "perdu": "Perdu"}
    if lead.status != status:
        lead.status = status
        add_event(db, lead, "status", f"Statut : {labels.get(status, status)}", why)


# ------------------------------------------------------------------ documents
def next_number(db: Session, kind: str) -> str:
    year = datetime.now().year
    prefix = f"VC-{'DEV' if kind == 'devis' else 'FAC'}-{year}-"
    last = db.scalar(select(Document.number).where(Document.number.like(f"{prefix}%")).order_by(Document.number.desc()))
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def money(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_totals(lines: list[dict]) -> tuple[list[dict], Decimal, Decimal, Decimal]:
    clean, sub, vat = [], Decimal("0"), Decimal("0")
    for l in lines:
        qty = Decimal(str(l.get("qty") or 0))
        unit = money(l.get("unit_price"))
        rate = Decimal(str(l.get("vat") if l.get("vat") is not None else 20))
        ht = money(qty * unit)
        sub += ht
        vat += money(ht * rate / 100)
        clean.append({"label": str(l.get("label", "")).strip(), "qty": float(qty), "unit_price": float(unit),
                      "vat": float(rate), "total": float(ht)})
    return clean, money(sub), money(vat), money(sub + vat)


def fmt_eur(v) -> str:
    s = f"{float(v):,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} €"


def render_document_html(doc: Document, company: dict, for_email: bool = False) -> str:
    """A4 page used for the preview, the PDF (browser print) and the email."""
    e = html.escape
    title = "Devis" if doc.kind == "devis" else "Facture"
    issued = doc.issued_at.strftime("%d/%m/%Y") if doc.issued_at else ""
    valid = doc.valid_until.strftime("%d/%m/%Y") if doc.valid_until else ""
    rows = "".join(
        f"<tr><td style='padding:12px 10px;border-bottom:1px solid #EEF1F6'>{e(l['label'])}</td>"
        f"<td style='padding:12px 10px;border-bottom:1px solid #EEF1F6;text-align:right;white-space:nowrap'>{l['qty']:g}</td>"
        f"<td style='padding:12px 10px;border-bottom:1px solid #EEF1F6;text-align:right;white-space:nowrap'>{fmt_eur(l['unit_price'])}</td>"
        f"<td style='padding:12px 10px;border-bottom:1px solid #EEF1F6;text-align:right;white-space:nowrap'>{l['vat']:g} %</td>"
        f"<td style='padding:12px 10px;border-bottom:1px solid #EEF1F6;text-align:right;font-weight:600;white-space:nowrap'>{fmt_eur(l['total'])}</td></tr>"
        for l in (doc.lines or [])
    )
    meta_extra = f"<div>Valable jusqu'au <b>{valid}</b></div>" if doc.kind == "devis" and valid else ""
    paid = "<div style='margin-top:6px;display:inline-block;padding:3px 10px;border-radius:999px;background:#10B98122;color:#059669;font-weight:700;font-size:12px'>PAYÉE</div>" if doc.status == "payee" else ""
    return f"""<div style="font-family:'Plus Jakarta Sans','Helvetica Neue',Arial,sans-serif;color:#0F1729;background:#fff;max-width:800px;margin:auto;padding:{'24px' if for_email else '48px 48px'};font-size:14px;line-height:1.5">
  <table style="width:100%;border-collapse:collapse"><tr>
    <td style="vertical-align:top">
      <div style="display:inline-flex;align-items:center;gap:10px"><span style="display:inline-block;width:34px;height:34px;border-radius:10px;background:linear-gradient(135deg,#2F5BFF,#0EA5E9);text-align:center;line-height:0"><svg width="34" height="34" viewBox="0 0 28 28"><path d="M15.3 6 8.6 15.4h4.7l-1.1 6.8 7.2-9.9h-4.8z" fill="#fff"/></svg></span>
      <span style="font-size:22px;font-weight:800;letter-spacing:-.02em">{e(company['company_name'])}</span></div>
      <div style="margin-top:10px;color:#5B6475;font-size:13px">{e(company['legal_name'])}<br>{e(company['address'])}<br>{e(company['phone'])} · {e(company['email'])}</div>
    </td>
    <td style="vertical-align:top;text-align:right">
      <div style="font-size:30px;font-weight:800;letter-spacing:-.02em">{title}</div>
      <div style="color:#5B6475">N° <b style="color:#0F1729">{e(doc.number)}</b></div>
      <div style="color:#5B6475">Date : <b style="color:#0F1729">{issued}</b></div>
      <div style="color:#5B6475">{meta_extra}</div>{paid}
    </td></tr></table>
  <table style="width:100%;border-collapse:collapse;margin-top:34px"><tr>
    <td style="vertical-align:top;width:50%;padding:18px 20px;background:#F5F7FB;border-radius:14px">
      <div style="font-size:12px;color:#5B6475;font-weight:700;letter-spacing:.06em">CLIENT</div>
      <div style="margin-top:6px;font-weight:700;font-size:16px">{e(doc.client_name)}</div>
      <div style="color:#5B6475">{e(doc.client_address)}<br>{e(doc.client_email)}<br>{e(doc.client_phone)}</div>
    </td><td style="width:20px"></td>
    <td style="vertical-align:top;padding:18px 20px;background:#F5F7FB;border-radius:14px">
      <div style="font-size:12px;color:#5B6475;font-weight:700;letter-spacing:.06em">VÉHICULE</div>
      <div style="margin-top:6px;font-weight:700;font-size:16px">{e(doc.vehicle or '—')}</div>
    </td></tr></table>
  <table style="width:100%;border-collapse:collapse;margin-top:30px">
    <thead><tr style="color:#5B6475;font-size:12px;text-align:left">
      <th style="padding:10px;border-bottom:2px solid #0F1729">Désignation</th><th style="padding:10px;border-bottom:2px solid #0F1729;text-align:right">Qté</th>
      <th style="padding:10px;border-bottom:2px solid #0F1729;text-align:right">Prix unit. HT</th><th style="padding:10px;border-bottom:2px solid #0F1729;text-align:right">TVA</th>
      <th style="padding:10px;border-bottom:2px solid #0F1729;text-align:right">Total HT</th></tr></thead>
    <tbody>{rows}</tbody></table>
  <table style="margin-left:auto;margin-top:20px;border-collapse:collapse;min-width:280px">
    <tr><td style="padding:6px 10px;color:#5B6475">Total HT</td><td style="padding:6px 10px;text-align:right">{fmt_eur(doc.subtotal)}</td></tr>
    <tr><td style="padding:6px 10px;color:#5B6475">TVA</td><td style="padding:6px 10px;text-align:right">{fmt_eur(doc.vat_total)}</td></tr>
    <tr><td style="padding:12px 10px;font-weight:800;font-size:18px;border-top:2px solid #0F1729">Total TTC</td>
        <td style="padding:12px 10px;text-align:right;font-weight:800;font-size:18px;border-top:2px solid #0F1729;color:#2F5BFF">{fmt_eur(doc.total)}</td></tr>
  </table>
  {f"<p style='margin-top:26px;color:#5B6475'>{e(doc.notes)}</p>" if doc.notes else ""}
  <div style="margin-top:40px;padding-top:16px;border-top:1px solid #EEF1F6;color:#8A93A5;font-size:12px">
    {e(company['payment_terms'])}<br>IBAN : {e(company['iban'])} · SIRET : {e(company['siret'])} · TVA : {e(company['vat_number'])}
  </div>
</div>"""


def log_mail(db: Session, *, direction: str, to: str, subject: str, body_html: str, body_text: str = "",
             lead: Lead | None = None, from_addr: str | None = None, error: str | None = None,
             at: datetime | None = None, site: str | None = None) -> MailMessage:
    m = MailMessage(direction=direction, lead_id=lead.id if lead else None, site=site or (lead.site if lead else settings.default_site),
                    from_addr=from_addr or settings.SMTP_FROM, to_addr=to, subject=subject, body_html=body_html,
                    body_text=body_text, read=direction == "out", error=error, created_at=at or datetime.now(timezone.utc))
    db.add(m)
    return m


def send_customer_email(db: Session, *, to: str, subject: str, body_html: str, body_text: str,
                        lead: Lead | None = None, site: str | None = None) -> MailMessage:
    """Send an email to a customer and keep it in the back-office mailbox."""
    error = None
    try:
        send_email(to, subject, body_html, body_text)
    except EmailNotConfigured as exc:
        error = str(exc)
    except Exception as exc:  # SMTP auth error...
        log.exception("Customer email failed")
        error = f"{type(exc).__name__}: {exc}"
    msg = log_mail(db, direction="out", to=to, subject=subject, body_html=body_html, body_text=body_text,
                   lead=lead, error=error, site=site)
    if lead:
        add_event(db, lead, "email_out", f"Email envoyé : {subject}", "" if not error else f"Non délivré : {error}")
    db.commit()
    return msg


def quote_validity(db: Session) -> datetime:
    days = int(get_company(db).get("quote_validity_days") or 30)
    return datetime.now(timezone.utc) + timedelta(days=days)
