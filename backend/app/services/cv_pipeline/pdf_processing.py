from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List

import cv2
import numpy as np
import pymupdf as fitz


@dataclass
class PdfPageInspection:
    page_number: int
    width_pt: float
    height_pt: float
    orientation: str
    is_digital_vector: bool
    word_count: int


def inspect_pdf_pages(pdf_path: Path) -> List[PdfPageInspection]:
    """Inspect all pages of a PDF using PyMuPDF without modifying original layout."""
    pages: List[PdfPageInspection] = []
    with fitz.open(str(pdf_path)) as doc:
        for idx in range(doc.page_count):
            page = doc[idx]
            words = page.get_text("words")
            drawings = page.get_drawings()
            is_digital = len(words) >= 3 or len(drawings) >= 5
            rect = page.rect
            orient = "landscape" if rect.width > rect.height else "portrait"
            pages.append(
                PdfPageInspection(
                    page_number=idx + 1,
                    width_pt=round(float(rect.width), 2),
                    height_pt=round(float(rect.height), 2),
                    orientation=orient,
                    is_digital_vector=is_digital,
                    word_count=len(words),
                )
            )
    return pages


def render_pdf_page_image(
    pdf_path: Path,
    page_number: int,
    *,
    dpi: float = 150.0,
    max_dim: int = 1800,
) -> np.ndarray:
    """Render a single 1-based PDF page cleanly to OpenCV BGR capped at `max_dim` px."""
    with fitz.open(str(pdf_path)) as doc:
        idx = max(0, min(page_number - 1, doc.page_count - 1))
        page = doc[idx]
        rect = page.rect
        longest = max(float(rect.width), float(rect.height), 1.0)
        scale = min(dpi / 72.0, float(max_dim) / longest)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        if pix.n >= 4:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 1:
            return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
