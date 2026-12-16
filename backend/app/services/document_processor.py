from __future__ import annotations

import logging
import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import pymupdf as fitz
import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

# Paper sizes in PDF points (1 inch = 72 pt)
PAPER_SIZES_PT = {
    "A4": (595.28, 841.89),
    "A3": (841.89, 1190.55),
    "Letter": (612.0, 792.0),
    "Legal": (612.0, 1008.0),
}


@dataclass
class PageAnalysisResult:
    page_number: int
    is_blank_detected: bool
    blank_confidence: float
    auto_rotation_deg: int
    skew_angle_deg: float
    perspective_applied: bool
    recommended_orientation: str
    margin_warning: Optional[str]
    processing_note: Optional[str]
    differs_from_original: bool
    original_preview_path: str
    adjusted_preview_path: str


def _pixmap_to_bgr(pix: fitz.Pixmap) -> np.ndarray:
    if pix.n >= 4:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _detect_blank_page(bgr: np.ndarray) -> Tuple[bool, float]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    # Ignore outermost 2% border to avoid scanner edge shadows
    h, w = gray.shape
    pad_y, pad_x = max(2, int(h * 0.02)), max(2, int(w * 0.02))
    core = gray[pad_y:h - pad_y, pad_x:w - pad_x]
    if core.size == 0:
        return True, 1.0

    std_val = float(np.std(core))
    _, thresh = cv2.threshold(core, 235, 255, cv2.THRESH_BINARY_INV)
    ink_ratio = float(np.count_nonzero(thresh)) / float(core.size)
    edges = cv2.Canny(core, 50, 150)
    edge_ratio = float(np.count_nonzero(edges)) / float(core.size)

    if ink_ratio < 0.0018 and edge_ratio < 0.0018 and std_val < 7.0:
        confidence = round(min(0.99, max(0.75, 1.0 - (ink_ratio * 250.0))), 2)
        return True, confidence
    return False, 0.0


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]  # top-left
    rect[2] = pts[np.argmax(s)]  # bottom-right
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]  # top-right
    rect[3] = pts[np.argmax(diff)]  # bottom-left
    return rect


def _interior_angles_ok(quad: np.ndarray) -> bool:
    for i in range(4):
        p0 = quad[i]
        p1 = quad[(i - 1) % 4]
        p2 = quad[(i + 1) % 4]
        v1 = p1 - p0
        v2 = p2 - p0
        denom = (np.linalg.norm(v1) * np.linalg.norm(v2)) + 1e-6
        cos_ang = np.clip(np.dot(v1, v2) / denom, -1.0, 1.0)
        deg = math.degrees(math.acos(cos_ang))
        if deg < 55.0 or deg > 125.0:
            return False
    return True


def _try_perspective_correction(bgr: np.ndarray) -> Tuple[np.ndarray, bool]:
    """
    Detect a photographed sheet boundary and apply perspective warp ONLY when
    detection confidence is high and a genuine trapezoidal distortion exists.
    Never crops content when confidence is low.
    """
    h, w = bgr.shape[:2]
    img_area = float(h * w)
    if img_area < 40_000:
        return bgr, False

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    # Check if background around borders is dark/colored (characteristic of a photographed page on a table)
    border_pixels = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    if float(np.mean(border_pixels)) > 235.0:
        # Already on a clean white canvas; skip perspective crop to avoid clipping content
        return bgr, False

    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edged = cv2.Canny(blurred, 45, 140)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(edged, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:5]

    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < 0.30 * img_area or area > 0.96 * img_area:
            continue
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue

        quad = _order_quad_points(approx.reshape(4, 2).astype("float32"))
        if not _interior_angles_ok(quad):
            continue

        # Ensure edges aren't already nearly aligned to image frame
        top_w = np.linalg.norm(quad[1] - quad[0])
        bot_w = np.linalg.norm(quad[2] - quad[3])
        left_h = np.linalg.norm(quad[3] - quad[0])
        right_h = np.linalg.norm(quad[2] - quad[1])

        max_w = int(round(max(top_w, bot_w)))
        max_h = int(round(max(left_h, right_h)))
        if max_w < 200 or max_h < 200:
            continue

        # Require meaningful perspective skew/inset before warping
        skew_diff = max(abs(top_w - bot_w) / max(top_w, bot_w, 1), abs(left_h - right_h) / max(left_h, right_h, 1))
        inset_ok = (quad[:, 0].min() > w * 0.015 or quad[:, 1].min() > h * 0.015 or
                    quad[:, 0].max() < w * 0.985 or quad[:, 1].max() < h * 0.985)
        if skew_diff < 0.015 and not inset_ok:
            continue

        dst = np.array(
            [[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]],
            dtype="float32",
        )
        matrix = cv2.getPerspectiveTransform(quad, dst)
        warped = cv2.warpPerspective(
            bgr,
            matrix,
            (max_w, max_h),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(255, 255, 255),
        )
        return warped, True

    return bgr, False


