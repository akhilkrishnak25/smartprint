from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

A4_WIDTH_MM = 210
A4_HEIGHT_MM = 297
A4_DPI = 300
A4_WIDTH_PX = 2480   # round(210 / 25.4 * 300) = 2480
A4_HEIGHT_PX = 3508  # round(297 / 25.4 * 300) = 3508

PAPER_DIMENSIONS_MM: Dict[str, Tuple[float, float]] = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A5": (148.0, 210.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
}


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
    paper_size: str = "A4"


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


def fit_image_to_paper_canvas(
    bgr: np.ndarray,
    *,
    paper_size: str = "A4",
    custom_width_mm: Optional[float] = None,
    custom_height_mm: Optional[float] = None,
    dpi: int = A4_DPI,
    rotation_deg: int = 0,
    margin_px: int = 0,
    background_bgr: Tuple[int, int, int] = (255, 255, 255),
) -> A4FitResult:
    """
    Proportionally fit a document image onto a target paper canvas (A4, A3, A5, Letter,
    Legal, custom mm, or 'original' to preserve natural pixel dimensions) without
    stretching, clipping, or distorting aspect ratio.
    """
    if bgr is None or bgr.size == 0:
        raise ValueError("Cannot fit an empty image to paper canvas.")

    rot = rotation_deg % 360
    work = rotate_bgr_right_angle(bgr, rot)
    src_h, src_w = work.shape[:2]

    if paper_size == "original":
        w_mm = int(round(src_w * 25.4 / float(dpi)))
        h_mm = int(round(src_h * 25.4 / float(dpi)))
        return A4FitResult(
            image=work.copy(),
            width_px=src_w,
            height_px=src_h,
            dpi=dpi,
            width_mm=max(1, w_mm),
            height_mm=max(1, h_mm),
            content_width_px=src_w,
            content_height_px=src_h,
            x_offset_px=0,
            y_offset_px=0,
            scale_factor=1.0,
            rotation_deg=rot,
            paper_size="original",
        )

    if paper_size == "custom" and custom_width_mm and custom_height_mm:
        mm_w = max(40.0, min(1200.0, float(custom_width_mm)))
        mm_h = max(40.0, min(1600.0, float(custom_height_mm)))
        resolved_label = "custom"
    else:
        resolved_label = next((k for k in PAPER_DIMENSIONS_MM if k.lower() == paper_size.lower()), "A4")
        mm_w, mm_h = PAPER_DIMENSIONS_MM[resolved_label]

    target_width = max(100, int(round((mm_w / 25.4) * float(dpi))))
    target_height = max(100, int(round((mm_h / 25.4) * float(dpi))))
    if resolved_label == "A4" and dpi == A4_DPI:
        target_width, target_height = A4_WIDTH_PX, A4_HEIGHT_PX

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
        dpi=dpi,
        width_mm=int(round(mm_w)),
        height_mm=int(round(mm_h)),
        content_width_px=new_w,
        content_height_px=new_h,
        x_offset_px=x_offset,
        y_offset_px=y_offset,
        scale_factor=round(scale, 6),
        rotation_deg=rot,
        paper_size=resolved_label,
    )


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
        paper_size="A4",
    )


def save_a4_png(bgr: np.ndarray, path: Path, *, dpi: int = A4_DPI) -> None:
    """Atomically write PNG carrying explicit 300 DPI metadata for exact physical A4 output."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.png")
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    Image.fromarray(rgb).save(str(tmp), format="PNG", dpi=(dpi, dpi), compress_level=1)
    os.replace(str(tmp), str(path))
