from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Kiosk, PrintJob, PrintQueueItem, PrinterSettings, SystemSettings
from app.schemas import (
    KioskConfigResponse,
    PermanentQrResponse,
    PrinterStatusPublic,
    QrSessionCreateResponse,
    QrSessionExchangeRequest,
    SessionCreateRequest,
    SessionCreateResponse,
)
from app.services.audit_service import record_audit
from app.services.cleanup_service import cleanup_job_files
from app.services.job_state_machine import ACTIVE_FILE_LOCK_STATUSES, JobStatus
from app.services.payment_service import generate_qr_base64
from app.services.pricing_service import get_pricing_settings
from app.services.printer_service import get_printer_backend
from app.services.session_service import require_kiosk_session, session_manager

router = APIRouter(prefix="/api/kiosk", tags=["kiosk"])


def _request_origin(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def _parse_paper_sizes(val) -> List[str]:
    if isinstance(val, list) and val:
        return [str(x) for x in val]
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list) and parsed:
                return [str(x) for x in parsed]
        except Exception:
            pass
    return ["A4", "Letter", "Legal"]


def get_live_printer_public(db: Session, kiosk_id: Optional[str] = None) -> tuple[PrinterStatusPublic, bool]:
    """Return `(printer_status, controller_online)` for the specified kiosk."""
    settings = get_settings()
    kid = kiosk_id or settings.kiosk_id
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()

    if settings.printer_backend.lower() == "remote_agent":
        now = datetime.now(timezone.utc)
        last_chk = kiosk.last_heartbeat_at if kiosk else None
        if last_chk and last_chk.tzinfo is None:
            last_chk = last_chk.replace(tzinfo=timezone.utc)
        fresh = bool(last_chk and (now - last_chk).total_seconds() <= 35)
        st = (kiosk.printer_status if (kiosk and fresh) else "offline")
        avail = fresh and st in ("online", "busy")
        msg = (
            (kiosk.printer_message or ("Printer is ready." if avail else "Printer unavailable."))
            if (fresh and kiosk)
            else f"Kiosk controller '{kid}' is offline. Paid jobs are safely held in the cloud queue until it reconnects."
        )
        return (
            PrinterStatusPublic(
                printer_name=kiosk.printer_name if kiosk else (cfg.printer_name if cfg else "Kiosk Printer"),
                is_available=avail,
                status=st,
                message=msg,
                supports_color=kiosk.supports_color if kiosk else (cfg.supports_color if cfg else True),
                supports_duplex=kiosk.supports_duplex if kiosk else (cfg.supports_duplex if cfg else False),
                supported_paper_sizes=_parse_paper_sizes(kiosk.supported_paper_sizes if kiosk else (cfg.supported_paper_sizes if cfg else None)),
                max_copies=kiosk.max_copies if kiosk else (cfg.max_copies if cfg else 50),
            ),
            fresh,
        )

    backend = get_printer_backend()
    configured_name = cfg.printer_name if cfg and cfg.printer_name != "Default System Printer" else None
    info = backend.get_printer_status(configured_name)

    if cfg:
        cfg.last_status = info.status
        cfg.last_error = None if info.is_available else info.message
        cfg.last_checked_at = datetime.now(timezone.utc)
    if kiosk:
        kiosk.printer_name = info.printer_name
        kiosk.printer_status = info.status
        kiosk.printer_message = info.message
        kiosk.last_heartbeat_at = datetime.now(timezone.utc)
    db.commit()

    return (
        PrinterStatusPublic(
            printer_name=info.printer_name,
            is_available=info.is_available,
            status=info.status,
            message=info.message,
            supports_color=cfg.supports_color if cfg else info.supports_color,
            supports_duplex=cfg.supports_duplex if cfg else info.supports_duplex,
            supported_paper_sizes=_parse_paper_sizes(cfg.supported_paper_sizes if cfg else info.supported_paper_sizes),
            max_copies=cfg.max_copies if cfg else 50,
        ),
        True,
    )


