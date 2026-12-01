from __future__ import annotations

import base64
import hashlib
import hmac
import io
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from urllib.parse import urlencode

import qrcode
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import PaymentTransaction, PrintJob, SystemSettings
from app.services.audit_service import record_audit
from app.services.job_state_machine import JobStatus, transition_job_status


def generate_qr_base64(payload: str) -> str:
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def build_upi_payload(
    *,
    upi_id: str,
    merchant_name: str,
    transaction_ref: str,
    amount: Decimal,
    currency: str,
    job_id: str,
) -> str:
    params = urlencode(
        {
            "pa": upi_id,
            "pn": merchant_name,
            "tr": transaction_ref,
            "tn": f"Print {job_id}",
            "am": f"{amount:.2f}",
            "cu": currency,
        }
    )
    return f"upi://pay?{params}"


def verify_webhook_signature(raw_body: bytes, signature_header: str) -> bool:
    settings = get_settings()
    secret = settings.webhook_secret
    if not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def create_payment_transaction(
    db: Session,
    job: PrintJob,
    *,
    method: str,
    idempotency_key: Optional[str] = None,
) -> PaymentTransaction:
    settings = get_settings()
    sys_settings = db.query(SystemSettings).first()
    mode = (sys_settings.payment_mode if sys_settings else settings.payment_mode) or "test"

    if job.payment_status == "paid":
        existing_verified = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.print_job_id == job.id, PaymentTransaction.status == "verified")
            .first()
        )
        if existing_verified:
            return existing_verified
        raise ValueError("Print job is already marked paid.")

    if job.status == JobStatus.AWAITING_CONFIRMATION:
        transition_job_status(job, JobStatus.AWAITING_PAYMENT)

    if job.status != JobStatus.AWAITING_PAYMENT:
        raise ValueError(f"Job '{job.id}' is in status '{job.status}' and cannot initiate payment.")

    now = datetime.now(timezone.utc)
    active_pending = (
        db.query(PaymentTransaction)
        .filter(
            PaymentTransaction.print_job_id == job.id,
            PaymentTransaction.status == "pending",
            PaymentTransaction.expires_at > now,
        )
        .order_by(PaymentTransaction.created_at.desc())
        .first()
    )
    if active_pending and active_pending.amount == job.total_cost:
        return active_pending

    db.query(PaymentTransaction).filter(
        PaymentTransaction.print_job_id == job.id,
        PaymentTransaction.status == "pending",
    ).update({"status": "expired"})

    if idempotency_key:
        job.idempotency_key = idempotency_key

    tx_ref = f"TXN-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4).upper()}"
    provider = "test" if mode == "test" else "upi_gateway"

    if mode == "test":
        upi_payload = build_upi_payload(
            upi_id="testmode@smartprint",
            merchant_name=f"{settings.merchant_name} (TEST MODE)",
            transaction_ref=tx_ref,
            amount=Decimal(job.total_cost),
            currency=job.currency,
            job_id=job.id,
        )
    else:
        if not settings.merchant_upi_id:
            raise ValueError(
                "Live payment mode is enabled, but KIOSK_MERCHANT_UPI_ID / payment provider credentials are not configured."
            )
        upi_payload = build_upi_payload(
            upi_id=settings.merchant_upi_id,
            merchant_name=settings.merchant_name,
            transaction_ref=tx_ref,
            amount=Decimal(job.total_cost),
            currency=job.currency,
            job_id=job.id,
        )

    tx = PaymentTransaction(
        transaction_ref=tx_ref,
        print_job_id=job.id,
        provider=provider,
        mode=mode,
        method=method,
        amount=Decimal(job.total_cost),
        currency=job.currency,
        status="pending",
        upi_qr_payload=upi_payload,
        expires_at=now + timedelta(minutes=5),
    )
    db.add(tx)
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=job.session_id,
        action="payment_initiated",
        resource_type="payment_transaction",
        resource_id=tx_ref,
        details={"job_id": job.id, "amount": str(job.total_cost), "mode": mode, "method": method},
    )
    db.commit()
    db.refresh(tx)
    return tx


def verify_payment_transaction(
    db: Session,
    tx: PaymentTransaction,
    *,
    provider_payment_id: str,
    actor_type: str = "system",
    enqueue: bool = True,
) -> PaymentTransaction:
    """
    Atomically verify payment, transition job to PAYMENT_SUCCESSFUL -> QUEUED,
    and place the authorized job into the centralized print queue.
    Idempotent on duplicate callbacks for the same verified payment.
    """
    from app.services.queue_worker import enqueue_paid_job

    now = datetime.now(timezone.utc)
    job = db.query(PrintJob).filter(PrintJob.id == tx.print_job_id).first()
    if not job:
        raise ValueError("Associated print job not found.")

    # Idempotent protection for duplicate callbacks hitting the same verified transaction
    if tx.status == "verified" and tx.provider_payment_id == provider_payment_id:
        if enqueue and job.payment_status == "paid":
            enqueue_paid_job(db, job)
            db.commit()
        return tx

    # Check if another transaction already used this provider_payment_id
    if provider_payment_id:
        dup = (
            db.query(PaymentTransaction)
            .filter(
                PaymentTransaction.provider_payment_id == provider_payment_id,
                PaymentTransaction.transaction_ref != tx.transaction_ref,
            )
            .first()
        )
        if dup:
            raise ValueError("Duplicate provider_payment_id detected and blocked.")

    if job.payment_status == "paid":
        raise ValueError("Duplicate payment blocked: this print job has already been paid.")

    if tx.status not in {"pending"}:
        raise ValueError(f"Transaction {tx.transaction_ref} cannot be verified from status '{tx.status}'.")

    expires_at = tx.expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at and expires_at < now:
        tx.status = "expired"
        tx.failure_reason = "Payment session timed out."
        db.commit()
        raise ValueError("Payment session timed out. Please retry payment.")

    tx.status = "verified"
    tx.provider_payment_id = provider_payment_id
    tx.verified_at = now
    tx.receipt_token = f"RCPT-{secrets.token_hex(8).upper()}"

    job.payment_status = "paid"
    transition_job_status(job, JobStatus.PAYMENT_SUCCESSFUL)
    if enqueue:
        enqueue_paid_job(db, job)

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=job.session_id,
        action="payment_verified",
        resource_type="payment_transaction",
        resource_id=tx.transaction_ref,
        details={"job_id": job.id, "amount": str(tx.amount), "mode": tx.mode, "source_mode": job.source_mode},
    )
    db.commit()
    db.refresh(tx)
    return tx


def mark_payment_failed(
    db: Session,
    tx: PaymentTransaction,
    *,
    status: str,
    reason: str,
) -> PaymentTransaction:
    if tx.status == "verified":
        raise ValueError("Cannot fail an already verified payment.")
    tx.status = status
    tx.failure_reason = reason
    record_audit(
        db,
        actor_type="system",
        actor_id=tx.print_job.session_id if tx.print_job else None,
        action=f"payment_{status}",
        resource_type="payment_transaction",
        resource_id=tx.transaction_ref,
        details={"job_id": tx.print_job_id, "reason": reason},
    )
    db.commit()
    db.refresh(tx)
    return tx
