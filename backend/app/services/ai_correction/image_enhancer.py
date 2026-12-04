from __future__ import annotations

from typing import Tuple

import cv2
import numpy as np

ENHANCEMENT_MODES: Tuple[str, ...] = (
    "original",
    "auto_enhance",
    "black_white",
    "grayscale",
    "high_clarity",
)


def _normalize_illumination_gray(gray: np.ndarray, strength: float = 1.0) -> np.ndarray:
    """
    Estimate smooth paper background using morphological closing + Gaussian blur
    and divide it out to suppress shadows and uneven lighting.
    """
    h, w = gray.shape[:2]
    scale = min(1.0, 500.0 / float(max(h, w, 1)))
    if scale < 1.0:
        small = cv2.resize(gray, (max(16, int(w * scale)), max(16, int(h * scale))), interpolation=cv2.INTER_AREA)
    else:
        small = gray

    k = max(15, (min(small.shape[:2]) // 10) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg_small = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    bg_small = cv2.GaussianBlur(bg_small, (k, k), 0)
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)

    norm = cv2.divide(gray.astype(np.float32), np.maximum(bg.astype(np.float32), 1.0)) * 245.0
    norm_u8 = np.clip(norm, 0, 255).astype(np.uint8)
    if strength < 1.0:
        return cv2.addWeighted(norm_u8, strength, gray, 1.0 - strength, 0)
    return norm_u8


def _unsharp_mask(img: np.ndarray, sigma: float = 1.1, amount: float = 0.65) -> np.ndarray:
    blurred = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1.0 + amount, blurred, -amount, 0)


def enhance_document_image(bgr: np.ndarray, mode: str = "auto_enhance") -> np.ndarray:
    """
    Apply CPU-friendly document image enhancement without altering text or official details.

    Supported modes:
    - original: untouched copy
    - auto_enhance: shadow reduction, brightness/contrast balance, denoise, mild sharpen
    - black_white: illumination-normalized adaptive thresholding for crisp B&W text
    - grayscale: clean normalized grayscale with contrast & readability boost
    - high_clarity: white-paper background recovery + strong local contrast + crisp text edges
    """
    normalized_mode = (mode or "original").strip().lower()
    if normalized_mode == "original":
        return bgr.copy()

    if len(bgr.shape) == 2:
        bgr = cv2.cvtColor(bgr, cv2.COLOR_GRAY2BGR)

    if normalized_mode == "grayscale":
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        norm = _normalize_illumination_gray(gray, strength=0.75)
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
        contrasted = clahe.apply(norm)
        denoised = cv2.bilateralFilter(contrasted, 5, 35, 35)
        sharp = _unsharp_mask(denoised, sigma=1.0, amount=0.55)
        return cv2.cvtColor(sharp, cv2.COLOR_GRAY2BGR)

    if normalized_mode == "black_white":
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        norm = _normalize_illumination_gray(gray, strength=0.9)
        denoised = cv2.GaussianBlur(norm, (3, 3), 0)
        h, w = denoised.shape[:2]
        block_size = max(15, min(51, (min(h, w) // 25) | 1))
        bw = cv2.adaptiveThreshold(
            denoised,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            11,
        )
        # Mild despeckle without eroding thin characters
        return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)

    if normalized_mode == "high_clarity":
        # Preserve color stamps/signatures while whitening shaded paper & sharpening ink
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        l_norm = _normalize_illumination_gray(l_ch, strength=0.92)
        clahe = cv2.createCLAHE(clipLimit=2.4, tileGridSize=(8, 8))
        l_clahe = clahe.apply(l_norm)
        # Push bright paper highlights cleanly toward white while keeping dark ink crisp
        l_stretched = np.clip((l_clahe.astype(np.float32) - 10.0) * (255.0 / 232.0), 0, 255).astype(np.uint8)
        merged = cv2.merge((l_stretched, a_ch, b_ch))
        out = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
        out = cv2.bilateralFilter(out, 5, 30, 30)
        return _unsharp_mask(out, sigma=1.0, amount=0.85)

    # Default: "auto_enhance"
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    l_norm = _normalize_illumination_gray(l_ch, strength=0.65)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    l_clahe = clahe.apply(l_norm)
    merged = cv2.merge((l_clahe, a_ch, b_ch))
    out = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
    out = cv2.bilateralFilter(out, 5, 35, 35)
    return _unsharp_mask(out, sigma=1.0, amount=0.55)
