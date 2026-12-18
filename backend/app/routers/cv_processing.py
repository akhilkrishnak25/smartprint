from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, List, Literal, Optional

import cv2
import numpy as np
import pymupdf as fitz
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import PrintJob, PrintJobPage
from app.routers.documents import serialize_job
from app.services.cv_pipeline.a4_fitter import A4_DPI, fit_image_to_a4_canvas, save_a4_png
from app.services.cv_pipeline.auto_crop import auto_crop_document, crop_with_manual_corners
from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.docres_service import (
    DocResTask,
    probe_docres_capabilities,
    run_docres_enhancement,
)
from app.services.cv_pipeline.edge_detection import detect_document_edges, render_edge_overlay
from app.services.cv_pipeline.image_enhancement import EnhancementMode, EnhancementOptions, enhance_document_image
from app.services.cv_pipeline.pdf_processing import inspect_pdf_pages, render_pdf_page_image
from app.services.cv_pipeline.perspective_correction import render_corner_overlay
from app.services.cv_pipeline.print_ready_generator import PrintPageInput, build_cv_print_ready_pdf
from app.services.cv_pipeline.quality_detection import QualityReport, assess_document_quality
from app.services.session_service import require_kiosk_session, session_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/cv", tags=["cv-processing"])

_LOCKS_GUARD = threading.Lock()
_JOB_LOCKS: Dict[str, threading.Lock] = {}


def _job_lock(job_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _JOB_LOCKS.get(job_id)
        if lock is None:
            lock = threading.Lock()
            _JOB_LOCKS[job_id] = lock
        return lock


# --- Request Schemas ---

class CropAdjustRequest(BaseModel):
    auto: bool = False
    corners_norm: Optional[List[List[float]]] = Field(default=None, min_length=4, max_length=4)


class EnhancePageRequest(BaseModel):
    mode: EnhancementMode = "original"
    brightness: int = Field(default=0, ge=-80, le=80)
    contrast: float = Field(default=1.0, ge=0.5, le=2.0)
    denoise: bool = False
    clahe: bool = True
    sharpen: bool = True
    normalize_background: bool = True


class DocResTaskRequest(BaseModel):
    task: DocResTask = "appearance"


class SelectOutputRequest(BaseModel):
    choice: Literal["original", "opencv", "docres"]


class RotatePageRequest(BaseModel):
    delta_degrees: int = Field(default=90)


# --- Helpers ---

def _get_job(db: Session, job_id: str, session_id: str) -> PrintJob:
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Print job not found for this session.")
    if job.files_cleaned_up:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Document temporary files have already been cleaned up.")
    return job


def _cv_dirs(session_id: str, job: PrintJob) -> Dict[str, Path]:
    sess_dir = session_manager.get_session_dir(session_id)
    work_dir = Path(job.working_pdf_path).parent if job.working_pdf_path else (sess_dir / "working" / job.id)
    adj_dir = Path(job.adjusted_pdf_path).parent if job.adjusted_pdf_path else (sess_dir / "adjusted" / job.id)
    prev_dir = sess_dir / "previews" / job.id
    for d in (work_dir, adj_dir, prev_dir):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "work": work_dir,
        "adj": adj_dir,
        "prev": prev_dir,
        "state_file": adj_dir / "cv_state.json",
    }


def _load_state(state_file: Path) -> Optional[dict]:
    if not state_file.exists():
        return None
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_state(state_file: Path, state: dict) -> None:
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(state_file))


def _extract_source_bgr(working_pdf: Path, page_number: int) -> tuple[np.ndarray, bool]:
    """
    Extract exact embedded raster pixels when a PDF page wraps a single uploaded image;
    otherwise render cleanly with PyMuPDF. Returns (bgr, is_digital_vector).
    """
    with fitz.open(str(working_pdf)) as doc:
        idx = max(0, min(page_number - 1, doc.page_count - 1))
        page = doc[idx]
        words = page.get_text("words")
        drawings = page.get_drawings()
        is_digital = len(words) >= 3 or len(drawings) >= 5
        imgs = page.get_images(full=True)
        if not is_digital and len(imgs) == 1:
            try:
                xref = imgs[0][0]
                info = doc.extract_image(xref)
                raw_bytes = info.get("image")
                if raw_bytes:
                    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
                    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                    if decoded is not None and decoded.size > 0:
                        return decoded, False
            except Exception:
                pass
    return render_pdf_page_image(working_pdf, page_number, dpi=180.0, max_dim=1800), is_digital