def _detect_vector_pdf_rotation(page: fitz.Page) -> int:
    """
    Inspect vector text span direction vectors in PyMuPDF without modifying or
    re-encoding text. Returns 0, 90, 180, or 270 clockwise correction needed.
    """
    try:
        text_dict = page.get_text("dict")
    except Exception:
        return 0

    counts = {0: 0, 90: 0, 180: 0, 270: 0}
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            char_count = sum(len(span.get("text", "").strip()) for span in line.get("spans", []))
            if char_count == 0:
                continue
            # Normal horizontal left-to-right text has dir ≈ (1, 0)
            if abs(dx - 1.0) < 0.3 and abs(dy) < 0.3:
                counts[0] += char_count
            elif abs(dx + 1.0) < 0.3 and abs(dy) < 0.3:
                counts[180] += char_count
            elif abs(dx) < 0.3 and abs(dy + 1.0) < 0.3:
                # Reading upwards -> rotate 90° clockwise to make horizontal
                counts[90] += char_count
            elif abs(dx) < 0.3 and abs(dy - 1.0) < 0.3:
                # Reading downwards -> rotate 270° clockwise to make horizontal
                counts[270] += char_count

    total = sum(counts.values())
    if total < 10:
        return 0
    best_rot, best_cnt = max(counts.items(), key=lambda kv: kv[1])
    if best_rot != 0 and (best_cnt / total) >= 0.80:
        return best_rot
    return 0