@router.get("/config", response_model=KioskConfigResponse)
def get_kiosk_config(
    request: Request,
    kiosk_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    kid = (kiosk_id or settings.kiosk_id).strip()
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    if not kiosk:
        raise HTTPException(status_code=404, detail=f"Kiosk '{kid}' not found.")

    sys_cfg = db.query(SystemSettings).first()
    pricing = get_pricing_settings(db)
    printer, controller_online = get_live_printer_public(db, kid)

    queue_len = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == kid, PrintQueueItem.status.in_(["waiting", "printing"]))
        .count()
    )
    starting_price = min(pricing.bw_price_per_page, pricing.color_price_per_page)

    req_origin = _request_origin(request)
    public_base = settings.get_public_base_url(req_origin)
    perm_url = session_manager.build_permanent_qr_url(kid, req_origin)
    perm_qr_b64 = generate_qr_base64(perm_url)

    return KioskConfigResponse(
        app_name=settings.app_name,
        kiosk_id=kid,
        kiosk_location=kiosk.location,
        kiosk_title=sys_cfg.kiosk_title if sys_cfg else settings.app_name,
        default_language=sys_cfg.default_language if sys_cfg else "en",
        session_timeout_seconds=sys_cfg.session_timeout_seconds if sys_cfg else 180,
        qr_token_ttl_seconds=sys_cfg.qr_token_ttl_seconds if sys_cfg else settings.qr_token_ttl_seconds,
        public_base_url=public_base,
        permanent_qr_url=perm_url,
        permanent_qr_image_base64=perm_qr_b64,
        controller_online=controller_online,
        max_upload_size_mb=sys_cfg.max_upload_size_mb if sys_cfg else pricing.max_upload_size_mb,
        max_page_count=sys_cfg.max_page_count if sys_cfg else pricing.max_page_count,
        allowed_extensions=sys_cfg.allowed_extensions if sys_cfg else ["pdf", "jpg", "jpeg", "png", "docx", "pptx"],
        maintenance_mode=sys_cfg.maintenance_mode if sys_cfg else False,
        queue_paused=kiosk.queue_paused,
        payment_mode=sys_cfg.payment_mode if sys_cfg else settings.payment_mode,
        currency=pricing.currency,
        currency_symbol=pricing.currency_symbol,
        starting_price_per_page=starting_price,
        max_copies=pricing.max_copies,
        queue_length=queue_len,
        printer=printer,
    )


@router.get("/permanent-qr", response_model=PermanentQrResponse)
def get_permanent_kiosk_qr(
    request: Request,
    kiosk_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    kid = (kiosk_id or settings.kiosk_id).strip()
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    if not kiosk:
        raise HTTPException(status_code=404, detail=f"Kiosk '{kid}' not found.")

    qr_url = session_manager.build_permanent_qr_url(kid, _request_origin(request))
    return PermanentQrResponse(
        kiosk_id=kiosk.id,
        kiosk_name=kiosk.name,
        kiosk_location=kiosk.location,
        qr_url=qr_url,
        qr_image_base64=generate_qr_base64(qr_url),
    )


@router.get("/printer/status", response_model=PrinterStatusPublic)
def get_printer_status(kiosk_id: Optional[str] = Query(default=None), db: Session = Depends(get_db)):
    printer, _ = get_live_printer_public(db, kiosk_id)
    return printer


@router.get("/queue-summary")
def get_public_queue_summary(kiosk_id: Optional[str] = Query(default=None), db: Session = Depends(get_db)):
    settings = get_settings()
    kid = (kiosk_id or settings.kiosk_id).strip()
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    waiting = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == kid, PrintQueueItem.status == "waiting")
        .count()
    )
    printing = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == kid, PrintQueueItem.status == "printing")
        .first()
    )
    return {
        "kiosk_id": kid,
        "queue_paused": kiosk.queue_paused if kiosk else False,
        "waiting_count": waiting,
        "currently_printing_job_id": printing.print_job_id if printing else None,
    }


