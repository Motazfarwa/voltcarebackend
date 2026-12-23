from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from app import schemas
from app.database import get_db
from app.models import ContactRequest
from app.services import crm
from app.services.lead_alerts import alert_manager
from app.sites import current_site, site_name

router = APIRouter(prefix="/api/contact", tags=["contact"])


@router.post("", response_model=schemas.ContactOut, status_code=201)
def create_contact(payload: schemas.ContactIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
                   site: str = Depends(current_site)):
    c = ContactRequest(**payload.model_dump(), site=site)
    db.add(c)
    lead = crm.upsert_lead(db, name=payload.name, email=payload.email, phone=payload.phone, city=" ".join(x for x in (payload.postal_code, payload.city) if x),
                           vehicle=payload.vehicle, source="contact", commit=False, site=site)
    crm.add_event(lead=lead, db=db, kind="email_in", title=f"Formulaire de contact : {payload.request_type}",
                  detail=payload.message + (" — souhaite être rappelé" if payload.wants_callback else ""))
    crm.log_mail(db, direction="in", to="contact@voltcare.fr", from_addr=f"{payload.name} <{payload.email}>",
                 subject=f"Demande via le site {site_name(site)} : {payload.request_type}", body_text=payload.message,
                 body_html=f"<p>{crm.html.escape(payload.message)}</p><p>Téléphone : {crm.html.escape(payload.phone)}<br>Véhicule : {crm.html.escape(payload.vehicle)}</p>",
                 lead=lead)
    db.commit()
    db.refresh(c)
    background_tasks.add_task(alert_manager, f"Nouveau message de contact ({site_name(site)}) – {payload.name}", {
        "Site": site_name(site),
        "Nom": payload.name,
        "Téléphone": payload.phone,
        "E-mail": payload.email,
        "Code postal": payload.postal_code,
        "Ville": payload.city,
        "Type de demande": payload.request_type,
        "Véhicule": payload.vehicle,
        "Rappel souhaité": "Oui" if payload.wants_callback else "Non",
        "Message": payload.message,
    })
    return c
