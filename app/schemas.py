"""Pydantic schemas (request / response bodies)."""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth
class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: "UserOut"


class UserOut(ORM):
    id: int
    email: str
    full_name: str
    is_admin: bool


# ---------------------------------------------------------------- catalog
class BrandOut(ORM):
    id: int
    name: str
    slug: str
    logo_url: str | None = None
    model_count: int = 0


class VehicleModelOut(ORM):
    id: int
    brand_id: int
    name: str
    slug: str
    body_type: str
    year_start: int
    year_end: int | None
    powertrain: str
    battery_kwh: float
    battery_voltage: int
    battery_chemistry: str
    image_url: str | None = None


class VehicleModelDetail(VehicleModelOut):
    brand: BrandOut


class SymptomOut(ORM):
    id: int
    slug: str
    title: str
    description: str
    category: str
    severity: int
    advice: str


class FaultCodeOut(ORM):
    id: int
    code: str
    title: str
    description: str
    severity: int
    possible_causes: list[str]
    recommended_action: str
    can_drive: bool


class GuideListOut(ORM):
    id: int
    slug: str
    title: str
    excerpt: str
    category: str
    read_minutes: int
    published_at: datetime


class GuideOut(GuideListOut):
    content: str


class CatalogStats(BaseModel):
    brands: int
    models: int
    products: int
    fault_codes: int


# ---------------------------------------------------------------- shop
class ProductOut(ORM):
    id: int
    sku: str
    name: str
    slug: str
    category: str
    short_description: str
    description: str
    price: float
    compare_at_price: float | None
    stock: int
    warranty_months: int
    capacity: str
    voltage: str
    image_url: str | None
    is_active: bool


class ProductDetail(ProductOut):
    compatible_models: list[VehicleModelOut] = []


class ProductIn(BaseModel):
    sku: str
    name: str
    category: str
    short_description: str = ""
    description: str = ""
    price: float = Field(gt=0)
    compare_at_price: float | None = None
    stock: int = 0
    warranty_months: int = 24
    capacity: str = ""
    voltage: str = ""
    image_url: str | None = None
    is_active: bool = True
    compatible_model_ids: list[int] = []


class ProductPatch(BaseModel):
    price: float | None = None
    compare_at_price: float | None = None
    stock: int | None = None
    is_active: bool | None = None


class OrderItemIn(BaseModel):
    product_id: int
    quantity: int = Field(ge=1, le=20)


class OrderIn(BaseModel):
    customer_name: str = Field(min_length=2)
    email: EmailStr
    phone: str = Field(min_length=6)
    address: str = Field(min_length=3)
    city: str
    postal_code: str = ""
    delivery_method: str = "installation"
    payment_method: str = "on_site"
    notes: str = ""
    items: list[OrderItemIn] = Field(min_length=1)


class OrderItemOut(ORM):
    product_id: int
    product_name: str
    quantity: int
    unit_price: float


class OrderOut(ORM):
    site: str = "voltcare"
    id: int
    reference: str
    customer_name: str
    email: str
    phone: str
    address: str
    city: str
    postal_code: str
    delivery_method: str
    payment_method: str
    notes: str
    status: str
    subtotal: float
    installation_fee: float
    total: float
    created_at: datetime
    items: list[OrderItemOut]


class StatusPatch(BaseModel):
    status: str


# ---------------------------------------------------------------- diagnostic
class DiagnosticIn(BaseModel):
    vehicle_model_id: int | None = None
    vehicle_year: int | None = Field(default=None, ge=1997, le=2030)
    mileage_km: int | None = Field(default=None, ge=0, le=1_500_000)
    symptom_ids: list[int] = []
    fault_codes: list[str] = []
    customer_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    city: str | None = None
    notes: str | None = Field(default=None, max_length=1000)


class DiagnosticOut(ORM):
    site: str = "voltcare"
    id: int
    reference: str
    vehicle_model_id: int | None
    vehicle_year: int | None
    mileage_km: int | None
    symptom_ids: list[int]
    fault_codes: list[str]
    health_score: int
    verdict: str
    recommended_service: str
    estimate_min: float
    estimate_max: float
    explanation: list[str]
    customer_name: str | None
    email: str | None
    phone: str | None
    city: str | None
    status: str
    created_at: datetime
    vehicle_model: VehicleModelOut | None = None
    recommended_products: list[ProductOut] = []


class DiagnosticContactIn(BaseModel):
    customer_name: str
    email: EmailStr
    phone: str
    city: str | None = None


# ---------------------------------------------------------------- contact
class ContactIn(BaseModel):
    name: str = Field(min_length=2)
    email: EmailStr
    phone: str = Field(min_length=6)
    postal_code: str = Field(default="", max_length=20)
    city: str = ""
    request_type: str = "diagnostic"
    vehicle: str = ""
    message: str = ""
    wants_callback: bool = False


class ContactOut(ORM):
    site: str = "voltcare"
    id: int
    name: str
    email: str
    phone: str
    city: str
    request_type: str
    vehicle: str
    message: str
    wants_callback: bool
    status: str
    created_at: datetime


# ---------------------------------------------------------------- calls
class CallMessageOut(ORM):
    id: int
    role: str
    content: str
    offset_seconds: float | None = None
    created_at: datetime


class CallReportOut(ORM):
    id: int
    summary: str
    caller_intent: str
    sentiment: str
    urgency: str
    lead_score: int
    customer_name: str
    callback_number: str
    vehicle: str
    symptoms: list[str]
    action_items: list[str]
    outcome: str = ""
    commitments: list[str] = []
    employee_score: int | None = None
    employee_strengths: list[str] = []
    employee_improvements: list[str] = []
    alerts: list[str] = []
    email_sent: bool
    email_sent_at: datetime | None
    email_error: str | None
    created_at: datetime


class CallListOut(ORM):
    site: str = "voltcare"
    id: int
    call_sid: str
    channel: str
    from_number: str
    status: str
    turns: int
    answered: bool = False
    employee_number: str = ""
    transcript_status: str = "none"
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None
    report: CallReportOut | None = None


class CallDetailOut(CallListOut):
    to_number: str
    recording_url: str | None
    transcript_error: str | None = None
    messages: list[CallMessageOut]


class WebCallStartIn(BaseModel):
    visitor_name: str | None = None


class WebCallMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class WebCallReply(BaseModel):
    call_id: int
    call_sid: str
    reply: str
    ended: bool = False


class DashboardStats(BaseModel):
    calls_total: int
    calls_today: int
    reports_emailed: int
    avg_lead_score: float
    hot_leads: int
    missed_calls: int = 0
    avg_employee_score: float | None = None
    diagnostics_total: int
    contacts_new: int
    orders_total: int
    revenue_total: float
    recent_calls: list[CallListOut]


TokenOut.model_rebuild()
