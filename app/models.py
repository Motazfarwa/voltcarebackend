"""SQLAlchemy ORM models (PostgreSQL tables)."""
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- users
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), default="")
    hashed_password: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- catalog
class Brand(Base):
    __tablename__ = "brands"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    models: Mapped[list["VehicleModel"]] = relationship(back_populates="brand", cascade="all, delete-orphan")


product_compatibility = Table(
    "product_compatibility",
    Base.metadata,
    Column("product_id", ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
    Column("vehicle_model_id", ForeignKey("vehicle_models.id", ondelete="CASCADE"), primary_key=True),
)


class VehicleModel(Base):
    __tablename__ = "vehicle_models"

    id: Mapped[int] = mapped_column(primary_key=True)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(150))
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    body_type: Mapped[str] = mapped_column(String(50), default="")
    year_start: Mapped[int] = mapped_column(Integer)
    year_end: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = present
    powertrain: Mapped[str] = mapped_column(String(10))  # HEV | PHEV | EV | MHEV
    battery_kwh: Mapped[float] = mapped_column(Float, default=0)
    battery_voltage: Mapped[int] = mapped_column(Integer, default=0)
    battery_chemistry: Mapped[str] = mapped_column(String(50), default="Li-ion")
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    brand: Mapped[Brand] = relationship(back_populates="models")
    products: Mapped[list["Product"]] = relationship(secondary=product_compatibility, back_populates="compatible_models")


class Symptom(Base):
    __tablename__ = "symptoms"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(50))  # autonomie | puissance | voyant | charge | thermique
    severity: Mapped[int] = mapped_column(Integer, default=2)  # 1 (low) .. 5 (critical)
    advice: Mapped[str] = mapped_column(Text, default="")


class FaultCode(Base):
    __tablename__ = "fault_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[int] = mapped_column(Integer, default=3)
    possible_causes: Mapped[list] = mapped_column(JSON, default=list)
    recommended_action: Mapped[str] = mapped_column(Text, default="")
    can_drive: Mapped[bool] = mapped_column(Boolean, default=True)


class Guide(Base):
    __tablename__ = "guides"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    excerpt: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)  # markdown
    category: Mapped[str] = mapped_column(String(80))
    read_minutes: Mapped[int] = mapped_column(Integer, default=4)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- shop
class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    # hv_pack_new | hv_pack_reconditioned | hv_module | battery_12v | charger | accessory
    category: Mapped[str] = mapped_column(String(50), index=True)
    short_description: Mapped[str] = mapped_column(String(500), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[float] = mapped_column(Numeric(10, 2))
    compare_at_price: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    warranty_months: Mapped[int] = mapped_column(Integer, default=24)
    capacity: Mapped[str] = mapped_column(String(50), default="")
    voltage: Mapped[str] = mapped_column(String(50), default="")
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    compatible_models: Mapped[list[VehicleModel]] = relationship(
        secondary=product_compatibility, back_populates="products"
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(50))
    address: Mapped[str] = mapped_column(String(500))
    city: Mapped[str] = mapped_column(String(120))
    postal_code: Mapped[str] = mapped_column(String(20), default="")
    delivery_method: Mapped[str] = mapped_column(String(30), default="installation")  # installation | delivery | pickup
    payment_method: Mapped[str] = mapped_column(String(30), default="on_site")  # on_site | transfer
    notes: Mapped[str] = mapped_column(Text, default="")
    # pending | confirmed | scheduled | completed | cancelled
    status: Mapped[str] = mapped_column(String(30), default="pending")
    subtotal: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    installation_fee: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    total: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    product_name: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Numeric(10, 2))

    order: Mapped[Order] = relationship(back_populates="items")


# ---------------------------------------------------------------- leads
class DiagnosticRequest(Base):
    __tablename__ = "diagnostic_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    vehicle_model_id: Mapped[int | None] = mapped_column(ForeignKey("vehicle_models.id"), nullable=True)
    vehicle_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mileage_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    symptom_ids: Mapped[list] = mapped_column(JSON, default=list)
    fault_codes: Mapped[list] = mapped_column(JSON, default=list)
    health_score: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(30))  # healthy | monitor | repair | replace
    recommended_service: Mapped[str] = mapped_column(String(50))
    estimate_min: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    estimate_max: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    explanation: Mapped[list] = mapped_column(JSON, default=list)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="new")  # new | contacted | booked | closed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    vehicle_model: Mapped[VehicleModel | None] = relationship()


class ContactRequest(Base):
    __tablename__ = "contact_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(50))
    city: Mapped[str] = mapped_column(String(120), default="")
    request_type: Mapped[str] = mapped_column(String(50), default="diagnostic")
    vehicle: Mapped[str] = mapped_column(String(255), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    wants_callback: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(30), default="new")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- AI calls
class CallSession(Base):
    """One phone call (Twilio) or one web conversation with the AI agent."""

    __tablename__ = "call_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_sid: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    channel: Mapped[str] = mapped_column(String(10), default="phone")  # phone | web
    from_number: Mapped[str] = mapped_column(String(50), default="")
    to_number: Mapped[str] = mapped_column(String(50), default="")
    # in_progress | completed | transferred | failed
    status: Mapped[str] = mapped_column(String(30), default="in_progress")
    turns: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recording_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    messages: Mapped[list["CallMessage"]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="CallMessage.id"
    )
    report: Mapped["CallReport | None"] = relationship(back_populates="call", cascade="all, delete-orphan", uselist=False)


class CallMessage(Base):
    __tablename__ = "call_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("call_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # caller | agent
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    call: Mapped[CallSession] = relationship(back_populates="messages")


class CallReport(Base):
    """AI analysis of a finished call; emailed to the manager."""

    __tablename__ = "call_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("call_sessions.id", ondelete="CASCADE"), unique=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    caller_intent: Mapped[str] = mapped_column(String(80), default="")
    sentiment: Mapped[str] = mapped_column(String(20), default="neutral")  # positive | neutral | negative
    urgency: Mapped[str] = mapped_column(String(20), default="medium")  # low | medium | high
    lead_score: Mapped[int] = mapped_column(Integer, default=0)  # 0..100
    customer_name: Mapped[str] = mapped_column(String(255), default="")
    callback_number: Mapped[str] = mapped_column(String(50), default="")
    vehicle: Mapped[str] = mapped_column(String(255), default="")
    symptoms: Mapped[list] = mapped_column(JSON, default=list)
    action_items: Mapped[list] = mapped_column(JSON, default=list)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    email_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    email_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    call: Mapped[CallSession] = relationship(back_populates="report")
