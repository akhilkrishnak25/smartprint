from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


# --- Kiosk Session, Permanent QR & Public Config ---

class KioskConfigResponse(BaseModel):
    app_name: str
    kiosk_id: str
    kiosk_location: str
    kiosk_title: str
    default_language: str
    session_timeout_seconds: int
    qr_token_ttl_seconds: int
    public_base_url: str
    permanent_qr_url: str
    permanent_qr_image_base64: str
    controller_online: bool
    max_upload_size_mb: int
    max_page_count: int
    allowed_extensions: List[str]
    maintenance_mode: bool
    queue_paused: bool
    payment_mode: str
    currency: str
    currency_symbol: str
    starting_price_per_page: Decimal
    max_copies: int
    queue_length: int
    printer: "PrinterStatusPublic"


class SessionCreateRequest(BaseModel):
    source_mode: Literal["usb", "mobile"] = "usb"
    kiosk_id: Optional[str] = None


class SessionCreateResponse(BaseModel):
    session_id: str
    source_mode: str
    kiosk_id: str
    expires_in_seconds: int
    created_at: datetime


class PermanentQrResponse(BaseModel):
    kiosk_id: str
    kiosk_name: str
    kiosk_location: str
    qr_url: str
    qr_image_base64: str


class QrSessionCreateResponse(BaseModel):
    qr_token: str
    kiosk_id: str
    mobile_url: str
    qr_image_base64: str
    expires_in_seconds: int
    expires_at: datetime


class QrSessionExchangeRequest(BaseModel):
    qr_token: str = Field(min_length=10, max_length=256)
    kiosk_id: Optional[str] = None


class PrinterStatusPublic(BaseModel):
    printer_name: str
    is_available: bool
    status: str
    message: str
    supports_color: bool
    supports_duplex: bool
    supported_paper_sizes: List[str]
    max_copies: int


# --- USB Mode Schemas ---

class UsbDriveResponse(BaseModel):
    drive_id: str
    label: str
    mount_path: str
    free_bytes: Optional[int] = None


class UsbFileEntryResponse(BaseModel):
    name: str
    relative_path: str
    is_dir: bool
    size_bytes: int
    extension: str
    modified_ts: float


class UsbBrowseResponse(BaseModel):
    drive: UsbDriveResponse
    current_path: str
    entries: List[UsbFileEntryResponse]


class UsbImportRequest(BaseModel):
    drive_id: str = Field(min_length=1, max_length=64)
    file_paths: List[str] = Field(min_length=1, max_length=25)
    password: Optional[str] = None
    passwords_map: Optional[Dict[str, str]] = None


class UsbEjectRequest(BaseModel):
    drive_id: str = Field(min_length=1, max_length=64)


# --- Documents & Pages ---

class PrintJobPageResponse(BaseModel):
    id: int
    page_number: int
    display_order: int
    is_selected: bool
    is_blank_detected: bool
    blank_confidence: float
    auto_rotation_deg: int
    user_rotation_deg: int
    skew_angle_deg: float
    perspective_applied: bool
    recommended_orientation: str
    margin_warning: Optional[str] = None
    processing_note: Optional[str] = None
    differs_from_original: bool


class PrintJobResponse(BaseModel):
    id: str
    session_id: str
    kiosk_id: str
    source_mode: str
    original_filename: str
    file_extension: str
    file_size_bytes: int
    total_pages: int
    selected_pages_count: int
    use_adjusted_version: bool
    has_alignment_changes: bool
    has_blank_pages: bool
    blank_pages_confirmed: bool
    processing_summary: Optional[str] = None
    paper_size: str
    color_mode: str
    print_side: str
    copies: int
    scaling: str
    orientation: str
    total_cost: Decimal
    currency: str
    pricing_breakdown: Dict[str, Any]
    status: str
    payment_status: str
    printer_status: str
    printer_name: Optional[str] = None
    priority: int = 0
    queue_position: Optional[int] = None
    jobs_ahead: int = 0
    estimated_wait_seconds: int = 0
    failure_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    queued_at: Optional[datetime] = None
    printing_started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    pages: List[PrintJobPageResponse] = Field(default_factory=list)


class PageSelectionUpdateRequest(BaseModel):
    selected_page_ids: List[int] = Field(default_factory=list)
    ordered_page_ids: Optional[List[int]] = None
    use_adjusted_version: Optional[bool] = None
    blank_pages_confirmed: Optional[bool] = None


class PageRotateRequest(BaseModel):
    delta_degrees: Literal[90, -90, 180, 270] = 90


class PrintSettingsRequest(BaseModel):
    paper_size: Literal["A4", "A3", "Letter", "Legal"] = "A4"
    color_mode: Literal["bw", "color"] = "bw"
    print_side: Literal["single", "double"] = "single"
    copies: int = Field(default=1, ge=1, le=500)
    scaling: Literal["fit", "actual"] = "fit"
    orientation: Literal["auto", "portrait", "landscape"] = "auto"
    page_selection_mode: Literal["all", "selected", "custom"] = "selected"
    custom_page_range: Optional[str] = None


