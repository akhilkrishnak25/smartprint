from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

import cv2
import numpy as np

EnhancementMode = Literal["original", "color_enhanced", "grayscale", "black_white"]


@dataclass
class EnhancementOptions:
    mode: EnhancementMode = "original"
    brightness: int = 0          # -80 .. +80
    contrast: float = 1.0        # 0.5 .. 2.0
    sharpness: float = 0.0       # 0.0 .. 2.0 (0 = untouched)
    denoise: bool = False
    grayscale: bool = False
    document_clarity: bool = False
    clahe: Optional[bool] = None
    sharpen: Optional[bool] = None
    normalize_background: Optional[bool] = None


def has_active_enhancement(options: EnhancementOptions) -> bool:
    """Return True only when the user explicitly enabled at least one enhancement."""
    if options.mode != "original":
        return True
    if options.brightness != 0:
        return True
    if abs(options.contrast - 1.0) >= 1e-3:
        return True
    if options.sharpness > 0.01:
        return True
    if options.denoise or options.grayscale or options.document_clarity:
        return True
    if options.clahe is True or options.sharpen is True or options.normalize_background is True:
        return True
    return False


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


def _white_balance_paper(bgr: np.ndarray) -> np.ndarray:
    """
    Neutralize cool blue or warm yellow lighting casts on paper using bright,
    low-saturation paper-background pixels while preserving logos, photos, and ink.
    """
    h, w = bgr.shape[:2]
    step = max(1, min(h, w) // 360)
    probe = bgr[::step, ::step]
    hsv = cv2.cvtColor(probe, cv2.COLOR_BGR2HSV)
    gray = hsv[:, :, 2]
    sat = hsv[:, :, 1]
    bright_thresh = max(105.0, float(np.percentile(gray, 60)))
    paper_mask = (gray >= bright_thresh) & (sat <= 85)
    if int(np.count_nonzero(paper_mask)) < 40:
        paper_mask = gray >= bright_thresh

    pixels = probe[paper_mask]
    if pixels.size < 30:
        return bgr

    med = np.median(pixels, axis=0).astype(np.float32)
    med = np.maximum(med, 24.0)
    target = float(min(248.0, max(med[0], med[1], med[2]) * 1.02))
    gains = np.clip(target / med, 0.75, 1.38)
    # Use a 256-entry 3-channel LUT: zero float32 full-image allocations (~10x faster & O(1) memory)
    lut = np.empty((256, 1, 3), dtype=np.uint8)
    vals = np.arange(256, dtype=np.float32)
    for c in range(3):
        lut[:, 0, c] = np.clip(vals * gains[c], 0, 255).astype(np.uint8)
    return cv2.LUT(bgr, lut)


def _normalize_paper_lighting(bgr: np.ndarray, strength: float = 0.78) -> np.ndarray:
    """
    Lift uneven shadows AND local color casts across the sheet by estimating the
    smooth illumination field on a downscaled copy and blending in-place channel-wise
    to avoid multi-hundred-MB float32 allocations on 12MP+ photos.
    """
    h, w = bgr.shape[:2]
    max_dim = max(h, w)
    if max_dim > 512:
        s = 512.0 / float(max_dim)
        small = cv2.resize(bgr, (max(32, int(round(w * s))), max(32, int(round(h * s)))), interpolation=cv2.INTER_AREA)
    else:
        small = bgr

    sh, sw = small.shape[:2]
    k_dil = max(5, (min(sh, sw) // 45) | 1)
    k_blur = max(15, (min(sh, sw) // 7) | 1)
    dilated = cv2.dilate(small, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_dil, k_dil)))
    bg_small = cv2.GaussianBlur(dilated, (k_blur, k_blur), 0)
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)

    # Process channel-by-channel in-place so peak float32 temp buffer is 1/3rd size
    out = np.empty_like(bgr)
    inv_strength = 1.0 - strength
    for c in range(3):
        ch_f = bgr[:, :, c].astype(np.float32)
        bg_c = np.maximum(bg[:, :, c].astype(np.float32), 18.0)
        norm_c = (ch_f / bg_c) * 252.0
        np.clip(norm_c, 0, 255, out=norm_c)
        norm_c *= strength
        norm_c += inv_strength * ch_f
        np.clip(norm_c, 0, 255, out=norm_c)
        out[:, :, c] = norm_c.astype(np.uint8)
    return out


def _apply_clahe_and_contrast_lab(
    bgr: np.ndarray,
    *,
    use_clahe: bool,
    clip_limit: float = 1.4,
    stretch_strength: float = 0.85,
) -> np.ndarray:
    """Single BGR<->LAB pass combining optional CLAHE + LUT luminance contrast stretch."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    if use_clahe:
        l_ch = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8)).apply(l_ch)
    if stretch_strength > 0.0:
        h, w = l_ch.shape
        step = max(1, min(h, w) // 400)
        p2, p70 = np.percentile(l_ch[::step, ::step], [2.0, 70.0])
        if p70 - p2 >= 12.0:
            low = min(float(p2), 110.0)
            high = max(float(p70), low + 28.0)
            lut_vals = np.arange(256, dtype=np.float32)
            stretched = np.clip(((lut_vals - low) / (high - low)) * 246.0 + 7.0, 0, 255)
            l_lut = np.clip((1.0 - stretch_strength) * lut_vals + stretch_strength * stretched, 0, 255).astype(np.uint8)
            l_ch = cv2.LUT(l_ch, l_lut)
    return cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)


def _stretch_document_contrast(bgr: np.ndarray, strength: float = 0.85) -> np.ndarray:
    return _apply_clahe_and_contrast_lab(bgr, use_clahe=False, stretch_strength=strength)


def _reduce_noise(bgr: np.ndarray) -> np.ndarray:
    return cv2.bilateralFilter(bgr, d=5, sigmaColor=30, sigmaSpace=30)


def _sharpen_text(bgr: np.ndarray, amount: float = 0.55) -> np.ndarray:
    if amount <= 0.01:
        return bgr
    blurred = cv2.GaussianBlur(bgr, (0, 0), sigmaX=1.05)
    sharpened = cv2.addWeighted(bgr, 1.0 + amount, blurred, -amount, 0)
    return sharpened


def enhance_document_image(bgr: np.ndarray, options: EnhancementOptions) -> np.ndarray:
    """
    Apply completely user-controlled, independent OpenCV enhancement steps:
    - When all options are neutral/disabled, returns an untouched copy of `bgr`.
    - Each control (brightness, contrast, sharpness, noise reduction, grayscale,
      document clarity) works independently on `mode='original'` or with presets.
    """
    if not has_active_enhancement(options):
        return bgr.copy()

    out = bgr.copy()

    if options.denoise:
        out = _reduce_noise(out)

    sharp_amt = float(np.clip(options.sharpness, 0.0, 2.0))
    if sharp_amt <= 0.01 and options.sharpen is True:
        sharp_amt = 0.52

    if options.mode == "original":
        if options.document_clarity:
            out = _white_balance_paper(out)
            out = _normalize_paper_lighting(out, strength=0.72)
            out = _apply_clahe_and_contrast_lab(out, use_clahe=True, clip_limit=1.4, stretch_strength=0.78)
        else:
            if options.normalize_background is True:
                out = _white_balance_paper(out)
                out = _normalize_paper_lighting(out, strength=0.72)
            if options.clahe is True:
                out = _apply_clahe_lab(out, clip_limit=1.4)

        if options.grayscale:
            gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
            out = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

        out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        if sharp_amt > 0.01:
            out = _sharpen_text(out, amount=sharp_amt)
        return out

    if options.mode == "color_enhanced":
        use_bg = options.document_clarity or (options.normalize_background is not False)
        use_clahe = options.document_clarity or (options.clahe is not False)
        eff_sharp = sharp_amt if sharp_amt > 0.01 else (0.52 if options.sharpen is not False else 0.0)

        out = _white_balance_paper(out)
        if use_bg:
            out = _normalize_paper_lighting(out, strength=0.78)
        out = _apply_clahe_and_contrast_lab(out, use_clahe=use_clahe, clip_limit=1.4, stretch_strength=0.85)
        if options.grayscale:
            out = cv2.cvtColor(cv2.cvtColor(out, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        if eff_sharp > 0.01:
            out = _sharpen_text(out, amount=eff_sharp)
        return out

    if options.mode == "grayscale":
        use_bg = options.document_clarity or (options.normalize_background is not False)
        use_clahe = options.document_clarity or (options.clahe is not False)
        eff_sharp = sharp_amt if sharp_amt > 0.01 else (0.52 if options.sharpen is not False else 0.0)

        out = _white_balance_paper(out)
        if use_bg:
            out = _normalize_paper_lighting(out, strength=0.76)
        out = _stretch_document_contrast(out, strength=0.60)
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
        if use_clahe:
            clahe = cv2.createCLAHE(clipLimit=1.9, tileGridSize=(8, 8))
            gray = clahe.apply(gray)
        gray_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        gray_bgr = _apply_brightness_contrast(gray_bgr, options.brightness, options.contrast)
        if eff_sharp > 0.01:
            gray_bgr = _sharpen_text(gray_bgr, amount=eff_sharp)
        return gray_bgr

    if options.mode == "black_white":
        if options.brightness != 0 or abs(options.contrast - 1.0) > 1e-3:
            out = _apply_brightness_contrast(out, options.brightness, options.contrast)
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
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
        if min(h, w) >= 900:
            bw = cv2.medianBlur(bw, 3)
        res = cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
        if sharp_amt > 0.01:
            res = _sharpen_text(res, amount=sharp_amt)
        return res

    return out
