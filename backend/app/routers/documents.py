from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf as fitz
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import PrintJob, PrintJobPage, SystemSettings
from app.schemas import (
    PageRotateRequest,
    PageSelectionUpdateRequest,
    PrintJobPageResponse,
    PrintJobResponse,
)
from app.services.audit_service import record_audit
from app.services.converter_service import (
    DocumentValidationError,
    merge_pdfs,
    sanitize_filename,
    validate_and_convert_to_pdf,
    validate_file_extension,
)
from app.services.document_processor import (
    build_print_ready_pdf,
    process_document_pages,
    render_single_page_preview,
)
from app.services.job_state_machine import JobStatus, transition_job_status
from app.services.pricing_service import calculate_job_quote, get_pricing_settings
from app.services.queue_worker import get_queue_metrics_for_job
from app.services.session_service import require_kiosk_session, session_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/documents", tags=["documents"])


def serialize_job(job: PrintJob, db: Optional[Session] = None) -> PrintJobResponse:
    q_metrics = {"queue_position": None, "jobs_ahead": 0, "estimated_wait_seconds": 0}
    if db is not None and job.status in {JobStatus.QUEUED, JobStatus.PRINTING, JobStatus.PAYMENT_SUCCESSFUL}:
        q_metrics = get_queue_metrics_for_job(db, job)

    return PrintJobResponse(
        id=job.id,
        session_id=job.session_id,
        kiosk_id=job.kiosk_id,
        source_mode=job.source_mode,
        original_filename=job.original_filename,
        file_extension=job.file_extension,
        file_size_bytes=job.file_size_bytes,
        total_pages=job.total_pages,
        selected_pages_count=job.selected_pages_count,
        use_adjusted_version=job.use_adjusted_version,
        has_alignment_changes=job.has_alignment_changes,
        has_blank_pages=job.has_blank_pages,
        blank_pages_confirmed=job.blank_pages_confirmed,
        processing_summary=job.processing_summary,
        paper_size=job.paper_size,
        color_mode=job.color_mode,
        print_side=job.print_side,
        copies=job.copies,
        scaling=job.scaling,
        orientation=job.orientation,
        total_cost=job.total_cost,
        currency=job.currency,
        pricing_breakdown=job.pricing_breakdown or {},
        status=job.status,
        payment_status=job.payment_status,
        printer_status=job.printer_status,
        printer_name=job.printer_name,
        priority=job.priority,
        queue_position=q_metrics["queue_position"],
        jobs_ahead=q_metrics["jobs_ahead"],
        estimated_wait_seconds=q_metrics["estimated_wait_seconds"],
        failure_reason=job.failure_reason,
        created_at=job.created_at,
        updated_at=job.updated_at,
        queued_at=job.queued_at,
        printing_started_at=job.printing_started_at,
        completed_at=job.completed_at,
        pages=[
            PrintJobPageResponse(
                id=p.id,
                page_number=p.page_number,
                display_order=p.display_order,
                is_selected=p.is_selected,
                is_blank_detected=p.is_blank_detected,
                blank_confidence=p.blank_confidence,
                auto_rotation_deg=p.auto_rotation_deg,
                user_rotation_deg=p.user_rotation_deg,
                skew_angle_deg=p.skew_angle_deg,
                perspective_applied=p.perspective_applied,
                recommended_orientation=p.recommended_orientation,
                margin_warning=p.margin_warning,
                processing_note=p.processing_note,
                differs_from_original=p.differs_from_original,
            )
            for p in sorted(job.pages, key=lambda item: item.display_order)
        ],
    )


def _get_session_job(db: Session, job_id: str, session_id: str) -> PrintJob:
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Print job not found for this session.")
    return job


