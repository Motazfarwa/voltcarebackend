"""Back-office API (JWT admin only): calls & AI reports, leads, orders, products."""
from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app import schemas
from app.database import get_db
from app.models import (
    CallReport,
    CallSession,
    ContactRequest,
    DiagnosticRequest,
    Order,
    Product,
    VehicleModel,
)
from app.security import require_admin
from app.services.call_analyzer import analyze_call, email_report, transcribe_call
from app.utils import slugify

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])

LEAD_STATUSES = {"new", "contacted", "booked", "closed"}
ORDER_STATUSES = {"pending", "confirmed", "scheduled", "completed", "cancelled"}


@router.get("/stats", response_model=schemas.DashboardStats)
def stats(db: Session = Depends(get_db)):
    today = datetime.combine(datetime.now(timezone.utc).date(), time.min, tzinfo=timezone.utc)
    recent = db.scalars(
        select(CallSession).options(selectinload(CallSession.report)).order_by(CallSession.started_at.desc()).limit(6)
    ).all()
    return schemas.DashboardStats(
        calls_total=db.scalar(select(func.count(CallSession.id))),
        calls_today=db.scalar(select(func.count(CallSession.id)).where(CallSession.started_at >= today)),
        reports_emailed=db.scalar(select(func.count(CallReport.id)).where(CallReport.email_sent)),
        avg_lead_score=round(float(db.scalar(select(func.avg(CallReport.lead_score))) or 0), 1),
        hot_leads=db.scalar(select(func.count(CallReport.id)).where(CallReport.lead_score >= 70)),
        missed_calls=db.scalar(select(func.count(CallSession.id)).where(CallSession.status.in_(["missed", "voicemail"]))),
        avg_employee_score=(lambda v: round(float(v), 1) if v is not None else None)(
            db.scalar(select(func.avg(CallReport.employee_score)).where(CallReport.employee_score.is_not(None)))),
        diagnostics_total=db.scalar(select(func.count(DiagnosticRequest.id))),
        contacts_new=db.scalar(select(func.count(ContactRequest.id)).where(ContactRequest.status == "new")),
        orders_total=db.scalar(select(func.count(Order.id))),
        revenue_total=float(db.scalar(select(func.sum(Order.total)).where(Order.status != "cancelled")) or 0),
        recent_calls=recent,
    )


# ------------------------------------------------------------------ calls
@router.get("/calls", response_model=list[schemas.CallListOut])
def list_calls(channel: str | None = None, min_score: int | None = None, site: str | None = None, db: Session = Depends(get_db)):
    stmt = select(CallSession).options(selectinload(CallSession.report)).order_by(CallSession.started_at.desc())
    if site:
        stmt = stmt.where(CallSession.site == site)
    if channel:
        stmt = stmt.where(CallSession.channel == channel)
    if min_score is not None:
        stmt = stmt.join(CallReport).where(CallReport.lead_score >= min_score)
    return db.scalars(stmt.limit(300)).all()


@router.get("/calls/{call_id}", response_model=schemas.CallDetailOut)
def call_detail(call_id: int, db: Session = Depends(get_db)):
    call = db.scalar(
        select(CallSession)
        .options(selectinload(CallSession.messages), selectinload(CallSession.report))
        .where(CallSession.id == call_id)
    )
    if not call:
        raise HTTPException(404, "Appel introuvable")
    return call


@router.post("/calls/{call_id}/reprocess", response_model=schemas.CallDetailOut)
def reprocess_call(call_id: int, resend_email: bool = True, transcribe: bool = False, db: Session = Depends(get_db)):
    """Re-run the AI analysis (optionally re-transcribe the recording) and (re)send the report."""
    call = db.get(CallSession, call_id)
    if not call:
        raise HTTPException(404, "Appel introuvable")
    if transcribe and call.recording_url:
        transcribe_call(db, call)
    report = analyze_call(db, call)
    if resend_email:
        email_report(db, call, report)
    db.refresh(call)
    return call


@router.get("/calls/{call_id}/audio")
def call_audio(call_id: int, db: Session = Depends(get_db)):
    """Stream the Twilio recording to the dashboard (Twilio media needs account auth)."""
    import httpx
    from fastapi.responses import Response

    from app.config import get_settings

    s = get_settings()
    call = db.get(CallSession, call_id)
    if not call or not call.recording_url:
        raise HTTPException(404, "Pas d'enregistrement")
    if call.recording_url.startswith("local:"):  # uploaded by the garage's own PBX (Option A)
        from pathlib import Path

        from fastapi.responses import FileResponse

        path = Path(call.recording_url.removeprefix("local:"))
        if not path.is_file():
            raise HTTPException(404, "Fichier d'enregistrement introuvable")
        return FileResponse(path, media_type="audio/wav")
    base = call.recording_url.removesuffix(".mp3").removesuffix(".wav")
    r = httpx.get(f"{base}.mp3", params={"RequestedChannels": 2} if call.recording_channels == 2 else None,
                  auth=(s.TWILIO_ACCOUNT_SID, s.TWILIO_AUTH_TOKEN), timeout=60, follow_redirects=True)
    if r.status_code != 200:
        raise HTTPException(502, f"Twilio a répondu {r.status_code}")
    return Response(content=r.content, media_type="audio/mpeg")


