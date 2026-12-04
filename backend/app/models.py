from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Admin(Base):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="superadmin", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Kiosk(Base):
    __tablename__ = "kiosks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), default="Main Kiosk Terminal", nullable=False)
    location: Mapped[str] = mapped_column(String(128), default="Main Lobby", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    queue_paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Per-kiosk device authentication & printer telemetry (supports multiple kiosks cleanly)
    device_token_hash: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    printer_name: Mapped[str] = mapped_column(String(255), default="Kiosk Printer", nullable=False)
    printer_status: Mapped[str] = mapped_column(String(32), default="offline", nullable=False)
    printer_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    supports_color: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    supports_duplex: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supported_paper_sizes: Mapped[list] = mapped_column(
        JSON, default=lambda: ["A4", "A3", "Letter", "Legal"], nullable=False
    )
    max_copies: Mapped[int] = mapped_column(Integer, default=50, nullable=False)

    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CustomerSession(Base):
    __tablename__ = "customer_sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kiosk_id: Mapped[str] = mapped_column(String(32), default="KIOSK-01", nullable=False, index=True)
    source_mode: Mapped[str] = mapped_column(String(16), default="usb", nullable=False, index=True)
    qr_token_id: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    qr_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False, index=True)
    client_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PricingSettings(Base):
    __tablename__ = "pricing_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)
    currency_symbol: Mapped[str] = mapped_column(String(8), default="₹", nullable=False)

    bw_price_per_page: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("2.00"), nullable=False)
    color_price_per_page: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("10.00"), nullable=False)

    a4_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.000"), nullable=False)
    a3_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("2.000"), nullable=False)
    letter_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.000"), nullable=False)
    legal_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.250"), nullable=False)

    single_sided_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.000"), nullable=False)
    double_sided_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("0.900"), nullable=False)
    additional_copy_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.000"), nullable=False)

    max_copies: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    min_payment_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("2.00"), nullable=False)
    max_upload_size_mb: Mapped[int] = mapped_column(Integer, default=25, nullable=False)
    max_page_count: Mapped[int] = mapped_column(Integer, default=100, nullable=False)

    updated_by_admin_id: Mapped[Optional[int]] = mapped_column(ForeignKey("admins.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class PrinterSettings(Base):
    __tablename__ = "printer_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    printer_name: Mapped[str] = mapped_column(String(255), nullable=False)
    backend_type: Mapped[str] = mapped_column(String(32), default="auto", nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    supports_color: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    supports_duplex: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supported_paper_sizes: Mapped[list] = mapped_column(JSON, default=lambda: ["A4", "Letter", "Legal"], nullable=False)
    max_copies: Mapped[int] = mapped_column(Integer, default=50, nullable=False)

    last_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class PrintJob(Base):
    __tablename__ = "print_jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kiosk_id: Mapped[str] = mapped_column(String(32), default="KIOSK-01", nullable=False, index=True)
    source_mode: Mapped[str] = mapped_column(String(16), default="usb", nullable=False, index=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True)

    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_extension: Mapped[str] = mapped_column(String(16), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)

    total_pages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_pages_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_pages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    use_adjusted_version: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    has_alignment_changes: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_blank_pages: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    blank_pages_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    processing_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    paper_size: Mapped[str] = mapped_column(String(16), default="A4", nullable=False)
    color_mode: Mapped[str] = mapped_column(String(16), default="bw", nullable=False)
    print_side: Mapped[str] = mapped_column(String(16), default="single", nullable=False)
    copies: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    scaling: Mapped[str] = mapped_column(String(16), default="fit", nullable=False)
    orientation: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)

    total_cost: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)
    pricing_breakdown: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    status: Mapped[str] = mapped_column(String(32), default="uploaded", nullable=False, index=True)
    payment_status: Mapped[str] = mapped_column(String(32), default="unpaid", nullable=False, index=True)
    printer_status: Mapped[str] = mapped_column(String(32), default="not_submitted", nullable=False)
    printer_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    os_spool_job_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    print_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    original_file_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    working_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    adjusted_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    print_ready_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    files_cleaned_up: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)

    queued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    printing_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_wait_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    pages: Mapped[list["PrintJobPage"]] = relationship(
        "PrintJobPage", back_populates="print_job", cascade="all, delete-orphan", order_by="PrintJobPage.display_order"
    )
    transactions: Mapped[list["PaymentTransaction"]] = relationship(
        "PaymentTransaction", back_populates="print_job", cascade="all, delete-orphan"
    )
    queue_item: Mapped[Optional["PrintQueueItem"]] = relationship(
        "PrintQueueItem", back_populates="print_job", uselist=False, cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_print_jobs_status_created", "status", "created_at"),
        Index("ix_print_jobs_session_created", "session_id", "created_at"),
        Index("ix_print_jobs_source_status", "source_mode", "status"),
    )


