from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, get_db
from app.models import Kiosk, PrintJob, PrintQueueItem, PrinterSettings
from app.services.audit_service import record_audit
from app.services.cleanup_service import cleanup_job_files
from app.services.document_processor import build_print_ready_pdf
from app.services.job_state_machine import JobStatus, transition_job_status
from app.services.queue_worker import job_event_bus
from app.services.session_service import session_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/agent", tags=["agent"])


def hash_device_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_kiosk_credential(db: Session, kiosk_id: str, raw_token: Optional[str]) -> Kiosk:
    """
    Authenticate an outbound kiosk controller against either:
    1. Its unique per-kiosk `Kiosk.device_token_hash`, OR
    2. The global `KIOSK_AGENT_TOKEN` fallback (when per-kiosk token isn't set).
    """
    settings = get_settings()
    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing kiosk device credential.")

    kiosk = db.query(Kiosk).filter(Kiosk.id == kiosk_id).first()
    if not kiosk or not kiosk.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Kiosk '{kiosk_id}' is unknown or disabled.")

    if kiosk.device_token_hash:
        cand = hash_device_token(raw_token)
        if hmac.compare_digest(cand, kiosk.device_token_hash):
            return kiosk
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid device credential for this kiosk.")

    if settings.agent_token and hmac.compare_digest(raw_token, settings.agent_token):
        return kiosk

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or unconfigured kiosk agent credential.")


def require_agent_kiosk(
    kiosk_id: str = Query(default="KIOSK-01"),
    x_kiosk_id: Optional[str] = Header(default=None),
    x_agent_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> Kiosk:
    effective_kiosk_id = (x_kiosk_id or kiosk_id).strip()
    return verify_kiosk_credential(db, effective_kiosk_id, x_agent_token)


class AgentHeartbeatRequest(BaseModel):
    kiosk_id: str = "KIOSK-01"
    printer_name: str
    status: str
    is_available: bool
    message: str
    supports_color: bool = True
    supports_duplex: bool = False
    supported_paper_sizes: List[str] = ["A4", "Letter", "Legal"]
    max_copies: int = 50


class AgentJobStatusUpdate(BaseModel):
    printer_status: str  # submitted | processing | completed | failed | status_unknown | download_failed
    os_spool_job_id: Optional[str] = None
    failure_reason: Optional[str] = None


@router.post("/heartbeat")
def agent_heartbeat(
    payload: AgentHeartbeatRequest,
    x_agent_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    kiosk = verify_kiosk_credential(db, payload.kiosk_id, x_agent_token)
    now = datetime.now(timezone.utc)

    kiosk.last_heartbeat_at = now
    kiosk.printer_name = payload.printer_name
    kiosk.printer_status = payload.status if payload.is_available else (payload.status or "offline")
    kiosk.printer_message = payload.message
    kiosk.supports_color = payload.supports_color
    kiosk.supports_duplex = payload.supports_duplex
    kiosk.supported_paper_sizes = payload.supported_paper_sizes
    kiosk.max_copies = payload.max_copies

    # Also update global PrinterSettings when primary kiosk checks in
    if kiosk.id == get_settings().kiosk_id:
        cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
        if not cfg:
            cfg = PrinterSettings(printer_name=payload.printer_name, backend_type="remote_agent")
            db.add(cfg)
        cfg.printer_name = payload.printer_name
        cfg.supports_color = payload.supports_color
        cfg.supports_duplex = payload.supports_duplex
        cfg.supported_paper_sizes = payload.supported_paper_sizes
        cfg.max_copies = payload.max_copies
        cfg.last_status = kiosk.printer_status
        cfg.last_error = None if payload.is_available else payload.message
        cfg.last_checked_at = now

    db.commit()
    return {"ok": True, "kiosk_id": kiosk.id, "queue_paused": kiosk.queue_paused}


@router.get("/next-job")
def claim_next_job(
    kiosk: Kiosk = Depends(require_agent_kiosk),
    db: Session = Depends(get_db),
):
    if kiosk.queue_paused:
        return {"job": None}

    now = datetime.now(timezone.utc)
    active_printing = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == kiosk.id, PrintQueueItem.status == "printing")
        .first()
    )
    if active_printing:
        started_at = active_printing.started_at
        if started_at is not None and started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        if started_at is not None and (now - started_at) > timedelta(minutes=3):
            stale_job = active_printing.print_job
            if active_printing.attempts >= 3 or (stale_job and stale_job.files_cleaned_up):
                active_printing.status = "failed"
                active_printing.last_error = "Printing timed out on kiosk controller."
                active_printing.finished_at = now
                if stale_job:
                    transition_job_status(stale_job, JobStatus.FAILED, reason=active_printing.last_error)
            else:
                active_printing.status = "waiting"
                active_printing.queued_at = now
                active_printing.last_error = "Recovered stale printing lock after controller timeout."
                if stale_job and stale_job.status == JobStatus.PRINTING:
                    stale_job.status = JobStatus.QUEUED
                    stale_job.failure_reason = active_printing.last_error
            db.commit()
        else:
            return {"job": None}

    item = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == kiosk.id, PrintQueueItem.status == "waiting")
        .order_by(PrintQueueItem.priority.desc(), PrintQueueItem.queued_at.asc(), PrintQueueItem.id.asc())
        .first()
    )
    if not item or not item.print_job:
        return {"job": None}

    job = item.print_job
    if job.payment_status != "paid" or job.kiosk_id != kiosk.id:
        item.status = "cancelled"
        db.commit()
        return {"job": None}

    now = datetime.now(timezone.utc)
    item.status = "printing"
    item.attempts += 1
    item.started_at = now
    job.print_attempts += 1
    job.printing_started_at = now
    if job.status in (JobStatus.PAYMENT_SUCCESSFUL, JobStatus.FAILED):
        transition_job_status(job, JobStatus.QUEUED)
    transition_job_status(job, JobStatus.PRINTING)
    db.commit()
    job_event_bus.publish_threadsafe("job_printing", job.id)

    return {
        "job": {
            "id": job.id,
            "kiosk_id": job.kiosk_id,
            "paper_size": job.paper_size,
            "color_mode": job.color_mode,
            "print_side": job.print_side,
            "copies": job.copies,
            "scaling": job.scaling,
            "orientation": job.orientation,
        }
    }


