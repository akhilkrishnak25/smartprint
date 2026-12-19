from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

import cv2
import numpy as np

from app.services.cv_pipeline.cache import compute_image_fingerprint, cv_edge_cache


@dataclass
class EdgeDetectionMaps:
    """Multi-cue OpenCV edge and foreground maps computed on working resolution."""

    scale: float
    work_shape: Tuple[int, int]
    gray: np.ndarray
    blurred: np.ndarray
    canny_edges: np.ndarray
    morph_closed: np.ndarray
    illumination_canny: np.ndarray
    border_fg_mask: np.ndarray
    adaptive_mask: np.ndarray
    grad_mag: np.ndarray


def _auto_canny(gray: np.ndarray, sigma: float = 0.33) -> np.ndarray:
    med = float(np.median(gray))
    lower = int(max(12, (1.0 - sigma) * med))
    upper = int(min(250, max(lower + 25, (1.0 + sigma) * med)))
    return cv2.Canny(gray, lower, upper)


def _normalize_illumination(gray: np.ndarray) -> np.ndarray:
    """Suppress gradual shadow gradients while keeping sharp page edges intact."""
    h, w = gray.shape
    ksize = max(15, (min(h, w) // 10) | 1)
    bg = cv2.GaussianBlur(gray, (ksize, ksize), 0)
    bg = np.maximum(bg, 1).astype(np.float32)
    norm = np.clip((gray.astype(np.float32) / bg) * 210.0, 0, 255).astype(np.uint8)
    return norm


def _compute_border_distance_mask(bgr: np.ndarray) -> np.ndarray:
    """
    Separate document sheet from background whether it is white-on-dark OR dark-on-white
    by measuring CIE Lab color distance against the outermost frame strip.
    """
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    band = max(4, int(round(min(h, w) * 0.03)))
    border_samples = np.concatenate(
        [
            lab[:band, :, :].reshape(-1, 3),
            lab[-band:, :, :].reshape(-1, 3),
            lab[:, :band, :].reshape(-1, 3),
            lab[:, -band:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_lab = np.median(border_samples, axis=0)
    diff = np.linalg.norm(lab - bg_lab[None, None, :], axis=2)
    diff_u8 = cv2.normalize(diff, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    blur = cv2.GaussianBlur(diff_u8, (5, 5), 0)
    _, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    # Clear frame-edge noise and bridge small gaps along document edges
    k_close = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    cleaned = cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, k_close)
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, k_open)
    return cleaned


def detect_document_edges(bgr: np.ndarray, work_max_dim: int = 560) -> EdgeDetectionMaps:
    """
    Run OpenCV grayscale conversion, Gaussian blur, Canny edge detection,
    morphological closing, illumination-normalized edges, and border separation.
    Results are cached by image fingerprint + working dimension so repeated UI
    toggles reuse the exact edge maps in <1ms.
    """
    fp = compute_image_fingerprint(bgr)
    cache_key = (fp, int(work_max_dim))
    cached = cv_edge_cache.get(cache_key)
    if cached is not None:
        return cached

    orig_h, orig_w = bgr.shape[:2]
    longest = max(orig_h, orig_w)
    scale = 1.0 if longest <= work_max_dim else float(work_max_dim) / float(longest)
    if scale < 1.0:
        work = cv2.resize(
            bgr,
            (max(64, int(round(orig_w * scale))), max(64, int(round(orig_h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work = bgr.copy()

    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    # Bilateral smoothing preserves sharp paper boundaries while suppressing texture & low-light grain
    denoised = cv2.bilateralFilter(gray, d=5, sigmaColor=35, sigmaSpace=35)
    blurred = cv2.GaussianBlur(denoised, (5, 5), 0)

    # Gradient magnitude for geometric edge-support verification
    gx = cv2.Sobel(blurred, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blurred, cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = cv2.magnitude(gx, gy)

    # Standard Canny + tight/medium morphological closing (also include CLAHE edges for low-contrast paper)
    clahe_gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(blurred)
    canny_auto = _auto_canny(blurred, sigma=0.33)
    canny_wide = cv2.Canny(blurred, 35, 115)
    canny_clahe = _auto_canny(clahe_gray, sigma=0.30)
    canny_edges = cv2.bitwise_or(canny_auto, canny_wide)
    canny_edges = cv2.bitwise_or(canny_edges, canny_clahe)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    morph_closed = cv2.morphologyEx(canny_edges, cv2.MORPH_CLOSE, kernel)
    morph_closed = cv2.dilate(morph_closed, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)

    # Illumination-normalized edges (robust under shadows & uneven lighting)
    illum = _normalize_illumination(blurred)
    illum_edges = _auto_canny(illum, sigma=0.28)
    illumination_canny = cv2.morphologyEx(illum_edges, cv2.MORPH_CLOSE, kernel)

    # Adaptive thresholding boundary mask
    block_sz = max(21, (min(work.shape[:2]) // 18) | 1)
    adapt = cv2.adaptiveThreshold(
        blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block_sz, 5
    )
    adaptive_mask = cv2.morphologyEx(adapt, cv2.MORPH_CLOSE, kernel)

    border_fg_mask = _compute_border_distance_mask(work)

    maps = EdgeDetectionMaps(
        scale=scale,
        work_shape=work.shape[:2],
        gray=gray,
        blurred=blurred,
        canny_edges=canny_edges,
        morph_closed=morph_closed,
        illumination_canny=illumination_canny,
        border_fg_mask=border_fg_mask,
        adaptive_mask=adaptive_mask,
        grad_mag=grad_mag,
    )
    cv_edge_cache.put(cache_key, maps)
    return maps


def render_edge_overlay(bgr: np.ndarray, maps: EdgeDetectionMaps) -> np.ndarray:
    """Create a bright visual edge overlay image matching the working frame."""
    h, w = maps.work_shape
    base = cv2.resize(bgr, (w, h), interpolation=cv2.INTER_AREA) if bgr.shape[:2] != (h, w) else bgr.copy()
    overlay = base.copy()
    overlay[maps.canny_edges > 0] = (0, 220, 120)
    return cv2.addWeighted(base, 0.55, overlay, 0.45, 0)
