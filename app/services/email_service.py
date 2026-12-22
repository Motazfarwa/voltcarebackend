"""Builds and sends the call report email to the manager (SMTP, e.g. Gmail)."""
import html
import logging
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

from app.config import get_settings
from app.models import CallReport, CallSession

log = logging.getLogger("voltcare.email")
settings = get_settings()
OUTBOX = Path(__file__).resolve().parents[2] / "outbox"

INK, MUTED, LINE, MIST, BLUE = "#1C2230", "#5B6475", "#E4E8EE", "#F3F5F8", "#0A5CFF"
GREEN, AMBER, RED = "#13A26B", "#B7791F", "#E5484D"


class EmailNotConfigured(RuntimeError):
    pass


INTENT_LABELS = {
    "diagnostic": "Diagnostic batterie", "reparation": "Réparation", "remplacement": "Remplacement batterie",
    "achat_batterie": "Achat de batterie", "devis": "Demande de devis", "rendez_vous": "Prise de rendez-vous",
    "suivi_commande": "Suivi de commande", "reclamation": "Réclamation", "information": "Demande d'information",
    "autre": "Autre",
}
OUTCOME_LABELS = {
    "rdv_pris": "Rendez-vous pris", "devis_a_envoyer": "Devis à envoyer", "a_rappeler": "À rappeler",
    "vente": "Vente conclue", "information_donnee": "Information donnée", "perdu": "Client perdu",
    "message_vocal": "Message vocal", "appel_manque": "Appel manqué",
}
SENTIMENT = {"positive": ("Positif", GREEN), "neutral": ("Neutre", MUTED), "negative": ("Négatif", RED)}
URGENCY = {"low": ("Faible", MUTED), "medium": ("Moyenne", AMBER), "high": ("Haute", RED)}
SPEAKER = {"caller": ("Client", INK), "employee": ("Conseiller", BLUE), "agent": ("Assistant IA", BLUE)}


def _fmt_duration(seconds: int | None) -> str:
    if not seconds:
        return "—"
    return f"{seconds // 60} min {seconds % 60:02d} s"


