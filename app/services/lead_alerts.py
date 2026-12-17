"""E-mail d'alerte au gérant pour chaque nouvelle demande (diagnostic, rappel, commande, contact)."""
import html
import logging

from app.config import get_settings
from app.services.email_service import send_email

log = logging.getLogger(__name__)


def _one_line(value) -> str:
    return " ".join(str(value or "").split())


def alert_manager(title: str, fields: dict) -> None:
    """Envoie un e-mail simple au gérant. Ne bloque jamais le site en cas d'erreur."""
    rows = [(label, str(value).strip()) for label, value in fields.items() if value not in (None, "", [])]
    text = "\n".join([title, ""] + [f"{label} : {value}" for label, value in rows])
    html_rows = "".join(
        f"<tr><td style='padding:6px 12px;color:#667;'>{html.escape(label)}</td>"
        f"<td style='padding:6px 12px;font-weight:600;'>{html.escape(value)}</td></tr>"
        for label, value in rows
    )
    html_body = (
        f"<div style='font-family:Arial,sans-serif'><h2 style='color:#2340E6'>{html.escape(title)}</h2>"
        f"<table style='border-collapse:collapse'>{html_rows}</table>"
        "<p style='color:#667'>Retrouvez la demande dans l'espace gérant VoltCare.</p></div>"
    )
    try:
        send_email(get_settings().MANAGER_EMAIL, _one_line(title)[:150], html_body, text)
    except Exception:
        log.exception("Alerte e-mail non envoyée : %s", _one_line(title))