class PriceQuoteResponse(BaseModel):
    job_id: str
    document_name: str
    printable_pages: int
    copies: int
    color_mode: str
    paper_size: str
    print_side: str
    currency: str
    currency_symbol: str
    unit_page_price: Decimal
    paper_multiplier: Decimal
    side_multiplier: Decimal
    subtotal: Decimal
    total_cost: Decimal
    minimum_payment_applied: bool
    breakdown_lines: List[Dict[str, Any]]


# --- Payments & Receipts ---

class PaymentInitiateRequest(BaseModel):
    method: Literal["upi_qr", "upi_id", "online", "test"] = "upi_qr"
    idempotency_key: Optional[str] = None


class PaymentTransactionResponse(BaseModel):
    transaction_ref: str
    print_job_id: str
    provider: str
    mode: str
    method: str
    amount: Decimal
    currency: str
    status: str
    upi_qr_payload: Optional[str] = None
    qr_image_base64: Optional[str] = None
    provider_payment_id: Optional[str] = None
    failure_reason: Optional[str] = None
    receipt_token: Optional[str] = None
    verified_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    created_at: datetime


class TestPaymentActionRequest(BaseModel):
    outcome: Literal["success", "failed", "timeout"] = "success"
    reason: Optional[str] = None


class PaymentWebhookPayload(BaseModel):
    transaction_ref: str
    provider_payment_id: str
    status: Literal["verified", "failed"]
    reason: Optional[str] = None


class ReceiptResponse(BaseModel):
    app_name: str
    transaction_ref: str
    print_job_id: str
    receipt_token: str
    timestamp: datetime
    pages: int
    color_mode: str
    paper_size: str
    print_side: str
    copies: int
    amount_paid: Decimal
    currency: str
    currency_symbol: str
    payment_status: str
    qr_image_base64: str


# --- Admin & Multi-Kiosk Schemas ---

class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    email: str
    role: str
    must_change_password: bool


class AdminPasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8, max_length=256)


class KioskCreateRequest(BaseModel):
    id: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=128)
    location: str = Field(min_length=2, max_length=128)


class PricingSettingsUpdate(BaseModel):
    currency: Optional[str] = None
    currency_symbol: Optional[str] = None
    bw_price_per_page: Optional[Decimal] = Field(default=None, ge=0)
    color_price_per_page: Optional[Decimal] = Field(default=None, ge=0)
    a4_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    a3_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    letter_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    legal_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    single_sided_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    double_sided_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    additional_copy_multiplier: Optional[Decimal] = Field(default=None, gt=0)
    max_copies: Optional[int] = Field(default=None, ge=1, le=500)
    min_payment_amount: Optional[Decimal] = Field(default=None, ge=0)
    max_upload_size_mb: Optional[int] = Field(default=None, ge=1, le=200)
    max_page_count: Optional[int] = Field(default=None, ge=1, le=1000)


class PrinterSettingsUpdate(BaseModel):
    printer_name: str = Field(min_length=1, max_length=255)
    supports_color: Optional[bool] = None
    supports_duplex: Optional[bool] = None
    supported_paper_sizes: Optional[List[str]] = None
    max_copies: Optional[int] = Field(default=None, ge=1, le=500)


class SystemSettingsUpdate(BaseModel):
    kiosk_title: Optional[str] = Field(default=None, min_length=2, max_length=128)
    default_language: Optional[str] = Field(default=None, min_length=2, max_length=16)
    session_timeout_seconds: Optional[int] = Field(default=None, ge=30, le=3600)
    qr_token_ttl_seconds: Optional[int] = Field(default=None, ge=60, le=1800)
    file_retention_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    abandoned_upload_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    max_upload_size_mb: Optional[int] = Field(default=None, ge=1, le=200)
    max_page_count: Optional[int] = Field(default=None, ge=1, le=1000)
    allowed_extensions: Optional[List[str]] = None
    maintenance_mode: Optional[bool] = None
    payment_mode: Optional[Literal["test", "upi_gateway"]] = None

    @field_validator("allowed_extensions")
    @classmethod
    def normalize_extensions(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        allowed_whitelist = {"pdf", "jpg", "jpeg", "png", "docx", "pptx"}
        cleaned = [ext.lower().lstrip(".") for ext in value if ext.strip()]
        invalid = [ext for ext in cleaned if ext not in allowed_whitelist]
        if invalid:
            raise ValueError(f"Unsupported extension(s) for kiosk safety: {', '.join(invalid)}")
        return sorted(set(cleaned))


class AdminRefundRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)
    record_type: Literal["refund", "credit"] = "refund"


class AdminPriorityRequest(BaseModel):
    priority: int = Field(ge=-10, le=100)


class AdminJobActionResponse(BaseModel):
    job_id: str
    status: str
    printer_status: str
    message: str


KioskConfigResponse.model_rebuild()