@router.get("/jobs/{job_id}/document")
def download_job_print_ready_pdf(
    job_id: str,
    kiosk: Kiosk = Depends(require_agent_kiosk),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.kiosk_id == kiosk.id).first()
    if not job or job.payment_status != "paid":
        raise HTTPException(status_code=404, detail="Authorized print job not found for this kiosk.")

    if job.files_cleaned_up:
        raise HTTPException(status_code=410, detail="Job document files unavailable.")

    if job.print_ready_pdf_path:
        cached_ready = Path(job.print_ready_pdf_path)
        if cached_ready.exists() and cached_ready.is_file():
            return FileResponse(path=str(cached_ready), media_type="application/pdf")

    candidates = (
        [job.adjusted_pdf_path, job.working_pdf_path]
        if job.use_adjusted_version
        else [job.working_pdf_path]
    )
    source_path = next(
        (Path(p) for p in candidates if p and Path(p).exists() and Path(p).is_file()),
        None,
    )
    if source_path is None:
        raise HTTPException(status_code=410, detail="Job document files unavailable.")

    selected = [
        (p.page_number, p.user_rotation_deg)
        for p in sorted(job.pages, key=lambda x: x.display_order)
        if p.is_selected
    ]
    if not selected:
        raise HTTPException(status_code=400, detail="No printable pages selected for this job.")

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
    db.commit()
    return FileResponse(path=str(print_ready_path), media_type="application/pdf")


