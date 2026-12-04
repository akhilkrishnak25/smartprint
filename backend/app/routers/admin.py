from __future__ import annotations

import csv
import io
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import (
    AICorrectionMetric,
    Admin,
    AuditLog,
    Kiosk,
    PaymentTransaction,
    PrintJob,
    PrintQueueItem,
    PrinterSettings,
    RefundRecord,
    SystemSettings,
)
from app.routers.agent import hash_device_token
from app.routers.documents import serialize_job
from app.routers.kiosk import _request_origin, get_live_printer_public
from app.schemas import (
    AdminJobActionResponse,
    AdminLoginRequest,
    AdminLoginResponse,
    AdminPasswordChangeRequest,
    AdminPriorityRequest,
    AdminRefundRequest,
    KioskCreateRequest,
    PricingSettingsUpdate,
    PrinterSettingsUpdate,
    SystemSettingsUpdate,
)
from app.services.payment_service import generate_qr_base64
from app.services.session_service import session_manager
from app.services.audit_service import record_audit
from app.services.auth_service import (
    create_access_token,
    get_current_admin,
    hash_password,
    verify_password,
)
from app.services.cleanup_service import cleanup_job_files
from app.services.job_state_machine import JobStatus, transition_job_status
from app.services.pricing_service import get_pricing_settings
from app.services.printer_service import get_printer_backend
from app.services.queue_worker import enqueue_paid_job, job_event_bus, process_next_queue_item

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.post("/login", response_model=AdminLoginResponse)
def admin_login(payload: AdminLoginRequest, db: Session = Depends(get_db)):
    admin = (
        db.query(Admin)
        .filter((Admin.username == payload.username) | (Admin.email == payload.username))
        .first()
    )
    if not admin or not admin.is_active or not verify_password(payload.password, admin.password_hash):
        record_audit(db, actor_type="admin", actor_id=payload.username, action="admin_login_failed")
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password.")

    admin.last_login_at = datetime.now(timezone.utc)
    record_audit(db, actor_type="admin", actor_id=admin.username, action="admin_login_success")
    db.commit()

    token = create_access_token(admin.id, admin.username)
    return AdminLoginResponse(
        access_token=token,
        username=admin.username,
        email=admin.email,
        role=admin.role,
        must_change_password=admin.must_change_password,
    )