def _ts(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"


def _pill(label: str, color: str) -> str:
    return (f'<span style="display:inline-block;padding:3px 10px;border-radius:999px;background:{color}14;'
            f'color:{color};font-weight:600;font-size:12px">{html.escape(label)}</span>')


def _channel_label(call: CallSession) -> str:
    if call.channel == "web":
        return "Assistant IA du site"
    return {"voicemail": "Message vocal", "missed": "Appel manqué"}.get(call.status, "Appel client ↔ conseiller")


def build_report_email(call: CallSession, report: CallReport) -> tuple[str, str, str]:
    """Return (subject, html_body, text_body)."""
    e = html.escape
    intent = INTENT_LABELS.get(report.caller_intent, report.caller_intent or "Autre")
    outcome = OUTCOME_LABELS.get(report.outcome, "")
    sent_label, sent_color = SENTIMENT.get(report.sentiment, SENTIMENT["neutral"])
    urg_label, urg_color = URGENCY.get(report.urgency, URGENCY["medium"])
    who = report.customer_name or call.from_number or "Client inconnu"
    channel = _channel_label(call)
    flag = "🔴 " if report.urgency == "high" else ""
    alerts = report.alerts
    alert_tag = f"[ALERTE : {', '.join(alerts)}] " if alerts else ""
    from app.sites import site_name
    brand = site_name(getattr(call, "site", ""))
    subject = f"{flag}{alert_tag}[{brand}] {channel} – {who} – {outcome or intent} (score {report.lead_score}/100)"
    started = call.started_at.strftime("%d/%m/%Y à %H:%M") if call.started_at else "—"
    callback = report.callback_number or (call.from_number if call.channel == "phone" else "") or "—"
    score_color = GREEN if report.lead_score >= 70 else AMBER if report.lead_score >= 40 else MUTED

    def li(items: list[str]) -> str:
        if not items:
            return f"<p style='color:{MUTED};margin:0'>—</p>"
        return "<ul style='margin:0;padding-left:18px;line-height:1.6'>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>"

    def row(label: str, value: str) -> str:
        return (f"<tr><td style='padding:7px 0;color:{MUTED};width:190px;border-top:1px solid {LINE}'>{label}</td>"
                f"<td style='padding:7px 0;border-top:1px solid {LINE}'>{value}</td></tr>")

    def h3(t: str) -> str:
        return f"<h3 style='font-size:15px;margin:26px 0 8px;color:{INK}'>{t}</h3>"

    transcript_rows = "".join(
        f"<tr><td style='vertical-align:top;padding:7px 10px;color:{MUTED};font-size:12px;white-space:nowrap'>{_ts(m.offset_seconds)}</td>"
        f"<td style='vertical-align:top;padding:7px 10px;font-weight:600;white-space:nowrap;color:{SPEAKER.get(m.role, ('?', INK))[1]}'>"
        f"{SPEAKER.get(m.role, (m.role, INK))[0]}</td><td style='padding:7px 10px;line-height:1.5'>{e(m.content)}</td></tr>"
        for m in call.messages
    ) or f"<tr><td style='padding:8px 10px;color:{MUTED}'>Aucun échange enregistré.</td></tr>"

    employee_block = ""
    if report.employee_score is not None:
        ec = GREEN if report.employee_score >= 75 else AMBER if report.employee_score >= 50 else RED
        employee_block = (
            h3("Évaluation du conseiller")
            + f"<p style='margin:0 0 10px'><b style='color:{ec};font-size:20px'>{report.employee_score}/100</b>"
            + (f" <span style='color:{MUTED}'>· ligne {e(call.employee_number)}</span>" if call.employee_number else "") + "</p>"
            + "<table style='width:100%;border-collapse:collapse;font-size:14px'><tr>"
            + f"<td style='vertical-align:top;width:50%;padding-right:12px'><b style='color:{GREEN}'>Points forts</b>{li(report.employee_strengths)}</td>"
            + f"<td style='vertical-align:top;width:50%'><b style='color:{AMBER}'>À améliorer</b>{li(report.employee_improvements)}</td>"
            + "</tr></table>"
        )

    alert_html = (f"<div style='margin-top:16px;padding:12px 14px;border-radius:12px;background:#FEF2F2;border:1px solid #FECACA;color:#B91C1C;font-size:14px'>"
                  f"<b>À traiter :</b> {e(' · '.join(alerts))}</div>" if alerts else "")

    if call.recording_url and call.recording_url.startswith("local:"):
        link = f"{settings.FRONTEND_URL.rstrip('/')}/admin/appels/{call.id}" if settings.FRONTEND_URL else ""
        recording = (f"<p style='margin:16px 0 0'><a style='color:{BLUE}' href='{e(link)}'>Écouter l'enregistrement dans le tableau de bord</a></p>" if link else "")
    else:
        recording = (f"<p style='margin:16px 0 0'><a style='color:{BLUE}' href='{e(call.recording_url)}'>Écouter l'enregistrement</a> "
                     f"<span style='color:{MUTED};font-size:12px'>(connexion Twilio requise)</span></p>" if call.recording_url else "")

    body_html = f"""\
<div style="font-family:Geist,'Helvetica Neue',Arial,sans-serif;background:{MIST};padding:28px 16px;color:{INK}">
 <div style="max-width:680px;margin:auto;background:#fff;border-radius:20px;overflow:hidden;border:1px solid {LINE}">
  <div style="padding:26px 28px 20px;border-bottom:1px solid {LINE}">
    <div style="font-size:13px;color:{BLUE};font-weight:600">{e(brand)} · Rapport d'appel</div>
    <div style="font-size:26px;font-weight:700;margin-top:6px;letter-spacing:-.01em">{e(who)}</div>
    <div style="font-size:14px;color:{MUTED};margin-top:4px">{e(channel)} · {started} · {_fmt_duration(call.duration_seconds)}</div>
  </div>
  <div style="padding:8px 28px 28px">
    {alert_html}
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin-top:12px">
      {row("Score du prospect", f"<b style='color:{score_color};font-size:18px'>{report.lead_score}/100</b>")}
      {row("Résultat de l'appel", _pill(outcome, BLUE) if outcome else "—")}
      {row("Demande", _pill(intent, INK))}
      {row("Urgence", _pill(urg_label, urg_color))}
      {row("Ressenti du client", _pill(sent_label, sent_color))}
      {row("Numéro à rappeler", f"<b>{e(callback)}</b>")}
      {row("Véhicule", e(report.vehicle or "—"))}
    </table>
    {h3("Résumé")}
    <p style="margin:0;line-height:1.6">{e(report.summary or '—')}</p>
    {h3("Engagements pris envers le client")}{li(report.commitments)}
    {h3("Actions recommandées")}{li(report.action_items)}
    {h3("Symptômes signalés")}{li(report.symptoms)}
    {employee_block}
    {h3("Transcription")}
    <table style="width:100%;border-collapse:collapse;font-size:13px;background:{MIST};border-radius:12px">{transcript_rows}</table>
    {recording}
  </div>
  <div style="padding:14px 28px;background:{MIST};color:{MUTED};font-size:12px">
    Rapport généré automatiquement par l'IA à partir de l'enregistrement · Appel #{call.id}
  </div>
 </div>
</div>"""

    lines = [
        *( [f"À TRAITER : {' · '.join(alerts)}", ""] if alerts else []),
        f"{brand} – Rapport d'appel", f"Client : {who}",
        f"{channel} | {started} | Durée : {_fmt_duration(call.duration_seconds)}",
        f"Score : {report.lead_score}/100 | Résultat : {outcome or '—'} | Demande : {intent} | Urgence : {urg_label} | Ressenti : {sent_label}",
        f"Rappeler : {callback}", f"Véhicule : {report.vehicle or '—'}", "",
        "RÉSUMÉ", report.summary or "—", "",
        "ENGAGEMENTS", *[f"- {s}" for s in report.commitments], "",
        "ACTIONS", *[f"- {a}" for a in report.action_items], "",
    ]
    if report.employee_score is not None:
        lines += [f"ÉVALUATION DU CONSEILLER : {report.employee_score}/100",
                  *[f"+ {s}" for s in report.employee_strengths], *[f"- {s}" for s in report.employee_improvements], ""]
    lines += ["TRANSCRIPTION", *[f"[{_ts(m.offset_seconds)}] {SPEAKER.get(m.role, (m.role,))[0]} : {m.content}" for m in call.messages]]
    if call.recording_url:
        lines += ["", f"Enregistrement : {call.recording_url}"]
    return subject, body_html, "\n".join(lines)


def send_email(to: str, subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM if "@" in settings.SMTP_FROM else settings.SMTP_USER
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain="voltcare.local")
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if not (settings.SMTP_HOST and settings.SMTP_USER and settings.SMTP_PASSWORD):
        OUTBOX.mkdir(exist_ok=True)
        path = OUTBOX / f"{datetime.now():%Y%m%d-%H%M%S}-report.eml"
        path.write_bytes(bytes(msg))
        log.warning("SMTP not configured – email saved to %s", path)
        raise EmailNotConfigured(f"SMTP non configuré – email enregistré dans {path.name}")

    context = ssl.create_default_context()
    if settings.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, context=context, timeout=20) as s:
            s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as s:
            if settings.SMTP_USE_TLS:
                s.starttls(context=context)
            s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)
    log.info("Report email sent to %s", to)