@router.post("/jobs/{job_id}/status")
def report_agent_job_status(
    job_id: str,
    payload: AgentJobStatusUpdate,
    kiosk: Kiosk = Depends(require_agent_kiosk),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.kiosk_id == kiosk.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found for this kiosk.")

    item = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job_id).first()
    job.printer_status = payload.printer_status
    job.printer_name = kiosk.printer_name
    if payload.os_spool_job_id:
        job.os_spool_job_id = payload.os_spool_job_id

    if payload.printer_status == "completed":
        if item:
            item.status = "completed"
            item.finished_at = datetime.now(timezone.utc)
        transition_job_status(job, JobStatus.COMPLETED)
        cleanup_job_files(db, job, reason="remote_agent_completed")
    elif payload.printer_status == "download_failed":
        reason_l = (payload.failure_reason or "").lower()
        is_permanent = (
            bool(job.files_cleaned_up)
            or any(tok in reason_l for tok in ("410", "404", "400", "unavailable"))
            or (item is not None and item.attempts >= 3)
        )
        if is_permanent:
            fail_msg = payload.failure_reason or "Document download failed permanently."
            if item:
                item.status = "failed"
                item.last_error = fail_msg
                item.finished_at = datetime.now(timezone.utc)
            transition_job_status(job, JobStatus.FAILED, reason=fail_msg)
        else:
            # Preserve paid job safely in queue so controller can retry without double charge,
            # moving it behind healthy waiting jobs so it never causes head-of-line blocking.
            if item:
                item.status = "waiting"
                item.queued_at = datetime.now(timezone.utc)
                item.last_error = payload.failure_reason or "Transient download failure; re-queued."
            job.status = JobStatus.QUEUED
            job.failure_reason = payload.failure_reason or "Document download failed; awaiting retry."
    elif payload.printer_status == "failed":
        if item:
            item.status = "failed"
            item.last_error = payload.failure_reason
            item.finished_at = datetime.now(timezone.utc)
        transition_job_status(job, JobStatus.FAILED, reason=payload.failure_reason or "Printer agent failure")
    elif payload.printer_status == "status_unknown":
        if item:
            item.status = "completed"
            item.finished_at = datetime.now(timezone.utc)

    record_audit(
        db,
        actor_type="system",
        actor_id=f"controller:{kiosk.id}",
        action="agent_job_status_reported",
        resource_type="print_job",
        resource_id=job_id,
        details={"printer_status": payload.printer_status, "kiosk_id": kiosk.id},
    )
    db.commit()
    job_event_bus.publish_threadsafe("queue_update", job_id)
    return {"ok": True, "job_status": job.status}


@router.websocket("/ws")
async def kiosk_controller_websocket(
    websocket: WebSocket,
    kiosk_id: str = Query(default="KIOSK-01"),
    token: Optional[str] = Query(default=None),
):
    """
    Persistent outbound WebSocket channel maintained by the Kiosk PC / Raspberry Pi
    behind NAT/4G without requiring any inbound public port on the kiosk device.
    """
    hdr_token = websocket.headers.get("x-agent-token") or token
    db = SessionLocal()
    try:
        kiosk = verify_kiosk_credential(db, kiosk_id, hdr_token)
        kiosk.last_heartbeat_at = datetime.now(timezone.utc)
        db.commit()
    except HTTPException:
        await websocket.close(code=1008)
        return
    finally:
        db.close()

    await websocket.accept()
    q = job_event_bus.subscribe()
    try:
        await websocket.send_json({"event": "connected", "kiosk_id": kiosk_id})
        while True:
            try:
                evt = await asyncio.wait_for(q.get(), timeout=15.0)
                await websocket.send_json(evt)
            except asyncio.TimeoutError:
                await websocket.send_json({"event": "ping", "kiosk_id": kiosk_id})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Kiosk controller WS closed for %s: %s", kiosk_id, exc)
    finally:
        job_event_bus.unsubscribe(q)
