from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from app import schemas
from app.database import get_db
from app.services.lead_alerts import alert_manager

router = APIRouter(prefix="/api/contact", tags=["contact"])


@router.post("", response_model=schemas.ContactOut, status_code=201)
def create_contact(payload: schemas.ContactIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    c = ContactRequest(**payload.model_dump())
    db.add(c)
    db.commit()
    db.refresh(c)
    background_tasks.add_task(alert_manager, f"Nouveau message de contact – {payload.name}", {
        "Nom": payload.name,
        "Téléphone": payload.phone,
        "E-mail": payload.email,
        "Ville": payload.city,
        "Type de demande": payload.request_type,
        "Véhicule": payload.vehicle,
        "Rappel souhaité": "Oui" if payload.wants_callback else "Non",
        "Message": payload.message,
    })
    return c
