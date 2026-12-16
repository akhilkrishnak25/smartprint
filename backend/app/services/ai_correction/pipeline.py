from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image
from sqlalchemy.orm import Session

from app.models import AICorrectionMetric, PrintJob, PrintJobPage
from app.services.ai_correction.document_corrector import correct_document_image
from app.services.ai_correction.edge_detector import draw_edge_overlay
from app.services.ai_correction.image_enhancer import ENHANCEMENT_MODES, enhance_document_image
from app.services.ai_correction.ocr_corrector import (
    apply_suggestion_decisions,
    check_ocr_availability,
    run_ocr_and_spellcheck,
)
from app.services.session_service import session_manager

logger = logging.getLogger(__name__)

MAX_RENDER_PIXELS = 16_000_000  # ~4000x4000 ceiling to keep CPU & RAM safe
MAX_AI_PAGES = 30
DEFAULT_JOB_TIMEOUT_SECONDS = 45


def _pixmap_to_bgr(pix: fitz.Pixmap) -> np.ndarray:
    if pix.n >= 4:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _clamp_image_size(bgr: np.ndarray, max_pixels: int = MAX_RENDER_PIXELS) -> np.ndarray:
    h, w = bgr.shape[:2]
    pixels = h * w
    if pixels <= max_pixels:
        return bgr
    scale = (max_pixels / float(pixels)) ** 0.5
    return cv2.resize(bgr, (max(64, int(w * scale)), max(64, int(h * scale))), interpolation=cv2.INTER_AREA)


def _ai_state_path(session_id: str, job_id: str) -> Path:
    session_dir = session_manager.get_session_dir(session_id)
    ai_dir = session_dir / "adjusted" / job_id
    ai_dir.mkdir(parents=True, exist_ok=True)
    return ai_dir / "ai_state.json"


