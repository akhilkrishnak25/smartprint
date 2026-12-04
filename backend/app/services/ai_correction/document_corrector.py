from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.services.ai_correction.edge_detector import (
    EdgeDetectionResult,
    detect_document_edges,
    order_quad_points,
)


@dataclass
class CorrectionResult:
    """Output from automatic edge cropping, perspective correction, orientation, and deskew."""

    image: np.ndarray
    edge_result: EdgeDetectionResult
    cropped: bool
    perspective_applied: bool
    deskew_angle_deg: float
    rotation_deg: int
    background_trimmed: bool
    notes: List[str] = field(default_factory=list)


def _needs_perspective_or_crop(quad: np.ndarray, width: int, height: int) -> bool:
    """Check whether the detected quad differs meaningfully from the full image rectangle."""
    top_w = float(np.linalg.norm(quad[1] - quad[0]))
    bot_w = float(np.linalg.norm(quad[2] - quad[3]))
    left_h = float(np.linalg.norm(quad[3] - quad[0]))
    right_h = float(np.linalg.norm(quad[2] - quad[1]))

    skew_diff = max(
        abs(top_w - bot_w) / max(top_w, bot_w, 1.0),
        abs(left_h - right_h) / max(left_h, right_h, 1.0),
    )
    inset = (
        float(quad[:, 0].min()) > width * 0.015
        or float(quad[:, 1].min()) > height * 0.015
        or float(quad[:, 0].max()) < width * 0.985
        or float(quad[:, 1].max()) < height * 0.985
    )
    return skew_diff >= 0.015 or inset


