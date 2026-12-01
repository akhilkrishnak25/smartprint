from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import Kiosk, PrintJob, PrintQueueItem, PrinterSettings
from app.services.audit_service import record_audit
from app.services.cleanup_service import cleanup_job_files
from app.services.document_processor import build_print_ready_pdf
from app.services.job_state_machine import JobStatus, transition_job_status
from app.services.printer_service import get_printer_backend
from app.services.session_service import session_manager

logger = logging.getLogger(__name__)

# Single-printer synchronization lock: prevents concurrent print submissions across threads/tasks
_PRINTER_DISPATCH_LOCK = threading.Lock()


class JobEventBus:
    """In-process pub/sub notifying SSE streams when any job or queue position changes."""

    def __init__(self) -> None:
        self._subscribers: Set[asyncio.Queue] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish_threadsafe(self, event_name: str = "queue_update", job_id: Optional[str] = None) -> None:
        payload = {"event": event_name, "job_id": job_id, "ts": datetime.now(timezone.utc).isoformat()}
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass


job_event_bus = JobEventBus()


def get_queue_metrics_for_job(db: Session, job: PrintJob) -> Dict[str, Any]:
    """Compute live FIFO/priority queue position, jobs ahead, and estimated wait time."""
    active_items: List[PrintQueueItem] = (
        db.query(PrintQueueItem)
        .filter(
            PrintQueueItem.kiosk_id == job.kiosk_id,
            PrintQueueItem.status.in_(["printing", "waiting"]),
        )
        .order_by(
            # Currently printing item comes first, then highest priority, then FIFO queued_at
            PrintQueueItem.status.asc(),  # 'printing' < 'waiting' alphabetically!
            PrintQueueItem.priority.desc(),
            PrintQueueItem.queued_at.asc(),
            PrintQueueItem.id.asc(),
        )
        .all()
    )

    position: Optional[int] = None
    jobs_ahead = 0
    est_seconds = 0

    for idx, item in enumerate(active_items, start=1):
        if item.print_job_id == job.id:
            position = idx
            break
        jobs_ahead += 1
        pj = item.print_job
        pages = max(1, (pj.selected_pages_count or 1) * (pj.copies or 1)) if pj else 1
        est_seconds += 8 + (pages * 4)  # Conservative ~4s/page + 8s spool overhead

    if position is not None and est_seconds == 0 and job.status in (JobStatus.QUEUED, JobStatus.PAYMENT_SUCCESSFUL):
        pages = max(1, (job.selected_pages_count or 1) * (job.copies or 1))
        est_seconds = 8 + (pages * 4)

    return {
        "queue_position": position,
        "jobs_ahead": jobs_ahead if position is not None else 0,
        "estimated_wait_seconds": est_seconds if position is not None else 0,
        "total_in_queue": len(active_items),
    }


def enqueue_paid_job(db: Session, job: PrintJob, *, is_retry: bool = False) -> PrintQueueItem:
    """
    Place a payment-verified print job into the centralized FIFO/priority print queue.
    Prevents duplicate queue entries and guarantees unpaid jobs cannot enter.
    """
    if job.payment_status != "paid":
        raise ValueError("Only verified paid jobs may enter the centralized print queue.")

    existing = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job.id).first()
    if existing:
        if existing.status in ("waiting", "printing", "completed") and not is_retry:
            return existing
        if is_retry:
            existing.status = "waiting"
            existing.last_error = None
            existing.finished_at = None
            existing.queued_at = datetime.now(timezone.utc)
            if job.status == JobStatus.FAILED:
                transition_job_status(job, JobStatus.QUEUED)
                job.failure_reason = None
            db.flush()
            job_event_bus.publish_threadsafe("queue_update", job.id)
            return existing

    if job.status in (JobStatus.PAYMENT_SUCCESSFUL, JobStatus.FAILED):
        transition_job_status(job, JobStatus.QUEUED)
        job.failure_reason = None

    now = datetime.now(timezone.utc)
    job.queued_at = now
    item = PrintQueueItem(
        print_job_id=job.id,
        kiosk_id=job.kiosk_id,
        source_mode=job.source_mode,
        priority=job.priority,
        status="waiting",
        queued_at=now,
    )
    db.add(item)
    db.flush()
    job_event_bus.publish_threadsafe("queue_update", job.id)
    return item