def load_ai_state(session_id: str, job_id: str) -> Optional[Dict[str, Any]]:
    path = _ai_state_path(session_id, job_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_ai_state(session_id: str, job_id: str, state: Dict[str, Any]) -> None:
    path = _ai_state_path(session_id, job_id)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _record_metric(
    db: Optional[Session],
    *,
    job: PrintJob,
    enabled: bool,
    enhancement_mode: str,
    edge_status: str,
    edges_detected: int,
    edges_failed: int,
    crop_applied: bool,
    perspective_applied: bool,
    deskew_applied: bool,
    ocr_status: str,
    ocr_word_count: int,
    ocr_issues_count: int,
    processing_time_ms: int,
    error_message: Optional[str],
) -> None:
    if db is None:
        return
    try:
        existing = db.query(AICorrectionMetric).filter(AICorrectionMetric.print_job_id == job.id).first()
        if existing is None:
            existing = AICorrectionMetric(print_job_id=job.id, kiosk_id=job.kiosk_id)
            db.add(existing)
        existing.ai_enabled = enabled
        existing.enhancement_mode = enhancement_mode
        existing.edge_detection_status = edge_status
        existing.edges_detected_count = edges_detected
        existing.edges_failed_count = edges_failed
        existing.crop_applied = crop_applied
        existing.perspective_applied = perspective_applied
        existing.deskew_applied = deskew_applied
        existing.ocr_status = ocr_status
        existing.ocr_word_count = ocr_word_count
        existing.ocr_issues_count = ocr_issues_count
        existing.processing_time_ms = processing_time_ms
        existing.error_message = error_message[:500] if error_message else None
        db.commit()
    except Exception as exc:
        logger.warning("Failed to persist AI correction metric for %s: %s", job.id, exc)
        db.rollback()


def _process_pages_worker(
    *,
    working_pdf_path: Path,
    adjusted_pdf_path: Path,
    previews_dir: Path,
    temp_dir: Path,
    pages_meta: List[Dict[str, Any]],
    auto_detect_edges: bool,
    auto_crop: bool,
    auto_straighten: bool,
    enhancement_mode: str,
    run_ocr: bool,
    target_page_id: Optional[int],
) -> Dict[str, Any]:
    """
    Execute AI geometric correction, image enhancement, and optional OCR inside an
    isolated worker so timeouts and failures never disturb the original document.
    """
    src_doc = fitz.open(str(working_pdf_path))
    adj_doc = fitz.open()
    page_results: List[Dict[str, Any]] = []

    edges_detected = 0
    edges_failed = 0
    any_crop = False
    any_perspective = False
    any_deskew = False
    any_changes = False
    ocr_status = "skipped"
    total_ocr_words = 0
    total_ocr_issues = 0

    try:
        page_limit = min(src_doc.page_count, MAX_AI_PAGES)
        meta_by_num = {m["page_number"]: m for m in pages_meta}

        for idx in range(src_doc.page_count):
            page_num = idx + 1
            page_meta = meta_by_num.get(page_num, {})
            page_id = page_meta.get("id", page_num)
            page = src_doc[idx]
            vector_text = page.get_text("text") or ""
            has_vector_text = len(page.get_text("words")) > 0

            # If user requested OCR/correction for a single page or within page cap
            should_process_ai = idx < page_limit and (target_page_id is None or target_page_id == page_id)

            if not should_process_ai:
                adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                page_results.append(
                    {
                        "page_id": page_id,
                        "page_number": page_num,
                        "edge_detected": False,
                        "edge_method": "skipped",
                        "edge_confidence": 0.0,
                        "corners": None,
                        "cropped": False,
                        "perspective_applied": False,
                        "deskew_angle_deg": 0.0,
                        "rotation_deg": 0,
                        "enhancement_mode": "original",
                        "notes": ["Skipped (page limit or single-page target)"],
                        "ocr": None,
                    }
                )
                continue

            # Render at capped 150 DPI when enhancement/raster correction applies, 110 DPI otherwise
            target_dpi = 150.0 if not has_vector_text or enhancement_mode != "original" else 110.0
            rect = page.rect
            longest_pt = max(float(rect.width), float(rect.height), 1.0)
            scale = min(target_dpi / 72.0, 1800.0 / longest_pt)
            dpi = max(24.0, scale * 72.0)

            geom_flags = {
                "edges": bool(auto_detect_edges and not has_vector_text),
                "crop": bool(auto_crop and not has_vector_text),
                "straighten": bool(auto_straighten and not has_vector_text),
                "dpi": round(dpi, 2),
            }
            geom_meta_path = previews_dir / f"page_{page_num}_geom.json"
            geom_img_path = previews_dir / f"page_{page_num}_geom.jpg"
            cached_meta = None
            cached_geom_bgr = None
            if geom_meta_path.exists() and geom_img_path.exists():
                try:
                    m = json.loads(geom_meta_path.read_text(encoding="utf-8"))
                    if m.get("flags") == geom_flags:
                        cached_geom_bgr = cv2.imread(str(geom_img_path))
                        if cached_geom_bgr is not None:
                            cached_meta = m
                except Exception:
                    cached_meta = None

            if cached_meta is not None and cached_geom_bgr is not None:
                corr_image = cached_geom_bgr
                edge_detected = bool(cached_meta["edge_detected"])
                edge_method = str(cached_meta["edge_method"])
                edge_confidence = float(cached_meta["edge_confidence"])
                fallback_reason = cached_meta.get("fallback_reason")
                corners = cached_meta.get("corners")
                normalized_corners = cached_meta.get("normalized_corners")
                cropped = bool(cached_meta["cropped"])
                perspective_applied = bool(cached_meta["perspective_applied"])
                deskew_angle_deg = float(cached_meta["deskew_angle_deg"])
                rotation_deg = int(cached_meta["rotation_deg"])
                corr_notes = list(cached_meta.get("notes", []))
            else:
                hi_pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                raw_bgr = _clamp_image_size(_pixmap_to_bgr(hi_pix))

                corr = correct_document_image(
                    raw_bgr,
                    auto_detect_edges=auto_detect_edges and not has_vector_text,
                    auto_crop=auto_crop and not has_vector_text,
                    auto_straighten=auto_straighten and not has_vector_text,
                    fix_orientation=not has_vector_text,
                )
                corr_image = corr.image
                edge_detected = corr.edge_result.detected
                edge_method = corr.edge_result.method
                edge_confidence = corr.edge_result.confidence
                fallback_reason = corr.edge_result.fallback_reason
                corners = corr.edge_result.corners
                normalized_corners = corr.edge_result.normalized_corners
                cropped = corr.cropped
                perspective_applied = corr.perspective_applied
                deskew_angle_deg = corr.deskew_angle_deg
                rotation_deg = corr.rotation_deg
                corr_notes = corr.notes

                # Save edge-overlay preview image in previews_dir if edges were detected
                if edge_detected and corners:
                    overlay = draw_edge_overlay(raw_bgr, corners)
                    overlay_prev = _clamp_image_size(overlay, max_pixels=700_000)
                    overlay_path = previews_dir / f"page_{page_num}_edges.png"
                    cv2.imwrite(str(overlay_path), overlay_prev, [cv2.IMWRITE_PNG_COMPRESSION, 1])

                # Cache aligned geometry so switching enhancement modes is near-instant
                try:
                    cv2.imwrite(str(geom_img_path), corr_image, [cv2.IMWRITE_JPEG_QUALITY, 94])
                    geom_meta_path.write_text(
                        json.dumps(
                            {
                                "flags": geom_flags,
                                "edge_detected": edge_detected,
                                "edge_method": edge_method,
                                "edge_confidence": edge_confidence,
                                "fallback_reason": fallback_reason,
                                "corners": corners,
                                "normalized_corners": normalized_corners,
                                "cropped": cropped,
                                "perspective_applied": perspective_applied,
                                "deskew_angle_deg": deskew_angle_deg,
                                "rotation_deg": rotation_deg,
                                "notes": corr_notes,
                            }
                        ),
                        encoding="utf-8",
                    )
                except Exception:
                    pass

            if auto_detect_edges and not has_vector_text:
                if edge_detected:
                    edges_detected += 1
                else:
                    edges_failed += 1

            if cropped:
                any_crop = True
            if perspective_applied:
                any_perspective = True
            if abs(deskew_angle_deg) >= 0.5:
                any_deskew = True

            enhanced_bgr = enhance_document_image(corr_image, mode=enhancement_mode)
            geom_changed = cropped or perspective_applied or abs(deskew_angle_deg) >= 0.5 or rotation_deg != 0
            enh_changed = enhancement_mode != "original"
            page_changed = geom_changed or enh_changed
            if page_changed:
                any_changes = True

            adj_prev_path = previews_dir / f"page_{page_num}_adj.png"
            orig_prev_path = previews_dir / f"page_{page_num}_orig.png"

            # Write adjusted PDF page: preserve vector PDF if unchanged and no raster enhancement requested
            if page_changed:
                eh, ew = enhanced_bgr.shape[:2]
                pt_w = max(72.0, ew * 72.0 / float(dpi))
                pt_h = max(72.0, eh * 72.0 / float(dpi))
                adj_page = adj_doc.new_page(width=pt_w, height=pt_h)
                if enhancement_mode == "black_white":
                    ok, encoded = cv2.imencode(".png", enhanced_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                else:
                    ok, encoded = cv2.imencode(".jpg", enhanced_bgr, [cv2.IMWRITE_JPEG_QUALITY, 93])
                if ok:
                    adj_page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), stream=encoded.tobytes())
                else:
                    adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                prev_bgr = _clamp_image_size(enhanced_bgr, max_pixels=700_000)
                cv2.imwrite(str(adj_prev_path), prev_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            else:
                adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                adj_page = adj_doc[-1]
                if orig_prev_path.exists():
                    shutil.copy2(orig_prev_path, adj_prev_path)
                else:
                    adj_pix = adj_page.get_pixmap(dpi=110, alpha=False)
                    prev_bgr = _clamp_image_size(_pixmap_to_bgr(adj_pix), max_pixels=700_000)
                    cv2.imwrite(str(adj_prev_path), prev_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])

            ocr_dict: Optional[Dict[str, Any]] = None
            if run_ocr:
                ocr_res = run_ocr_and_spellcheck(
                    enhanced_bgr if not has_vector_text else None,
                    vector_text=vector_text if has_vector_text else None,
                )
                ocr_dict = ocr_res.to_dict()
                ocr_status = ocr_res.status
                total_ocr_words += ocr_res.word_count
                total_ocr_issues += ocr_res.flagged_count

            page_results.append(
                {
                    "page_id": page_id,
                    "page_number": page_num,
                    "edge_detected": edge_detected,
                    "edge_method": edge_method,
                    "edge_confidence": edge_confidence,
                    "fallback_reason": fallback_reason,
                    "corners": corners,
                    "normalized_corners": normalized_corners,
                    "cropped": cropped,
                    "perspective_applied": perspective_applied,
                    "deskew_angle_deg": deskew_angle_deg,
                    "rotation_deg": rotation_deg,
                    "enhancement_mode": enhancement_mode,
                    "differs_from_original": page_changed,
                    "notes": corr_notes + ([f"Applied {enhancement_mode} enhancement"] if enh_changed else []),
                    "ocr": ocr_dict,
                }
            )
            fitz.TOOLS.store_shrink(100)

        if any_changes:
            adj_doc.save(str(adjusted_pdf_path), deflate=False, garbage=0)
        else:
            adj_doc.close()
            shutil.copy2(working_pdf_path, adjusted_pdf_path)
    finally:
        src_doc.close()
        try:
            adj_doc.close()
        except Exception:
            pass

    return {
        "any_changes": any_changes,
        "edges_detected": edges_detected,
        "edges_failed": edges_failed,
        "any_crop": any_crop,
        "any_perspective": any_perspective,
        "any_deskew": any_deskew,
        "ocr_status": ocr_status,
        "total_ocr_words": total_ocr_words,
        "total_ocr_issues": total_ocr_issues,
        "pages": page_results,
    }


