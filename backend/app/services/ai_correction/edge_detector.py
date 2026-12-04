from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np


@dataclass
class EdgeDetectionResult:
    """Result of automatic 4-corner document boundary detection."""

    detected: bool
    corners: Optional[List[List[float]]]  # [[x, y], ...] ordered: tl, tr, br, bl
    normalized_corners: Optional[List[List[float]]]  # [[nx, ny], ...] in [0, 1]
    confidence: float
    method: str
    fallback_reason: Optional[str]
    image_size: Tuple[int, int]  # (width, height)


def order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Order 4 points consistently as top-left, top-right, bottom-right, bottom-left."""
    arr = np.asarray(pts, dtype="float32").reshape(4, 2)
    rect = np.zeros((4, 2), dtype="float32")
    s = arr.sum(axis=1)
    rect[0] = arr[np.argmin(s)]  # top-left
    rect[2] = arr[np.argmax(s)]  # bottom-right
    diff = np.diff(arr, axis=1)
    rect[1] = arr[np.argmin(diff)]  # top-right
    rect[3] = arr[np.argmax(diff)]  # bottom-left
    return rect


def _interior_angles_valid(quad: np.ndarray, min_deg: float = 48.0, max_deg: float = 132.0) -> bool:
    for i in range(4):
        p0 = quad[i]
        p1 = quad[(i - 1) % 4]
        p2 = quad[(i + 1) % 4]
        v1 = p1 - p0
        v2 = p2 - p0
        n1 = float(np.linalg.norm(v1))
        n2 = float(np.linalg.norm(v2))
        if n1 < 12.0 or n2 < 12.0:
            return False
        cos_ang = float(np.clip(np.dot(v1, v2) / (n1 * n2 + 1e-6), -1.0, 1.0))
        deg = math.degrees(math.acos(cos_ang))
        if deg < min_deg or deg > max_deg:
            return False
    return True


def _aspect_ratio_valid(quad: np.ndarray, max_ratio: float = 6.0) -> bool:
    top_w = float(np.linalg.norm(quad[1] - quad[0]))
    bot_w = float(np.linalg.norm(quad[2] - quad[3]))
    left_h = float(np.linalg.norm(quad[3] - quad[0]))
    right_h = float(np.linalg.norm(quad[2] - quad[1]))
    w = max(top_w, bot_w)
    h = max(left_h, right_h)
    if w < 20.0 or h < 20.0:
        return False
    ratio = max(w / h, h / w)
    return ratio <= max_ratio


def _extract_best_quad(
    binary_or_edges: np.ndarray,
    img_area: float,
    min_area_ratio: float,
    max_area_ratio: float,
) -> Optional[Tuple[np.ndarray, float]]:
    contours, _ = cv2.findContours(binary_or_edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]

    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < min_area_ratio * img_area or area > max_area_ratio * img_area:
            continue
        peri = cv2.arcLength(cnt, True)
        if peri <= 0:
            continue
        for eps in (0.015, 0.02, 0.03, 0.04):
            approx = cv2.approxPolyDP(cnt, eps * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                quad = order_quad_points(approx.reshape(4, 2))
                if _interior_angles_valid(quad) and _aspect_ratio_valid(quad):
                    fill_ratio = area / max(float(cv2.contourArea(quad.astype(np.float32))), 1.0)
                    conf = min(0.98, max(0.72, 0.80 + 0.15 * min(1.0, fill_ratio)))
                    return quad, round(conf, 3)

    # Fallback: rectangular sheet with slightly rounded or shadowed corners via minAreaRect
    for cnt in contours[:3]:
        area = float(cv2.contourArea(cnt))
        if area < max(0.20, min_area_ratio) * img_area or area > max_area_ratio * img_area:
            continue
        rect = cv2.minAreaRect(cnt)
        rw, rh = rect[1]
        rect_area = float(rw * rh)
        if rect_area <= 0:
            continue
        rectangularity = area / rect_area
        if rectangularity >= 0.82:
            box = cv2.boxPoints(rect)
            quad = order_quad_points(box)
            if _interior_angles_valid(quad) and _aspect_ratio_valid(quad):
                return quad, round(min(0.84, 0.60 + 0.24 * rectangularity), 3)

    return None


def _is_clean_white_canvas(gray: np.ndarray) -> bool:
    """Detect whether the image already sits flush on a clean white/digital page canvas."""
    border_pixels = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    return float(np.mean(border_pixels)) > 240.0 and float(np.std(border_pixels)) < 14.0


def detect_document_edges(
    bgr: np.ndarray,
    *,
    min_area_ratio: float = 0.15,
    max_area_ratio: float = 0.97,
    allow_white_canvas_skip: bool = True,
) -> EdgeDetectionResult:
    """
    Detect 4 document corners from a photographed or scanned image using multi-strategy
    OpenCV edge/contour and illumination-normalized segmentation.

    Always returns a clean EdgeDetectionResult and falls back gracefully if edges
    cannot be detected reliably.
    """
    if bgr is None or bgr.size == 0 or len(bgr.shape) < 2:
        return EdgeDetectionResult(
            detected=False,
            corners=None,
            normalized_corners=None,
            confidence=0.0,
            method="invalid_input",
            fallback_reason="Empty or invalid image buffer.",
            image_size=(0, 0),
        )

    orig_h, orig_w = bgr.shape[:2]
    if orig_w < 80 or orig_h < 80:
        return EdgeDetectionResult(
            detected=False,
            corners=None,
            normalized_corners=None,
            confidence=0.0,
            method="too_small",
            fallback_reason="Image resolution is too small for reliable edge detection.",
            image_size=(orig_w, orig_h),
        )

    # Downscale for consistent speed and noise robustness, then scale corners back
    max_dim = 1000.0
    scale = min(1.0, max_dim / float(max(orig_w, orig_h)))
    if scale < 1.0:
        proc = cv2.resize(bgr, (int(round(orig_w * scale)), int(round(orig_h * scale))), interpolation=cv2.INTER_AREA)
    else:
        proc = bgr

    ph, pw = proc.shape[:2]
    img_area = float(ph * pw)
    gray = cv2.cvtColor(proc, cv2.COLOR_BGR2GRAY) if len(proc.shape) == 3 else proc

    if allow_white_canvas_skip and _is_clean_white_canvas(gray):
        return EdgeDetectionResult(
            detected=False,
            corners=None,
            normalized_corners=None,
            confidence=0.0,
            method="clean_canvas_fallback",
            fallback_reason="Document already occupies a clean white canvas; no border crop needed.",
            image_size=(orig_w, orig_h),
        )

    # 1. Illumination normalization + CLAHE + bilateral smoothing for shadows & uneven lighting
    bg_ksize = max(15, (min(ph, pw) // 12) | 1)
    bg = cv2.GaussianBlur(gray, (bg_ksize, bg_ksize), 0)
    norm_gray = cv2.divide(gray, np.maximum(bg, 1), scale=220)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced_gray = clahe.apply(norm_gray)
    smooth = cv2.bilateralFilter(enhanced_gray, 7, 50, 50)
    raw_blur = cv2.GaussianBlur(gray, (5, 5), 0)

    morph_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    candidates: List[Tuple[str, np.ndarray]] = []

    # Pipeline A: Standard Canny + morphological close on blurred grayscale
    for lo, hi in ((40, 130), (60, 175)):
        edges = cv2.Canny(raw_blur, lo, hi)
        closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, morph_kernel, iterations=2)
        candidates.append((f"canny_{lo}_{hi}", closed))

    # Pipeline B: Illumination-normalized Canny (handles shadows and uneven lighting)
    edges_norm = cv2.Canny(smooth, 45, 135)
    closed_norm = cv2.morphologyEx(edges_norm, cv2.MORPH_CLOSE, morph_kernel, iterations=2)
    candidates.append(("illumination_canny", closed_norm))

    # Pipeline C: Otsu foreground segmentation (both light-on-dark and dark/colored-on-light)
    _, otsu_fg = cv2.threshold(raw_blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    _, otsu_inv = cv2.threshold(raw_blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    candidates.append(("otsu_foreground", cv2.morphologyEx(otsu_fg, cv2.MORPH_CLOSE, morph_kernel, iterations=2)))
    candidates.append(("otsu_inverse", cv2.morphologyEx(otsu_inv, cv2.MORPH_CLOSE, morph_kernel, iterations=2)))

    # Pipeline D: Lab color-distance from image border (handles colored/wood/textured paper backgrounds)
    if len(proc.shape) == 3:
        lab = cv2.cvtColor(proc, cv2.COLOR_BGR2LAB).astype(np.float32)
        border_samples = np.vstack([lab[0, :, :], lab[-1, :, :], lab[:, 0, :], lab[:, -1, :]])
        bg_med = np.median(border_samples, axis=0)
        dist = np.linalg.norm(lab - bg_med, axis=2)
        dist_u8 = np.clip((dist / max(float(np.max(dist)), 1.0)) * 255.0, 0, 255).astype(np.uint8)
        _, color_mask = cv2.threshold(cv2.GaussianBlur(dist_u8, (5, 5), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        color_mask = cv2.morphologyEx(color_mask, cv2.MORPH_CLOSE, morph_kernel, iterations=2)
        candidates.append(("lab_background_contrast", color_mask))

    best_quad: Optional[np.ndarray] = None
    best_conf = 0.0
    best_method = "fallback_none"

    for method_name, mask in candidates:
        res = _extract_best_quad(mask, img_area, min_area_ratio, max_area_ratio)
        if res is None:
            continue
        quad, conf = res
        if conf > best_conf:
            best_quad = quad
            best_conf = conf
            best_method = method_name
            if conf >= 0.90:
                break

    if best_quad is None:
        return EdgeDetectionResult(
            detected=False,
            corners=None,
            normalized_corners=None,
            confidence=0.0,
            method="fallback_none",
            fallback_reason="No high-confidence 4-corner document boundary found; preserving full page.",
            image_size=(orig_w, orig_h),
        )

    # Scale back to original resolution and clamp safely
    full_quad = best_quad / scale
    full_quad[:, 0] = np.clip(full_quad[:, 0], 0.0, float(orig_w - 1))
    full_quad[:, 1] = np.clip(full_quad[:, 1], 0.0, float(orig_h - 1))

    corners_list = [[round(float(x), 2), round(float(y), 2)] for x, y in full_quad]
    norm_list = [[round(float(x / orig_w), 4), round(float(y / orig_h), 4)] for x, y in full_quad]

    return EdgeDetectionResult(
        detected=True,
        corners=corners_list,
        normalized_corners=norm_list,
        confidence=best_conf,
        method=best_method,
        fallback_reason=None,
        image_size=(orig_w, orig_h),
    )


def draw_edge_overlay(bgr: np.ndarray, corners: Optional[List[List[float]]]) -> np.ndarray:
    """Draw detected 4-corner boundary polygon on a copy of the image for visual preview."""
    out = bgr.copy()
    if not corners or len(corners) != 4:
        return out
    pts = np.array(corners, dtype=np.int32).reshape((-1, 1, 2))
    cv2.polylines(out, [pts], isClosed=True, color=(37, 99, 235), thickness=max(2, min(out.shape[:2]) // 200))
    for x, y in corners:
        cv2.circle(out, (int(round(x)), int(round(y))), max(5, min(out.shape[:2]) // 110), (16, 185, 129), -1)
    return out
