"""Public shop: battery products and orders."""
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import schemas
from app.database import get_db
from app.models import Order, OrderItem, Product, VehicleModel, product_compatibility
from app.services import crm
from app.services.lead_alerts import alert_manager
from app.sites import current_site
from app.utils import make_reference

router = APIRouter(prefix="/api", tags=["shop"])

INSTALLATION_FEE = Decimal("89.00")  # flat fee for in-workshop / at-home installation


@router.get("/products", response_model=list[schemas.ProductOut])
def list_products(
    category: str | None = None,
    model_id: int | None = None,
    q: str | None = None,
    sort: str = "popular",
    db: Session = Depends(get_db),
):
    stmt = select(Product).where(Product.is_active)
    if category:
        stmt = stmt.where(Product.category == category)
    if model_id:
        stmt = stmt.join(product_compatibility).where(product_compatibility.c.vehicle_model_id == model_id)
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q}%"))
    order = {
        "price_asc": Product.price.asc(),
        "price_desc": Product.price.desc(),
        "newest": Product.created_at.desc(),
    }.get(sort, Product.id.asc())
    return db.scalars(stmt.order_by(order)).unique().all()


@router.get("/products/{slug}", response_model=schemas.ProductDetail)
def product_detail(slug: str, db: Session = Depends(get_db)):
    p = db.scalar(
        select(Product).options(selectinload(Product.compatible_models)).where(Product.slug == slug)
    )
    if not p or not p.is_active:
        raise HTTPException(404, "Produit introuvable")
    return p


@router.post("/orders", response_model=schemas.OrderOut, status_code=201)
def create_order(payload: schemas.OrderIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
                 site: str = Depends(current_site)):
    ids = [i.product_id for i in payload.items]
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids))).all()}

    order = Order(
        reference=make_reference("CMD"),
        site=site,
        **payload.model_dump(exclude={"items"}),
    )
    subtotal = Decimal("0")
    for item in payload.items:
        p = products.get(item.product_id)
        if not p or not p.is_active:
            raise HTTPException(400, f"Produit {item.product_id} indisponible")
        if p.stock < item.quantity:
            raise HTTPException(400, f"Stock insuffisant pour « {p.name} » (reste {p.stock})")
        p.stock -= item.quantity
        price = Decimal(str(p.price))
        subtotal += price * item.quantity
        order.items.append(
            OrderItem(product_id=p.id, product_name=p.name, quantity=item.quantity, unit_price=price)
        )

    order.subtotal = subtotal
    order.installation_fee = INSTALLATION_FEE if payload.delivery_method == "installation" else Decimal("0")
    order.total = subtotal + order.installation_fee
    db.add(order)
    db.flush()
    lead = crm.upsert_lead(db, name=payload.customer_name, email=payload.email, phone=payload.phone, city=payload.city,
                           source="boutique", value=float(order.total), commit=False, site=site)
    crm.add_event(db, lead, "order", f"Commande {order.reference}", crm.fmt_eur(order.total), "order", order.id)
    db.commit()
    db.refresh(order)
    background_tasks.add_task(alert_manager, f"Nouvelle commande {order.reference}", {
        "Référence": order.reference,
        "Client": order.customer_name,
        "Téléphone": order.phone,
        "E-mail": order.email,
        "Adresse": f"{order.address}, {order.postal_code} {order.city}",
        "Produits": ", ".join(f"{i.quantity} × {i.product_name}" for i in order.items),
        "Livraison": order.delivery_method,
        "Paiement": order.payment_method,
        "Total": f"{order.total} €",
        "Notes": order.notes,
    })
    return order


@router.get("/orders/{reference}", response_model=schemas.OrderOut)
def get_order(reference: str, email: str, db: Session = Depends(get_db)):
    """Order tracking: the customer needs the reference AND the email used."""
    o = db.scalar(select(Order).options(selectinload(Order.items)).where(Order.reference == reference))
    if not o or o.email.lower() != email.lower():
        raise HTTPException(404, "Commande introuvable")
    return o


@router.get("/models/{model_id}/products", response_model=list[schemas.ProductOut])
def compatible_products(model_id: int, db: Session = Depends(get_db)):
    m = db.scalar(select(VehicleModel).options(selectinload(VehicleModel.products)).where(VehicleModel.id == model_id))
    if not m:
        raise HTTPException(404, "Modèle introuvable")
    return [p for p in m.products if p.is_active]