def run_ai_correction_for_job(
    db: Session,
    job: PrintJob,
    *,
    enabled: bool = True,
    auto_detect_edges: bool = True,
    auto_crop: bool = True,
    auto_straighten: bool = True,
    enhancement_mode: str = "auto_enhance",
    run_ocr: bool = False,
    target_page_id: Optional[int] = None,
    timeout_seconds: int = DEFAULT_JOB_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Safely execute AI document correction on a PrintJob without modifying
    `working_pdf_path` (original document). On any failure or timeout, preserves
    the original document and falls back gracefully so printing is never blocked.
    """
    started = time.perf_counter()
    mode = enhancement_mode if enhancement_mode in ENHANCEMENT_MODES else "original"

    if not enabled:
        return reset_ai_correction_for_job(db, job)

    working_pdf = Path(job.working_pdf_path or "")
    if not working_pdf.exists():
        return {
            "job_id": job.id,
            "status": "error_fallback",
            "fallback_to_original": True,
            "error_message": "Working document file is unavailable.",
        }

    session_dir = session_manager.get_session_dir(job.session_id)
    previews_dir = session_dir / "previews" / job.id
    previews_dir.mkdir(parents=True, exist_ok=True)
    adjusted_pdf = Path(job.adjusted_pdf_path or (session_dir / "adjusted" / job.id / "adjusted.pdf"))
    adjusted_pdf.parent.mkdir(parents=True, exist_ok=True)

    pages_meta = [
        {"id": p.id, "page_number": p.page_number}
        for p in sorted(job.pages, key=lambda x: x.display_order)
    ]

    temp_dir = Path(tempfile.mkdtemp(prefix=f"sp_ai_{job.id}_"))
    try:
        # Write to staging adjusted file first so an error never corrupts existing files
        staged_adjusted_pdf = temp_dir / "adjusted_staged.pdf"
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                _process_pages_worker,
                working_pdf_path=working_pdf,
                adjusted_pdf_path=staged_adjusted_pdf,
                previews_dir=previews_dir,
                temp_dir=temp_dir,
                pages_meta=pages_meta,
                auto_detect_edges=auto_detect_edges,
                auto_crop=auto_crop,
                auto_straighten=auto_straighten,
                enhancement_mode=mode,
                run_ocr=run_ocr,
                target_page_id=target_page_id,
            )
            worker_out = fut.result(timeout=timeout_seconds)

        shutil.copy2(staged_adjusted_pdf, adjusted_pdf)
        job.adjusted_pdf_path = str(adjusted_pdf)
        job.use_adjusted_version = True
        job.has_alignment_changes = bool(worker_out["any_changes"])

        # Update PrintJobPage metadata cleanly
        page_out_map = {p["page_number"]: p for p in worker_out["pages"]}
        for p in job.pages:
            po = page_out_map.get(p.page_number)
            if not po:
                continue
            p.skew_angle_deg = float(po.get("deskew_angle_deg", 0.0))
            p.perspective_applied = bool(po.get("perspective_applied", False))
            p.differs_from_original = bool(po.get("differs_from_original", False))
            p.adjusted_preview_path = str(previews_dir / f"page_{p.page_number}_adj.png")
            if po.get("notes"):
                p.processing_note = "; ".join(po["notes"])[:250]

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        edge_status = (
            "skipped"
            if not auto_detect_edges
            else ("success" if worker_out["edges_detected"] > 0 else "fallback")
        )

        # Preserve previous OCR results if current call didn't re-run OCR
        prev_state = load_ai_state(job.session_id, job.id) or {}
        prev_pages_by_num = {p.get("page_number"): p for p in prev_state.get("pages", [])}
        if not run_ocr:
            for p in worker_out["pages"]:
                if p.get("ocr") is None and p["page_number"] in prev_pages_by_num:
                    p["ocr"] = prev_pages_by_num[p["page_number"]].get("ocr")

        state = {
            "job_id": job.id,
            "enabled": True,
            "status": "completed",
            "fallback_to_original": False,
            "options": {
                "auto_detect_edges": auto_detect_edges,
                "auto_crop": auto_crop,
                "auto_straighten": auto_straighten,
                "enhancement_mode": mode,
                "run_ocr": run_ocr,
            },
            "edge_detection_status": edge_status,
            "edges_detected_count": worker_out["edges_detected"],
            "edges_failed_count": worker_out["edges_failed"],
            "ocr_status": worker_out["ocr_status"] if run_ocr else prev_state.get("ocr_status", "not_run"),
            "processing_time_ms": elapsed_ms,
            "error_message": None,
            "engine": check_ocr_availability(),
            "pages": worker_out["pages"],
        }
        save_ai_state(job.session_id, job.id, state)
        db.commit()
        db.refresh(job)

        _record_metric(
            db,
            job=job,
            enabled=True,
            enhancement_mode=mode,
            edge_status=edge_status,
            edges_detected=worker_out["edges_detected"],
            edges_failed=worker_out["edges_failed"],
            crop_applied=worker_out["any_crop"],
            perspective_applied=worker_out["any_perspective"],
            deskew_applied=worker_out["any_deskew"],
            ocr_status=state["ocr_status"],
            ocr_word_count=worker_out["total_ocr_words"],
            ocr_issues_count=worker_out["total_ocr_issues"],
            processing_time_ms=elapsed_ms,
            error_message=None,
        )
        return state

    except FuturesTimeout:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        msg = f"AI correction timed out after {timeout_seconds}s; continuing with original document."
        logger.warning("%s (job=%s)", msg, job.id)
        job.use_adjusted_version = False
        db.commit()
        _record_metric(
            db,
            job=job,
            enabled=True,
            enhancement_mode=mode,
            edge_status="error",
            edges_detected=0,
            edges_failed=job.total_pages,
            crop_applied=False,
            perspective_applied=False,
            deskew_applied=False,
            ocr_status="failed" if run_ocr else "skipped",
            ocr_word_count=0,
            ocr_issues_count=0,
            processing_time_ms=elapsed_ms,
            error_message=msg,
        )
        return {
            "job_id": job.id,
            "enabled": False,
            "status": "timeout_fallback",
            "fallback_to_original": True,
            "processing_time_ms": elapsed_ms,
            "error_message": msg,
            "pages": [],
        }
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        msg = f"AI correction encountered an error ({exc}); original document preserved."
        logger.exception("AI correction failed safely for job %s", job.id)
        job.use_adjusted_version = False
        db.commit()
        _record_metric(
            db,
            job=job,
            enabled=True,
            enhancement_mode=mode,
            edge_status="error",
            edges_detected=0,
            edges_failed=job.total_pages,
            crop_applied=False,
            perspective_applied=False,
            deskew_applied=False,
            ocr_status="failed" if run_ocr else "skipped",
            ocr_word_count=0,
            ocr_issues_count=0,
            processing_time_ms=elapsed_ms,
            error_message=str(exc),
        )
        return {
            "job_id": job.id,
            "enabled": False,
            "status": "error_fallback",
            "fallback_to_original": True,
            "processing_time_ms": elapsed_ms,
            "error_message": msg,
            "pages": [],
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def reset_ai_correction_for_job(db: Session, job: PrintJob) -> Dict[str, Any]:
    """
    Reset a job back to its untouched original document (`use_adjusted_version = False`)
    while preserving original files cleanly.
    """
    job.use_adjusted_version = False
    for p in job.pages:
        p.differs_from_original = False
        p.user_rotation_deg = 0
        if p.original_preview_path and p.adjusted_preview_path:
            orig = Path(p.original_preview_path)
            adj = Path(p.adjusted_preview_path)
            if orig.exists():
                shutil.copy2(orig, adj)
    if job.working_pdf_path and job.adjusted_pdf_path:
        work = Path(job.working_pdf_path)
        adj_pdf = Path(job.adjusted_pdf_path)
        if work.exists():
            shutil.copy2(work, adj_pdf)

    state = {
        "job_id": job.id,
        "enabled": False,
        "status": "reset_original",
        "fallback_to_original": False,
        "options": {
            "auto_detect_edges": False,
            "auto_crop": False,
            "auto_straighten": False,
            "enhancement_mode": "original",
            "run_ocr": False,
        },
        "edge_detection_status": "skipped",
        "edges_detected_count": 0,
        "edges_failed_count": 0,
        "ocr_status": "not_run",
        "processing_time_ms": 0,
        "error_message": None,
        "engine": check_ocr_availability(),
        "pages": [],
    }
    save_ai_state(job.session_id, job.id, state)
    db.commit()
    db.refresh(job)
    return state


def update_ocr_decisions_for_job(
    session_id: str,
    job_id: str,
    page_id: int,
    decisions: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    state = load_ai_state(session_id, job_id)
    if not state:
        return {"updated": False, "error": "No AI/OCR state found for this job."}

    updated_page = None
    for p in state.get("pages", []):
        if p.get("page_id") == page_id or p.get("page_number") == page_id:
            if p.get("ocr"):
                p["ocr"] = apply_suggestion_decisions(p["ocr"], decisions)
                updated_page = p
            break

    save_ai_state(session_id, job_id, state)
    return {"updated": updated_page is not None, "state": state, "page": updated_page}
