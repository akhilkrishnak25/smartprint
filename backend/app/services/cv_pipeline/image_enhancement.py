from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

EnhancementMode = Literal["original", "color_enhanced", "grayscale", "black_white"]


@dataclass
class EnhancementOptions:
    mode: EnhancementMode = "original"
    brightness: int = 0          # -80 .. +80
    contrast: float = 1.0        # 0.5 .. 2.0
    clahe: bool = True
    denoise: bool = False
    sharpen: bool = True
    normalize_background: bool = True


def _apply_brightness_contrast(bgr: np.ndarray, brightness: int, contrast: float) -> np.ndarray:
    if brightness == 0 and abs(contrast - 1.0) < 1e-3:
        return bgr
    alpha = float(np.clip(contrast, 0.5, 2.2))
    beta = float(np.clip(brightness, -100, 100))
    # Pivot contrast around mid-gray 128 so increasing contrast doesn't darken dark areas uniformly
    out = bgr.astype(np.float32)
    out = (out - 128.0) * alpha + 128.0 + beta
    return np.clip(out, 0, 255).astype(np.uint8)


def _apply_clahe_lab(bgr: np.ndarray, clip_limit: float = 2.0) -> np.ndarray:
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8))
    l_enh = clahe.apply(l_ch)
    merged = cv2.merge((l_enh, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def _normalize_paper_lighting(bgr: np.ndarray, strength: float = 0.45) -> np.ndarray:
    """
    Gently lift uneven shadows in the luminance channel using smooth illumination division
    while preserving natural paper colors, stamps, signatures, and photos.
    """
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    h, w = l_ch.shape
    k = max(21, (min(h, w) // 8) | 1)
    # Dilation suppresses dark text ink before Gaussian blur estimates paper illumination
    dilated = cv2.dilate(l_ch, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    bg = cv2.GaussianBlur(dilated, (k, k), 0).astype(np.float32)
    bg = np.maximum(bg, 16.0)
    norm_l = np.clip((l_ch.astype(np.float32) / bg) * 242.0, 0, 255)
    blended_l = np.clip((1.0 - strength) * l_ch.astype(np.float32) + strength * norm_l, 0, 255).astype(np.uint8)
    return cv2.cvtColor(cv2.merge((blended_l, a_ch, b_ch)), cv2.COLOR_LAB2BGR)


def _reduce_noise(bgr: np.ndarray) -> np.ndarray:
    # Edge-preserving bilateral filter preserves crisp character strokes cleanly at CPU speed
    return cv2.bilateralFilter(bgr, d=5, sigmaColor=36, sigmaSpace=36)


def _sharpen_text(bgr: np.ndarray, amount: float = 0.55) -> np.ndarray:
    blurred = cv2.GaussianBlur(bgr, (0, 0), sigmaX=1.2)
    sharpened = cv2.addWeighted(bgr, 1.0 + amount, blurred, -amount, 0)
    return sharpened


def enhance_document_image(bgr: np.ndarray, options: EnhancementOptions) -> np.ndarray:
    """
    Apply OpenCV enhancement pipeline supporting:
    - original (plus optional slider/denoise tweaks)
    - color_enhanced (background cleanup + LAB CLAHE + sharpen)
    - grayscale (balanced monochrome scan + CLAHE + sharpen)
    - black_white (illumination cleanup + adaptive thresholding)
    """
    out = bgr.copy()

    if options.denoise:
        out = _reduce_noise(out)

    if options.mode == "original":
        out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        return out

    if options.mode == "color_enhanced":
        if options.normalize_background:
            out = _normalize_paper_lighting(out, strength=0.45)
        if options.clahe:
            out = _apply_clahe_lab(out, clip_limit=1.8)
        out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        if options.sharpen:
            out = _sharpen_text(out, amount=0.45)
        return out

    if options.mode == "grayscale":
        if options.normalize_background:
            out = _normalize_paper_lighting(out, strength=0.55)
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
        if options.clahe:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            gray = clahe.apply(gray)
        gray_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        gray_bgr = _apply_brightness_contrast(gray_bgr, options.brightness, options.contrast)
        if options.sharpen:
            gray_bgr = _sharpen_text(gray_bgr, amount=0.5)
        return gray_bgr

    if options.mode == "black_white":
        if options.brightness != 0 or abs(options.contrast - 1.0) > 1e-3:
            out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
        # Illumination normalization prevents black blotches under shadows before adaptive threshold
        h, w = gray.shape
        k = max(21, (min(h, w) // 10) | 1)
        bg = cv2.GaussianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), (k, k), 0).astype(np.float32)
        norm = np.clip((gray.astype(np.float32) / np.maximum(bg, 12.0)) * 245.0, 0, 255).astype(np.uint8)
        norm = cv2.GaussianBlur(norm, (3, 3), 0)
        block_sz = max(21, (min(h, w) // 24) | 1)
        bw = cv2.adaptiveThreshold(
            norm,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_sz,
            11,
        )
        # Gentle despeckle via 2x2 close/open? Keep thin strokes intact; only remove single-pixel speckles via median 3 on large images
        if min(h, w) >= 900:
            bw = cv2.medianBlur(bw, 3)
        return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)

    return out
