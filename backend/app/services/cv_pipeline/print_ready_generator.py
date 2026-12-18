from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import cv2
import pymupdf as fitz

PAPER_SIZES_PT = {
    "A4": (595.28, 841.89),
    "A3": (841.89, 1190.55),
    "Letter": (612.0, 792.0),
    "Legal": (612.0, 1008.0),
}


@dataclass
class PrintPageInput:
    page_number: int
    user_rotation_deg: int = 0
    processed_image_path: Optional[Path] = None  # Lossless PNG when raster-processed by CV pipeline


def _resolve_target_box(
    eff_w: float,
    eff_h: float,
    paper_size: str,
    orientation: str,
) -> tuple[float, float]:
    base_w, base_h = PAPER_SIZES_PT.get(paper_size, PAPER_SIZES_PT["A4"])
    if orientation == "landscape":
        return max(base_w, base_h), min(base_w, base_h)
    if orientation == "portrait":
        return min(base_w, base_h), max(base_w, base_h)
    # auto
    if eff_w > eff_h:
        return max(base_w, base_h), min(base_w, base_h)
    return min(base_w, base_h), max(base_w, base_h)


def build_cv_print_ready_pdf(
    source_pdf_path: Path,
    output_pdf_path: Path,
    pages: List[PrintPageInput],
    *,
    paper_size: str = "A4",
    scaling: str = "fit",
    orientation: str = "auto",
    color_mode: str = "color",
    margin_pt: float = 12.0,
) -> Path:
    """
    Generate a high-resolution print-ready PDF mixing lossless vector PDF pages
    and processed PNG raster pages (avoiding lossy JPEG recompression).
    """
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    src_doc = fitz.open(str(source_pdf_path))
    out_doc = fitz.open()
    tmp_gray_files: List[Path] = []

    try:
        for p_item in pages:
            img_path = p_item.processed_image_path
            rot = p_item.user_rotation_deg % 360

            if img_path is not None and img_path.exists():
                embed_path = img_path
                img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
                if img is None:
                    continue
                if rot == 90:
                    img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
                elif rot == 180:
                    img = cv2.rotate(img, cv2.ROTATE_180)
                elif rot == 270:
                    img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)

                if color_mode == "bw" and img.ndim == 3:
                    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

                if rot != 0 or color_mode == "bw":
                    tmp_path = output_pdf_path.parent / f"_tmp_print_p{p_item.page_number}.png"
                    cv2.imwrite(str(tmp_path), img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                    tmp_gray_files.append(tmp_path)
                    embed_path = tmp_path

                ih, iw = img.shape[:2]
                target_w, target_h = _resolve_target_box(float(iw), float(ih), paper_size, orientation)
                out_page = out_doc.new_page(width=target_w, height=target_h)

                img_ratio = max(float(iw), float(ih)) / max(1.0, min(float(iw), float(ih)))
                target_ratio = max(target_w, target_h) / max(1.0, min(target_w, target_h))
                eff_margin = 0.0 if abs(img_ratio - target_ratio) <= 0.03 else margin_pt

                avail_w = max(20.0, target_w - 2.0 * eff_margin)
                avail_h = max(20.0, target_h - 2.0 * eff_margin)
                scale = min(avail_w / max(1.0, float(iw)), avail_h / max(1.0, float(ih)))
                if scaling == "actual":
                    # Map 300 DPI A4 master (2480x3508) directly 1:1 to 210x297 mm points
                    dpi_base = 300.0 if (iw, ih) in ((2480, 3508), (3508, 2480)) else 200.0
                    pt_w = float(iw) * (72.0 / dpi_base)
                    pt_h = float(ih) * (72.0 / dpi_base)
                    s_act = min(1.0, target_w / max(1.0, pt_w), target_h / max(1.0, pt_h))
                    draw_w, draw_h = pt_w * s_act, pt_h * s_act
                else:
                    draw_w, draw_h = float(iw) * scale, float(ih) * scale

                x0 = (target_w - draw_w) / 2.0
                y0 = (target_h - draw_h) / 2.0
                rect = fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h)
                out_page.insert_image(rect, filename=str(embed_path), keep_proportion=True)
            else:
                idx = p_item.page_number - 1
                if idx < 0 or idx >= src_doc.page_count:
                    continue
                src_page = src_doc[idx]
                s_rect = src_page.rect
                eff_w = s_rect.height if rot in (90, 270) else s_rect.width
                eff_h = s_rect.width if rot in (90, 270) else s_rect.height
                target_w, target_h = _resolve_target_box(eff_w, eff_h, paper_size, orientation)
                out_page = out_doc.new_page(width=target_w, height=target_h)

                if scaling == "actual":
                    s_act = min(1.0, target_w / max(1.0, eff_w), target_h / max(1.0, eff_h))
                    draw_w, draw_h = eff_w * s_act, eff_h * s_act
                else:
                    avail_w = max(20.0, target_w - 2.0 * margin_pt)
                    avail_h = max(20.0, target_h - 2.0 * margin_pt)
                    s_fit = min(avail_w / max(1.0, eff_w), avail_h / max(1.0, eff_h))
                    draw_w, draw_h = eff_w * s_fit, eff_h * s_fit

                x0 = (target_w - draw_w) / 2.0
                y0 = (target_h - draw_h) / 2.0
                out_page.show_pdf_page(
                    fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h),
                    src_doc,
                    idx,
                    rotate=rot,
                    keep_proportion=True,
                )

        out_doc.save(str(output_pdf_path), deflate=False, garbage=0)
    finally:
        src_doc.close()
        out_doc.close()
        for t in tmp_gray_files:
            t.unlink(missing_ok=True)
        fitz.TOOLS.store_shrink(100)

    return output_pdf_path