def _run_conversion_and_alignment_sync(
    staged_files: List[Tuple[Path, str, str, Optional[str]]],
    job_work_dir: Path,
    job_adj_dir: Path,
    job_prev_dir: Path,
    max_pages: int,
):
    converted_pdfs: List[Path] = []
    for orig_path, ext, safe_name, file_pw in staged_files:
        try:
            pdf_part = validate_and_convert_to_pdf(orig_path, ext, job_work_dir, password=file_pw)
            converted_pdfs.append(pdf_part)
        except DocumentValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"code": exc.code, "message": exc.user_message, "filename": safe_name},
            )

    working_pdf = job_work_dir / "merged_working.pdf"
    merge_pdfs(converted_pdfs, working_pdf)

    with fitz.open(str(working_pdf)) as doc:
        page_count = doc.page_count

    if page_count > max_pages:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "TOO_MANY_PAGES",
                "message": f"Document has {page_count} pages, exceeding the maximum allowed {max_pages} pages.",
            },
        )

    adjusted_pdf = job_adj_dir / "adjusted.pdf"
    page_results, any_changes, any_blanks, summary = process_document_pages(
        working_pdf_path=working_pdf,
        adjusted_pdf_path=adjusted_pdf,
        previews_dir=job_prev_dir,
    )
    return working_pdf, adjusted_pdf, page_count, page_results, any_changes, any_blanks, summary


