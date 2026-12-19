from __future__ import annotations

import asyncio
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
from app.services.cv_pipeline.a4_fitter import (
    A4_DPI,
    fit_image_to_paper_canvas,
    save_a4_png,
)
from app.services.cv_pipeline.auto_crop import auto_crop_document, crop_with_manual_corners
from app.services.cv_pipeline.cache import compute_image_fingerprint, cv_crop_cache
from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.docres_service import (
    DocResTask,
    probe_docres_capabilities,
    run_docres_enhancement,
)
from app.services.cv_pipeline.document_classifier import classify_uploaded_page
from app.services.cv_pipeline.edge_detection import detect_document_edges, render_edge_overlay
from app.services.cv_pipeline.image_enhancement import (
    EnhancementMode,
    EnhancementOptions,
    enhance_document_image,
    has_active_enhancement,
)
from app.services.cv_pipeline.pdf_processing import inspect_pdf_pages, render_pdf_page_image
from app.services.cv_pipeline.perspective_correction import render_corner_overlay
from app.services.cv_pipeline.print_ready_generator import PrintPageInput, build_cv_print_ready_pdf
from app.services.cv_pipeline.quality_detection import QualityReport, assess_document_quality
from app.services.session_service import require_kiosk_session, session_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/cv", tags=["cv-processing"])

_LOCKS_GUARD = threading.Lock()
_JOB_LOCKS: Dict[str, threading.Lock] = {}

PaperTargetSize = Literal["original", "A4", "A3", "A5", "Letter", "Legal", "custom"]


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
    perspective_correction: bool = True
    paper_size: PaperTargetSize = "original"
    custom_width_mm: Optional[float] = Field(default=None, ge=40, le=1200)
    custom_height_mm: Optional[float] = Field(default=None, ge=40, le=1600)


class EnhancePageRequest(BaseModel):
    enabled: Optional[bool] = None
    mode: EnhancementMode = "original"
    brightness: int = Field(default=0, ge=-80, le=80)
    contrast: float = Field(default=1.0, ge=0.5, le=2.0)
    sharpness: float = Field(default=0.0, ge=0.0, le=2.0)
    denoise: bool = False
    grayscale: bool = False
    document_clarity: bool = False
    clahe: Optional[bool] = None
    sharpen: Optional[bool] = None
    normalize_background: Optional[bool] = None


class ProcessPageRequest(BaseModel):
    processing_mode: Optional[Literal["original", "ai"]] = None
    edge_detection: Optional[bool] = None
    auto_crop: Optional[bool] = None
    perspective_correction: Optional[bool] = None
    manual_crop: Optional[bool] = None
    corners_norm: Optional[List[List[float]]] = Field(default=None, min_length=4, max_length=4)
    rotation_deg: Optional[int] = None
    paper_size: Optional[PaperTargetSize] = None
    custom_width_mm: Optional[float] = Field(default=None, ge=40, le=1200)
    custom_height_mm: Optional[float] = Field(default=None, ge=40, le=1600)
    enhancement_enabled: Optional[bool] = None
    enhancement: Optional[EnhancePageRequest] = None
    apply_to_print: Optional[bool] = None
    preview_only: bool = False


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


def _enh_dict_from_opts(opts: EnhancementOptions, enabled: bool) -> dict:
    return {
        "enabled": enabled,
        "mode": opts.mode,
        "brightness": opts.brightness,
        "contrast": opts.contrast,
        "sharpness": opts.sharpness,
        "denoise": opts.denoise,
        "grayscale": opts.grayscale,
        "document_clarity": opts.document_clarity,
        "clahe": bool(opts.clahe),
        "sharpen": bool(opts.sharpen),
        "normalize_background": bool(opts.normalize_background),
    }


def _opts_from_dict(raw: dict, enabled_override: Optional[bool] = None) -> tuple[EnhancementOptions, bool]:
    enabled = bool(raw.get("enabled", False)) if enabled_override is None else bool(enabled_override)
    if not enabled:
        return EnhancementOptions(mode="original"), False
    opts = EnhancementOptions(
        mode=raw.get("mode", "original"),
        brightness=int(raw.get("brightness", 0)),
        contrast=float(raw.get("contrast", 1.0)),
        sharpness=float(raw.get("sharpness", 0.0)),
        denoise=bool(raw.get("denoise", False)),
        grayscale=bool(raw.get("grayscale", False)),
        document_clarity=bool(raw.get("document_clarity", False)),
        clahe=raw.get("clahe"),
        sharpen=raw.get("sharpen"),
        normalize_background=raw.get("normalize_background"),
    )
    return opts, True


def _default_options_dict() -> dict:
    return {
        "edge_detection": False,
        "auto_crop": False,
        "perspective_correction": False,
        "manual_crop": False,
        "enhancement_enabled": False,
    }


