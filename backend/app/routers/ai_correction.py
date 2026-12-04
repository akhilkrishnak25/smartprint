from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import PrintJob, PrintJobPage
from app.routers.documents import serialize_job
from app.services.ai_correction.ocr_corrector import check_ocr_availability
from app.services.ai_correction.pipeline import (
    load_ai_state,
    run_ai_correction_for_job,
    reset_ai_correction_for_job,
    update_ocr_decisions_for_job,
)
from app.services.audit_service import record_audit
from app.services.session_service import require_kiosk_session, session_manager

router = APIRouter(prefix="/api/ai-correction", tags=["ai-correction"])


class AiCorrectionProcessRequest(BaseModel):
    enabled: bool = True
    auto_detect_edges: bool = True
    auto_crop: bool = True
    auto_straighten: bool = True
    enhancement_mode: Literal[
        "original", "auto_enhance", "black_white", "grayscale", "high_clarity"
    ] = "auto_enhance"
    run_ocr: bool = False
    page_id: Optional[int] = None


class AiOcrRequest(BaseModel):
    page_id: Optional[int] = None


class OcrSuggestionDecisionItem(BaseModel):
    action: Literal["accept", "reject", "reset"]
    replacement: Optional[str] = Field(default=None, max_length=120)


class AiOcrDecisionRequest(BaseModel):
    page_id: int
    decisions: Dict[str, OcrSuggestionDecisionItem] = Field(default_factory=dict)


def _get_session_job(db: Session, job_id: str, session_id: str) -> PrintJob:
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Print job not found for this session.")
    return job


@router.get("/status")
def get_ai_engine_status():
    """Return non-sensitive AI correction & OCR capability status."""
    import cv2

    ocr_info = check_ocr_availability()
    return {
        "ai_correction_ready": True,
        "opencv_version": cv2.__version__,
        "cpu_only": True,
        **ocr_info,
    }


@router.get("/jobs/{job_id}")
def get_job_ai_state(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    state = load_ai_state(session_id, job.id)
    is_raster_source = job.file_extension.lower() in {"jpg", "jpeg", "png"}
    return {
        "job_id": job.id,
        "is_raster_source": is_raster_source,
        "use_adjusted_version": job.use_adjusted_version,
        "engine": check_ocr_availability(),
        "state": state,
    }


@router.post("/jobs/{job_id}/process")
async def process_job_with_ai(
    job_id: str,
    payload: AiCorrectionProcessRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot modify document after payment.")
    if job.files_cleaned_up:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Document files were cleaned up.")

    state = await asyncio.to_thread(
        run_ai_correction_for_job,
        db,
        job,
        enabled=payload.enabled,
        auto_detect_edges=payload.auto_detect_edges,
        auto_crop=payload.auto_crop,
        auto_straighten=payload.auto_straighten,
        enhancement_mode=payload.enhancement_mode,
        run_ocr=payload.run_ocr,
        target_page_id=payload.page_id,
    )
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="ai_correction_applied",
        resource_type="print_job",
        resource_id=job.id,
        details={
            "enabled": payload.enabled,
            "enhancement_mode": payload.enhancement_mode,
            "run_ocr": payload.run_ocr,
            "status": state.get("status"),
        },
    )
    db.commit()
    db.refresh(job)
    return {
        "job": serialize_job(job, db),
        "state": state,
    }


@router.post("/jobs/{job_id}/ocr")
async def run_job_ocr(
    job_id: str,
    payload: AiOcrRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.files_cleaned_up:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Document files were cleaned up.")

    prev = load_ai_state(session_id, job.id) or {}
    opts = prev.get("options") or {}
    state = await asyncio.to_thread(
        run_ai_correction_for_job,
        db,
        job,
        enabled=True,
        auto_detect_edges=bool(opts.get("auto_detect_edges", False)),
        auto_crop=bool(opts.get("auto_crop", False)),
        auto_straighten=bool(opts.get("auto_straighten", False)),
        enhancement_mode=str(opts.get("enhancement_mode", "original")),
        run_ocr=True,
        target_page_id=payload.page_id,
    )
    db.refresh(job)
    return {
        "job": serialize_job(job, db),
        "state": state,
    }


@router.post("/jobs/{job_id}/ocr/decision")
def apply_ocr_decision(
    job_id: str,
    payload: AiOcrDecisionRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    decisions_dict = {
        k: {"action": v.action, "replacement": v.replacement}
        for k, v in payload.decisions.items()
    }
    res = update_ocr_decisions_for_job(session_id, job.id, payload.page_id, decisions_dict)
    if not res.get("updated"):
        raise HTTPException(status_code=404, detail=res.get("error", "OCR state not found for page."))
    return res


@router.post("/jobs/{job_id}/reset")
def reset_job_to_original(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot reset document after payment.")

    state = reset_ai_correction_for_job(db, job)
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="ai_correction_reset_original",
        resource_type="print_job",
        resource_id=job.id,
    )
    db.commit()
    db.refresh(job)
    return {
        "job": serialize_job(job, db),
        "state": state,
    }


@router.get("/jobs/{job_id}/pages/{page_id}/edge-preview")
def get_edge_overlay_preview(
    job_id: str,
    page_id: int,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_session_job(db, job_id, session_id)
    if job.files_cleaned_up:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Document previews were cleaned up.")
    page = db.query(PrintJobPage).filter(PrintJobPage.id == page_id, PrintJobPage.print_job_id == job.id).first()
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")

    session_dir = session_manager.get_session_dir(session_id)
    overlay_path = session_dir / "previews" / job.id / f"page_{page.page_number}_edges.png"
    target_path = overlay_path if overlay_path.exists() else Path(page.original_preview_path or "")
    if not target_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Edge preview unavailable.")

    return FileResponse(
        path=str(target_path),
        media_type="image/png",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )
