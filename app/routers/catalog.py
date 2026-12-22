"""Public catalog: brands, vehicle models, symptoms, fault codes, guides."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app import schemas
from app.database import get_db
from app.models import Brand, FaultCode, Guide, Product, Symptom, VehicleModel

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/stats", response_model=schemas.CatalogStats)
def catalog_stats(db: Session = Depends(get_db)):
    return schemas.CatalogStats(
        brands=db.scalar(select(func.count(Brand.id))),
        models=db.scalar(select(func.count(VehicleModel.id))),
        products=db.scalar(select(func.count(Product.id)).where(Product.is_active)),
        fault_codes=db.scalar(select(func.count(FaultCode.id))),
    )


@router.get("/brands", response_model=list[schemas.BrandOut])
def list_brands(q: str | None = None, db: Session = Depends(get_db)):
    stmt = (
        select(Brand, func.count(VehicleModel.id))
        .outerjoin(VehicleModel, (VehicleModel.brand_id == Brand.id) & VehicleModel.is_active)
        .where(Brand.is_active)
        .group_by(Brand.id)
        .order_by(Brand.name)
    )
    if q:
        stmt = stmt.where(Brand.name.ilike(f"%{q}%"))
    return [
        schemas.BrandOut(id=b.id, name=b.name, slug=b.slug, logo_url=b.logo_url, model_count=n)
        for b, n in db.execute(stmt).all()
    ]


@router.get("/brands/{slug}/models", response_model=list[schemas.VehicleModelOut])
def brand_models(slug: str, powertrain: str | None = None, db: Session = Depends(get_db)):
    brand = db.scalar(select(Brand).where(Brand.slug == slug, Brand.is_active))
    if not brand:
        raise HTTPException(404, "Marque introuvable")
    stmt = select(VehicleModel).where(VehicleModel.brand_id == brand.id, VehicleModel.is_active)
    if powertrain:
        stmt = stmt.where(VehicleModel.powertrain == powertrain.upper())
    return db.scalars(stmt.order_by(VehicleModel.name, VehicleModel.year_start)).all()


@router.get("/models/search", response_model=list[schemas.VehicleModelDetail])
def search_models(q: str = Query(min_length=1), db: Session = Depends(get_db)):
    stmt = (
        select(VehicleModel)
        .join(Brand)
        .options(selectinload(VehicleModel.brand))
        .where(or_(VehicleModel.name.ilike(f"%{q}%"), Brand.name.ilike(f"%{q}%")), VehicleModel.is_active, Brand.is_active)
        .limit(20)
    )
    return db.scalars(stmt).all()


@router.get("/models/{slug}", response_model=schemas.VehicleModelDetail)
def model_detail(slug: str, db: Session = Depends(get_db)):
    m = db.scalar(select(VehicleModel).options(selectinload(VehicleModel.brand)).where(VehicleModel.slug == slug))
    if not m:
        raise HTTPException(404, "Modèle introuvable")
    return m


@router.get("/symptoms", response_model=list[schemas.SymptomOut])
def list_symptoms(category: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Symptom).order_by(Symptom.severity.desc(), Symptom.title)
    if category:
        stmt = stmt.where(Symptom.category == category)
    return db.scalars(stmt).all()


@router.get("/fault-codes", response_model=list[schemas.FaultCodeOut])
def list_fault_codes(q: str | None = None, db: Session = Depends(get_db)):
    stmt = select(FaultCode).order_by(FaultCode.code)
    if q:
        stmt = stmt.where(or_(FaultCode.code.ilike(f"%{q}%"), FaultCode.title.ilike(f"%{q}%")))
    return db.scalars(stmt).all()


@router.get("/fault-codes/{code}", response_model=schemas.FaultCodeOut)
def fault_code(code: str, db: Session = Depends(get_db)):
    fc = db.scalar(select(FaultCode).where(FaultCode.code == code.upper()))
    if not fc:
        raise HTTPException(404, "Code défaut inconnu")
    return fc


@router.get("/guides", response_model=list[schemas.GuideListOut])
def list_guides(category: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Guide).order_by(Guide.published_at.desc())
    if category:
        stmt = stmt.where(Guide.category == category)
    return db.scalars(stmt).all()


@router.get("/guides/{slug}", response_model=schemas.GuideOut)
def guide_detail(slug: str, db: Session = Depends(get_db)):
    g = db.scalar(select(Guide).where(Guide.slug == slug))
    if not g:
        raise HTTPException(404, "Guide introuvable")
    return g