def _fit_page_output(
    page_db: PrintJobPage,
    dirs: Dict[str, Path],
    source_bgr: np.ndarray,
    *,
    paper_size: PaperTargetSize = "original",
    custom_width_mm: Optional[float] = None,
    custom_height_mm: Optional[float] = None,
    rotation_deg: int = 0,
    update_preview: bool = True,
) -> dict:
    """
    Rotate and optionally fit processed image onto target paper dimensions
    (original proportions, A4, A3, A5, Letter, Legal, or custom mm) without distortion.
    """
    fit = fit_image_to_paper_canvas(
        source_bgr,
        paper_size=paper_size,
        custom_width_mm=custom_width_mm,
        custom_height_mm=custom_height_mm,
        dpi=A4_DPI,
        rotation_deg=rotation_deg,
    )
    fitted_path = dirs["adj"] / f"cv_fitted_p{page_db.page_number}.png"
    save_a4_png(fit.image, fitted_path, dpi=fit.dpi)

    a4_path = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"
    if paper_size == "A4":
        shutil.copy2(fitted_path, a4_path)
    elif a4_path.exists():
        a4_path.unlink(missing_ok=True)

    if update_preview:
        adj_preview_path = (
            Path(page_db.adjusted_preview_path)
            if page_db.adjusted_preview_path
            else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")
        )
        _save_png(fit.image, adj_preview_path, max_dim=850)
        page_db.adjusted_preview_path = str(adj_preview_path)
        page_db.user_rotation_deg = 0

    return {
        "paper_size": fit.paper_size,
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
    Sync processed outputs into `job.adjusted_pdf_path`.
    Pages left as 'original' or marked digital_pdf are preserved verbatim from `working_pdf_path`.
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
        fitted_path = dirs["adj"] / f"cv_fitted_p{db_page.page_number}.png"
        a4_path = dirs["adj"] / f"cv_a4_p{db_page.page_number}.png"
        enh_path = dirs["adj"] / f"cv_enhanced_p{db_page.page_number}.png"
        chosen_img = next((p for p in (fitted_path, a4_path, enh_path) if p.exists()), enh_path)
        use_raster = (
            bool(p_meta)
            and p_meta.get("source_type") != "digital_pdf"
            and p_meta.get("selected_output", "original") != "original"
            and bool(p_meta.get("differs_from_original", False))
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
        if not adjusted_pdf.exists() or adjusted_pdf.stat().st_size != working_pdf.stat().st_size:
            shutil.copy2(working_pdf, adjusted_pdf)
        return

    build_cv_print_ready_pdf(
        source_pdf_path=working_pdf,
        output_pdf_path=adjusted_pdf,
        pages=inputs,
        paper_size=job.paper_size or "A4",
        scaling=job.scaling or "fit",
        orientation=job.orientation or "auto",
        color_mode="color",
    )


def _build_lazy_placeholder_page(job: PrintJob, page_db: PrintJobPage, is_digital_pdf: bool) -> dict:
    """Fast metadata-only state for pages 2..N of a multi-page PDF until actually opened."""
    is_pdf_upload = (job.file_extension or "").lower() == "pdf" or is_digital_pdf
    doc_type = "well_defined_pdf" if is_digital_pdf else ("scanned_pdf" if is_pdf_upload else "image")
    label = "Well-Defined PDF" if is_digital_pdf else ("Scanned PDF" if is_pdf_upload else "Document")
    desc = (
        "Native vector PDF detected. Original layout, fonts, and page dimensions are preserved."
        if is_digital_pdf
        else "PDF containing scanned/raster page image(s). Kept unchanged by default; AI scanning tools are optional."
    )
    return {
        "page_id": page_db.id,
        "page_number": page_db.page_number,
        "lazy_initialized": False,
        "source_type": "digital_pdf" if is_digital_pdf else ("scanned_pdf" if is_pdf_upload else "image"),
        "processing_mode": "original",
        "classification": {
            "document_type": doc_type,
            "label": label,
            "confidence": 0.95 if is_digital_pdf else 0.88,
            "recommended_mode": "original",
            "description": desc,
            "is_digital_pdf": is_digital_pdf,
            "hints": [],
        },
        "options": _default_options_dict(),
        "paper_size": "original",
        "custom_width_mm": None,
        "custom_height_mm": None,
        "edge_detected": False,
        "confidence": 1.0 if is_digital_pdf else 0.0,
        "method": "digital_vector_pdf" if is_digital_pdf else "original",
        "corners_norm": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        "needs_manual_adjustment": False,
        "reason": None,
        "cropped": False,
        "perspective_applied": False,
        "skew_angle_deg": 0.0,
        "rotation_deg": 0,
        "a4_output": None,
        "enhancement": _enh_dict_from_opts(EnhancementOptions(mode="original"), enabled=False),
        "differs_from_original": False,
        "preview_stale": False,
        "selected_output": "original",
        "docres": None,
        "quality": {
            "blur_variance": 999.0 if is_digital_pdf else 120.0,
            "is_blurry": False,
            "width_px": 0,
            "height_px": 0,
            "estimated_dpi": 300 if is_digital_pdf else 150,
            "is_low_resolution": False,
            "brightness_mean": 230.0,
            "is_too_dark": False,
            "is_overexposed": False,
            "contrast_range": 200.0,
            "is_low_contrast": False,
            "boundary_valid": True,
            "crop_edge_clipped": False,
            "overall_status": "good",
            "warnings": [],
        },
        "notes": [desc],
    }


def _analyze_single_page_initial(
    job: PrintJob,
    page_db: PrintJobPage,
    working_pdf: Path,
    dirs: Dict[str, Path],
    *,
    is_digital_pdf: bool,
) -> dict:
    """
    Fast Stage 1 non-destructive inspection ONLY.
    - Generates/reuses 850px preview without redundant PNG copies.
    - Classifies document type (cached edge/corner maps are preserved in LRU cache).
    - Never crops, warps, rotates, or enhances automatically.
    """
    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    orig_preview_path = Path(page_db.original_preview_path) if page_db.original_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_orig.png")
    adj_preview_path = Path(page_db.adjusted_preview_path) if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")

    raw_bgr, detected_digital = _extract_source_bgr(working_pdf, page_db.page_number)
    if detected_digital:
        is_digital_pdf = True

    if not raw_path.exists():
        _save_png(raw_bgr, raw_path)
    if not orig_preview_path.exists():
        _save_png(raw_bgr, orig_preview_path, max_dim=850)

    is_pdf_upload = (job.file_extension or "").lower() == "pdf" or is_digital_pdf
    cls = classify_uploaded_page(
        raw_bgr,
        is_pdf=is_pdf_upload,
        is_digital_pdf=is_digital_pdf,
    )
    quality = assess_document_quality(raw_bgr, is_digital_pdf=is_digital_pdf)

    page_db.perspective_applied = False
    page_db.skew_angle_deg = 0.0
    page_db.differs_from_original = False
    page_db.original_preview_path = str(orig_preview_path)
    page_db.adjusted_preview_path = str(adj_preview_path)
    page_db.processing_note = f"{cls.label} — Original preserved (no AI processing applied)"

    return {
        "page_id": page_db.id,
        "page_number": page_db.page_number,
        "lazy_initialized": True,
        "source_type": "digital_pdf" if is_digital_pdf else ("scanned_pdf" if is_pdf_upload else "image"),
        "processing_mode": "original",
        "classification": {
            "document_type": cls.document_type,
            "label": cls.label,
            "confidence": cls.confidence,
            "recommended_mode": cls.recommended_mode,
            "description": cls.description,
            "is_digital_pdf": cls.is_digital_pdf,
            "hints": cls.hints,
        },
        "options": _default_options_dict(),
        "paper_size": "original",
        "custom_width_mm": None,
        "custom_height_mm": None,
        "edge_detected": False,
        "confidence": 1.0 if is_digital_pdf else 0.0,
        "method": "digital_vector_pdf" if is_digital_pdf else "original",
        "corners_norm": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        "needs_manual_adjustment": False,
        "reason": None,
        "cropped": False,
        "perspective_applied": False,
        "skew_angle_deg": 0.0,
        "rotation_deg": 0,
        "a4_output": None,
        "enhancement": _enh_dict_from_opts(EnhancementOptions(mode="original"), enabled=False),
        "differs_from_original": False,
        "preview_stale": False,
        "selected_output": "original",
        "docres": None,
        "quality": _quality_to_dict(quality),
        "notes": [cls.description],
    }


def _ensure_page_initialized(job: PrintJob, page_db: PrintJobPage, dirs: Dict[str, Path], state: dict) -> dict:
    existing_p = next((p for p in state["pages"] if p["page_id"] == page_db.id), None)
    if existing_p and existing_p.get("lazy_initialized", True):
        return existing_p
    working_pdf = Path(job.working_pdf_path or "")
    is_dig = bool(existing_p and existing_p.get("source_type") == "digital_pdf")
    full_p = _analyze_single_page_initial(job, page_db, working_pdf, dirs, is_digital_pdf=is_dig)
    state["pages"] = [full_p if p["page_id"] == page_db.id else p for p in state["pages"]]
    _save_state(dirs["state_file"], state)
    return full_p


def _execute_user_controlled_page(
    page_db: PrintJobPage,
    working_pdf: Path,
    dirs: Dict[str, Path],
    existing_p: dict,
    *,
    processing_mode: Literal["original", "ai"],
    options: dict,
    manual_corners_norm: Optional[List[List[float]]],
    rotation_deg: int,
    paper_size: PaperTargetSize,
    custom_width_mm: Optional[float],
    custom_height_mm: Optional[float],
    enh_opts: EnhancementOptions,
    enhancement_enabled: bool,
    preview_only: bool = False,
) -> dict:
    """
    Two-stage user-controlled CV execution:
    - `preview_only=True`: Stage 1 Instant Preview on <=850px copy (~10-25ms, no A4 PNG / PDF write).
    - `preview_only=False`: Stage 2 Final Processing at full original resolution, with LRU caching
      for edge maps, corners, and cropped rasters so repeated adjustments never duplicate work.
    """
    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    enhanced_path = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    opencv_path = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    fitted_path = dirs["adj"] / f"cv_fitted_p{page_db.page_number}.png"
    a4_path = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"
    orig_preview_path = Path(page_db.original_preview_path) if page_db.original_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_orig.png")
    adj_preview_path = Path(page_db.adjusted_preview_path) if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")

    is_digital = existing_p.get("source_type") == "digital_pdf"
    cls_meta = existing_p.get("classification", {})

    # Load fast 850px preview source when preview_only=True, or full-res raw_bgr for Stage 2
    if preview_only and orig_preview_path.exists():
        work_bgr = cv2.imread(str(orig_preview_path), cv2.IMREAD_COLOR)
    else:
        work_bgr = cv2.imread(str(raw_path), cv2.IMREAD_COLOR) if raw_path.exists() else None

    if work_bgr is None:
        raw_bgr, _ = _extract_source_bgr(working_pdf, page_db.page_number)
        _save_png(raw_bgr, raw_path)
        if not orig_preview_path.exists():
            _save_png(raw_bgr, orig_preview_path, max_dim=850)
        work_bgr = cv2.imread(str(orig_preview_path), cv2.IMREAD_COLOR) if preview_only else raw_bgr

    if is_digital:
        page_db.perspective_applied = False
        page_db.user_rotation_deg = rotation_deg % 360
        page_db.differs_from_original = (rotation_deg % 360) != 0
        page_db.processing_note = (
            f"Digital PDF rotated {rotation_deg % 360}° (vector preserved)."
            if (rotation_deg % 360) != 0
            else "Digital vector PDF preserved losslessly."
        )
        updated = dict(existing_p)
        updated["lazy_initialized"] = True
        updated["processing_mode"] = processing_mode
        updated["rotation_deg"] = rotation_deg % 360
        updated["differs_from_original"] = page_db.differs_from_original
        updated["preview_stale"] = False
        updated["selected_output"] = "opencv" if page_db.differs_from_original else "original"
        return updated

    # Option 1: Original Document -> restore untouched state immediately
    if processing_mode == "original":
        if orig_preview_path.exists():
            shutil.copy2(orig_preview_path, adj_preview_path)
        for p_del in (cropped_path, opencv_path, enhanced_path, fitted_path, a4_path):
            p_del.unlink(missing_ok=True)
        quality = assess_document_quality(work_bgr, is_digital_pdf=False)

        page_db.perspective_applied = False
        page_db.skew_angle_deg = 0.0
        page_db.user_rotation_deg = 0
        page_db.differs_from_original = False
        page_db.processing_note = "Original Document mode — untouched original preserved."

        return {
            "page_id": page_db.id,
            "page_number": page_db.page_number,
            "lazy_initialized": True,
            "source_type": existing_p.get("source_type", "image"),
            "processing_mode": "original",
            "classification": cls_meta,
            "options": _default_options_dict(),
            "paper_size": "original",
            "custom_width_mm": None,
            "custom_height_mm": None,
            "edge_detected": False,
            "confidence": 0.0,
            "method": "original",
            "corners_norm": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            "needs_manual_adjustment": False,
            "reason": None,
            "cropped": False,
            "perspective_applied": False,
            "skew_angle_deg": 0.0,
            "rotation_deg": 0,
            "a4_output": None,
            "enhancement": _enh_dict_from_opts(EnhancementOptions(mode="original"), enabled=False),
            "differs_from_original": False,
            "preview_stale": False,
            "selected_output": "original",
            "docres": existing_p.get("docres"),
            "quality": _quality_to_dict(quality),
            "notes": ["Original Document mode active; zero AI modifications applied."],
        }

    # Option 2: AI Document Processing — independent cached stages
    opt_edge = bool(options.get("edge_detection", False))
    opt_auto_crop = bool(options.get("auto_crop", False))
    opt_persp = bool(options.get("perspective_correction", False))
    opt_manual = bool(options.get("manual_crop", False))

    work_fp = compute_image_fingerprint(work_bgr)
    corners_key = tuple(tuple(round(float(v), 4) for v in pt) for pt in (manual_corners_norm or []))
    crop_cache_key = (work_fp, opt_edge, opt_auto_crop, opt_persp, opt_manual, corners_key)

    notes: List[str] = []
    c_res: Optional[CornerDetectionResult] = None
    corners_norm = existing_p.get("corners_norm", [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    conf = float(existing_p.get("confidence", 0.0))
    method = str(existing_p.get("method", "original"))
    edge_detected = bool(existing_p.get("edge_detected", False))
    needs_manual = False
    reason: Optional[str] = None
    cropped_flag = False
    persp_flag = False
    skew = 0.0

    cached_crop = cv_crop_cache.get(crop_cache_key)
    if cached_crop is not None:
        crop_res_img, c_res, cropped_flag, persp_flag, skew, corners_norm, conf, edge_detected, method, needs_manual, reason, notes = cached_crop
        notes = list(notes)
    else:
        crop_res_img = work_bgr
        if opt_manual and manual_corners_norm is not None:
            crop_res = crop_with_manual_corners(
                work_bgr,
                manual_corners_norm,
                perspective_correction=opt_persp,
            )
            crop_res_img = crop_res.image
            cropped_flag = crop_res.cropped
            persp_flag = crop_res.perspective_applied
            skew = crop_res.skew_angle_deg
            corners_norm = crop_res.corners_norm
            conf = 1.0
            edge_detected = True
            method = "manual_4corner" if opt_persp else "manual_bbox_crop"
            needs_manual = False
            c_res = CornerDetectionResult(
                detected=True,
                confidence=1.0,
                corners_norm=corners_norm,
                corners_px=crop_res.corners_px,
                method=method,
                needs_manual_adjustment=False,
                area_ratio=1.0,
            )
            notes.append("Applied manual 4-corner crop" + (" with perspective correction." if opt_persp else "."))
        elif opt_edge or opt_auto_crop or opt_persp:
            maps = detect_document_edges(work_bgr)
            c_res = detect_document_corners(work_bgr, maps=maps)
            edge_detected = c_res.detected
            conf = c_res.confidence
            corners_norm = c_res.corners_norm
            method = c_res.method

            if not preview_only:
                (dirs["prev"] / f"cv_edges_p{page_db.page_number}.png").unlink(missing_ok=True)
                (dirs["prev"] / f"cv_corners_p{page_db.page_number}.png").unlink(missing_ok=True)

            if opt_auto_crop or opt_persp:
                crop_res = auto_crop_document(
                    work_bgr,
                    corner_result=c_res,
                    confidence_threshold=0.55,
                    perspective_correction=opt_persp,
                )
                crop_res_img = crop_res.image
                cropped_flag = crop_res.cropped
                persp_flag = crop_res.perspective_applied
                skew = crop_res.skew_angle_deg
                needs_manual = crop_res.needs_manual_adjustment
                reason = crop_res.reason
                if not cropped_flag and needs_manual:
                    notes.append(reason or "Low boundary confidence — original image kept; please adjust corners manually.")
                elif cropped_flag:
                    notes.append(
                        f"Cropped to detected boundaries ({round(conf * 100)}% confidence)"
                        + (" with perspective correction." if persp_flag else " without perspective warp.")
                    )
                else:
                    notes.extend(c_res.notes)
            else:
                needs_manual = (not c_res.detected) or c_res.needs_manual_adjustment
                reason = c_res.reason
                if c_res.detected:
                    notes.append(f"Detected 4 document corners ({round(conf * 100)}% confidence). Cropping is off.")
                else:
                    notes.append(reason or "Low boundary confidence — adjust corners manually or enable Manual Crop.")
        else:
            notes.append("No cropping applied; full original frame retained.")

        cv_crop_cache.put(
            crop_cache_key,
            (crop_res_img, c_res, cropped_flag, persp_flag, skew, corners_norm, conf, edge_detected, method, needs_manual, reason, list(notes)),
        )

    is_enh_modified = enhancement_enabled and has_active_enhancement(enh_opts)
    enhanced_bgr = enhance_document_image(crop_res_img, enh_opts) if is_enh_modified else crop_res_img
    if is_enh_modified:
        notes.append("Applied user-selected image enhancement.")

    rot_norm = rotation_deg % 360
    has_paper_fit = paper_size != "original"
    differs = bool(cropped_flag or persp_flag or is_enh_modified or rot_norm != 0 or has_paper_fit)

    # STAGE 1: Fast interactive preview only (skip full-res PNGs, A4 canvas, and PDF rebuild)
    if preview_only:
        preview_out = enhanced_bgr
        if has_paper_fit or rot_norm != 0:
            fit_prev = fit_image_to_paper_canvas(
                enhanced_bgr,
                paper_size=paper_size,
                custom_width_mm=custom_width_mm,
                custom_height_mm=custom_height_mm,
                dpi=96,
                rotation_deg=rot_norm,
            )
            preview_out = fit_prev.image
        _save_png(preview_out, adj_preview_path, max_dim=850)
        page_db.adjusted_preview_path = str(adj_preview_path)
        page_db.perspective_applied = persp_flag
        page_db.skew_angle_deg = skew
        page_db.differs_from_original = differs
        page_db.processing_note = "; ".join(notes[:2]) if notes else "Live preview updated"
        quality = assess_document_quality(enhanced_bgr, corner_result=c_res, cropped=cropped_flag, is_digital_pdf=False)
        return {
            "page_id": page_db.id,
            "page_number": page_db.page_number,
            "lazy_initialized": True,
            "source_type": existing_p.get("source_type", "image"),
            "processing_mode": "ai",
            "classification": cls_meta,
            "options": {
                "edge_detection": opt_edge,
                "auto_crop": opt_auto_crop,
                "perspective_correction": opt_persp,
                "manual_crop": opt_manual,
                "enhancement_enabled": enhancement_enabled,
            },
            "paper_size": paper_size,
            "custom_width_mm": custom_width_mm,
            "custom_height_mm": custom_height_mm,
            "edge_detected": edge_detected,
            "confidence": conf,
            "method": method,
            "corners_norm": corners_norm,
            "needs_manual_adjustment": needs_manual,
            "reason": reason,
            "cropped": cropped_flag,
            "perspective_applied": persp_flag,
            "skew_angle_deg": skew,
            "rotation_deg": rot_norm,
            "a4_output": existing_p.get("a4_output"),
            "enhancement": _enh_dict_from_opts(enh_opts, enabled=enhancement_enabled),
            "differs_from_original": differs,
            "preview_stale": differs,
            "selected_output": "opencv" if differs else "original",
            "docres": existing_p.get("docres"),
            "quality": _quality_to_dict(quality),
            "notes": notes,
        }

    # STAGE 2: Final high-resolution output for printing & crisp inspection
    if cropped_flag or persp_flag:
        _save_png(crop_res_img, cropped_path)
    else:
        cropped_path.unlink(missing_ok=True)

    if is_enh_modified or cropped_flag or persp_flag:
        _save_png(enhanced_bgr, enhanced_path)
        shutil.copy2(enhanced_path, opencv_path)
    else:
        enhanced_path.unlink(missing_ok=True)
        opencv_path.unlink(missing_ok=True)

    if has_paper_fit or rot_norm != 0:
        a4_meta = _fit_page_output(
            page_db,
            dirs,
            enhanced_bgr,
            paper_size=paper_size,
            custom_width_mm=custom_width_mm,
            custom_height_mm=custom_height_mm,
            rotation_deg=rot_norm,
            update_preview=True,
        )
    else:
        fitted_path.unlink(missing_ok=True)
        a4_path.unlink(missing_ok=True)
        if differs:
            _save_png(enhanced_bgr, adj_preview_path, max_dim=850)
        elif orig_preview_path.exists():
            shutil.copy2(orig_preview_path, adj_preview_path)
        page_db.adjusted_preview_path = str(adj_preview_path)
        page_db.user_rotation_deg = 0
        a4_meta = None

    quality = assess_document_quality(enhanced_bgr, corner_result=c_res, cropped=cropped_flag, is_digital_pdf=False)
    page_db.perspective_applied = persp_flag
    page_db.skew_angle_deg = skew
    page_db.differs_from_original = differs
    page_db.original_preview_path = str(orig_preview_path)
    if quality.warnings:
        page_db.margin_warning = quality.warnings[0]
    page_db.processing_note = "; ".join(notes[:2]) if notes else "AI processing updated"

    return {
        "page_id": page_db.id,
        "page_number": page_db.page_number,
        "lazy_initialized": True,
        "source_type": existing_p.get("source_type", "image"),
        "processing_mode": "ai",
        "classification": cls_meta,
        "options": {
            "edge_detection": opt_edge,
            "auto_crop": opt_auto_crop,
            "perspective_correction": opt_persp,
            "manual_crop": opt_manual,
            "enhancement_enabled": enhancement_enabled,
        },
        "paper_size": paper_size,
        "custom_width_mm": custom_width_mm,
        "custom_height_mm": custom_height_mm,
        "edge_detected": edge_detected,
        "confidence": conf,
        "method": method,
        "corners_norm": corners_norm,
        "needs_manual_adjustment": needs_manual,
        "reason": reason,
        "cropped": cropped_flag,
        "perspective_applied": persp_flag,
        "skew_angle_deg": skew,
        "rotation_deg": rot_norm,
        "a4_output": a4_meta,
        "enhancement": _enh_dict_from_opts(enh_opts, enabled=enhancement_enabled),
        "differs_from_original": differs,
        "preview_stale": False,
        "selected_output": "opencv" if differs else "original",
        "docres": existing_p.get("docres"),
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
        for idx, db_page in enumerate(ordered_pages):
            pdf_info = inspected.get(db_page.page_number)
            is_digital = bool(pdf_info.is_digital_vector) if pdf_info else False
            if idx == 0:
                p_state = _analyze_single_page_initial(
                    job,
                    db_page,
                    working_pdf,
                    dirs,
                    is_digital_pdf=is_digital,
                )
            else:
                p_state = _build_lazy_placeholder_page(job, db_page, is_digital_pdf=is_digital)
            page_states.append(p_state)

        state = {
            "job_id": job.id,
            "stage": "analyzed_original",
            "processing_mode": "original",
            "processing_time_ms": int(round((time.perf_counter() - t0) * 1000)),
            "pages": page_states,
        }
        _save_state(dirs["state_file"], state)
        job.has_alignment_changes = False
        job.use_adjusted_version = False
        db.commit()
        db.refresh(job)
        return state


# --- Routes ---

@router.get("/jobs/{job_id}")
async def get_cv_job_state(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    job = _get_job(db, job_id, session_id)
    state = await asyncio.to_thread(_init_or_load_job_cv_state, db, session_id, job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/process")
async def process_page_with_options(
    job_id: str,
    page_id: int,
    payload: ProcessPageRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """
    Two-stage user-controlled AI document processing endpoint.
    Offloads CPU-heavy OpenCV processing to a worker thread so the event loop stays responsive.
    """
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    page_db = next((p for p in job.pages if p.id == page_id), None)
    if not page_db:
        raise HTTPException(status_code=404, detail="Page not found.")

    state = await asyncio.to_thread(_init_or_load_job_cv_state, db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")
    existing_p = await asyncio.to_thread(_ensure_page_initialized, job, page_db, dirs, state)

    t0 = time.perf_counter()

    next_mode: Literal["original", "ai"] = payload.processing_mode or existing_p.get("processing_mode", "ai")
    if payload.processing_mode is None and any(
        x is not None
        for x in (
            payload.edge_detection,
            payload.auto_crop,
            payload.perspective_correction,
            payload.manual_crop,
            payload.enhancement_enabled,
            payload.enhancement,
            payload.rotation_deg,
            payload.paper_size,
        )
    ):
        next_mode = "ai"

    cur_opts = dict(existing_p.get("options") or _default_options_dict())
    if payload.edge_detection is not None:
        cur_opts["edge_detection"] = payload.edge_detection
    if payload.auto_crop is not None:
        cur_opts["auto_crop"] = payload.auto_crop
        if payload.auto_crop:
            cur_opts["manual_crop"] = False
    if payload.perspective_correction is not None:
        cur_opts["perspective_correction"] = payload.perspective_correction
    if payload.manual_crop is not None:
        cur_opts["manual_crop"] = payload.manual_crop
        if payload.manual_crop:
            cur_opts["auto_crop"] = False

    manual_corners = payload.corners_norm if payload.corners_norm is not None else (
        existing_p.get("corners_norm") if cur_opts.get("manual_crop") else None
    )

    enh_raw = dict(existing_p.get("enhancement") or {})
    if payload.enhancement is not None:
        enh_raw.update(payload.enhancement.model_dump(exclude_none=True))
    enh_enabled = (
        payload.enhancement_enabled
        if payload.enhancement_enabled is not None
        else (
            payload.enhancement.enabled
            if payload.enhancement and payload.enhancement.enabled is not None
            else bool(cur_opts.get("enhancement_enabled", False))
        )
    )
    cur_opts["enhancement_enabled"] = enh_enabled
    enh_opts, enh_enabled = _opts_from_dict(enh_raw, enabled_override=enh_enabled)

    rot_deg = int(payload.rotation_deg if payload.rotation_deg is not None else existing_p.get("rotation_deg", 0)) % 360
    paper_size: PaperTargetSize = payload.paper_size or existing_p.get("paper_size", "original")
    cw_mm = payload.custom_width_mm if payload.custom_width_mm is not None else existing_p.get("custom_width_mm")
    ch_mm = payload.custom_height_mm if payload.custom_height_mm is not None else existing_p.get("custom_height_mm")

    try:
        updated_p = await asyncio.to_thread(
            _execute_user_controlled_page,
            page_db,
            working_pdf,
            dirs,
            existing_p,
            processing_mode=next_mode,
            options=cur_opts,
            manual_corners_norm=manual_corners,
            rotation_deg=rot_deg,
            paper_size=paper_size,
            custom_width_mm=cw_mm,
            custom_height_mm=ch_mm,
            enh_opts=enh_opts,
            enhancement_enabled=enh_enabled,
            preview_only=payload.preview_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    state["pages"] = [updated_p if p["page_id"] == page_id else p for p in state["pages"]]
    state["processing_mode"] = (
        "ai" if any(p.get("processing_mode") == "ai" for p in state["pages"]) else "original"
    )
    state["processing_time_ms"] = int(round((time.perf_counter() - t0) * 1000))
    _save_state(dirs["state_file"], state)

    any_differs = any(p.get("differs_from_original", False) for p in state["pages"])
    job.has_alignment_changes = any_differs

    if not payload.preview_only and (payload.apply_to_print is True or (payload.apply_to_print is None and any_differs) or next_mode == "original"):
        await asyncio.to_thread(_rebuild_adjusted_pdf, job, dirs, state)

    if payload.apply_to_print is not None:
        job.use_adjusted_version = bool(payload.apply_to_print) and any_differs
    elif next_mode == "original" and not any_differs:
        job.use_adjusted_version = False
    elif any_differs:
        job.use_adjusted_version = True

    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/apply")
async def apply_job_processing(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """
    Finalize any Stage 1 preview-only pages at full print resolution and commit
    the user-reviewed processed pages to the print job.
    """
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    state = await asyncio.to_thread(_init_or_load_job_cv_state, db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")

    # Promote any preview_stale pages to full-resolution Stage 2 output before printing
    finalized_pages = []
    promoted_any = False
    for p_state in state["pages"]:
        if p_state.get("preview_stale"):
            page_db = next((p for p in job.pages if p.id == p_state["page_id"]), None)
            if page_db:
                opts = dict(p_state.get("options") or _default_options_dict())
                enh_opts, enh_en = _opts_from_dict(p_state.get("enhancement") or {})
                p_state = await asyncio.to_thread(
                    _execute_user_controlled_page,
                    page_db,
                    working_pdf,
                    dirs,
                    p_state,
                    processing_mode=p_state.get("processing_mode", "ai"),
                    options=opts,
                    manual_corners_norm=p_state.get("corners_norm") if opts.get("manual_crop") else None,
                    rotation_deg=int(p_state.get("rotation_deg", 0)),
                    paper_size=p_state.get("paper_size", "original"),
                    custom_width_mm=p_state.get("custom_width_mm"),
                    custom_height_mm=p_state.get("custom_height_mm"),
                    enh_opts=enh_opts,
                    enhancement_enabled=enh_en,
                    preview_only=False,
                )
                promoted_any = True
        finalized_pages.append(p_state)

    if promoted_any:
        state["pages"] = finalized_pages
        _save_state(dirs["state_file"], state)

    await asyncio.to_thread(_rebuild_adjusted_pdf, job, dirs, state)
    any_differs = any(p.get("differs_from_original", False) for p in state["pages"])
    job.has_alignment_changes = any_differs
    job.use_adjusted_version = any_differs
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/reset")
async def reset_job_to_original(
    job_id: str,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """Restore all pages of a job back to untouched Option 1: Original Document."""
    job = _get_job(db, job_id, session_id)
    if job.payment_status == "paid":
        raise HTTPException(status_code=400, detail="Cannot edit document after payment.")

    state = await asyncio.to_thread(_init_or_load_job_cv_state, db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    working_pdf = Path(job.working_pdf_path or "")

    new_pages = []
    for p_state in state["pages"]:
        if not p_state.get("differs_from_original") and p_state.get("processing_mode") == "original":
            new_pages.append(p_state)
            continue
        page_db = next((p for p in job.pages if p.id == p_state["page_id"]), None)
        if not page_db:
            new_pages.append(p_state)
            continue
        new_pages.append(
            await asyncio.to_thread(
                _execute_user_controlled_page,
                page_db,
                working_pdf,
                dirs,
                p_state,
                processing_mode="original",
                options=_default_options_dict(),
                manual_corners_norm=None,
                rotation_deg=0,
                paper_size="original",
                custom_width_mm=None,
                custom_height_mm=None,
                enh_opts=EnhancementOptions(mode="original"),
                enhancement_enabled=False,
                preview_only=False,
            )
        )

    state["pages"] = new_pages
    state["processing_mode"] = "original"
    _save_state(dirs["state_file"], state)
    await asyncio.to_thread(_rebuild_adjusted_pdf, job, dirs, state)
    job.has_alignment_changes = False
    job.use_adjusted_version = False
    db.commit()
    db.refresh(job)
    return {"job": serialize_job(job, db), "state": state}


@router.post("/jobs/{job_id}/pages/{page_id}/crop")
async def update_page_crop(
    job_id: str,
    page_id: int,
    payload: CropAdjustRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """Apply automatic or manual 4-corner crop WITHOUT automatically enabling enhancement."""
    proc = ProcessPageRequest(
        processing_mode="ai",
        edge_detection=True if payload.auto else None,
        auto_crop=bool(payload.auto),
        manual_crop=not payload.auto,
        corners_norm=None if payload.auto else payload.corners_norm,
        perspective_correction=payload.perspective_correction,
        paper_size=payload.paper_size,
        custom_width_mm=payload.custom_width_mm,
        custom_height_mm=payload.custom_height_mm,
        apply_to_print=True,
    )
    return await process_page_with_options(job_id=job_id, page_id=page_id, payload=proc, session_id=session_id, db=db)


@router.post("/jobs/{job_id}/pages/{page_id}/enhance")
async def enhance_page(
    job_id: str,
    page_id: int,
    payload: EnhancePageRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """Apply ONLY image enhancement controls requested by the user."""
    explicit_active = (
        payload.enabled
        if payload.enabled is not None
        else (
            payload.mode != "original"
            or payload.brightness != 0
            or abs(payload.contrast - 1.0) >= 1e-3
            or payload.sharpness > 0.01
            or payload.denoise
            or payload.grayscale
            or payload.document_clarity
            or payload.clahe is True
            or payload.sharpen is True
            or payload.normalize_background is True
        )
    )
    proc = ProcessPageRequest(
        processing_mode="ai",
        enhancement_enabled=explicit_active,
        enhancement=payload,
        apply_to_print=True,
    )
    return await process_page_with_options(job_id=job_id, page_id=page_id, payload=proc, session_id=session_id, db=db)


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
    existing_p = _ensure_page_initialized(job, page_db, dirs, state)
    if existing_p.get("source_type") == "digital_pdf":
        return {"job": serialize_job(job, db), "state": state}

    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    base_bgr = cv2.imread(str(cropped_path if cropped_path.exists() else raw_path), cv2.IMREAD_COLOR)
    if base_bgr is None:
        base_bgr, _ = _extract_source_bgr(Path(job.working_pdf_path or ""), page_db.page_number)
        _save_png(base_bgr, raw_path)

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
    existing_p = _ensure_page_initialized(job, page_db, dirs, state)

    raw_path = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    opencv_path = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    cropped_path = dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png"
    docres_path = dirs["adj"] / f"cv_docres_p{page_db.page_number}.png"
    enhanced_path = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    fitted_path = dirs["adj"] / f"cv_fitted_p{page_db.page_number}.png"
    a4_path = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"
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
        src = next((p for p in (opencv_path, cropped_path, raw_path) if p.exists()), raw_path)
        enh_mode = existing_p.get("enhancement", {}).get("mode", "original")
        differs = bool(
            existing_p.get("cropped")
            or existing_p.get("perspective_applied")
            or existing_p.get("enhancement", {}).get("enabled", False)
            or enh_mode != "original"
            or int(existing_p.get("rotation_deg", 0)) != 0
            or existing_p.get("paper_size", "original") != "original"
        )

    chosen_bgr = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if chosen_bgr is None:
        raise HTTPException(status_code=404, detail="Selected image variant unavailable.")

    _save_png(chosen_bgr, enhanced_path)
    rotation_deg = 0 if payload.choice == "original" else int(existing_p.get("rotation_deg", 0))
    paper_size: PaperTargetSize = "original" if payload.choice == "original" else existing_p.get("paper_size", "original")

    if payload.choice == "original":
        fitted_path.unlink(missing_ok=True)
        a4_path.unlink(missing_ok=True)
        _save_png(chosen_bgr, adj_preview_path, max_dim=850)
        a4_meta = None
    elif paper_size != "original" or rotation_deg != 0:
        a4_meta = _fit_page_output(
            page_db,
            dirs,
            chosen_bgr,
            paper_size=paper_size,
            custom_width_mm=existing_p.get("custom_width_mm"),
            custom_height_mm=existing_p.get("custom_height_mm"),
            rotation_deg=rotation_deg,
            update_preview=True,
        )
    else:
        _save_png(chosen_bgr, adj_preview_path, max_dim=850)
        a4_meta = None

    c_res = CornerDetectionResult(
        detected=bool(existing_p.get("edge_detected", False)),
        confidence=float(existing_p.get("confidence", 0.0)),
        corners_norm=existing_p.get("corners_norm", []),
        corners_px=[],
        method=str(existing_p.get("method", "existing")),
        needs_manual_adjustment=bool(existing_p.get("needs_manual_adjustment", False)),
        area_ratio=1.0,
    )
    quality = assess_document_quality(
        chosen_bgr,
        corner_result=c_res if existing_p.get("edge_detected") else None,
        cropped=(payload.choice != "original" and bool(existing_p.get("cropped"))),
        is_digital_pdf=(existing_p.get("source_type") == "digital_pdf"),
    )

    existing_p["processing_mode"] = "original" if payload.choice == "original" else "ai"
    existing_p["selected_output"] = payload.choice
    existing_p["differs_from_original"] = differs
    existing_p["preview_stale"] = False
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
async def rotate_cv_page(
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

    state = await asyncio.to_thread(_init_or_load_job_cv_state, db, session_id, job)
    dirs = _cv_dirs(session_id, job)
    existing_p = await asyncio.to_thread(_ensure_page_initialized, job, page_db, dirs, state)

    new_rot = (int(existing_p.get("rotation_deg", 0)) + payload.delta_degrees) % 360
    proc = ProcessPageRequest(
        processing_mode="ai" if new_rot != 0 else existing_p.get("processing_mode", "original"),
        rotation_deg=new_rot,
        apply_to_print=True,
    )
    return await process_page_with_options(job_id=job_id, page_id=page_id, payload=proc, session_id=session_id, db=db)


@router.post("/jobs/{job_id}/pages/{page_id}/reset")
async def reset_page_to_original(
    job_id: str,
    page_id: int,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    proc = ProcessPageRequest(
        processing_mode="original",
        edge_detection=False,
        auto_crop=False,
        perspective_correction=False,
        manual_crop=False,
        rotation_deg=0,
        paper_size="original",
        enhancement_enabled=False,
        enhancement=EnhancePageRequest(enabled=False, mode="original"),
        apply_to_print=False,
    )
    return await process_page_with_options(job_id=job_id, page_id=page_id, payload=proc, session_id=session_id, db=db)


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
    kind: Literal["raw", "corners", "edges", "cropped", "enhanced", "opencv", "docres", "a4", "fitted", "original"] = Query(default="enhanced"),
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
    p_meta = _ensure_page_initialized(job, page_db, dirs, state)

    orig_preview = Path(page_db.original_preview_path or "") if page_db.original_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_orig.png")
    adj_preview = Path(page_db.adjusted_preview_path or "") if page_db.adjusted_preview_path else (dirs["prev"] / f"page_{page_db.page_number}_adj.png")
    raw_file = dirs["work"] / f"cv_raw_p{page_db.page_number}.png"
    opencv_file = dirs["adj"] / f"cv_opencv_p{page_db.page_number}.png"
    enh_file = dirs["adj"] / f"cv_enhanced_p{page_db.page_number}.png"
    fitted_file = dirs["adj"] / f"cv_fitted_p{page_db.page_number}.png"
    a4_file = dirs["adj"] / f"cv_a4_p{page_db.page_number}.png"

    # Fast-path for Stage 1 display previews (already capped at 850px — zero resize or temp PNG write)
    if display and not download:
        if kind in ("raw", "original") and orig_preview.exists():
            return FileResponse(path=str(orig_preview), media_type="image/png", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
        if kind in ("enhanced", "opencv", "fitted", "a4"):
            if not p_meta.get("differs_from_original", False) and orig_preview.exists():
                return FileResponse(path=str(orig_preview), media_type="image/png", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
            if adj_preview.exists() and (p_meta.get("preview_stale") or not enh_file.exists() or adj_preview.stat().st_mtime >= enh_file.stat().st_mtime):
                return FileResponse(path=str(adj_preview), media_type="image/png", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    # Generate 300 DPI A4 canvas on demand ONLY when full-res A4 image is requested
    if kind == "a4" and not a4_file.exists():
        src_for_a4 = next((p for p in (enh_file, opencv_file, raw_file) if p.exists()), None)
        if src_for_a4 is not None:
            bgr_src = cv2.imread(str(src_for_a4), cv2.IMREAD_COLOR)
            if bgr_src is not None:
                rot = int(p_meta.get("rotation_deg", 0))
                fit = fit_image_to_paper_canvas(bgr_src, paper_size="A4", dpi=A4_DPI, rotation_deg=rot)
                save_a4_png(fit.image, a4_file, dpi=A4_DPI)

    path_map = {
        "raw": raw_file,
        "original": orig_preview if orig_preview.exists() else raw_file,
        "corners": dirs["prev"] / f"cv_corners_p{page_db.page_number}.png",
        "edges": dirs["prev"] / f"cv_edges_p{page_db.page_number}.png",
        "cropped": dirs["adj"] / f"cv_cropped_p{page_db.page_number}.png",
        "enhanced": enh_file,
        "opencv": opencv_file if opencv_file.exists() else enh_file,
        "docres": dirs["adj"] / f"cv_docres_p{page_db.page_number}.png",
        "fitted": fitted_file if fitted_file.exists() else (a4_file if a4_file.exists() else enh_file),
        "a4": a4_file if a4_file.exists() else enh_file,
    }
    target = path_map[kind]

    if not target.exists() and kind in ("edges", "corners") and raw_file.exists():
        raw_bgr = cv2.imread(str(raw_file), cv2.IMREAD_COLOR)
        if raw_bgr is not None:
            if kind == "edges":
                maps = detect_document_edges(raw_bgr)
                _save_png(render_edge_overlay(raw_bgr, maps), target, max_dim=850)
            else:
                corners = p_meta.get("corners_norm", [[0, 0], [1, 0], [1, 1], [0, 1]])
                conf = float(p_meta.get("confidence", 1.0))
                _save_png(render_corner_overlay(raw_bgr, corners, conf, max_dim=850), target, max_dim=850)

    if not target.exists():
        if not raw_file.exists():
            raise HTTPException(status_code=404, detail=f"CV image '{kind}' unavailable.")
        target = raw_file

    if display and not download and kind in ("cropped", "docres"):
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
        headers["Content-Disposition"] = f'attachment; filename="{stem}_p{page_db.page_number}_{kind}.png"'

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
        fitted_path = dirs["adj"] / f"cv_fitted_p{db_p.page_number}.png"
        a4_path = dirs["adj"] / f"cv_a4_p{db_p.page_number}.png"
        enh_path = dirs["adj"] / f"cv_enhanced_p{db_p.page_number}.png"
        chosen_img = next((p for p in (fitted_path, a4_path, enh_path) if p.exists()), enh_path)
        use_raster = (
            job.use_adjusted_version
            and bool(p_meta)
            and p_meta.get("source_type") != "digital_pdf"
            and p_meta.get("selected_output", "original") != "original"
            and bool(p_meta.get("differs_from_original", False))
            and chosen_img.exists()
        )
        inputs.append(
            PrintPageInput(
                page_number=db_p.page_number,
                user_rotation_deg=0 if (use_raster and (fitted_path.exists() or a4_path.exists())) else db_p.user_rotation_deg,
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