class PrintQueueItem(Base):
    __tablename__ = "print_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    print_job_id: Mapped[str] = mapped_column(
        ForeignKey("print_jobs.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    kiosk_id: Mapped[str] = mapped_column(String(32), default="KIOSK-01", nullable=False, index=True)
    source_mode: Mapped[str] = mapped_column(String(16), default="usb", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), default="waiting", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    print_job: Mapped["PrintJob"] = relationship("PrintJob", back_populates="queue_item")

    __table_args__ = (
        Index("ix_print_queue_dispatch", "kiosk_id", "status", "priority", "queued_at"),
    )


class PrintJobPage(Base):
    __tablename__ = "print_job_pages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    print_job_id: Mapped[str] = mapped_column(ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_selected: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    is_blank_detected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    blank_confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    auto_rotation_deg: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    user_rotation_deg: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skew_angle_deg: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    perspective_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    recommended_orientation: Mapped[str] = mapped_column(String(16), default="portrait", nullable=False)
    margin_warning: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    processing_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    differs_from_original: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    original_preview_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    adjusted_preview_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    print_job: Mapped["PrintJob"] = relationship("PrintJob", back_populates="pages")

    __table_args__ = (
        Index("ix_print_job_pages_job_order", "print_job_id", "display_order"),
    )


class PaymentTransaction(Base):
    __tablename__ = "payment_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transaction_ref: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    print_job_id: Mapped[str] = mapped_column(ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False, index=True)

    provider: Mapped[str] = mapped_column(String(32), default="test", nullable=False)
    mode: Mapped[str] = mapped_column(String(16), default="test", nullable=False)
    method: Mapped[str] = mapped_column(String(32), default="upi_qr", nullable=False)

    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)

    upi_qr_payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    receipt_token: Mapped[Optional[str]] = mapped_column(String(64), unique=True, nullable=True, index=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    refunded_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2), nullable=True)
    refund_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    refunded_by_admin_id: Mapped[Optional[int]] = mapped_column(ForeignKey("admins.id"), nullable=True)
    refunded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    print_job: Mapped["PrintJob"] = relationship("PrintJob", back_populates="transactions")


class RefundRecord(Base):
    __tablename__ = "refund_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    print_job_id: Mapped[str] = mapped_column(ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    transaction_ref: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="INR", nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    record_type: Mapped[str] = mapped_column(String(24), default="refund", nullable=False)
    admin_id: Mapped[Optional[int]] = mapped_column(ForeignKey("admins.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SystemSettings(Base):
    __tablename__ = "system_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kiosk_title: Mapped[str] = mapped_column(String(128), default="SmartPrint Public Kiosk", nullable=False)
    default_language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    session_timeout_seconds: Mapped[int] = mapped_column(Integer, default=180, nullable=False)
    qr_token_ttl_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    wifi_network_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    file_retention_minutes: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    abandoned_upload_minutes: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_upload_size_mb: Mapped[int] = mapped_column(Integer, default=25, nullable=False)
    max_page_count: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    allowed_extensions: Mapped[list] = mapped_column(
        JSON, default=lambda: ["pdf", "jpg", "jpeg", "png", "docx", "pptx"], nullable=False
    )
    maintenance_mode: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(16), default="test", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    resource_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    __table_args__ = (
        Index("ix_audit_logs_resource", "resource_type", "resource_id"),
    )


class AICorrectionMetric(Base):
    __tablename__ = "ai_correction_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    print_job_id: Mapped[str] = mapped_column(
        ForeignKey("print_jobs.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    kiosk_id: Mapped[str] = mapped_column(String(32), default="KIOSK-01", nullable=False, index=True)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    enhancement_mode: Mapped[str] = mapped_column(String(32), default="original", nullable=False)
    edge_detection_status: Mapped[str] = mapped_column(String(24), default="skipped", nullable=False)
    edges_detected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    edges_failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    crop_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    perspective_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    deskew_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ocr_status: Mapped[str] = mapped_column(String(24), default="not_run", nullable=False)
    ocr_word_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ocr_issues_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processing_time_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

