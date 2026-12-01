from __future__ import annotations

import json
from pathlib import Path

from reportlab.lib.pagesizes import A5
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

from app.config import get_settings
from app.models import PaymentTransaction, PricingSettings, PrintJob
from app.services.payment_service import generate_qr_base64


def build_receipt_payload(job: PrintJob, tx: PaymentTransaction, pricing: PricingSettings) -> dict:
    settings = get_settings()
    # Receipt QR contains ONLY transaction & verification identifiers — ZERO document content or filenames!
    qr_data = json.dumps(
        {
            "app": settings.app_name,
            "receipt": tx.receipt_token,
            "txn": tx.transaction_ref,
            "job": job.id,
            "amount": f"{tx.amount:.2f}",
            "currency": tx.currency,
            "status": tx.status,
        },
        separators=(",", ":"),
    )
    return {
        "app_name": settings.app_name,
        "transaction_ref": tx.transaction_ref,
        "print_job_id": job.id,
        "receipt_token": tx.receipt_token or "",
        "timestamp": tx.verified_at or tx.created_at,
        "pages": job.selected_pages_count,
        "color_mode": job.color_mode,
        "paper_size": job.paper_size,
        "print_side": job.print_side,
        "copies": job.copies,
        "amount_paid": tx.amount,
        "currency": tx.currency,
        "currency_symbol": pricing.currency_symbol,
        "payment_status": tx.status,
        "qr_image_base64": generate_qr_base64(qr_data),
    }


def generate_receipt_pdf(
    output_path: Path,
    job: PrintJob,
    tx: PaymentTransaction,
    pricing: PricingSettings,
) -> Path:
    settings = get_settings()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    c = rl_canvas.Canvas(str(output_path), pagesize=A5)
    width, height = A5
    margin = 14 * mm
    y = height - 18 * mm

    c.setFont("Helvetica-Bold", 15)
    c.drawString(margin, y, settings.app_name)
    y -= 6 * mm
    c.setFont("Helvetica", 10)
    c.drawString(margin, y, "Customer Payment & Print Receipt")
    y -= 4 * mm
    c.line(margin, y, width - margin, y)
    y -= 9 * mm

    rows = [
        ("Receipt ID:", tx.receipt_token or "-"),
        ("Transaction ID:", tx.transaction_ref),
        ("Print Job ID:", job.id),
        ("Date & Time:", (tx.verified_at or tx.created_at).strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Pages Printed:", str(job.selected_pages_count)),
        ("Color Mode:", "Black & White" if job.color_mode == "bw" else "Color"),
        ("Paper Size:", job.paper_size),
        ("Print Side:", "Single-sided" if job.print_side == "single" else "Double-sided"),
        ("Copies:", str(job.copies)),
        ("Amount Paid:", f"{pricing.currency} {tx.amount:.2f}"),
        ("Payment Status:", tx.status.upper()),
        ("Payment Mode:", tx.mode.upper()),
    ]

    for label, val in rows:
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(margin, y, label)
        c.setFont("Helvetica", 9.5)
        c.drawString(margin + 38 * mm, y, val)
        y -= 6.5 * mm

    y -= 4 * mm
    c.line(margin, y, width - margin, y)
    y -= 7 * mm
    c.setFont("Helvetica", 8)
    c.drawString(margin, y, "For your privacy, uploaded documents are automatically deleted after printing.")
    c.save()
    return output_path
