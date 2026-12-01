from __future__ import annotations

import asyncio
import logging
from typing import List, Set

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import PrintJob, PrintQueueItem
from app.routers.documents import serialize_job
from app.routers.kiosk import get_live_printer_public
from app.schemas import PriceQuoteResponse, PrintJobResponse, PrintSettingsRequest
from app.services.cleanup_service import cleanup_job_files
from app.services.job_state_machine import JobStatus, transition_job_status
from app.services.pricing_service import calculate_job_quote, get_pricing_settings
from app.services.printer_service import get_printer_backend
from app.services.queue_worker import enqueue_paid_job, job_event_bus, process_next_queue_item
from app.services.session_service import require_kiosk_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _parse_page_range(range_str: str, max_page: int) -> Set[int]:
    selected: Set[int] = set()
    for part in range_str.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            start_s, end_s = token.split("-", 1)
            start = int(start_s.strip())
            end = int(end_s.strip())
            if start < 1 or end > max_page or start > end:
                raise ValueError(f"Page range '{token}' is outside 1-{max_page}.")
            selected.update(range(start, end + 1))
        else:
            p = int(token)
            if p < 1 or p > max_page:
                raise ValueError(f"Page '{p}' is outside 1-{max_page}.")
            selected.add(p)
    if not selected:
        raise ValueError("Custom page range cannot be empty.")
    return selected


@router.get("/session-jobs", response_model=List[PrintJobResponse])
def list_session_jobs(
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    jobs = (
        db.query(PrintJob)
        .filter(PrintJob.session_id == session_id)
        .order_by(PrintJob.created_at.desc())
        .all()
    )
    return [serialize_job(j, db) for j in jobs]


@router.post("/{job_id}/settings")
def update_print_settings_and_quote(
    job_id: str,
    payload: PrintSettingsRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Print job not found.")
    if job.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Print settings are locked after payment.")

    pricing = get_pricing_settings(db)
    printer, _controller_online = get_live_printer_public(db, job.kiosk_id)

    if payload.paper_size not in printer.supported_paper_sizes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Paper size {payload.paper_size} is not supported by the connected printer.",
        )
    if payload.color_mode == "color" and not printer.supports_color:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Color printing is not supported by the connected printer.",
        )
    if payload.print_side == "double" and not printer.supports_duplex:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Double-sided printing is not supported by the connected printer.",
        )
    max_copies = min(pricing.max_copies, printer.max_copies)
    if payload.copies > max_copies:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Maximum allowed copies is {max_copies}.",
        )

    if payload.page_selection_mode == "all":
        for p in job.pages:
            p.is_selected = True
    elif payload.page_selection_mode == "custom":
        if not payload.custom_page_range:
            raise HTTPException(status_code=400, detail="Please enter a custom page range (e.g. 1-3, 5).")
        try:
            wanted_orders = _parse_page_range(payload.custom_page_range, job.total_pages)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for p in job.pages:
            p.is_selected = p.display_order in wanted_orders

    ordered_selected = [
        p.page_number for p in sorted(job.pages, key=lambda x: x.display_order) if p.is_selected
    ]
    if not ordered_selected:
        raise HTTPException(status_code=400, detail="Please select at least one page to print.")

    job.selected_pages_json = ordered_selected
    job.selected_pages_count = len(ordered_selected)
    job.paper_size = payload.paper_size
    job.color_mode = payload.color_mode
    job.print_side = payload.print_side
    job.copies = payload.copies
    job.scaling = payload.scaling
    job.orientation = payload.orientation

    quote = calculate_job_quote(
        db,
        job,
        printable_pages=job.selected_pages_count,
        paper_size=job.paper_size,
        color_mode=job.color_mode,
        print_side=job.print_side,
        copies=job.copies,
    )
    job.total_cost = quote["total_cost"]
    job.pricing_breakdown = {
        "unit_page_price": str(quote["unit_page_price"]),
        "breakdown_lines": quote["breakdown_lines"],
    }

    if job.status == JobStatus.AWAITING_CONFIRMATION:
        transition_job_status(job, JobStatus.AWAITING_PAYMENT)

    db.commit()
    db.refresh(job)
    return {
        "job": serialize_job(job, db),
        "quote": PriceQuoteResponse(**quote),
    }


@router.post("/{job_id}/submit-print", response_model=PrintJobResponse)
async def submit_print_job(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """
    Ensure a payment-verified job is inside the centralized FIFO print queue
    and trigger the single-printer queue worker immediately.
    """
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")
    if job.payment_status != "paid":
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail="Payment has not been verified.")

    if job.status == JobStatus.PAYMENT_SUCCESSFUL:
        enqueue_paid_job(db, job)
        db.commit()
        db.refresh(job)

    if job.status == JobStatus.QUEUED:
        from app.config import get_settings
        if get_settings().printer_backend.lower() != "remote_agent":
            await asyncio.to_thread(process_next_queue_item, db, job.kiosk_id)
            db.refresh(job)

    if job.status == JobStatus.FAILED and job.failure_reason:
        # Preserve HTTP 503 hint when printer is offline/paper_out during synchronous submit
        if job.printer_status in {"offline", "paper_out", "paper_jam", "unavailable", "error"}:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=job.failure_reason)

    return serialize_job(job, db)


@router.get("/{job_id}/status", response_model=PrintJobResponse)
def poll_job_status(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")

    if job.status in {JobStatus.QUEUED, JobStatus.PRINTING} and job.os_spool_job_id and job.printer_name:
        backend = get_printer_backend()
        spool = backend.get_job_status(job.printer_name, job.os_spool_job_id)
        if spool.status == "completed":
            job.printer_status = "completed"
            transition_job_status(job, JobStatus.COMPLETED)
            if job.queue_item:
                job.queue_item.status = "completed"
            cleanup_job_files(db, job, reason="spooler_confirmed_completed")
            db.commit()
            db.refresh(job)
        elif spool.status == "failed":
            job.printer_status = "failed"
            transition_job_status(job, JobStatus.FAILED, reason=spool.raw_status)
            if job.queue_item:
                job.queue_item.status = "failed"
                job.queue_item.last_error = spool.raw_status
            db.commit()
            db.refresh(job)
        elif spool.status == "unknown":
            job.printer_status = "status_unknown"
            db.commit()
            db.refresh(job)

    return serialize_job(job, db)


@router.post("/{job_id}/cancel", response_model=PrintJobResponse)
def cancel_kiosk_job(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found.")
    if job.status == JobStatus.COMPLETED:
        raise HTTPException(status_code=400, detail="Completed print jobs cannot be cancelled.")
    if job.status == JobStatus.PRINTING:
        raise HTTPException(status_code=400, detail="Cannot cancel a job while it is actively printing.")

    if job.os_spool_job_id and job.printer_name and job.status == JobStatus.QUEUED:
        get_printer_backend().cancel_job(job.printer_name, job.os_spool_job_id)

    q_item = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job.id).first()
    if q_item and q_item.status == "waiting":
        q_item.status = "cancelled"

    transition_job_status(job, JobStatus.CANCELLED, reason="Cancelled by customer before printing.")
    cleanup_job_files(db, job, reason="customer_cancelled")
    db.commit()
    db.refresh(job)
    job_event_bus.publish_threadsafe("queue_update", job.id)
    return serialize_job(job, db)