def _save_png(bgr: np.ndarray, path: Path, max_dim: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = bgr
    if max_dim and max(bgr.shape[:2]) > max_dim:
        h, w = bgr.shape[:2]
        scale = float(max_dim) / float(max(h, w))
        out = cv2.resize(
            bgr,
            (max(32, int(round(w * scale))), max(32, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    # Write to temp file inside same folder before atomic replace so FileResponse never reads half-written PNGs
    tmp = path.with_suffix(".tmp.png")
    cv2.imwrite(str(tmp), out, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    os.replace(str(tmp), str(path))


def _quality_to_dict(q: QualityReport) -> dict:
    return {
        "blur_variance": q.blur_variance,
        "is_blurry": q.is_blurry,
        "width_px": q.width_px,
        "height_px": q.height_px,
        "estimated_dpi": q.estimated_dpi,
        "is_low_resolution": q.is_low_resolution,
        "brightness_mean": q.brightness_mean,
        "is_too_dark": q.is_too_dark,
        "is_overexposed": q.is_overexposed,
        "contrast_range": q.contrast_range,
        "is_low_contrast": q.is_low_contrast,
        "boundary_valid": q.boundary_valid,
        "crop_edge_clipped": q.crop_edge_clipped,
        "overall_status": q.overall_status,
        "warnings": q.warnings,
    }


def _update_page_a4_output(
    page_db: PrintJobPage,
    dirs: Dict[str, Path],
    source_bgr: np.ndarray,
    *,
    rotation_deg: int = 0,
    update_preview: bool = True,
) -> dict:
    """
    Proportionally fit the processed document image onto a 300 DPI A4 canvas
    (2480 x 3508 px, pure white background, centered, Lanczos interpolation)
    and sync the adjusted preview thumbnail without double-rotating downstream PDFs.
    """
    fit = fit_image_to_a4_canvas(source_bgr, rotation_deg=rotation_deg)
    a4_path = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"
    save_a4_png(fit.image, a4_path, dpi=A4_DPI)

    if update_preview:
        adj_preview_path = (
            Path(page_db.adjusted_preview_path)
            if page_db.adjusted_preview_path
            else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")
        )
        _save_png(fit.image, adj_preview_path, max_dim=850)
        page_db.adjusted_preview_path = str(adj_preview_path)
        # Rotation is baked upright onto the 2480x3508 A4 raster so print/PDF never double-rotates
        page_db.user_rotation_deg = 0

    return {
        "width_px": fit.width_px,
        "height_px": fit.height_px,
        "dpi": fit.dpi,
        "width_mm": fit.width_mm,
        "height_mm": fit.height_mm,
        "content_width_px": fit.content_width_px,
        "content_height_px": fit.content_height_px,
        "x_offset_px": fit.x_offset_px,
        "y_offset_px": fit.y_offset_px,
        "scale_factor": fit.scale_factor,
        "rotation_deg": fit.rotation_deg,
    }


def _rebuild_adjusted_pdf(job: PrintJob, dirs: Dict[str, Path], state: dict) -> None:
    """
    Sync processed Stage 1 CV outputs (final 2480x3508 A4 fitted raster images for photos/scans,
    lossless vector preservation for digital PDFs) directly into `job.adjusted_pdf_path`.
    """
    if not job.working_pdf_path or not job.adjusted_pdf_path:
        return
    working_pdf = Path(job.working_pdf_path)
    adjusted_pdf = Path(job.adjusted_pdf_path)
    if not working_pdf.exists():
        return

    pages_by_num = {int(p["page_number"]): p for p in state.get("pages", [])}
    ordered_pages = sorted(job.pages, key=lambda p: p.display_order)
    inputs: List[PrintPageInput] = []

    for db_page in ordered_pages:
        p_meta = pages_by_num.get(db_page.page_number)
        a4_path = dirs["adj"] / f"cv_a4_p{db_page.page_number}.png"
        enh_path = dirs["adj"] / f"cv_enhanced_p{db_page.page_number}.png"
        chosen_img = a4_path if a4_path.exists() else enh_path
        use_raster = (
            bool(p_meta)
            and p_meta.get("source_type") != "digital_pdf"
            and p_meta.get("selected_output", "opencv") != "original"
            and chosen_img.exists()
        )
        inputs.append(
            PrintPageInput(
                page_number=db_page.page_number,
                user_rotation_deg=0,
                processed_image_path=chosen_img if use_raster else None,
            )
        )

    if not any(inp.processed_image_path is not None for inp in inputs):
        shutil.copy2(working_pdf, adjusted_pdf)
        return

    build_cv_print_ready_pdf(
        source_pdf_path=working_pdf,
        output_pdf_path=adjusted_pdf,
        pages=inputs,
        paper_size="A4",
        scaling="fit",
        orientation="auto",
        color_mode="color",
    )


def _process_single_page_stage1(
    page_db: PrintJobPage,
    working_pdf: Path,
    dirs: Dict[str, Path],
    *,
    is_digital_pdf: bool,
    enh_opts: EnhancementOptions,
    manual_corners_norm: Optional[List[List[float]]] = None,
    force_no_crop: bool = False,
    rotation_deg: int = 0,
) -> dict:
    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    edges_path = dirs["prev"] / f"cv_edges_p{page_db.page_number}.png"
    corners_path = dirs["prev"] / f"cv_corners_p{page_db.page_number}.png"
    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    enhanced_path = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    orig_preview_path = Path(page_db.original_preview_path) if page_db.original_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_orig.png")
    adj_preview_path = Path(page_db.adjusted_preview_path) if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")

    if raw_path.exists():
        raw_bgr = cv2.imread(str(raw_path), cv2.IMREAD_COLOR)
        if raw_bgr is None:
            raw_bgr, _ = _extract_source_bgr(working_pdf, page_db.page_number)
            _save_png(raw_bgr, raw_path)
    else:
        raw_bgr, detected_digital = _extract_source_bgr(working_pdf, page_db.page_number)
        if detected_digital:
            is_digital_pdf = True
        _save_png(raw_bgr, raw_path)

    if not orig_preview_path.exists():
        _save_png(raw_bgr, orig_preview_path, max_dim=850)

    if is_digital_pdf:
        # Never run destructive edge crop / perspective warp on native vector digital PDFs
        shutil.copy2(orig_preview_path, adj_preview_path)
        shutil.copy2(raw_path, cropped_path)
        shutil.copy2(raw_path, enhanced_path)
        quality = assess_document_quality(raw_bgr, is_digital_pdf=True)
        page_db.perspective_applied = False
        page_db.differs_from_original = page_db.auto_rotation_deg != 0
        page_db.processing_note = "Digital vector PDF preserved losslessly."
        return {
            "page_id": page_db.id,
            "page_number": page_db.page_number,
            "source_type": "digital_pdf",
            "edge_detected": True,
            "confidence": 1.0,
            "method": "digital_vector_pdf",
            "corners_norm": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            "needs_manual_adjustment": False,
            "reason": None,
            "cropped": False,
            "perspective_applied": False,
            "skew_angle_deg": 0.0,
            "enhancement": {
                "mode": "original",
                "brightness": 0,
                "contrast": 1.0,
                "denoise": False,
                "clahe": False,
                "sharpen": False,
                "normalize_background": False,
            },
            "differs_from_original": False,
            "quality": _quality_to_dict(quality),
            "notes": ["Digital PDF page: layout and vector text preserved without perspective warping."],
        }

    # Raster image or scanned PDF page -> full Stage 1 CV processing (edge/corner previews render lazily on request)
    maps = detect_document_edges(raw_bgr)

    if force_no_crop:
        c_res = CornerDetectionResult(
            detected=False,
            confidence=1.0,
            corners_norm=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            corners_px=[],
            method="original_un_cropped",
            needs_manual_adjustment=False,
            area_ratio=1.0,
        )
        crop_res_img = raw_bgr.copy()
        cropped_flag = False
        persp_flag = False
        skew = 0.0
        corners_norm = c_res.corners_norm
        conf = 1.0
        method = "original_un_cropped"
        needs_manual = False
        reason = None
        notes = ["Restored uncropped original geometry."]
    elif manual_corners_norm is not None:
        crop_res = crop_with_manual_corners(raw_bgr, manual_corners_norm)
        c_res = CornerDetectionResult(
            detected=True,
            confidence=1.0,
            corners_norm=crop_res.corners_norm,
            corners_px=crop_res.corners_px,
            method="manual_4corner",
            needs_manual_adjustment=False,
            area_ratio=1.0,
        )
        crop_res_img = crop_res.image
        cropped_flag = crop_res.cropped
        persp_flag = crop_res.perspective_applied
        skew = crop_res.skew_angle_deg
        corners_norm = crop_res.corners_norm
        conf = 1.0
        method = "manual_4corner"
        needs_manual = False
        reason = None
        notes = ["Applied manual 4-corner perspective crop."]
    else:
        c_res = detect_document_corners(raw_bgr, maps=maps)
        crop_res = auto_crop_document(raw_bgr, corner_result=c_res)
        crop_res_img = crop_res.image
        cropped_flag = crop_res.cropped
        persp_flag = crop_res.perspective_applied
        skew = crop_res.skew_angle_deg
        corners_norm = crop_res.corners_norm
        conf = crop_res.confidence
        method = c_res.method
        needs_manual = crop_res.needs_manual_adjustment
        reason = crop_res.reason
        notes = list(c_res.notes)

    if not cropped_flag and not persp_flag:
        shutil.copy2(raw_path, cropped_path)
    else:
        _save_png(crop_res_img, cropped_path)

    is_enh_modified = (
        enh_opts.mode != "original"
        or enh_opts.brightness != 0
        or abs(enh_opts.contrast - 1.0) >= 1e-3
        or enh_opts.denoise
    )
    opencv_path = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    if not is_enh_modified:
        enhanced_bgr = crop_res_img
        shutil.copy2(cropped_path, opencv_path)
        shutil.copy2(cropped_path, enhanced_path)
    else:
        enhanced_bgr = enhance_document_image(crop_res_img, enh_opts)
        _save_png(enhanced_bgr, opencv_path)
        shutil.copy2(opencv_path, enhanced_path)

    if force_no_crop:
        shutil.copy2(orig_preview_path, adj_preview_path)
        page_db.user_rotation_deg = 0
        a4_meta = _update_page_a4_output(page_db, dirs, enhanced_bgr, rotation_deg=0, update_preview=False)
        differs = False
    else:
        a4_meta = _update_page_a4_output(page_db, dirs, enhanced_bgr, rotation_deg=rotation_deg, update_preview=True)
        differs = True

    quality = assess_document_quality(enhanced_bgr, corner_result=c_res, cropped=cropped_flag, is_digital_pdf=False)

    page_db.perspective_applied = persp_flag
    page_db.skew_angle_deg = skew
    page_db.differs_from_original = differs
    page_db.original_preview_path = str(orig_preview_path)
    if quality.warnings:
        page_db.margin_warning = quality.warnings[0]
    page_db.processing_note = "; ".join(notes[:2]) if notes else "Fitted to A4 (2480×3508 @ 300 DPI)"

    return {
        "page_id": page_db.id,
        "page_number": page_db.page_number,
        "source_type": "scanned_pdf" if working_pdf.suffix.lower() == ".pdf" else "image",
        "edge_detected": c_res.detected,
        "confidence": conf,
        "method": method,
        "corners_norm": corners_norm,
        "needs_manual_adjustment": needs_manual,
        "reason": reason,
        "cropped": cropped_flag,
        "perspective_applied": persp_flag,
        "skew_angle_deg": skew,
        "rotation_deg": a4_meta["rotation_deg"],
        "a4_output": a4_meta,
        "enhancement": {
            "mode": enh_opts.mode,
            "brightness": enh_opts.brightness,
            "contrast": enh_opts.contrast,
            "denoise": enh_opts.denoise,
            "clahe": enh_opts.clahe,
            "sharpen": enh_opts.sharpen,
            "normalize_background": enh_opts.normalize_background,
        },
        "differs_from_original": differs,
        "selected_output": "original" if force_no_crop else "opencv",
        "docres": None,
        "quality": _quality_to_dict(quality),
        "notes": notes,
    }


def _init_or_load_job_cv_state(db: Session, session_id: str, job: PrintJob) -> dict:
    dirs = _cv_dirs(session_id, job)
    existing = _load_state(dirs["state_file"])
    if existing is not None:
        return existing

    with _job_lock(job.id):
        existing = _load_state(dirs["state_file"])
        if existing is not None:
            return existing

        t0 = time.perf_counter()
        if not job.working_pdf_path or not Path(job.working_pdf_path).exists():
            raise HTTPException(status_code=404, detail="Working document file unavailable.")

        working_pdf = Path(job.working_pdf_path)
        inspected = {p.page_number: p for p in inspect_pdf_pages(working_pdf)}
        ordered_pages = sorted(job.pages, key=lambda p: p.display_order)

        page_states = []
        for db_page in ordered_pages:
            pdf_info = inspected.get(db_page.page_number)
            is_digital = bool(pdf_info.is_digital_vector) if pdf_info else False
            default_opts = EnhancementOptions(mode="original" if is_digital else "color_enhanced")
            p_state = _process_single_page_stage1(
                db_page,
                working_pdf,
                dirs,
                is_digital_pdf=is_digital,
                enh_opts=default_opts,
            )
            page_states.append(p_state)

        any_differs = any(p.get("differs_from_original", False) for p in page_states)
        state = {
            "job_id": job.id,
            "stage": "stage1_opencv",
            "processing_time_ms": int(round((time.perf_counter() - t0) * 1000)),
            "pages": page_states,
        }
        _save_state(dirs["state_file"], state)
        _rebuild_adjusted_pdf(job, dirs, state)
        job.has_alignment_changes = any_differs
        job.use_adjusted_version = True
        db.commit()
        db.refresh(job)
        return state


# --- Routes ---

@router.get("/jobs/{job_id}")
def get_cv_job_state(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    state = _init_or_load_job_cv_state(db, session_id, job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/crop")
def update_page_crop(
    job_id: str,
    page_id: int,
    payload: CropAdjustRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")

    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)
    enh_raw = (existing_p or {}).get("enhancement", {})
    enh_opts = EnhancementOptions(
        mode=enh_raw.get("mode", "original"),
        brightness=int(enh_raw.get("brightness", 0)),
        contrast=float(enh_raw.get("contrast", 1.0)),
        denoise=bool(enh_raw.get("denoise", False)),
        clahe=bool(enh_raw.get("clahe", True)),
        sharpen=bool(enh_raw.get("sharpen", True)),
        normalize_background=bool(enh_raw.get("normalize_background", True)),
    )

    t0 = time.perf_counter()
    try:
        updated_p = _process_single_page_stage1(
            page_db,
            working_pdf,
            dirs,
            is_digital_pdf=(existing_p or {}).get("source_type") == "digital_pdf",
            enh_opts=enh_opts,
            manual_corners_norm=None if payload.auto else payload.corners_norm,
            rotation_deg=int((existing_p or {}).get("rotation_deg", 0)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    state["pages"] = [updated_p if p["page_id"] == page_id else p for p in state["pages"]]
    state["processing_time_ms"] = int(round((time.perf_counter() - t0) * 1000))
    _save_state(dirs["state_file"], state)
    _rebuild_adjusted_pdf(job, dirs, state)

    job.has_alignment_changes = any(p.get("differs_from_original", False) for p in state["pages"])
    job.use_adjusted_version = True
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/enhance")
def enhance_page(
    job_id: str,
    page_id: int,
    payload: EnhancePageRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)
    if not existing_p:
        raise HTTPException(status_code=404, detail="Page CV state not found.")

    if existing_p.get("source_type") == "digital_pdf":
        return {"job": serialize_job(job, db), "state": state}

    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    enhanced_path = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    adj_preview_path = Path(page_db.adjusted_preview_path) if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")

    base_bgr = cv2.imread(str(cropped_path), cv2.IMREAD_COLOR)
    if base_bgr is None:
        base_bgr, _ = _extract_source_bgr(Path(job.working_pdf_path or ""), page_db.page_number)
        _save_png(base_bgr, cropped_path)

    t0 = time.perf_counter()
    enh_opts = EnhancementOptions(
        mode=payload.mode,
        brightness=payload.brightness,
        contrast=payload.contrast,
        denoise=payload.denoise,
        clahe=payload.clahe,
        sharpen=payload.sharpen,
        normalize_background=payload.normalize_background,
    )
    enh_bgr = enhance_document_image(base_bgr, enh_opts)
    opencv_path = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    _save_png(enh_bgr, opencv_path)
    _save_png(enh_bgr, enhanced_path)
    rotation_deg = int(existing_p.get("rotation_deg", 0))
    a4_meta = _update_page_a4_output(page_db, dirs, enh_bgr, rotation_deg=rotation_deg, update_preview=True)

    is_enh_modified = (
        payload.mode != "original"
        or payload.brightness != 0
        or abs(payload.contrast - 1.0) >= 1e-3
        or payload.denoise
    )
    differs = bool(existing_p.get("cropped") or existing_p.get("perspective_applied") or is_enh_modified or rotation_deg != 0 or a4_meta)

    c_res = CornerDetectionResult(
        detected=bool(existing_p.get("edge_detected", True)),
        confidence=float(existing_p.get("confidence", 1.0)),
        corners_norm=existing_p.get("corners_norm", []),
        corners_px=[],
        method=str(existing_p.get("method", "existing")),
        needs_manual_adjustment=bool(existing_p.get("needs_manual_adjustment", False)),
        area_ratio=1.0,
    )
    quality = assess_document_quality(enh_bgr, corner_result=c_res, cropped=bool(existing_p.get("cropped")), is_digital_pdf=False)

    existing_p["enhancement"] = {
        "mode": payload.mode,
        "brightness": payload.brightness,
        "contrast": payload.contrast,
        "denoise": payload.denoise,
        "clahe": payload.clahe,
        "sharpen": payload.sharpen,
        "normalize_background": payload.normalize_background,
    }
    existing_p["selected_output"] = "opencv"
    existing_p["differs_from_original"] = differs
    existing_p["a4_output"] = a4_meta
    existing_p["quality"] = _quality_to_dict(quality)
    page_db.differs_from_original = differs
    if quality.warnings:
        page_db.margin_warning = quality.warnings[0]

    state["processing_time_ms"] = int(round((time.perf_counter() - t0) * 1000))
    _save_state(dirs["state_file"], state)
    _rebuild_adjusted_pdf(job, dirs, state)

    job.has_alignment_changes = any(p.get("differs_from_original", False) for p in state["pages"])
    job.use_adjusted_version = True
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/docres")
def run_docres_stage2(
    job_id: str,
    page_id: int,
    payload: DocResTaskRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)
    if not existing_p:
        raise HTTPException(status_code=404, detail="Page CV state not found.")
    if existing_p.get("source_type") == "digital_pdf":
        return {"job": serialize_job(job, db), "state": state}

    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    base_bgr = cv2.imread(str(cropped_path), cv2.IMREAD_COLOR)
    if base_bgr is None:
        base_bgr, _ = _extract_source_bgr(Path(job.working_pdf_path or ""), page_db.page_number)
        _save_png(base_bgr, cropped_path)

    t0 = time.perf_counter()
    res = run_docres_enhancement(base_bgr, task=payload.task)
    docres_path = dirs["adj"] / f"cv_docres_p{page_db.page_number}.png"
    _save_png(res.image, docres_path)

    existing_p["docres"] = {
        "task": res.task,
        "executed_engine": res.executed_engine,
        "fallback_used": res.fallback_used,
        "device": res.device,
        "notes": res.notes,
    }
    state["processing_time_ms"] = int(round((time.perf_counter() - t0) * 1000))
    _save_state(dirs["state_file"], state)
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/select-output")
def select_preferred_output(
    job_id: str,
    page_id: int,
    payload: SelectOutputRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)
    if not existing_p:
        raise HTTPException(status_code=404, detail="Page CV state not found.")

    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    opencv_path = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    docres_path = dirs["adj"] / f"cv_docres_p{page_db.page_number}.png"
    enhanced_path = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    adj_preview_path = Path(page_db.adjusted_preview_path) if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")

    if payload.choice == "original":
        src = raw_path
        differs = False
    elif payload.choice == "docres":
        if not docres_path.exists():
            raise HTTPException(status_code=400, detail="Run Stage 2 DocRes enhancement before selecting DocRes output.")
        src = docres_path
        differs = True
    else:
        src = opencv_path if opencv_path.exists() else (dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png")
        differs = bool(existing_p.get("cropped") or existing_p.get("perspective_applied") or existing_p.get("enhancement", {}).get("mode", "original") != "original")

    chosen_bgr = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if chosen_bgr is None:
        raise HTTPException(status_code=404, detail="Selected image variant unavailable.")

    _save_png(chosen_bgr, enhanced_path)
    rotation_deg = 0 if payload.choice == "original" else int(existing_p.get("rotation_deg", 0))
    if payload.choice == "original":
        _save_png(chosen_bgr, adj_preview_path, max_dim=850)
        a4_meta = _update_page_a4_output(page_db, dirs, chosen_bgr, rotation_deg=0, update_preview=False)
    else:
        a4_meta = _update_page_a4_output(page_db, dirs, chosen_bgr, rotation_deg=rotation_deg, update_preview=True)
        differs = True

    c_res = CornerDetectionResult(
        detected=bool(existing_p.get("edge_detected", True)),
        confidence=float(existing_p.get("confidence", 1.0)),
        corners_norm=existing_p.get("corners_norm", []),
        corners_px=[],
        method=str(existing_p.get("method", "existing")),
        needs_manual_adjustment=bool(existing_p.get("needs_manual_adjustment", False)),
        area_ratio=1.0,
    )
    quality = assess_document_quality(chosen_bgr, corner_result=c_res, cropped=(payload.choice != "original" and bool(existing_p.get("cropped"))), is_digital_pdf=(existing_p.get("source_type") == "digital_pdf"))

    existing_p["selected_output"] = payload.choice
    existing_p["differs_from_original"] = differs
    existing_p["rotation_deg"] = rotation_deg
    existing_p["a4_output"] = a4_meta
    existing_p["quality"] = _quality_to_dict(quality)
    page_db.differs_from_original = differs
    page_db.processing_note = f"Selected output: {payload.choice}"

    _save_state(dirs["state_file"], state)
    _rebuild_adjusted_pdf(job, dirs, state)
    job.has_alignment_changes = any(p.get("differs_from_original", False) for p in state["pages"])
    job.use_adjusted_version = job.has_alignment_changes or payload.choice != "original"
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/rotate")
def rotate_cv_page(
    job_id: str,
    page_id: int,
    payload: RotatePageRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)
    if not existing_p:
        raise HTTPException(status_code=404, detail="Page CV state not found.")

    if existing_p.get("source_type") == "digital_pdf":
        page_db.user_rotation_deg = (page_db.user_rotation_deg + payload.delta_degrees) % 360
        db.commit()
        db.refresh(job)
        return {"job": serialize_job(job, db), "state": state}

    enh_file = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    crop_file = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    raw_file = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    src_file = next((p for p in (enh_file, crop_file, raw_file) if p.exists()), None)
    if src_file is None:
        raise HTTPException(status_code=404, detail="Processed document image unavailable.")

    src_bgr = cv2.imread(str(src_file), cv2.IMREAD_COLOR)
    if src_bgr is None:
        raise HTTPException(status_code=404, detail="Processed document image unreadable.")

    new_rot = (int(existing_p.get("rotation_deg", 0)) + payload.delta_degrees) % 360
    a4_meta = _update_page_a4_output(page_db, dirs, src_bgr, rotation_deg=new_rot, update_preview=True)
    existing_p["rotation_deg"] = new_rot
    existing_p["a4_output"] = a4_meta
    if existing_p.get("selected_output") == "original":
        existing_p["selected_output"] = "opencv"
    existing_p["differs_from_original"] = True
    page_db.differs_from_original = True
    page_db.processing_note = f"Rotated {new_rot}° and fitted to A4 (2480×3508 @ 300 DPI)"

    _save_state(dirs["state_file"], state)
    _rebuild_adjusted_pdf(job, dirs, state)
    job.has_alignment_changes = any(p.get("differs_from_original", False) for p in state["pages"])
    job.use_adjusted_version = True
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/reset")
def reset_page_to_original(
    job_id: str,
    page_id: int,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_id), None)

    updated_p = _process_single_page_stage1(
        page_db,
        working_pdf,
        dirs,
        is_digital_pdf=(existing_p or {}).get("source_type") == "digital_pdf",
        enh_opts=EnhancementOptions(mode="original"),
        force_no_crop=True,
    )
    state["pages"] = [updated_p if p["page_id"] == page_id else p for p in state["pages"]]
    _save_state(dirs["state_file"], state)
    _rebuild_adjusted_pdf(job, dirs, state)

    job.has_alignment_changes = any(p.get("differs_from_original", False) for p in state["pages"])
    job.use_adjusted_version = job.has_alignment_changes
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.get("/docres/status")
def get_docres_status():
    caps = probe_docres_capabilities()
    return {
        "available": caps.available,
        "torch_available": caps.torch_available,
        "device": caps.device,
        "repo_present": caps.repo_present,
        "docres_weights_present": caps.docres_weights_present,
        "mbd_weights_present": caps.mbd_weights_present,
        "sufficient_memory": caps.sufficient_memory,
        "available_ram_gb": caps.available_ram_gb,
        "repo_dir": caps.repo_dir,
        "weights_dir": caps.weights_dir,
        "supported_tasks": caps.supported_tasks,
        "fallback_mode": caps.fallback_mode,
        "reason": caps.reason,
    }


@router.get("/jobs/{job_id}/pages/{page_id}/image")
def get_cv_page_image(
    job_id: str,
    page_id: int,
    kind: Literal["raw", "corners", "edges", "cropped", "enhanced", "opencv", "docres", "a4", "original"] = Query(default="enhanced"),
    display: bool = Query(default=False),
    download: bool = Query(default=False),
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)

    raw_file = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    opencv_file = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    enh_file = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    a4_file = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"
    path_map = {
        "raw": raw_file,
        "original": Path(page_db.original_preview_path or "") if page_db.original_preview_path else raw_file,
        "corners": dirs["prev"] / f"cv_corners_p{page_db.page_number}.png",
        "edges": dirs["prev"] / f"cv_edges_p{page_db.page_number}.png",
        "cropped": dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png",
        "enhanced": enh_file,
        "opencv": opencv_file if opencv_file.exists() else enh_file,
        "docres": dirs["adj"] / f"cv_docres_p{page_db.page_number}.png",
        "a4": a4_file if a4_file.exists() else enh_file,
    }
    target = path_map[kind]

    # Lazily generate edge or corner overlays only when requested
    if not target.exists() and kind in ("edges", "corners") and raw_file.exists():
        raw_bgr = cv2.imread(str(raw_file), cv2.IMREAD_COLOR)
        if raw_bgr is not None:
            if kind == "edges":
                maps = detect_document_edges(raw_bgr)
                _save_png(render_edge_overlay(raw_bgr, maps), target, max_dim=850)
            else:
                p_meta = next((p for p in state.get("pages", []) if p.get("page_id") == page_id), {})
                corners = p_meta.get("corners_norm", [[0, 0], [1, 0], [1, 1], [0, 1]])
                conf = float(p_meta.get("confidence", 1.0))
                _save_png(render_corner_overlay(raw_bgr, corners, conf, max_dim=850), target, max_dim=850)

    if not target.exists():
        if not raw_file.exists():
            raise HTTPException(status_code=404, detail=f"CV image '{kind}' unavailable.")
        target = raw_file

    # Serve fast 850px display preview for browser UI without downscaling full-res 2480x3508 print master
    if display and not download and kind in ("raw", "cropped", "enhanced", "opencv", "docres", "a4"):
        disp_target = target.with_suffix(".disp.png")
        if not disp_target.exists() or disp_target.stat().st_mtime < target.stat().st_mtime:
            bgr = cv2.imread(str(target), cv2.IMREAD_COLOR)
            if bgr is not None and max(bgr.shape[:2]) > 850:
                _save_png(bgr, disp_target, max_dim=850)
                target = disp_target
        else:
            target = disp_target

    headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    if download:
        stem = Path(job.original_filename or job.id).stem
        headers["Content-Disposition"] = f'attachment; filename="{stem}_p{page_db.page_number}_{kind}_A4.png"'

    return FileResponse(
        path=str(target),
        media_type="image/png",
        headers=headers,
    )


@router.get("/jobs/{job_id}/final-print.pdf")
def download_cv_final_print_pdf(
    job_id: str,
    download: bool = Query(default=False),
    paper_size: Optional[str] = Query(default=None),
    color_mode: Optional[str] = Query(default=None),
    orientation: Optional[str] = Query(default=None),
    scaling: Optional[str] = Query(default=None),
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    state = _init_or_load_job_cv_state(db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")
    if not working_pdf.exists():
        raise HTTPException(status_code=404, detail="Working document unavailable.")

    pages_by_num = {int(p["page_number"]): p for p in state.get("pages", [])}
    selected = [
        p for p in sorted(job.pages, key=lambda item: item.display_order) if p.is_selected
    ]
    if not selected:
        raise HTTPException(status_code=400, detail="At least one page must be selected.")

    inputs: List[PrintPageInput] = []
    for db_p in selected:
        p_meta = pages_by_num.get(db_p.page_number)
        a4_path = dirs["adj"] / f"cv_a4_p{db_p.page_number}.png"
        enh_path = dirs["adj"] / f"cv_enhanced_p{db_p.page_number}.png"
        chosen_img = a4_path if a4_path.exists() else enh_path
        use_raster = (
            job.use_adjusted_version
            and bool(p_meta)
            and p_meta.get("source_type") != "digital_pdf"
            and p_meta.get("selected_output", "opencv") != "original"
            and chosen_img.exists()
        )
        inputs.append(
            PrintPageInput(
                page_number=db_p.page_number,
                user_rotation_deg=0 if (use_raster and a4_path.exists()) else db_p.user_rotation_deg,
                processed_image_path=chosen_img if use_raster else None,
            )
        )

    out_pdf = session_manager.get_session_dir(session_id) / "print_ready" / f"{job.id}_cv_final.pdf"
    build_cv_print_ready_pdf(
        source_pdf_path=working_pdf,
        output_pdf_path=out_pdf,
        pages=inputs,
        paper_size=paper_size or job.paper_size,
        scaling=scaling or job.scaling,
        orientation=orientation or job.orientation,
        color_mode=color_mode or job.color_mode,
    )

    headers = {"Cache-Control": "no-store"}
    if download:
        stem = Path(job.original_filename or job.id).stem
        headers["Content-Disposition"] = f'attachment; filename="{stem}_print_ready.pdf"'

    return FileResponse(path=str(out_pdf), media_type="application/pdf", headers=headers)