def _detect_raster_90_rotation(bgr: np.ndarray) -> int:
    """
    Conservative 90-degree orientation detection for scanned/raster images using
    horizontal vs vertical text-line projection variance. Only rotates when
    vertical-line structure overwhelmingly dominates horizontal structure.
    """
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink_pixels = np.count_nonzero(binary)
    if ink_pixels < binary.size * 0.005:
        return 0

    # Downscale for speed and noise smoothing
    small = cv2.resize(binary, (0, 0), fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
    row_proj = np.sum(small > 0, axis=1).astype(np.float32)
    col_proj = np.sum(small > 0, axis=0).astype(np.float32)

    row_var = float(np.var(row_proj)) / (float(np.mean(row_proj) ** 2) + 1e-5)
    col_var = float(np.var(col_proj)) / (float(np.mean(col_proj) ** 2) + 1e-5)

    # Strong vertical text columns + weak horizontal rows suggests sideways 90/270 scan
    if col_var > row_var * 2.4 and col_var > 0.35:
        return 90
    return 0


def _detect_skew_angle(bgr: np.ndarray) -> float:
    """Detect small-angle tilt in [-12, +12] degrees using Hough lines on edges."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    h, w = gray.shape
    min_len = max(40, int(min(h, w) * 0.12))
    lines = cv2.HoughLinesP(edges, 1, np.pi / 360.0, threshold=80, minLineLength=min_len, maxLineGap=20)
    if lines is None or len(lines) < 3:
        return 0.0

    angles = []
    for line in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = line
        dx = x2 - x1
        dy = y2 - y1
        if dx == 0 and dy == 0:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        # Normalize near horizontal (-12..12 deg)
        if -12.0 <= ang <= 12.0:
            angles.append(ang)

    if len(angles) < 3:
        return 0.0

    median_ang = float(np.median(angles))
    # Require consistent angle cluster (low MAD)
    mad = float(np.median(np.abs(np.array(angles) - median_ang)))
    if mad > 1.8:
        return 0.0
    if abs(median_ang) < 0.6:
        return 0.0
    return round(median_ang, 2)


def _rotate_expanded_no_crop(bgr: np.ndarray, angle_deg: float) -> np.ndarray:
    """
    Rotate image by arbitrary angle while expanding canvas bounds so ZERO
    corners or content are ever clipped.
    """
    h, w = bgr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    mat = cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)
    cos = abs(mat[0, 0])
    sin = abs(mat[0, 1])
    new_w = int(math.ceil((h * sin) + (w * cos)))
    new_h = int(math.ceil((h * cos) + (w * sin)))
    mat[0, 2] += (new_w / 2.0) - cx
    mat[1, 2] += (new_h / 2.0) - cy
    return cv2.warpAffine(
        bgr,
        mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def _analyze_margins(bgr: np.ndarray) -> Optional[str]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mask = gray < 235
    coords = np.argwhere(mask)
    if coords.size == 0:
        return None
    y_min, x_min = coords.min(axis=0)
    y_max, x_max = coords.max(axis=0)
    h, w = gray.shape
    min_margin_x = min(x_min, w - 1 - x_max) / float(max(w, 1))
    min_margin_y = min(y_min, h - 1 - y_max) / float(max(h, 1))
    if min_margin_x < 0.015 or min_margin_y < 0.015:
        return "Document content is very close to the page edge. 'Fit to page' scaling is recommended."
    return None


def _rotate_90_cv(bgr: np.ndarray, deg_cw: int) -> np.ndarray:
    d = deg_cw % 360
    if d == 90:
        return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    if d == 180:
        return cv2.rotate(bgr, cv2.ROTATE_180)
    if d == 270:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return bgr


def _analyze_vector_margins(page: fitz.Page) -> Optional[str]:
    """Fast margin check on vector PDF pages using text/drawing bounding boxes."""
    rect = page.rect
    if rect.width <= 0 or rect.height <= 0:
        return None
    blocks = page.get_text("blocks")
    if not blocks:
        return None
    x0 = min(b[0] for b in blocks)
    y0 = min(b[1] for b in blocks)
    x1 = max(b[2] for b in blocks)
    y1 = max(b[3] for b in blocks)
    min_mx = min(x0 - rect.x0, rect.x1 - x1) / float(rect.width)
    min_my = min(y0 - rect.y0, rect.y1 - y1) / float(rect.height)
    if min_mx < 0.015 or min_my < 0.015:
        return "Document content is very close to the page edge. 'Fit to page' scaling is recommended."
    return None


def _save_preview_png(bgr: np.ndarray, dest_path: Path, max_dim: int = 950) -> None:
    """Write a fast, crisp PNG preview without expensive multi-pass zlib overhead."""
    h, w = bgr.shape[:2]
    longest = max(h, w)
    out = bgr
    if longest > max_dim:
        scale = max_dim / float(longest)
        out = cv2.resize(bgr, (max(64, int(round(w * scale))), max(64, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(dest_path), out, [cv2.IMWRITE_PNG_COMPRESSION, 1])


def _render_capped_pixmap(page: fitz.Page, target_dpi: float, max_dim: int) -> Tuple[fitz.Pixmap, float]:
    """Render a PDF page capping its longest dimension to `max_dim` px to avoid memory spikes."""
    rect = page.rect
    longest_pt = max(float(rect.width), float(rect.height), 1.0)
    scale = min(target_dpi / 72.0, max_dim / longest_pt)
    eff_dpi = max(24.0, scale * 72.0)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return pix, eff_dpi


def render_single_page_preview(pdf_path: Path, page_number: int, dest_path: Path, dpi: int = 110) -> Path:
    """Render and cache a single 1-based page preview PNG on demand."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open(str(pdf_path)) as doc:
        idx = max(0, min(page_number - 1, doc.page_count - 1))
        pix, _ = _render_capped_pixmap(doc[idx], dpi, 1300)
        _save_preview_png(_pixmap_to_bgr(pix), dest_path)
    fitz.TOOLS.store_shrink(100)
    return dest_path


def process_document_pages(
    working_pdf_path: Path,
    adjusted_pdf_path: Path,
    previews_dir: Path,
    *,
    eager_preview_pages: int = 3,
) -> Tuple[List[PageAnalysisResult], bool, bool, str]:
    """
    Analyze and geometrically align each page without altering any text, numbers,
    QR codes, barcodes, signatures, or images. Preserves vector PDF content wherever possible.
    """
    previews_dir.mkdir(parents=True, exist_ok=True)
    adjusted_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    src_doc = fitz.open(str(working_pdf_path))
    adj_doc = fitz.open()

    results: List[PageAnalysisResult] = []
    any_alignment_changes = False
    any_blank_pages = False

    try:
        for idx in range(src_doc.page_count):
            page_num = idx + 1
            page = src_doc[idx]
            has_vector_text = len(page.get_text("words")) > 0

            orig_preview_file = previews_dir / f"page_{page_num}_orig.png"
            adj_preview_file = previews_dir / f"page_{page_num}_adj.png"
            auto_rot = 0
            skew_angle = 0.0
            perspective_applied = False
            differs = False
            notes: List[str] = []

            if has_vector_text:
                is_blank = False
                blank_conf = 0.0
                auto_rot = _detect_vector_pdf_rotation(page)
                adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                adj_page = adj_doc[-1]
                if auto_rot != 0:
                    adj_page.set_rotation((adj_page.rotation + auto_rot) % 360)
                    differs = True
                    any_alignment_changes = True
                    notes.append(f"Adjusted orientation by {auto_rot}° (vector text preserved)")

                # Eagerly render only the first few pages; later pages render lazily on preview request
                if page_num <= eager_preview_pages:
                    orig_pix, _ = _render_capped_pixmap(page, 110, 1300)
                    orig_bgr = _pixmap_to_bgr(orig_pix)
                    _save_preview_png(orig_bgr, orig_preview_file)
                    if auto_rot != 0:
                        adj_pix, _ = _render_capped_pixmap(adj_page, 110, 1300)
                        adj_bgr = _pixmap_to_bgr(adj_pix)
                        _save_preview_png(adj_bgr, adj_preview_file)
                        margin_warn = _analyze_margins(adj_bgr)
                    else:
                        shutil.copy2(orig_preview_file, adj_preview_file)
                        margin_warn = _analyze_margins(orig_bgr)
                else:
                    margin_warn = _analyze_vector_margins(adj_page)

                rect = adj_page.rect
                rec_orient = "landscape" if rect.width > rect.height else "portrait"
            else:
                # Render preview at capped 110 DPI for blank check & fast geometric probe
                orig_pix, _ = _render_capped_pixmap(page, 110, 1300)
                orig_bgr = _pixmap_to_bgr(orig_pix)
                _save_preview_png(orig_bgr, orig_preview_file)

                is_blank, blank_conf = _detect_blank_page(orig_bgr)
                if is_blank:
                    any_blank_pages = True

                probe_bgr = orig_bgr
                probe_persp = False
                probe_rot = 0
                probe_skew = 0.0
                if not is_blank:
                    probe_bgr, probe_persp = _try_perspective_correction(probe_bgr)
                    probe_rot = _detect_raster_90_rotation(probe_bgr)
                    if probe_rot != 0:
                        probe_bgr = _rotate_90_cv(probe_bgr, probe_rot)
                    probe_skew = _detect_skew_angle(probe_bgr)

                needs_geom = probe_persp or probe_rot != 0 or abs(probe_skew) >= 0.6

                if needs_geom:
                    hi_pix, hi_dpi = _render_capped_pixmap(page, 200, 2300)
                    proc_bgr = _pixmap_to_bgr(hi_pix)

                    if probe_persp:
                        proc_bgr, perspective_applied = _try_perspective_correction(proc_bgr)
                        if perspective_applied:
                            differs = True
                            any_alignment_changes = True
                            notes.append("Applied perspective boundary alignment")
                        auto_rot = _detect_raster_90_rotation(proc_bgr)
                        if auto_rot != 0:
                            proc_bgr = _rotate_90_cv(proc_bgr, auto_rot)
                            differs = True
                            any_alignment_changes = True
                            notes.append(f"Rotated {auto_rot}° to upright orientation")
                        skew_angle = _detect_skew_angle(proc_bgr)
                    else:
                        auto_rot = probe_rot
                        if auto_rot != 0:
                            proc_bgr = _rotate_90_cv(proc_bgr, auto_rot)
                            differs = True
                            any_alignment_changes = True
                            notes.append(f"Rotated {auto_rot}° to upright orientation")
                        skew_angle = probe_skew

                    if abs(skew_angle) >= 0.6:
                        proc_bgr = _rotate_expanded_no_crop(proc_bgr, skew_angle)
                        differs = True
                        any_alignment_changes = True
                        notes.append(f"Deskewed {skew_angle:+.1f}° without cropping")

                    margin_warn = _analyze_margins(proc_bgr)

                    if differs:
                        h_px, w_px = proc_bgr.shape[:2]
                        pt_w = max(72.0, w_px * 72.0 / hi_dpi)
                        pt_h = max(72.0, h_px * 72.0 / hi_dpi)
                        adj_page = adj_doc.new_page(width=pt_w, height=pt_h)
                        ok, encoded = cv2.imencode(".png", proc_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                        if ok:
                            adj_page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), stream=encoded.tobytes())
                        else:
                            adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                            adj_page = adj_doc[-1]
                        _save_preview_png(proc_bgr, adj_preview_file)
                    else:
                        adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                        adj_page = adj_doc[-1]
                        shutil.copy2(orig_preview_file, adj_preview_file)
                else:
                    adj_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                    adj_page = adj_doc[-1]
                    shutil.copy2(orig_preview_file, adj_preview_file)
                    margin_warn = _analyze_margins(orig_bgr)

                rect = adj_page.rect
                rec_orient = "landscape" if rect.width > rect.height else "portrait"

            if is_blank:
                notes.append(f"Possible blank page detected ({int(blank_conf * 100)}% confidence)")
            if not notes:
                notes.append("Original alignment looks good; no changes applied")

            results.append(
                PageAnalysisResult(
                    page_number=page_num,
                    is_blank_detected=is_blank,
                    blank_confidence=blank_conf,
                    auto_rotation_deg=auto_rot,
                    skew_angle_deg=skew_angle,
                    perspective_applied=perspective_applied,
                    recommended_orientation=rec_orient,
                    margin_warning=margin_warn,
                    processing_note="; ".join(notes),
                    differs_from_original=differs,
                    original_preview_path=str(orig_preview_file),
                    adjusted_preview_path=str(adj_preview_file),
                )
            )
            fitz.TOOLS.store_shrink(100)

        if any_alignment_changes:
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

    summary_parts = []
    if any_alignment_changes:
        summary_parts.append("Geometric alignment adjustments are ready for preview (original preserved).")
    else:
        summary_parts.append("All pages are already well-aligned.")
    if any_blank_pages:
        summary_parts.append("Potential blank page(s) detected — please confirm before printing.")

    return results, any_alignment_changes, any_blank_pages, " ".join(summary_parts)