# ------------------------------------------------------------------ leads
@router.get("/diagnostics", response_model=list[schemas.DiagnosticOut])
def list_diagnostics(db: Session = Depends(get_db)):
    return db.scalars(
        select(DiagnosticRequest)
        .options(selectinload(DiagnosticRequest.vehicle_model))
        .order_by(DiagnosticRequest.created_at.desc())
        .limit(300)
    ).all()


@router.patch("/diagnostics/{item_id}", response_model=schemas.DiagnosticOut)
def update_diagnostic(item_id: int, payload: schemas.StatusPatch, db: Session = Depends(get_db)):
    if payload.status not in LEAD_STATUSES:
        raise HTTPException(400, "Statut invalide")
    d = db.get(DiagnosticRequest, item_id)
    if not d:
        raise HTTPException(404)
    d.status = payload.status
    db.commit()
    db.refresh(d)
    return d


@router.get("/contacts", response_model=list[schemas.ContactOut])
def list_contacts(db: Session = Depends(get_db)):
    return db.scalars(select(ContactRequest).order_by(ContactRequest.created_at.desc()).limit(300)).all()


@router.patch("/contacts/{item_id}", response_model=schemas.ContactOut)
def update_contact(item_id: int, payload: schemas.StatusPatch, db: Session = Depends(get_db)):
    if payload.status not in LEAD_STATUSES:
        raise HTTPException(400, "Statut invalide")
    c = db.get(ContactRequest, item_id)
    if not c:
        raise HTTPException(404)
    c.status = payload.status
    db.commit()
    db.refresh(c)
    return c


# ------------------------------------------------------------------ orders
@router.get("/orders", response_model=list[schemas.OrderOut])
def list_orders(site: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Order).options(selectinload(Order.items)).order_by(Order.created_at.desc())
    if site:
        stmt = stmt.where(Order.site == site)
    return db.scalars(stmt.limit(300)).all()


@router.patch("/orders/{order_id}", response_model=schemas.OrderOut)
def update_order(order_id: int, payload: schemas.StatusPatch, db: Session = Depends(get_db)):
    if payload.status not in ORDER_STATUSES:
        raise HTTPException(400, "Statut invalide")
    o = db.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
    if not o:
        raise HTTPException(404)
    if payload.status == "cancelled" and o.status != "cancelled":  # put stock back
        for item in o.items:
            p = db.get(Product, item.product_id)
            if p:
                p.stock += item.quantity
    o.status = payload.status
    db.commit()
    db.refresh(o)
    return o


# ------------------------------------------------------------------ products
@router.get("/products", response_model=list[schemas.ProductOut])
def admin_products(db: Session = Depends(get_db)):
    return db.scalars(select(Product).order_by(Product.category, Product.name)).all()


@router.post("/products", response_model=schemas.ProductDetail, status_code=201)
def create_product(payload: schemas.ProductIn, db: Session = Depends(get_db)):
    data = payload.model_dump(exclude={"compatible_model_ids"})
    p = Product(slug=slugify(payload.name), **data)
    if payload.compatible_model_ids:
        p.compatible_models = list(
            db.scalars(select(VehicleModel).where(VehicleModel.id.in_(payload.compatible_model_ids))).all()
        )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


@router.patch("/products/{product_id}", response_model=schemas.ProductOut)
def patch_product(product_id: int, payload: schemas.ProductPatch, db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    if not p:
        raise HTTPException(404)
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(p, k, v)
    db.commit()
    db.refresh(p)
    return p


@router.get("/assistant/knowledge")
def assistant_knowledge(q: str, db: Session = Depends(get_db)):
    """Test the assistant's knowledge search: the facts it would receive for this message, best first."""
    from app.services import rag

    hits = rag.search(db, q)
    return [{"rank": n, "id": h.card.id, "type": h.card.kind, "title": h.card.title, "relevance": round(h.score, 3),
             "keyword_rank": h.lexical or None, "semantic_rank": h.semantic or None, "text": h.card.text}
            for n, h in enumerate(hits, 1)]