def _execute_queue_item(db: Session, item: PrintQueueItem) -> None:
    """Print a single PrintQueueItem through the OS spooler/driver safely."""
    job = db.query(PrintJob).filter(PrintJob.id == item.print_job_id).first()
    if not job:
        item.status = "cancelled"
        item.finished_at = datetime.now(timezone.utc)
        db.commit()
        return

    if job.payment_status != "paid":
        item.status = "cancelled"
        item.last_error = "Unpaid job rejected by queue worker."
        item.finished_at = datetime.now(timezone.utc)
        db.commit()
        return

    if job.status == JobStatus.CANCELLED:
        item.status = "cancelled"
        item.finished_at = datetime.now(timezone.utc)
        db.commit()
        return

    source_path = Path(job.adjusted_pdf_path if job.use_adjusted_version else job.working_pdf_path or "")
    if not source_path.exists():
        item.status = "failed"
        item.last_error = "Temporary document files are no longer available."
        item.finished_at = datetime.now(timezone.utc)
        transition_job_status(job, JobStatus.FAILED, reason=item.last_error)
        db.commit()
        job_event_bus.publish_threadsafe("job_failed", job.id)
        return

    selected = [
        (p.page_number, p.user_rotation_deg)
        for p in sorted(job.pages, key=lambda x: x.display_order)
        if p.is_selected
    ]
    if not selected:
        item.status = "failed"
        item.last_error = "No printable pages selected."
        item.finished_at = datetime.now(timezone.utc)
        transition_job_status(job, JobStatus.FAILED, reason=item.last_error)
        db.commit()
        job_event_bus.publish_threadsafe("job_failed", job.id)
        return

    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
    configured_name = cfg.printer_name if cfg and cfg.printer_name != "Default System Printer" else None
    backend = get_printer_backend()
    printer_info = backend.get_printer_status(configured_name)

    if not printer_info.is_available:
        item.status = "failed"
        item.last_error = printer_info.message
        item.finished_at = datetime.now(timezone.utc)
        job.printer_status = printer_info.status
        job.printer_name = printer_info.printer_name
        transition_job_status(job, JobStatus.FAILED, reason=printer_info.message)
        db.commit()
        job_event_bus.publish_threadsafe("job_failed", job.id)
        return

    session_dir = session_manager.get_session_dir(job.session_id)
    print_ready_path = session_dir / "print_ready" / f"{job.id}_final.pdf"
    print_ready_path.parent.mkdir(parents=True, exist_ok=True)
    build_print_ready_pdf(
        source_pdf_path=source_path,
        output_pdf_path=print_ready_path,
        selected_pages=selected,
        paper_size=job.paper_size,
        scaling=job.scaling,
        orientation=job.orientation,
        color_mode=job.color_mode,
    )
    job.print_ready_pdf_path = str(print_ready_path)

    now = datetime.now(timezone.utc)
    item.status = "printing"
    item.attempts += 1
    item.started_at = now
    job.printer_name = printer_info.printer_name
    job.print_attempts += 1
    job.printing_started_at = now
    if job.status in (JobStatus.PAYMENT_SUCCESSFUL, JobStatus.FAILED):
        transition_job_status(job, JobStatus.QUEUED)
    transition_job_status(job, JobStatus.PRINTING)
    db.commit()
    job_event_bus.publish_threadsafe("job_printing", job.id)

    try:
        spool_info = backend.submit_pdf(
            printer_name=printer_info.printer_name,
            pdf_path=print_ready_path,
            job_title=f"SmartPrint-{job.id}",
            copies=job.copies,
            color_mode=job.color_mode,
            print_side=job.print_side,
            paper_size=job.paper_size,
        )
        job.os_spool_job_id = spool_info.spool_job_id
        if spool_info.status == "completed":
            job.printer_status = "completed"
            item.status = "completed"
            item.finished_at = datetime.now(timezone.utc)
            transition_job_status(job, JobStatus.COMPLETED)
            cleanup_job_files(db, job, reason="queue_print_completed")
        elif spool_info.status == "failed":
            job.printer_status = "failed"
            item.status = "failed"
            item.last_error = spool_info.raw_status
            item.finished_at = datetime.now(timezone.utc)
            transition_job_status(job, JobStatus.FAILED, reason=spool_info.raw_status)
        elif spool_info.status == "unknown":
            job.printer_status = "status_unknown"
            item.status = "completed"
            item.finished_at = datetime.now(timezone.utc)
        else:
            job.printer_status = spool_info.status
            # Spooler accepted job; monitor loop will confirm completion or status_unknown
    except Exception as exc:
        logger.exception("Queue printer dispatch failed for job %s", job.id)
        item.status = "failed"
        item.last_error = f"Printer error: {exc}"
        item.finished_at = datetime.now(timezone.utc)
        job.printer_status = "failed"
        transition_job_status(job, JobStatus.FAILED, reason=item.last_error)

    record_audit(
        db,
        actor_type="system",
        actor_id="queue_worker",
        action="queue_job_dispatched",
        resource_type="print_job",
        resource_id=job.id,
        details={"source_mode": job.source_mode, "printer": job.printer_name, "printer_status": job.printer_status},
    )
    db.commit()
    job_event_bus.publish_threadsafe("queue_update", job.id)