def apply_perspective_crop(bgr: np.ndarray, corners: List[List[float]]) -> np.ndarray:
    """
    Warp a 4-corner quadrilateral to an upright rectangle while preserving content
    and maintaining natural document aspect ratio.
    """
    quad = order_quad_points(np.array(corners, dtype="float32"))
    top_w = float(np.linalg.norm(quad[1] - quad[0]))
    bot_w = float(np.linalg.norm(quad[2] - quad[3]))
    left_h = float(np.linalg.norm(quad[3] - quad[0]))
    right_h = float(np.linalg.norm(quad[2] - quad[1]))

    # Preserve aspect ratio safely using average/max opposing edge lengths
    target_w = max(64, int(round(max(top_w, bot_w))))
    target_h = max(64, int(round(max(left_h, right_h))))

    dst = np.array(
        [[0, 0], [target_w - 1, 0], [target_w - 1, target_h - 1], [0, target_h - 1]],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(
        bgr,
        matrix,
        (target_w, target_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def detect_raster_orientation(bgr: np.ndarray) -> int:
    """
    Detect 90/180/270 clockwise rotation needed for scanned pages.
    Tries Tesseract OSD if available and falls back to projection-variance heuristics.
    """
    try:
        import pytesseract
        from app.services.ai_correction.ocr_corrector import configure_tesseract_cmd

        if configure_tesseract_cmd():
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            osd = pytesseract.image_to_osd(rgb, output_type=pytesseract.Output.DICT, timeout=6)
            rotate_val = int(osd.get("rotate", 0) or 0)
            conf = float(osd.get("orientation_conf", 0.0) or 0.0)
            if rotate_val in (90, 180, 270) and conf >= 2.5:
                return rotate_val
    except Exception:
        pass

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if len(bgr.shape) == 3 else bgr
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if np.count_nonzero(binary) < binary.size * 0.004:
        return 0

    small = cv2.resize(binary, (0, 0), fx=0.35, fy=0.35, interpolation=cv2.INTER_AREA)
    row_proj = np.sum(small > 0, axis=1).astype(np.float32)
    col_proj = np.sum(small > 0, axis=0).astype(np.float32)
    row_var = float(np.var(row_proj)) / (float(np.mean(row_proj) ** 2) + 1e-5)
    col_var = float(np.var(col_proj)) / (float(np.mean(col_proj) ** 2) + 1e-5)

    if col_var > row_var * 2.4 and col_var > 0.35:
        return 90
    return 0


def rotate_90_cw(bgr: np.ndarray, deg_cw: int) -> np.ndarray:
    d = deg_cw % 360
    if d == 90:
        return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    if d == 180:
        return cv2.rotate(bgr, cv2.ROTATE_180)
    if d == 270:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return bgr


def detect_skew_angle(bgr: np.ndarray, max_angle: float = 15.0) -> float:
    """Detect small tilt angle in [-max_angle, +max_angle] degrees via Hough line consensus."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if len(bgr.shape) == 3 else bgr
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    h, w = gray.shape
    min_len = max(35, int(min(h, w) * 0.10))
    lines = cv2.HoughLinesP(edges, 1, np.pi / 360.0, threshold=70, minLineLength=min_len, maxLineGap=20)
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
        if -max_angle <= ang <= max_angle:
            angles.append(ang)

    if len(angles) < 3:
        return 0.0

    median_ang = float(np.median(angles))
    mad = float(np.median(np.abs(np.array(angles) - median_ang)))
    if mad > 2.0 or abs(median_ang) < 0.5:
        return 0.0
    return round(median_ang, 2)


def straighten_page(bgr: np.ndarray, max_angle: float = 15.0) -> Tuple[np.ndarray, float]:
    """Deskew a tilted document while expanding the canvas so zero content is clipped."""
    angle = detect_skew_angle(bgr, max_angle=max_angle)
    if abs(angle) < 0.5:
        return bgr, 0.0

    h, w = bgr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    mat = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
    cos = abs(mat[0, 0])
    sin = abs(mat[0, 1])
    new_w = int(math.ceil((h * sin) + (w * cos)))
    new_h = int(math.ceil((h * cos) + (w * sin)))
    mat[0, 2] += (new_w / 2.0) - cx
    mat[1, 2] += (new_h / 2.0) - cy
    rotated = cv2.warpAffine(
        bgr,
        mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    return rotated, angle


def trim_outer_background(bgr: np.ndarray) -> Tuple[np.ndarray, bool]:
    """
    Trim solid dark/colored scanner border margins around a white document page
    without ever trimming into document ink or inner content.
    """
    h, w = bgr.shape[:2]
    if h < 120 or w < 120:
        return bgr, False

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    # Only trim if border is clearly dark/non-paper (< 170)
    if float(np.mean(border)) > 170.0:
        return bgr, False

    # Locate bright paper mask
    _, paper = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)
    coords = cv2.findNonZero(paper)
    if coords is None:
        return bgr, False

    x, y, bw, bh = cv2.boundingRect(coords)
    if bw * bh < 0.25 * h * w:
        return bgr, False
    # Only crop if it removes at least 3% from any side
    if x < w * 0.03 and y < h * 0.03 and (x + bw) > w * 0.97 and (y + bh) > h * 0.97:
        return bgr, False

    pad = 4
    x0 = max(0, x - pad)
    y0 = max(0, y - pad)
    x1 = min(w, x + bw + pad)
    y1 = min(h, y + bh + pad)
    return bgr[y0:y1, x0:x1].copy(), True


def correct_document_image(
    bgr: np.ndarray,
    *,
    auto_detect_edges: bool = True,
    auto_crop: bool = True,
    auto_straighten: bool = True,
    fix_orientation: bool = True,
) -> CorrectionResult:
    """
    Run automatic document boundary detection, perspective crop, orientation fix,
    and deskewing while preserving original document content.
    """
    proc = bgr.copy()
    notes: List[str] = []
    cropped = False
    perspective_applied = False
    bg_trimmed = False
    rotation_deg = 0
    deskew_angle = 0.0

    edge_res = EdgeDetectionResult(
        detected=False,
        corners=None,
        normalized_corners=None,
        confidence=0.0,
        method="skipped",
        fallback_reason=None,
        image_size=(bgr.shape[1], bgr.shape[0]),
    )

    if auto_detect_edges:
        edge_res = detect_document_edges(proc)
        if edge_res.detected and edge_res.corners is not None:
            quad = order_quad_points(np.array(edge_res.corners, dtype="float32"))
            if auto_crop and _needs_perspective_or_crop(quad, proc.shape[1], proc.shape[0]):
                proc = apply_perspective_crop(proc, edge_res.corners)
                cropped = True
                perspective_applied = True
                notes.append(f"Detected 4 corners ({edge_res.method}) and applied perspective crop")
            else:
                notes.append(f"Detected 4 corners ({edge_res.method}); no crop needed")
        elif edge_res.fallback_reason:
            notes.append(edge_res.fallback_reason)

    if auto_crop and not cropped:
        proc, bg_trimmed = trim_outer_background(proc)
        if bg_trimmed:
            cropped = True
            notes.append("Trimmed dark outer scanner border")

    if fix_orientation:
        rotation_deg = detect_raster_orientation(proc)
        if rotation_deg != 0:
            proc = rotate_90_cw(proc, rotation_deg)
            notes.append(f"Corrected orientation by {rotation_deg}°")

    if auto_straighten:
        proc, deskew_angle = straighten_page(proc)
        if abs(deskew_angle) >= 0.5:
            notes.append(f"Straightened tilt by {deskew_angle:+.1f}°")

    return CorrectionResult(
        image=proc,
        edge_result=edge_res,
        cropped=cropped,
        perspective_applied=perspective_applied,
        deskew_angle_deg=deskew_angle,
        rotation_deg=rotation_deg,
        background_trimmed=bg_trimmed,
        notes=notes,
    )
