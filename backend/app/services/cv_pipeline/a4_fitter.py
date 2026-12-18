from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

import cv2
import numpy as np
from PIL import Image

A4_WIDTH_MM = 210
A4_HEIGHT_MM = 297
A4_DPI = 300
A4_WIDTH_PX = 2480   # round(210 / 25.4 * 300) = 2480
A4_HEIGHT_PX = 3508  # round(297 / 25.4 * 300) = 3508


@dataclass
class A4FitResult:
    image: np.ndarray
    width_px: int
    height_px: int
    dpi: int
    width_mm: int
    height_mm: int
    content_width_px: int
    content_height_px: int
    x_offset_px: int
    y_offset_px: int
    scale_factor: float
    rotation_deg: int


def rotate_bgr_right_angle(bgr: np.ndarray, rotation_deg: int) -> np.ndarray:
    """Rotate a BGR raster cleanly by 0, 90, 180, or 270 degrees clockwise."""
    rot = rotation_deg % 360
    if rot == 90:
        return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    if rot == 180:
        return cv2.rotate(bgr, cv2.ROTATE_180)
    if rot == 270:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return bgr


def fit_image_to_a4_canvas(
    bgr: np.ndarray,
    *,
    target_width: int = A4_WIDTH_PX,
    target_height: int = A4_HEIGHT_PX,
    rotation_deg: int = 0,
    margin_px: int = 0,
    background_bgr: Tuple[int, int, int] = (255, 255, 255),
) -> A4FitResult:
    """
    Proportionally resize a corrected document image using Lanczos interpolation
    and center it inside a pure white 300 DPI A4 canvas (2480 x 3508 px)
    without stretching, squeezing, cropping, or altering document layout.
    """
    if bgr is None or bgr.size == 0:
        raise ValueError("Cannot fit an empty image to A4 canvas.")

    rot = rotation_deg % 360
    work = rotate_bgr_right_angle(bgr, rot)
    src_h, src_w = work.shape[:2]

    avail_w = max(1, target_width - 2 * max(0, margin_px))
    avail_h = max(1, target_height - 2 * max(0, margin_px))

    scale = min(float(avail_w) / float(max(1, src_w)), float(avail_h) / float(max(1, src_h)))
    new_w = max(1, min(avail_w, int(round(float(src_w) * scale))))
    new_h = max(1, min(avail_h, int(round(float(src_h) * scale))))

    if new_w == src_w and new_h == src_h:
        resized = work.copy()
    else:
        resized = cv2.resize(work, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)

    canvas = np.full((target_height, target_width, 3), background_bgr, dtype=np.uint8)
    x_offset = (target_width - new_w) // 2
    y_offset = (target_height - new_h) // 2
    canvas[y_offset:y_offset + new_h, x_offset:x_offset + new_w] = resized

    return A4FitResult(
        image=canvas,
        width_px=target_width,
        height_px=target_height,
        dpi=A4_DPI,
        width_mm=A4_WIDTH_MM,
        height_mm=A4_HEIGHT_MM,
        content_width_px=new_w,
        content_height_px=new_h,
        x_offset_px=x_offset,
        y_offset_px=y_offset,
        scale_factor=round(scale, 6),
        rotation_deg=rot,
    )


def save_a4_png(bgr: np.ndarray, path: Path, *, dpi: int = A4_DPI) -> None:
    """Atomically write PNG carrying explicit 300 DPI metadata for exact physical A4 output."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.png")
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    Image.fromarray(rgb).save(str(tmp), format="PNG", dpi=(dpi, dpi), compress_level=1)
    os.replace(str(tmp), str(path))