async def process_staged_files_into_job(
    *,
    db: Session,
    session_id: str,
    staged_entries: List[Tuple[Path, str, str, int, str, Optional[str]]],
    # (orig_path, ext, safe_name, file_len, content_type, password)
) -> PrintJobResponse:
    """Shared non-blocking pipeline for both Mobile/Browser uploads and USB imports."""
    sys_cfg = db.query(SystemSettings).first()
    max_pages = sys_cfg.max_page_count if sys_cfg else 100
    sess_rec = session_manager.get_session_record(db, session_id)
    source_mode = sess_rec.source_mode if sess_rec else "usb"
    kiosk_id = sess_rec.kiosk_id if sess_rec else "KIOSK-01"

    job_id = f"JOB-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3).upper()}"
    session_dir = session_manager.get_session_dir(session_id)
    job_orig_dir = session_dir / "original" / job_id
    job_work_dir = session_dir / "working" / job_id
    job_adj_dir = session_dir / "adjusted" / job_id
    job_prev_dir = session_dir / "previews" / job_id
    for d in (job_orig_dir, job_work_dir, job_adj_dir, job_prev_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Move or verify staged files sit inside job_orig_dir
    staged_for_worker: List[Tuple[Path, str, str, Optional[str]]] = []
    total_bytes = 0
    display_names: List[str] = []
    first_ext = ""
    first_mime = "application/octet-stream"

    for orig_path, ext, safe_name, file_len, content_type, file_pw in staged_entries:
        if not first_ext:
            first_ext = ext
            first_mime = content_type
        total_bytes += file_len
        display_names.append(safe_name)
        staged_for_worker.append((orig_path, ext, safe_name, file_pw))

    try:
        working_pdf, adjusted_pdf, page_count, page_results, any_changes, any_blanks, summary = await asyncio.to_thread(
            _run_conversion_and_alignment_sync,
            staged_for_worker,
            job_work_dir,
            job_adj_dir,
            job_prev_dir,
            max_pages,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Document geometric processing failed for %s", job_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "PROCESSING_FAILED", "message": "Unable to process this document safely."},
        ) from exc

    pricing = get_pricing_settings(db)
    combined_name = display_names[0] if len(display_names) == 1 else f"{display_names[0]} (+{len(display_names) - 1} more)"

    job = PrintJob(
        id=job_id,
        session_id=session_id,
        kiosk_id=kiosk_id,
        source_mode=source_mode,
        original_filename=combined_name,
        file_extension=first_ext if len(display_names) == 1 else "multi",
        mime_type=first_mime,
        file_size_bytes=total_bytes,
        total_pages=page_count,
        selected_pages_count=page_count,
        selected_pages_json=list(range(1, page_count + 1)),
        use_adjusted_version=False,
        paper_size="A4",
        color_mode="bw",
        print_side="single",
        copies=1,
        scaling="fit",
        orientation="auto",
        currency=pricing.currency,
        status=JobStatus.UPLOADED,
        original_file_path=str(job_orig_dir),
        working_pdf_path=str(working_pdf),
        adjusted_pdf_path=str(adjusted_pdf),
    )
    db.add(job)
    db.flush()

    transition_job_status(job, JobStatus.PROCESSING)

    for pr in page_results:
        db.add(
            PrintJobPage(
                print_job_id=job.id,
                page_number=pr.page_number,
                display_order=pr.page_number,
                is_selected=True,
                is_blank_detected=pr.is_blank_detected,
                blank_confidence=pr.blank_confidence,
                auto_rotation_deg=pr.auto_rotation_deg,
                user_rotation_deg=0,
                skew_angle_deg=pr.skew_angle_deg,
                perspective_applied=pr.perspective_applied,
                recommended_orientation=pr.recommended_orientation,
                margin_warning=pr.margin_warning,
                processing_note=pr.processing_note,
                differs_from_original=pr.differs_from_original,
                original_preview_path=pr.original_preview_path,
                adjusted_preview_path=pr.adjusted_preview_path,
            )
        )

    job.has_alignment_changes = any_changes
    job.has_blank_pages = any_blanks
    job.blank_pages_confirmed = not any_blanks
    job.processing_summary = summary

    quote = calculate_job_quote(
        db,
        job,
        printable_pages=page_count,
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

    transition_job_status(job, JobStatus.AWAITING_CONFIRMATION)
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="document_uploaded_processed",
        resource_type="print_job",
        resource_id=job.id,
        details={"source_mode": source_mode, "pages": page_count, "size_bytes": total_bytes, "alignment_changed": any_changes},
    )
    db.commit()
    db.refresh(job)
    return serialize_job(job, db)


@router.post("/upload", response_model=PrintJobResponse)
async def upload_documents(
    files: List[UploadFile] = File(...),
    password: Optional[str] = Form(default=None),
    passwords_json: Optional[str] = Form(default=None),
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    sys_cfg = db.query(SystemSettings).first()
    if sys_cfg and sys_cfg.maintenance_mode:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kiosk is currently in maintenance mode. Please try again later.",
        )
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please select at least one document.")

    allowed_exts = sys_cfg.allowed_extensions if sys_cfg else ["pdf", "jpg", "jpeg", "png", "docx", "pptx"]
    max_mb = sys_cfg.max_upload_size_mb if sys_cfg else 25
    max_bytes = max_mb * 1024 * 1024

    pw_map = {}
    if passwords_json:
        try:
            pw_map = json.loads(passwords_json)
        except Exception:
            pw_map = {}

    session_dir = session_manager.touch_session(session_id, sys_cfg.session_timeout_seconds if sys_cfg else 180, db=db)
    staging_dir = session_dir / "original" / f"stage_{secrets.token_hex(6)}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    staged_entries: List[Tuple[Path, str, str, int, str, Optional[str]]] = []

    for idx, upload in enumerate(files):
        safe_name = sanitize_filename(upload.filename or f"file_{idx + 1}")
        try:
            ext = validate_file_extension(safe_name, allowed_exts)
        except DocumentValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": exc.code, "message": exc.user_message})

        orig_path = staging_dir / f"{idx + 1}_{safe_name}"
        file_len = 0
        # Stream to disk in 1 MB chunks so concurrent large uploads don't spike RAM
        with open(orig_path, "wb") as out_f:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                file_len += len(chunk)
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    out_f.close()
                    orig_path.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail={"code": "FILE_TOO_LARGE", "message": f"Total upload size exceeds the {max_mb} MB limit."},
                    )
                out_f.write(chunk)

        if file_len == 0:
            orig_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "EMPTY_FILE", "message": f"'{safe_name}' is empty."},
            )

        file_pw = pw_map.get(upload.filename or safe_name) or password
        staged_entries.append((orig_path, ext, safe_name, file_len, upload.content_type or "application/octet-stream", file_pw))

    return await process_staged_files_into_job(db=db, session_id=session_id, staged_entries=staged_entries)


