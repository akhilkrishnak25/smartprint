from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.perspective_correction import (
    apply_bounding_box_crop,
    apply_perspective_correction,
    order_corners,
)


@dataclass
class CropResult:
    image: np.ndarray
    cropped: bool
    perspective_applied: bool
    skew_angle_deg: float
    corners_norm: List[List[float]]
    corners_px: List[List[int]]
    confidence: float
    needs_manual_adjustment: bool
    reason: Optional[str] = None


def auto_crop_document(
    bgr: np.ndarray,
    corner_result: Optional[CornerDetectionResult] = None,
    *,
    confidence_threshold: float = 0.55,
    perspective_correction: bool = True,
) -> CropResult:
    """
    Automatically crop (and optionally perspective-correct) a document ONLY when
    four-corner confidence meets `confidence_threshold`. Preserves full original image otherwise.
    """
    res = corner_result or detect_document_corners(bgr)
    if not res.detected or res.confidence < confidence_threshold:
        return CropResult(
            image=bgr.copy(),
            cropped=False,
            perspective_applied=False,
            skew_angle_deg=0.0,
            corners_norm=res.corners_norm,
            corners_px=res.corners_px,
            confidence=res.confidence,
            needs_manual_adjustment=True,
            reason=res.reason or "Detection confidence below safe threshold; adjust corners manually.",
        )

    h, w = bgr.shape[:2]
    is_full_canvas = res.method == "clean_canvas_full_frame" or res.area_ratio >= 0.96
    if is_full_canvas:
        return CropResult(
            image=bgr.copy(),
            cropped=False,
            perspective_applied=False,
            skew_angle_deg=0.0,
            corners_norm=res.corners_norm,
            corners_px=res.corners_px,
            confidence=res.confidence,
            needs_manual_adjustment=res.needs_manual_adjustment,
            reason=res.reason,
        )

    if perspective_correction:
        warped, skew = apply_perspective_correction(bgr, res.corners_px)
        return CropResult(
            image=warped,
            cropped=True,
            perspective_applied=(warped.shape[:2] != (h, w)),
            skew_angle_deg=skew,
            corners_norm=res.corners_norm,
            corners_px=res.corners_px,
            confidence=res.confidence,
            needs_manual_adjustment=res.needs_manual_adjustment,
            reason=res.reason,
        )

    # Axis-aligned crop only (no perspective warp)
    cropped_img = apply_bounding_box_crop(bgr, res.corners_px)
    return CropResult(
        image=cropped_img,
        cropped=(cropped_img.shape[:2] != (h, w)),
        perspective_applied=False,
        skew_angle_deg=0.0,
        corners_norm=res.corners_norm,
        corners_px=res.corners_px,
        confidence=res.confidence,
        needs_manual_adjustment=res.needs_manual_adjustment,
        reason=res.reason,
    )


def crop_with_manual_corners(
    bgr: np.ndarray,
    corners_norm: List[List[float]],
    *,
    perspective_correction: bool = True,
) -> CropResult:
    """
    Apply crop (and optional perspective warp) using user-supplied normalized [0..1]
    corner coordinates. Validates convexity and non-zero crop area.
    """
    if len(corners_norm) != 4:
        raise ValueError("Exactly 4 corner points [x, y] are required.")

    h, w = bgr.shape[:2]
    raw_px = np.array(
        [
            [
                float(np.clip(pt[0], 0.0, 1.0)) * float(w - 1),
                float(np.clip(pt[1], 0.0, 1.0)) * float(h - 1),
            ]
            for pt in corners_norm
        ],
        dtype=np.float32,
    )
    ordered_px = order_corners(raw_px)
    area_ratio = float(cv2.contourArea(ordered_px)) / float(max(1, h * w))
    if area_ratio < 0.02 or not cv2.isContourConvex(np.round(ordered_px).astype(np.int32)):
        raise ValueError("Selected 4 corners must form a valid convex region covering at least 2% of the image.")

    if perspective_correction:
        warped, skew = apply_perspective_correction(bgr, ordered_px, apply_small_deskew=False)
        persp_applied = True
    else:
        warped = apply_bounding_box_crop(bgr, ordered_px)
        skew = 0.0
        persp_applied = False

    norm_ordered = [
        [round(float(p[0] / float(max(1, w - 1))), 5), round(float(p[1] / float(max(1, h - 1))), 5)]
        for p in ordered_px
    ]
    px_ordered = [[int(round(p[0])), int(round(p[1]))] for p in ordered_px]
    return CropResult(
        image=warped,
        cropped=area_ratio < 0.98,
        perspective_applied=persp_applied,
        skew_angle_deg=skew,
        corners_norm=norm_ordered,
        corners_px=px_ordered,
        confidence=1.0,
        needs_manual_adjustment=False,
        reason=None,
    )
