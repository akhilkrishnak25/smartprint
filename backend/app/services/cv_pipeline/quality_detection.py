from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import cv2
import numpy as np

from app.services.cv_pipeline.corner_detection import CornerDetectionResult


@dataclass
class QualityReport:
    blur_variance: float
    is_blurry: bool
    width_px: int
    height_px: int
    estimated_dpi: int
    is_low_resolution: bool
    brightness_mean: float
    is_too_dark: bool
    is_overexposed: bool
    contrast_range: float
    is_low_contrast: bool
    boundary_valid: bool
    crop_edge_clipped: bool
    overall_status: str  # "good" | "warnings" | "needs_review"
    warnings: List[str] = field(default_factory=list)


def assess_document_quality(
    bgr: np.ndarray,
    corner_result: Optional[CornerDetectionResult] = None,
    *,
    cropped: bool = False,
    is_digital_pdf: bool = False,
) -> QualityReport:
    """
    Evaluate document sharpness (Laplacian variance), resolution, brightness,
    contrast, and boundary/crop completeness without auto-rejecting uploads.
    """
    h, w = bgr.shape[:2]
    longest = max(h, w)
    shortest = min(h, w)

    if is_digital_pdf:
        return QualityReport(
            blur_variance=999.0,
            is_blurry=False,
            width_px=w,
            height_px=h,
            estimated_dpi=300,
            is_low_resolution=False,
            brightness_mean=230.0,
            is_too_dark=False,
            is_overexposed=False,
            contrast_range=220.0,
            is_low_contrast=False,
            boundary_valid=True,
            crop_edge_clipped=False,
            overall_status="good",
            warnings=[],
        )

    # Resize BEFORE BGR->GRAY so 12MP images don't convert full array unnecessarily
    if longest > 1000:
        s = 1000.0 / float(longest)
        bgr_probe = cv2.resize(bgr, (max(32, int(round(w * s))), max(32, int(round(h * s)))), interpolation=cv2.INTER_AREA)
        gray_probe = cv2.cvtColor(bgr_probe, cv2.COLOR_BGR2GRAY)
    else:
        gray_probe = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    blur_var = float(cv2.Laplacian(gray_probe, cv2.CV_64F).var())
    is_blurry = blur_var < 65.0

    # Estimate effective DPI assuming A4 long edge (11.69 in)
    est_dpi = int(round(longest / 11.69))
    is_low_res = longest < 900 or shortest < 600

    brightness_mean = float(np.mean(gray_probe))
    is_too_dark = brightness_mean < 72.0
    is_overexposed = brightness_mean > 247.0 and float(np.std(gray_probe)) < 16.0

    p5, p95 = np.percentile(gray_probe, [5, 95])
    contrast_range = float(p95 - p5)
    is_low_contrast = contrast_range < 45.0

    boundary_valid = True
    warnings: List[str] = []

    if corner_result is not None and (not corner_result.detected or corner_result.confidence < 0.55):
        boundary_valid = False
        warnings.append(
            "Missing or uncertain document boundaries: please inspect or adjust the 4 corners before cropping."
        )

    # Check if genuinely clipped dark text touches outer 0.4% crop border across multiple edges
    crop_clipped = False
    if cropped:
        ph, pw = gray_probe.shape
        margin = max(2, int(round(min(ph, pw) * 0.004)))
        dark_mask = gray_probe < 95
        top_hit = float(np.mean(dark_mask[:margin, :])) > 0.28
        bot_hit = float(np.mean(dark_mask[-margin:, :])) > 0.28
        left_hit = float(np.mean(dark_mask[:, :margin])) > 0.28
        right_hit = float(np.mean(dark_mask[:, -margin:])) > 0.28
        if sum([top_hit, bot_hit, left_hit, right_hit]) >= 2:
            crop_clipped = True
            warnings.append(
                "Document content sits very close to the cropped edges; verify no text or borders were trimmed."
            )

    if is_blurry:
        warnings.append(f"Blurry document detected (sharpness score {round(blur_var, 1)}); text may print softly.")
    if is_low_res:
        warnings.append(f"Low resolution image ({w}×{h} px, ~{est_dpi} DPI); finer details may appear soft.")
    if is_too_dark:
        warnings.append("Document appears too dark; try enabling Color Enhanced mode or increasing Brightness.")
    elif is_overexposed:
        warnings.append("Document appears overexposed / washed out; light ink may be faint.")
    if is_low_contrast:
        warnings.append("Low contrast detected; try Color Enhanced or Black & White mode for readability.")

    if not boundary_valid or crop_clipped:
        overall = "needs_review"
    elif warnings:
        overall = "warnings"
    else:
        overall = "good"

    return QualityReport(
        blur_variance=round(blur_var, 2),
        is_blurry=is_blurry,
        width_px=w,
        height_px=h,
        estimated_dpi=est_dpi,
        is_low_resolution=is_low_res,
        brightness_mean=round(brightness_mean, 1),
        is_too_dark=is_too_dark,
        is_overexposed=is_overexposed,
        contrast_range=round(contrast_range, 1),
        is_low_contrast=is_low_contrast,
        boundary_valid=boundary_valid,
        crop_edge_clipped=crop_clipped,
        overall_status=overall,
        warnings=warnings,
    )