@router.get("/jobs/{job_id}", response_model=PrintJobResponse)
def get_job(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    return serialize_job(job, db)


@router.get("/jobs/{job_id}/pages/{page_id}/preview")
def get_page_preview(
    job_id: str,
    page_id: int,
    version: str = Query(default="adjusted", pattern="^(adjusted|original)$"),
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.files_cleaned_up:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Document previews were cleaned up.")

    page = db.query(PrintJobPage).filter(PrintJobPage.id == page_id, PrintJobPage.print_job_id == job.id).first()
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")

    path_str = page.adjusted_preview_path if version == "adjusted" else page.original_preview_path
    if not path_str:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Preview image unavailable.")

    target_path = Path(path_str)
    if not target_path.exists():
        # If adjusted preview hasn't been written yet and page is unmodified, reuse original preview if present
        if version == "adjusted" and not page.differs_from_original and page.original_preview_path:
            orig_path = Path(page.original_preview_path)
            if orig_path.exists():
                target_path = orig_path
        if not target_path.exists():
            # Lazily render pages beyond the eager startup batch on first view
            pdf_candidate = Path((job.adjusted_pdf_path if version == "adjusted" else job.working_pdf_path) or "")
            if not pdf_candidate.exists():
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Preview image unavailable.")
            render_single_page_preview(pdf_candidate, page.page_number, target_path)

    return FileResponse(
        path=str(target_path),
        media_type="image/png",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@router.put("/jobs/{job_id}/pages", response_model=PrintJobResponse)
def update_page_selection(
    job_id: str,
    payload: PageSelectionUpdateRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot edit pages after payment.")

    selected_set = set(payload.selected_page_ids)
    pages_by_id = {p.id: p for p in job.pages}

    if payload.ordered_page_ids:
        order_idx = 1
        seen = set()
        for pid in payload.ordered_page_ids:
            if pid in pages_by_id and pid not in seen:
                pages_by_id[pid].display_order = order_idx
                seen.add(pid)
                order_idx += 1
        for p in job.pages:
            if p.id not in seen:
                p.display_order = order_idx
                order_idx += 1

    for p in job.pages:
        p.is_selected = p.id in selected_set

    if payload.use_adjusted_version is not None:
        job.use_adjusted_version = payload.use_adjusted_version
    if payload.blank_pages_confirmed is not None:
        job.blank_pages_confirmed = payload.blank_pages_confirmed

    ordered_selected = [
        p.page_number for p in sorted(job.pages, key=lambda x: x.display_order) if p.is_selected
    ]
    job.selected_pages_json = ordered_selected
    job.selected_pages_count = len(ordered_selected)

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

    db.commit()
    db.refresh(job)
    return serialize_job(job, db)


@router.post("/jobs/{job_id}/pages/{page_id}/rotate", response_model=PrintJobResponse)
def rotate_page(
    job_id: str,
    page_id: int,
    payload: PageRotateRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot edit pages after payment.")

    page = db.query(PrintJobPage).filter(PrintJobPage.id == page_id, PrintJobPage.print_job_id == job.id).first()
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")

    page.user_rotation_deg = (page.user_rotation_deg + payload.delta_degrees) % 360
    db.commit()
    db.refresh(job)
    return serialize_job(job, db)


@router.get("/jobs/{job_id}/final-preview.pdf")
def get_final_preview_pdf(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    source_path = Path(job.adjusted_pdf_path if job.use_adjusted_version else job.working_pdf_path or "")
    if not source_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document file unavailable.")

    selected = [
        (p.page_number, p.user_rotation_deg)
        for p in sorted(job.pages, key=lambda item: item.display_order)
        if p.is_selected
    ]
    if not selected:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one page must be selected.")

    session_dir = session_manager.get_session_dir(session_id)
    preview_pdf = session_dir / "print_ready" / f"{job.id}_preview.pdf"
    preview_pdf.parent.mkdir(parents=True, exist_ok=True)
    build_print_ready_pdf(
        source_pdf_path=source_path,
        output_pdf_path=preview_pdf,
        selected_pages=selected,
        paper_size=job.paper_size,
        scaling=job.scaling,
        orientation=job.orientation,
        color_mode=job.color_mode,
    )
    return FileResponse(
        path=str(preview_pdf),
        media_type="application/pdf",
        headers={"Cache-Control": "no-store"},
    )