def build_print_ready_pdf(
    source_pdf_path: Path,
    output_pdf_path: Path,
    selected_pages: List[Tuple[int, int]],  # [(1-based page_number, user_rotation_deg), ...]
    paper_size: str = "A4",
    scaling: str = "fit",
    orientation: str = "auto",
    color_mode: str = "bw",
) -> Path:
    """
    Build the final print-ready PDF using vector-preserving `show_pdf_page`,
    honoring customer page selection, page order, manual rotations, paper size,
    scaling, and orientation.
    """
    base_w, base_h = PAPER_SIZES_PT.get(paper_size, PAPER_SIZES_PT["A4"])
    src_doc = fitz.open(str(source_pdf_path))
    out_doc = fitz.open()

    try:
        for page_num, user_rot in selected_pages:
            idx = page_num - 1
            if idx < 0 or idx >= src_doc.page_count:
                continue
            src_page = src_doc[idx]
            src_rect = src_page.rect
            eff_rot = user_rot % 360
            eff_w = src_rect.height if eff_rot in (90, 270) else src_rect.width
            eff_h = src_rect.width if eff_rot in (90, 270) else src_rect.height

            if orientation == "landscape":
                target_w, target_h = max(base_w, base_h), min(base_w, base_h)
            elif orientation == "portrait":
                target_w, target_h = min(base_w, base_h), max(base_w, base_h)
            else:  # auto
                if eff_w > eff_h:
                    target_w, target_h = max(base_w, base_h), min(base_w, base_h)
                else:
                    target_w, target_h = min(base_w, base_h), max(base_w, base_h)

            out_page = out_doc.new_page(width=target_w, height=target_h)

            if scaling == "actual":
                # Center content at 1:1 scale (clamped to target rect if larger than paper)
                scale = min(1.0, target_w / max(eff_w, 1.0), target_h / max(eff_h, 1.0))
                draw_w = eff_w * scale
                draw_h = eff_h * scale
                x0 = (target_w - draw_w) / 2.0
                y0 = (target_h - draw_h) / 2.0
                dest_rect = fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h)
            else:
                # Fit to page with subtle 10pt (~3.5mm) safe margin
                margin = 10.0
                avail_w = max(20.0, target_w - 2 * margin)
                avail_h = max(20.0, target_h - 2 * margin)
                scale = min(avail_w / max(eff_w, 1.0), avail_h / max(eff_h, 1.0))
                draw_w = eff_w * scale
                draw_h = eff_h * scale
                x0 = (target_w - draw_w) / 2.0
                y0 = (target_h - draw_h) / 2.0
                dest_rect = fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h)

            out_page.show_pdf_page(dest_rect, src_doc, idx, rotate=eff_rot, keep_proportion=True)

            if color_mode == "bw":
                # Note: For physical printing, printer driver handles grayscale; if vector PDF is printed via GDI/CUPS,
                # grayscale conversion happens at rasterization/driver level to preserve crisp vector text here.
                pass

        out_doc.save(str(output_pdf_path), deflate=False, garbage=0)
    finally:
        src_doc.close()
        out_doc.close()
        fitz.TOOLS.store_shrink(100)

    return output_pdf_path
