"""Online pre-diagnostic (instant health score + price estimate)."""
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import schemas
from app.database import get_db
from app.models import DiagnosticRequest, FaultCode, Product, Symptom, VehicleModel
from app.services.diagnostic_engine import CATEGORIES_BY_VERDICT, evaluate
from app.services import crm
from app.services.lead_alerts import alert_manager
from app.sites import current_site, site_name
from app.utils import make_reference

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])


def _with_products(db: Session, d: DiagnosticRequest) -> schemas.DiagnosticOut:
    out = schemas.DiagnosticOut.model_validate(d)
    cats = CATEGORIES_BY_VERDICT.get(d.verdict, [])
    products: list[Product] = []
    if d.vehicle_model_id:
        model = db.scalar(
            select(VehicleModel).options(selectinload(VehicleModel.products)).where(VehicleModel.id == d.vehicle_model_id)
        )
        products = [p for p in model.products if p.is_active and p.category in cats]
    if not d.vehicle_model_id:  # unknown vehicle: suggest generic products of the right categories
        extra = db.scalars(
            select(Product).where(Product.is_active, Product.category.in_(cats)).limit(6)
        ).all()
        products += [p for p in extra if p not in products]
    out.recommended_products = [schemas.ProductOut.model_validate(p) for p in products[:3]]
    return out


@router.post("", response_model=schemas.DiagnosticOut, status_code=201)
def run_diagnostic(payload: schemas.DiagnosticIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
                   site: str = Depends(current_site)):
    model = db.get(VehicleModel, payload.vehicle_model_id) if payload.vehicle_model_id else None
    if payload.vehicle_model_id and not model:
        raise HTTPException(404, "Modèle introuvable")

    symptoms = db.scalars(select(Symptom).where(Symptom.id.in_(payload.symptom_ids))).all() if payload.symptom_ids else []
    wanted = [c.strip().upper() for c in payload.fault_codes if c.strip()]
    codes = db.scalars(select(FaultCode).where(FaultCode.code.in_(wanted))).all() if wanted else []
    unknown = [c for c in wanted if c not in {fc.code for fc in codes}]

    result = evaluate(model, payload.vehicle_year, payload.mileage_km, list(symptoms), list(codes), unknown)

    d = DiagnosticRequest(
        reference=make_reference("DIAG"),
        site=site,
        vehicle_model_id=model.id if model else None,
        vehicle_year=payload.vehicle_year,
        mileage_km=payload.mileage_km,
        symptom_ids=[s.id for s in symptoms],
        fault_codes=wanted,
        health_score=result.health_score,
        verdict=result.verdict,
        recommended_service=result.recommended_service,
        estimate_min=result.estimate_min,
        estimate_max=result.estimate_max,
        explanation=result.explanation,
        customer_name=payload.customer_name,
        email=payload.email,
        phone=payload.phone,
        city=payload.city,
        notes=payload.notes,
    )
    db.add(d)
    db.flush()
    if d.phone or d.email:  # one-page form: the contact details come with the diagnostic
        vehicle = f"{model.brand.name} {model.name} {d.vehicle_year or ''}".strip() if model else ""
        lead = crm.upsert_lead(db, name=d.customer_name or "", email=d.email or "", phone=d.phone or "", city=d.city or "",
                               vehicle=vehicle, source="site_diagnostic", value=float(d.estimate_max or 0), commit=False, site=site)
        crm.add_event(db, lead, "diagnostic", f"Demande de diagnostic : score {d.health_score}/100",
                      f"Estimation {int(d.estimate_min)} – {int(d.estimate_max)} €." + (f" Autre : {d.notes}" if d.notes else ""),
                      "diagnostic", d.id)
    db.commit()
    db.refresh(d)
    if d.phone or d.email:
        background_tasks.add_task(alert_manager, f"Nouveau diagnostic {d.reference}", _alert_fields(d, model))
    return _with_products(db, d)


def _alert_fields(d: DiagnosticRequest, model: VehicleModel | None) -> dict:
    return {
        "Site": site_name(d.site),
        "Référence": d.reference,
        "Nom": d.customer_name,
        "Téléphone": d.phone,
        "E-mail": d.email,
        "Ville": d.city,
        "Véhicule": f"{model.brand.name} {model.name}" if model and getattr(model, "brand", None) else (model.name if model else ""),
        "Année": d.vehicle_year,
        "Kilométrage": d.mileage_km,
        "Codes défaut": ", ".join(d.fault_codes or []),
        "Autre symptôme": d.notes,
        "Verdict": d.verdict,
        "Estimation": f"{d.estimate_min} – {d.estimate_max} €" if d.estimate_min is not None else "",
    }


@router.get("/{reference}", response_model=schemas.DiagnosticOut)
def get_diagnostic(reference: str, db: Session = Depends(get_db)):
    d = db.scalar(select(DiagnosticRequest).where(DiagnosticRequest.reference == reference))
    if not d:
        raise HTTPException(404, "Diagnostic introuvable")
    return _with_products(db, d)


@router.post("/{reference}/contact", response_model=schemas.DiagnosticOut)
def attach_contact(reference: str, payload: schemas.DiagnosticContactIn, background_tasks: BackgroundTasks,
                   db: Session = Depends(get_db)):
    """The visitor saw the result and asks to be called back / book the free workshop diagnostic."""
    d = db.scalar(select(DiagnosticRequest).where(DiagnosticRequest.reference == reference))
    if not d:
        raise HTTPException(404, "Diagnostic introuvable")
    d.customer_name, d.email, d.phone, d.city = payload.customer_name, payload.email, payload.phone, payload.city
    d.status = "new"
    vehicle = f"{d.vehicle_model.brand.name} {d.vehicle_model.name} {d.vehicle_year or ''}".strip() if d.vehicle_model else ""
    lead = crm.upsert_lead(db, name=payload.customer_name, email=payload.email, phone=payload.phone, city=payload.city or "",
                           vehicle=vehicle, source="site_diagnostic", value=float(d.estimate_max or 0), commit=False, site=d.site)
    crm.add_event(db, lead, "diagnostic", f"Pré-diagnostic en ligne : score {d.health_score}/100",
                  f"Estimation {int(d.estimate_min)} – {int(d.estimate_max)} €. Rappel demandé.", "diagnostic", d.id)
    db.commit()
    db.refresh(d)
    background_tasks.add_task(alert_manager, f"Demande de rappel – diagnostic {d.reference}", _alert_fields(d, d.vehicle_model))
    return _with_products(db, d)