@router.post("/logout")
def admin_logout(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    record_audit(db, actor_type="admin", actor_id=admin.username, action="admin_logout")
    db.commit()
    return {"logged_out": True}


@router.get("/me")
def get_admin_me(admin: Admin = Depends(get_current_admin)):
    return {
        "id": admin.id,
        "username": admin.username,
        "email": admin.email,
        "role": admin.role,
        "must_change_password": admin.must_change_password,
        "last_login_at": admin.last_login_at,
    }


@router.post("/change-password")
def change_admin_password(
    payload: AdminPasswordChangeRequest,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, admin.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
    admin.password_hash = hash_password(payload.new_password)
    admin.must_change_password = False
    record_audit(db, actor_type="admin", actor_id=admin.username, action="admin_password_changed")
    db.commit()
    return {"updated": True}


@router.get("/dashboard")
def get_dashboard_overview(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    all_jobs = db.query(PrintJob).all()
    today_jobs = [j for j in all_jobs if (j.created_at.replace(tzinfo=timezone.utc) if j.created_at.tzinfo is None else j.created_at) >= today_start]

    today_revenue = (
        db.query(func.coalesce(func.sum(PaymentTransaction.amount), 0))
        .filter(PaymentTransaction.status == "verified", PaymentTransaction.verified_at >= today_start)
        .scalar()
    )
    total_revenue = (
        db.query(func.coalesce(func.sum(PaymentTransaction.amount), 0))
        .filter(PaymentTransaction.status == "verified")
        .scalar()
    )

    waiting_jobs = sum(1 for j in all_jobs if j.status in {JobStatus.QUEUED, JobStatus.PAYMENT_SUCCESSFUL})
    printing_jobs = sum(1 for j in all_jobs if j.status == JobStatus.PRINTING)
    completed_jobs = sum(1 for j in all_jobs if j.status == JobStatus.COMPLETED)
    failed_jobs = sum(1 for j in all_jobs if j.status == JobStatus.FAILED)

    successful_today = sum(1 for j in today_jobs if j.status == JobStatus.COMPLETED)
    failed_today = sum(1 for j in today_jobs if j.status == JobStatus.FAILED)
    pending_today = sum(
        1
        for j in today_jobs
        if j.status in {JobStatus.AWAITING_CONFIRMATION, JobStatus.AWAITING_PAYMENT, JobStatus.PAYMENT_SUCCESSFUL, JobStatus.QUEUED, JobStatus.PRINTING}
    )
    total_pages_printed_today = sum((j.selected_pages_count * j.copies) for j in today_jobs if j.status == JobStatus.COMPLETED)

    usb_jobs_count = sum(1 for j in all_jobs if j.source_mode == "usb")
    mobile_jobs_count = sum(1 for j in all_jobs if j.source_mode == "mobile")
    queue_length = (
        db.query(PrintQueueItem)
        .filter(PrintQueueItem.kiosk_id == settings.kiosk_id, PrintQueueItem.status.in_(["waiting", "printing"]))
        .count()
    )
    kiosk = db.query(Kiosk).filter(Kiosk.id == settings.kiosk_id).first()

    pricing = get_pricing_settings(db)
    printer, controller_online = get_live_printer_public(db)

    return {
        "currency": pricing.currency,
        "currency_symbol": pricing.currency_symbol,
        "today_revenue": str(Decimal(today_revenue or 0).quantize(Decimal("0.01"))),
        "total_revenue": str(Decimal(total_revenue or 0).quantize(Decimal("0.01"))),
        "total_jobs": len(all_jobs),
        "waiting_jobs": waiting_jobs,
        "printing_jobs": printing_jobs,
        "completed_jobs": completed_jobs,
        "failed_jobs": failed_jobs,
        "total_jobs_today": len(today_jobs),
        "successful_jobs_today": successful_today,
        "failed_jobs_today": failed_today,
        "pending_jobs_today": pending_today,
        "total_printed_pages_today": total_pages_printed_today,
        "queue_length": queue_length,
        "queue_paused": kiosk.queue_paused if kiosk else False,
        "controller_online": controller_online,
        "usb_jobs_count": usb_jobs_count,
        "mobile_jobs_count": mobile_jobs_count,
        "printer": printer,
    }


@router.get("/kiosks")
def list_kiosks(
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    kiosks = db.query(Kiosk).order_by(Kiosk.id.asc()).all()
    origin = _request_origin(request)
    out = []
    for k in kiosks:
        printer, ctrl_online = get_live_printer_public(db, k.id)
        qr_url = session_manager.build_permanent_qr_url(k.id, origin)
        waiting = (
            db.query(PrintQueueItem)
            .filter(PrintQueueItem.kiosk_id == k.id, PrintQueueItem.status.in_(["waiting", "printing"]))
            .count()
        )
        out.append(
            {
                "id": k.id,
                "name": k.name,
                "location": k.location,
                "is_active": k.is_active,
                "queue_paused": k.queue_paused,
                "controller_online": ctrl_online,
                "has_device_token": bool(k.device_token_hash),
                "printer": printer,
                "queue_length": waiting,
                "last_heartbeat_at": k.last_heartbeat_at,
                "permanent_qr_url": qr_url,
                "permanent_qr_image_base64": generate_qr_base64(qr_url),
            }
        )
    return out


@router.post("/kiosks")
def create_kiosk(
    request: Request,
    payload: KioskCreateRequest,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    existing = db.query(Kiosk).filter(Kiosk.id == payload.id).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Kiosk '{payload.id}' already exists.")

    raw_device_token = f"kdev_{secrets.token_urlsafe(24)}"
    k = Kiosk(
        id=payload.id,
        name=payload.name,
        location=payload.location,
        is_active=True,
        queue_paused=False,
        device_token_hash=hash_device_token(raw_device_token),
    )
    db.add(k)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="kiosk_registered",
        resource_type="kiosk",
        resource_id=k.id,
        details={"name": k.name, "location": k.location},
    )
    db.commit()
    qr_url = session_manager.build_permanent_qr_url(k.id, _request_origin(request))
    return {
        "id": k.id,
        "name": k.name,
        "location": k.location,
        "device_token": raw_device_token,
        "permanent_qr_url": qr_url,
        "permanent_qr_image_base64": generate_qr_base64(qr_url),
    }


@router.post("/kiosks/{kiosk_id}/rotate-token")
def rotate_kiosk_device_token(
    kiosk_id: str,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    kiosk = db.query(Kiosk).filter(Kiosk.id == kiosk_id).first()
    if not kiosk:
        raise HTTPException(status_code=404, detail="Kiosk not found.")
    raw_token = f"kdev_{secrets.token_urlsafe(24)}"
    kiosk.device_token_hash = hash_device_token(raw_token)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="kiosk_device_token_rotated",
        resource_type="kiosk",
        resource_id=kiosk.id,
    )
    db.commit()
    return {"kiosk_id": kiosk.id, "device_token": raw_token}


@router.get("/queue")
def get_admin_queue(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    source_mode: Optional[str] = Query(default=None),
    kiosk_id: Optional[str] = Query(default=None),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    target_kiosk = kiosk_id or settings.kiosk_id
    kiosk = db.query(Kiosk).filter(Kiosk.id == target_kiosk).first()
    query = db.query(PrintQueueItem)
    if kiosk_id:
        query = query.filter(PrintQueueItem.kiosk_id == kiosk_id)
    if status_filter:
        query = query.filter(PrintQueueItem.status == status_filter)
    if source_mode:
        query = query.filter(PrintQueueItem.source_mode == source_mode)

    items = query.order_by(PrintQueueItem.status.asc(), PrintQueueItem.priority.desc(), PrintQueueItem.queued_at.asc()).limit(200).all()
    rows = []
    for pos, item in enumerate(items, start=1):
        pj = item.print_job
        rows.append(
            {
                "queue_id": item.id,
                "kiosk_id": item.kiosk_id,
                "job_id": item.print_job_id,
                "session_id": pj.session_id if pj else None,
                "source_mode": item.source_mode,
                "priority": item.priority,
                "queue_status": item.status,
                "queue_position": pos if item.status in ("waiting", "printing") else None,
                "pages": pj.selected_pages_count if pj else 0,
                "copies": pj.copies if pj else 1,
                "amount": str(pj.total_cost) if pj else "0.00",
                "currency": pj.currency if pj else "INR",
                "payment_status": pj.payment_status if pj else "unknown",
                "job_status": pj.status if pj else item.status,
                "printer_status": pj.printer_status if pj else "unknown",
                "last_error": item.last_error or (pj.failure_reason if pj else None),
                "queued_at": item.queued_at,
                "started_at": item.started_at,
                "finished_at": item.finished_at,
            }
        )
    return {"queue_paused": kiosk.queue_paused if kiosk else False, "items": rows}


@router.post("/queue/pause")
def pause_print_queue(
    kiosk_id: Optional[str] = Query(default=None),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    kid = kiosk_id or settings.kiosk_id
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    if kiosk:
        kiosk.queue_paused = True
        record_audit(db, actor_type="admin", actor_id=admin.username, action="print_queue_paused", resource_id=kid)
        db.commit()
    return {"queue_paused": True, "kiosk_id": kid}


@router.post("/queue/resume")
def resume_print_queue(
    kiosk_id: Optional[str] = Query(default=None),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    kid = kiosk_id or settings.kiosk_id
    kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
    if kiosk:
        kiosk.queue_paused = False
        record_audit(db, actor_type="admin", actor_id=admin.username, action="print_queue_resumed", resource_id=kid)
        db.commit()
    if settings.printer_backend.lower() != "remote_agent":
        process_next_queue_item(db, kid)
    return {"queue_paused": False, "kiosk_id": kid}


@router.post("/jobs/{job_id}/priority")
def update_job_priority(
    job_id: str,
    payload: AdminPriorityRequest,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    job.priority = payload.priority
    q_item = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job_id).first()
    if q_item:
        q_item.priority = payload.priority
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="job_priority_updated",
        resource_type="print_job",
        resource_id=job_id,
        details={"priority": payload.priority},
    )
    db.commit()
    job_event_bus.publish_threadsafe("queue_update", job_id)
    return {"job_id": job_id, "priority": payload.priority}


@router.get("/pricing")
def get_admin_pricing(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    return get_pricing_settings(db)


@router.put("/pricing")
def update_admin_pricing(
    payload: PricingSettingsUpdate,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    pricing = get_pricing_settings(db)
    updates = payload.model_dump(exclude_none=True)
    for key, val in updates.items():
        setattr(pricing, key, val)
    pricing.updated_by_admin_id = admin.id

    sys_cfg = db.query(SystemSettings).first()
    if sys_cfg:
        if payload.max_upload_size_mb is not None:
            sys_cfg.max_upload_size_mb = payload.max_upload_size_mb
        if payload.max_page_count is not None:
            sys_cfg.max_page_count = payload.max_page_count

    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="pricing_updated",
        resource_type="pricing_settings",
        resource_id=str(pricing.id),
        details={k: str(v) for k, v in updates.items()},
    )
    db.commit()
    db.refresh(pricing)
    return pricing


@router.get("/printers")
def get_admin_printers(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    backend = get_printer_backend()
    detected = backend.list_printers()
    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
    active_name = cfg.printer_name if cfg and cfg.printer_name != "Default System Printer" else None
    current_status = backend.get_printer_status(active_name)
    queue = backend.list_queue(active_name)

    return {
        "configured": cfg,
        "current_status": current_status,
        "detected_printers": [p.__dict__ for p in detected],
        "queue": [q.__dict__ for q in queue],
    }


@router.put("/printers/select")
def update_printer_settings(
    payload: PrinterSettingsUpdate,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
    if not cfg:
        cfg = PrinterSettings(printer_name=payload.printer_name)
        db.add(cfg)

    cfg.printer_name = payload.printer_name
    if payload.supports_color is not None:
        cfg.supports_color = payload.supports_color
    if payload.supports_duplex is not None:
        cfg.supports_duplex = payload.supports_duplex
    if payload.supported_paper_sizes is not None:
        cfg.supported_paper_sizes = payload.supported_paper_sizes
    if payload.max_copies is not None:
        cfg.max_copies = payload.max_copies

    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="printer_settings_updated",
        resource_type="printer_settings",
        resource_id=cfg.printer_name,
    )
    db.commit()
    db.refresh(cfg)
    return cfg


@router.post("/printers/test-print")
def trigger_admin_test_print(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    cfg = db.query(PrinterSettings).order_by(PrinterSettings.id.asc()).first()
    configured_name = cfg.printer_name if cfg and cfg.printer_name != "Default System Printer" else None
    backend = get_printer_backend()
    status_info = backend.get_printer_status(configured_name)
    if not status_info.is_available:
        raise HTTPException(status_code=503, detail=status_info.message)

    tmp_dir = get_settings().storage_path / "admin_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    test_pdf = tmp_dir / "kiosk_test_page.pdf"

    c = rl_canvas.Canvas(str(test_pdf), pagesize=A4)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(25 * mm, 265 * mm, "SmartPrint Kiosk — Admin Test Print")
    c.setFont("Helvetica", 12)
    c.drawString(25 * mm, 250 * mm, f"Printer: {status_info.printer_name}")
    c.drawString(25 * mm, 240 * mm, f"Timestamp: {datetime.now(timezone.utc).isoformat()}")
    c.drawString(25 * mm, 230 * mm, "Status: Submitted by administrator verification.")
    c.rect(20 * mm, 30 * mm, 170 * mm, 190 * mm)
    c.save()

    try:
        spool = backend.submit_pdf(
            printer_name=status_info.printer_name,
            pdf_path=test_pdf,
            job_title="SmartPrint-Admin-Test",
            copies=1,
            color_mode="bw",
            print_side="single",
            paper_size="A4",
        )
        record_audit(
            db,
            actor_type="admin",
            actor_id=admin.username,
            action="admin_test_print",
            details={"printer": status_info.printer_name, "spool_id": spool.spool_job_id},
        )
        db.commit()
        return {"submitted": True, "spool_job_id": spool.spool_job_id, "printer_name": status_info.printer_name}
    finally:
        if test_pdf.exists():
            test_pdf.unlink(missing_ok=True)


@router.get("/jobs")
def list_admin_jobs(
    q: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    source_mode: Optional[str] = Query(default=None),
    kiosk_id: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    limit: int = Query(default=100, le=500),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = db.query(PrintJob)
    if q:
        query = query.filter(PrintJob.id.ilike(f"%{q.strip()}%"))
    if status_filter:
        query = query.filter(PrintJob.status == status_filter)
    if source_mode:
        query = query.filter(PrintJob.source_mode == source_mode)
    if kiosk_id:
        query = query.filter(PrintJob.kiosk_id == kiosk_id)
    if date_from:
        dt_from = datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc)
        query = query.filter(PrintJob.created_at >= dt_from)
    if date_to:
        dt_to = datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc) + timedelta(days=1)
        query = query.filter(PrintJob.created_at < dt_to)

    jobs = query.order_by(PrintJob.created_at.desc()).limit(limit).all()
    return [serialize_job(j, db) for j in jobs]


@router.get("/jobs/{job_id}")
def get_admin_job_detail(
    job_id: str,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return {
        "job": serialize_job(job, db),
        "transactions": job.transactions,
    }


@router.post("/jobs/{job_id}/retry", response_model=AdminJobActionResponse)
def retry_failed_job(
    job_id: str,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status != JobStatus.FAILED:
        raise HTTPException(status_code=400, detail="Only failed jobs are eligible for retry.")
    if job.payment_status != "paid":
        raise HTTPException(status_code=400, detail="Cannot retry an unpaid job.")

    enqueue_paid_job(db, job, is_retry=True)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin_job_retried",
        resource_type="print_job",
        resource_id=job.id,
    )
    db.commit()
    if get_settings().printer_backend.lower() != "remote_agent":
        process_next_queue_item(db, job.kiosk_id)
    db.refresh(job)

    if job.status == JobStatus.FAILED and job.failure_reason:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=job.failure_reason)

    return AdminJobActionResponse(
        job_id=job.id,
        status=job.status,
        printer_status=job.printer_status,
        message="Job retried without charging the customer again.",
    )


@router.post("/jobs/{job_id}/cancel", response_model=AdminJobActionResponse)
def admin_cancel_job(
    job_id: str,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    job = db.query(PrintJob).filter(PrintJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status == JobStatus.COMPLETED:
        raise HTTPException(status_code=400, detail="Completed jobs cannot be cancelled.")

    if job.os_spool_job_id and job.printer_name and job.status in {JobStatus.QUEUED, JobStatus.PRINTING}:
        get_printer_backend().cancel_job(job.printer_name, job.os_spool_job_id)

    q_item = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job.id).first()
    if q_item:
        q_item.status = "cancelled"

    transition_job_status(job, JobStatus.CANCELLED, reason=f"Cancelled by admin {admin.username}.")
    cleanup_job_files(db, job, reason="admin_cancelled")
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin_job_cancelled",
        resource_type="print_job",
        resource_id=job.id,
    )
    db.commit()
    job_event_bus.publish_threadsafe("queue_update", job.id)
    return AdminJobActionResponse(
        job_id=job.id,
        status=job.status,
        printer_status=job.printer_status,
        message="Job cancelled and temporary files cleaned up.",
    )


@router.post("/jobs/{job_id}/refund")
def record_manual_refund(
    job_id: str,
    payload: AdminRefundRequest,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.print_job_id == job_id, PaymentTransaction.status == "verified")
        .first()
    )
    if not tx:
        raise HTTPException(status_code=404, detail="No verified payment transaction found for this job.")
    if payload.amount > tx.amount:
        raise HTTPException(status_code=400, detail="Refund amount cannot exceed paid amount.")

    tx.status = "refunded"
    tx.refunded_amount = payload.amount
    tx.refund_reason = payload.reason
    tx.refunded_by_admin_id = admin.id
    tx.refunded_at = datetime.now(timezone.utc)
    if tx.print_job:
        tx.print_job.payment_status = "refunded"

    db.add(
        RefundRecord(
            print_job_id=job_id,
            transaction_ref=tx.transaction_ref,
            amount=payload.amount,
            currency=tx.currency,
            reason=payload.reason,
            record_type=payload.record_type,
            admin_id=admin.id,
        )
    )
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="manual_refund_recorded",
        resource_type="payment_transaction",
        resource_id=tx.transaction_ref,
        details={"job_id": job_id, "amount": str(payload.amount), "reason": payload.reason, "type": payload.record_type},
    )
    db.commit()
    return {"refunded": True, "transaction_ref": tx.transaction_ref, "amount": str(payload.amount)}


@router.get("/transactions")
def list_transactions(
    limit: int = Query(default=100, le=500),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    return db.query(PaymentTransaction).order_by(PaymentTransaction.created_at.desc()).limit(limit).all()


@router.get("/reports")
def get_reports(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=7)
    month_start = day_start - timedelta(days=30)

    def rev_since(dt: datetime) -> Decimal:
        val = (
            db.query(func.coalesce(func.sum(PaymentTransaction.amount), 0))
            .filter(PaymentTransaction.status == "verified", PaymentTransaction.verified_at >= dt)
            .scalar()
        )
        return Decimal(val or 0).quantize(Decimal("0.01"))

    all_jobs = db.query(PrintJob).all()
    all_tx = db.query(PaymentTransaction).filter(PaymentTransaction.status == "verified").all()
    completed = [j for j in all_jobs if j.status == JobStatus.COMPLETED]
    failed = [j for j in all_jobs if j.status == JobStatus.FAILED]
    bw_jobs = [j for j in all_jobs if j.color_mode == "bw"]
    color_jobs = [j for j in all_jobs if j.color_mode == "color"]
    usb_jobs = [j for j in all_jobs if j.source_mode == "usb"]
    mobile_jobs = [j for j in all_jobs if j.source_mode == "mobile"]
    total_pages_printed = sum(j.selected_pages_count * j.copies for j in completed)
    pricing = get_pricing_settings(db)

    # 7-day chart series
    daily_series = []
    for offset in range(6, -1, -1):
        d0 = day_start - timedelta(days=offset)
        d1 = d0 + timedelta(days=1)
        day_rev = sum(
            Decimal(t.amount)
            for t in all_tx
            if t.verified_at and d0 <= (t.verified_at.replace(tzinfo=timezone.utc) if t.verified_at.tzinfo is None else t.verified_at) < d1
        )
        day_jobs = sum(
            1
            for j in all_jobs
            if d0 <= (j.created_at.replace(tzinfo=timezone.utc) if j.created_at.tzinfo is None else j.created_at) < d1
        )
        daily_series.append(
            {
                "date": d0.strftime("%Y-%m-%d"),
                "label": d0.strftime("%b %d"),
                "revenue": float(Decimal(day_rev).quantize(Decimal("0.01"))),
                "jobs": day_jobs,
            }
        )

    return {
        "currency": pricing.currency,
        "currency_symbol": pricing.currency_symbol,
        "daily_revenue": str(rev_since(day_start)),
        "weekly_revenue": str(rev_since(week_start)),
        "monthly_revenue": str(rev_since(month_start)),
        "total_pages_printed": total_pages_printed,
        "color_jobs": len(color_jobs),
        "bw_jobs": len(bw_jobs),
        "usb_jobs": len(usb_jobs),
        "mobile_jobs": len(mobile_jobs),
        "successful_jobs": len(completed),
        "failed_jobs": len(failed),
        "daily_series": daily_series,
    }


@router.get("/reports/export.csv")
def export_reports_csv(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    jobs = db.query(PrintJob).order_by(PrintJob.created_at.desc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Job ID",
            "Source Mode",
            "Kiosk ID",
            "Created At",
            "Pages Selected",
            "Copies",
            "Paper Size",
            "Color Mode",
            "Print Side",
            "Total Cost",
            "Currency",
            "Payment Status",
            "Job Status",
            "Printer Status",
            "Failure Reason",
        ]
    )
    for j in jobs:
        writer.writerow(
            [
                j.id,
                j.source_mode,
                j.kiosk_id,
                j.created_at.isoformat(),
                j.selected_pages_count,
                j.copies,
                j.paper_size,
                j.color_mode,
                j.print_side,
                str(j.total_cost),
                j.currency,
                j.payment_status,
                j.status,
                j.printer_status,
                j.failure_reason or "",
            ]
        )

    record_audit(db, actor_type="admin", actor_id=admin.username, action="reports_csv_exported")
    db.commit()

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="smartprint_jobs_report.csv"'},
    )


@router.get("/settings")
def get_system_settings(admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    return db.query(SystemSettings).first()


@router.put("/settings")
def update_system_settings(
    payload: SystemSettingsUpdate,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    cfg = db.query(SystemSettings).first()
    if not cfg:
        cfg = SystemSettings()
        db.add(cfg)

    updates = payload.model_dump(exclude_none=True)
    for k, v in updates.items():
        setattr(cfg, k, v)

    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="system_settings_updated",
        details=updates,
    )
    db.commit()
    db.refresh(cfg)
    return cfg


@router.get("/audit-logs")
def get_audit_logs(
    limit: int = Query(default=100, le=500),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    return db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()


@router.get("/ai-metrics")
def get_admin_ai_metrics(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Return AI document correction & OCR telemetry for the Admin Dashboard."""
    from app.services.ai_correction.ocr_corrector import check_ocr_availability

    engine_info = check_ocr_availability()
    rows = (
        db.query(AICorrectionMetric)
        .order_by(AICorrectionMetric.updated_at.desc())
        .limit(200)
        .all()
    )
    docs_processed = len(rows)
    successful_edges = sum(r.edges_detected_count for r in rows)
    failed_edges = sum(r.edges_failed_count for r in rows)
    ocr_completed = sum(1 for r in rows if r.ocr_status == "completed")
    ocr_failed = sum(1 for r in rows if r.ocr_status in ("failed", "unavailable"))
    avg_time_ms = round(sum(r.processing_time_ms for r in rows) / docs_processed) if docs_processed else 0
    errors = [
        {
            "job_id": r.print_job_id,
            "error_message": r.error_message,
            "edge_detection_status": r.edge_detection_status,
            "ocr_status": r.ocr_status,
            "updated_at": r.updated_at,
        }
        for r in rows
        if r.error_message
    ][:10]

    return {
        "ai_correction_status": "active",
        "ocr_processing_status": "ready" if engine_info.get("tesseract_available") else "tesseract_missing_fallback",
        "engine": engine_info,
        "documents_processed": docs_processed,
        "successful_edge_detections": successful_edges,
        "failed_edge_detections": failed_edges,
        "ocr_completed_jobs": ocr_completed,
        "ocr_failed_jobs": ocr_failed,
        "avg_processing_time_ms": avg_time_ms,
        "error_count": len(errors),
        "recent_errors": errors,
        "recent_jobs": [
            {
                "job_id": r.print_job_id,
                "enhancement_mode": r.enhancement_mode,
                "edge_detection_status": r.edge_detection_status,
                "edges_detected_count": r.edges_detected_count,
                "edges_failed_count": r.edges_failed_count,
                "ocr_status": r.ocr_status,
                "ocr_issues_count": r.ocr_issues_count,
                "processing_time_ms": r.processing_time_ms,
                "error_message": r.error_message,
                "updated_at": r.updated_at,
            }
            for r in rows[:20]
        ],
    }