@router.post("/session", response_model=SessionCreateResponse)
def create_kiosk_session(
    request: Request,
    payload: Optional[SessionCreateRequest] = Body(default=None),
    db: Session = Depends(get_db),
):
    sys_cfg = db.query(SystemSettings).first()
    source_mode = payload.source_mode if payload else "usb"
    kiosk_id = payload.kiosk_id if payload else None
    client_ip = request.client.host if request.client else None

    row, created_at = session_manager.create_session(
        db,
        source_mode=source_mode,
        kiosk_id=kiosk_id,
        client_ip=client_ip,
    )
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=row.session_id,
        action="session_started",
        resource_type="session",
        resource_id=row.session_id,
        details={"source_mode": row.source_mode, "kiosk_id": row.kiosk_id},
        ip_address=client_ip,
    )
    db.commit()
    return SessionCreateResponse(
        session_id=row.session_id,
        source_mode=row.source_mode,
        kiosk_id=row.kiosk_id,
        expires_in_seconds=900 if row.source_mode == "mobile" else (sys_cfg.session_timeout_seconds if sys_cfg else 180),
        created_at=created_at,
    )


@router.post("/qr-session", response_model=QrSessionCreateResponse)
def create_qr_mobile_session(
    request: Request,
    kiosk_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    data = session_manager.create_qr_token(db, kiosk_id=kiosk_id, request_base_url=_request_origin(request))
    qr_b64 = generate_qr_base64(data["mobile_url"])
    return QrSessionCreateResponse(
        qr_token=data["qr_token"],
        kiosk_id=data["kiosk_id"],
        mobile_url=data["mobile_url"],
        qr_image_base64=qr_b64,
        expires_in_seconds=data["expires_in_seconds"],
        expires_at=data["expires_at"],
    )


@router.post("/qr-exchange", response_model=SessionCreateResponse)
def exchange_qr_for_mobile_session(
    request: Request,
    payload: QrSessionExchangeRequest,
    db: Session = Depends(get_db),
):
    client_ip = request.client.host if request.client else None
    row = session_manager.exchange_qr_token(
        db,
        qr_token=payload.qr_token,
        kiosk_id=payload.kiosk_id,
        client_ip=client_ip,
    )
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=row.session_id,
        action="mobile_qr_session_started",
        resource_type="session",
        resource_id=row.session_id,
        details={"kiosk_id": row.kiosk_id},
        ip_address=client_ip,
    )
    db.commit()
    return SessionCreateResponse(
        session_id=row.session_id,
        source_mode=row.source_mode,
        kiosk_id=row.kiosk_id,
        expires_in_seconds=900,
        created_at=row.created_at,
    )


@router.post("/session/reset")
def reset_kiosk_session(
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    sess = session_manager.get_session_record(db, session_id)
    jobs = db.query(PrintJob).filter(PrintJob.session_id == session_id).all()
    has_locked_job = False
    for job in jobs:
        if job.status in ACTIVE_FILE_LOCK_STATUSES:
            has_locked_job = True
            continue
        if job.status in {
            JobStatus.UPLOADED,
            JobStatus.PROCESSING,
            JobStatus.AWAITING_CONFIRMATION,
            JobStatus.AWAITING_PAYMENT,
        }:
            job.status = JobStatus.CANCELLED
            job.failure_reason = "Customer ended or reset session."
        cleanup_job_files(db, job, reason="session_reset")

    if sess and not has_locked_job:
        sess.status = "closed"

    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="session_reset",
        resource_type="session",
        resource_id=session_id,
        details={"deferred_active_print_files": has_locked_job},
    )
    db.commit()

    if not has_locked_job:
        session_manager.destroy_session_files(session_id)

    return {"reset": True, "deferred_active_print_files": has_locked_job}