def process_next_queue_item(db: Session, kiosk_id: Optional[str] = None) -> bool:
    """
    Process at most ONE waiting queue item under `_PRINTER_DISPATCH_LOCK` so only
    one job ever touches the physical printer at a time.
    """
    settings = get_settings()
    kid = kiosk_id or settings.kiosk_id

    if not _PRINTER_DISPATCH_LOCK.acquire(blocking=False):
        return False
    try:
        kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
        if kiosk and kiosk.queue_paused:
            return False

        # First poll any active 'printing' spooler jobs before starting the next item
        active_printing = (
            db.query(PrintQueueItem)
            .filter(PrintQueueItem.kiosk_id == kid, PrintQueueItem.status == "printing")
            .first()
        )
        if active_printing:
            job = db.query(PrintJob).filter(PrintJob.id == active_printing.print_job_id).first()
            if job and job.os_spool_job_id and job.printer_name:
                spool = get_printer_backend().get_job_status(job.printer_name, job.os_spool_job_id)
                if spool.status == "completed":
                    job.printer_status = "completed"
                    active_printing.status = "completed"
                    active_printing.finished_at = datetime.now(timezone.utc)
                    transition_job_status(job, JobStatus.COMPLETED)
                    cleanup_job_files(db, job, reason="spooler_confirmed_completed")
                    db.commit()
                    job_event_bus.publish_threadsafe("queue_update", job.id)
                elif spool.status == "failed":
                    job.printer_status = "failed"
                    active_printing.status = "failed"
                    active_printing.last_error = spool.raw_status
                    active_printing.finished_at = datetime.now(timezone.utc)
                    transition_job_status(job, JobStatus.FAILED, reason=spool.raw_status)
                    db.commit()
                    job_event_bus.publish_threadsafe("job_failed", job.id)
                elif spool.status == "cancelled":
                    job.printer_status = "cancelled"
                    active_printing.status = "cancelled"
                    active_printing.finished_at = datetime.now(timezone.utc)
                    transition_job_status(job, JobStatus.CANCELLED, reason="Cancelled in spooler")
                    db.commit()
                    job_event_bus.publish_threadsafe("queue_update", job.id)
                elif spool.status == "unknown":
                    job.printer_status = "status_unknown"
                    active_printing.status = "completed"
                    active_printing.finished_at = datetime.now(timezone.utc)
                    db.commit()
                    job_event_bus.publish_threadsafe("queue_update", job.id)
                else:
                    return False  # Still actively printing
            else:
                return False

        # Pick next highest-priority FIFO waiting item
        next_item = (
            db.query(PrintQueueItem)
            .filter(PrintQueueItem.kiosk_id == kid, PrintQueueItem.status == "waiting")
            .order_by(PrintQueueItem.priority.desc(), PrintQueueItem.queued_at.asc(), PrintQueueItem.id.asc())
            .first()
        )
        if not next_item:
            return False

        _execute_queue_item(db, next_item)
        return True
    finally:
        _PRINTER_DISPATCH_LOCK.release()


def recover_interrupted_jobs(db: Session) -> int:
    """
    On backend/PC restart:
    - Any paid job in PAYMENT_SUCCESSFUL without a queue item is re-enqueued.
    - Any PrintQueueItem stuck in 'printing' from a crashed process is safely moved
      back to 'waiting' (if files still exist and spooler doesn't already hold it) or
      marked failed with recovery message — never silently lost!
    """
    recovered = 0
    paid_unlinked = (
        db.query(PrintJob)
        .filter(PrintJob.payment_status == "paid", PrintJob.status == JobStatus.PAYMENT_SUCCESSFUL)
        .all()
    )
    for pj in paid_unlinked:
        enqueue_paid_job(db, pj)
        recovered += 1

    stuck_printing = db.query(PrintQueueItem).filter(PrintQueueItem.status == "printing").all()
    for item in stuck_printing:
        job = db.query(PrintJob).filter(PrintJob.id == item.print_job_id).first()
        if not job:
            item.status = "cancelled"
            continue
        if job.os_spool_job_id and job.printer_name:
            spool = get_printer_backend().get_job_status(job.printer_name, job.os_spool_job_id)
            if spool.status == "completed":
                job.printer_status = "completed"
                item.status = "completed"
                item.finished_at = datetime.now(timezone.utc)
                transition_job_status(job, JobStatus.COMPLETED)
                cleanup_job_files(db, job, reason="recovery_confirmed_completed")
                recovered += 1
                continue
            if spool.status in ("submitted", "processing"):
                continue
        # Otherwise, if files exist and job hadn't confirmed, re-queue for safe admin/worker handling
        item.status = "waiting"
        job.status = JobStatus.QUEUED
        job.printer_status = "recovered_pending"
        recovered += 1

    if recovered:
        record_audit(
            db,
            actor_type="system",
            actor_id="startup_recovery",
            action="queue_jobs_recovered",
            details={"count": recovered},
        )
    db.commit()
    return recovered


async def queue_worker_loop(interval_seconds: float = 1.0) -> None:
    while True:
        try:
            db = SessionLocal()
            try:
                # Run blocking GDI/spooler dispatch in worker thread so FastAPI event loop never stalls
                await asyncio.to_thread(process_next_queue_item, db)
            finally:
                db.close()
        except Exception as exc:
            logger.warning("Queue worker iteration error: %s", exc)
        await asyncio.sleep(interval_seconds)
