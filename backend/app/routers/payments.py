from __future__ import annotations

import secrets
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import PaymentTransaction, PrintJob, PrinterSettings
from app.schemas import (
    PaymentInitiateRequest,
    PaymentTransactionResponse,
    PaymentWebhookPayload,
    ReceiptResponse,
    TestPaymentActionRequest,
)
from app.services.payment_service import (
    create_payment_transaction,
    generate_qr_base64,
    mark_payment_failed,
    verify_payment_transaction,
    verify_webhook_signature,
)
from app.services.pricing_service import get_pricing_settings
from app.services.printer_service import get_printer_backend
from app.services.receipt_service import build_receipt_payload, generate_receipt_pdf
from app.services.session_service import require_kiosk_session, session_manager

router = APIRouter(prefix="/api/payments", tags=["payments"])


def _serialize_tx(tx: PaymentTransaction) -> PaymentTransactionResponse:
    qr_b64 = generate_qr_base64(tx.upi_qr_payload) if tx.upi_qr_payload else None
    return PaymentTransactionResponse(
        transaction_ref=tx.transaction_ref,
        print_job_id=tx.print_job_id,
        provider=tx.provider,
        mode=tx.mode,
        method=tx.method,
        amount=tx.amount,
        currency=tx.currency,
        status=tx.status,
        upi_qr_payload=tx.upi_qr_payload,
        qr_image_base64=qr_b64,
        provider_payment_id=tx.provider_payment_id,
        failure_reason=tx.failure_reason,
        receipt_token=tx.receipt_token,
        verified_at=tx.verified_at,
        expires_at=tx.expires_at,
        created_at=tx.created_at,
    )


@router.post("/jobs/{job_id}/initiate", response_model=PaymentTransactionResponse)
def initiate_payment(
    job_id: str,
    payload: PaymentInitiateRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Print job not found.")

    try:
        tx = create_payment_transaction(
            db,
            job,
            method=payload.method,
            idempotency_key=payload.idempotency_key,
        )
        return _serialize_tx(tx)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/transactions/{transaction_ref}", response_model=PaymentTransactionResponse)
def get_transaction_status(
    transaction_ref: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    tx = db.query(PaymentTransaction).filter(PaymentTransaction.transaction_ref == transaction_ref).first()
    if not tx or not tx.print_job or tx.print_job.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")
    return _serialize_tx(tx)


@router.post("/transactions/{transaction_ref}/test-action", response_model=PaymentTransactionResponse)
def trigger_test_payment_action(
    transaction_ref: str,
    payload: TestPaymentActionRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    tx = db.query(PaymentTransaction).filter(PaymentTransaction.transaction_ref == transaction_ref).first()
    if not tx or not tx.print_job or tx.print_job.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")

    if tx.mode != "test":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Test payment simulation is disabled in live payment mode.",
        )

    try:
        if payload.outcome == "success":
            tx = verify_payment_transaction(
                db,
                tx,
                provider_payment_id=f"TESTPAY-{secrets.token_hex(6).upper()}",
                actor_type="kiosk_test",
                enqueue=True,
            )
        elif payload.outcome == "timeout":
            tx = mark_payment_failed(
                db,
                tx,
                status="expired",
                reason=payload.reason or "Simulated payment timeout in TEST PAYMENT MODE.",
            )
        else:
            tx = mark_payment_failed(
                db,
                tx,
                status="failed",
                reason=payload.reason or "Simulated payment decline in TEST PAYMENT MODE.",
            )
        return _serialize_tx(tx)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/transactions/{transaction_ref}/verify", response_model=PaymentTransactionResponse)
def verify_gateway_payment(
    transaction_ref: str,
    provider_payment_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    tx = db.query(PaymentTransaction).filter(PaymentTransaction.transaction_ref == transaction_ref).first()
    if not tx or not tx.print_job or tx.print_job.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")

    if tx.mode != "test":
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Live gateway verification requires signed webhook verification.",
        )

    try:
        tx = verify_payment_transaction(db, tx, provider_payment_id=provider_payment_id, actor_type="gateway")
        return _serialize_tx(tx)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/webhook", response_model=PaymentTransactionResponse)
async def payment_provider_webhook(
    request: Request,
    payload: PaymentWebhookPayload,
    x_webhook_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """
    Server-to-server payment webhook with HMAC-SHA256 signature verification
    and idempotent duplicate-callback protection.
    """
    raw_body = await request.body()
    if not x_webhook_signature or not verify_webhook_signature(raw_body, x_webhook_signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature.")

    tx = db.query(PaymentTransaction).filter(PaymentTransaction.transaction_ref == payload.transaction_ref).first()
    if not tx:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")

    try:
        if payload.status == "verified":
            tx = verify_payment_transaction(
                db,
                tx,
                provider_payment_id=payload.provider_payment_id,
                actor_type="webhook",
                enqueue=True,
            )
        else:
            tx = mark_payment_failed(
                db,
                tx,
                status="failed",
                reason=payload.reason or "Payment declined by provider.",
            )
        return _serialize_tx(tx)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/jobs/{job_id}/receipt", response_model=ReceiptResponse)
def get_job_receipt(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")
    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.print_job_id == job.id, PaymentTransaction.status == "verified")
        .first()
    )
    if not tx:
        raise HTTPException(status_code=404, detail="No verified payment receipt found for this job.")

    pricing = get_pricing_settings(db)
    return ReceiptResponse(**build_receipt_payload(job, tx, pricing))


@router.get("/jobs/{job_id}/receipt.pdf")
def download_job_receipt_pdf(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")
    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.print_job_id == job.id, PaymentTransaction.status == "verified")
        .first()
    )
    if not tx:
        raise HTTPException(status_code=404, detail="Verified payment receipt not found.")

    pricing = get_pricing_settings(db)
    session_dir = session_manager.get_session_dir(session_id)
    pdf_path = session_dir / "receipts" / f"receipt_{job.id}.pdf"
    generate_receipt_pdf(pdf_path, job, tx, pricing)
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=f"SmartPrint_Receipt_{job.id}.pdf",
    )


@router.post("/jobs/{job_id}/print-receipt")
def print_job_receipt(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")
    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.print_job_id == job.id, PaymentTransaction.status == "verified")
        .first()
    )
    if not tx:
        raise HTTPException(status_code=404, detail="Verified payment receipt not found.")

    pricing = get_pricing_settings(db)
    session_dir = session_manager.get_session_dir(session_id)
    pdf_path = session_dir / "receipts" / f"receipt_{job.id}.pdf"
    generate_receipt_pdf(pdf_path, job, tx, pricing)

    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
    configured_name = cfg.printer_name if cfg and cfg.printer_name != "Default System Printer" else None
    backend = get_printer_backend()
    info = backend.get_printer_status(configured_name)
    if not info.is_available:
        raise HTTPException(status_code=503, detail=info.message)

    spool = backend.submit_pdf(
        printer_name=info.printer_name,
        pdf_path=Path(pdf_path),
        job_title=f"SmartPrint-Receipt-{job.id}",
        copies=1,
        color_mode="bw",
        print_side="single",
        paper_size="A4",
    )
    return {"submitted": True, "spool_job_id": spool.spool_job_id, "printer_name": info.printer_name}
