from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image, ImageOps

from app.services.converter_service import (
    DocumentValidationError,
    merge_pdfs,
    sanitize_filename,
    validate_and_convert_to_pdf,
    validate_file_extension,
)

logger = logging.getLogger(__name__)

CV_SUPPORTED_EXTENSIONS = ["jpg", "jpeg", "png", "pdf"]
MAX_IMAGE_MAGIC_BYTES = {
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "pdf": (b"%PDF",),
}


@dataclass
class DocumentPageInput:
    page_number: int
    source_type: str  # "image" | "digital_pdf" | "scanned_pdf"
    width: int
    height: int
    original_image_path: Optional[Path] = None


@dataclass
class PreparedUploadDocument:
    filename: str
    extension: str
    file_size_bytes: int
    total_pages: int
    working_pdf_path: Path
    pages: List[DocumentPageInput]


def validate_uploaded_file(
    file_path: Path,
    original_filename: str,
    *,
    allowed_extensions: Optional[List[str]] = None,
    max_size_mb: int = 25,
) -> str:
    """Validate extension, size bounds, and file signature without mutating original."""
    safe_name = sanitize_filename(original_filename)
    allowed = allowed_extensions or CV_SUPPORTED_EXTENSIONS
    ext = validate_file_extension(safe_name, allowed)

    if not file_path.exists():
        raise DocumentValidationError("MISSING_FILE", "Uploaded file could not be located on disk.")

    size = file_path.stat().st_size
    if size <= 0:
        raise DocumentValidationError("EMPTY_FILE", f"'{safe_name}' is empty.")
    if size > max_size_mb * 1024 * 1024:
        raise DocumentValidationError("FILE_TOO_LARGE", f"'{safe_name}' exceeds {max_size_mb} MB limit.")

    header = file_path.read_bytes()[:16]
    signatures = MAX_IMAGE_MAGIC_BYTES.get(ext)
    if signatures and not any(header.startswith(sig) for sig in signatures):
        raise DocumentValidationError(
            "CORRUPTED_FILE",
            f"'{safe_name}' does not match a valid {ext.upper()} header.",
        )
    return ext


def load_bgr_with_exif(image_path: Path, max_dim: Optional[int] = None) -> np.ndarray:
    """Load an image honoring EXIF Orientation tags and convert to OpenCV BGR."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.split()[3])
            rgb = np.array(canvas)
        else:
            rgb = np.array(img.convert("RGB"))

    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    if max_dim and max(bgr.shape[:2]) > max_dim:
        h, w = bgr.shape[:2]
        scale = float(max_dim) / float(max(h, w))
        bgr = cv2.resize(
            bgr,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return bgr


def _classify_pdf_page(page: fitz.Page) -> str:
    """Distinguish vector digital PDF pages from pure scanned image PDF pages."""
    words = page.get_text("words")
    drawings = page.get_drawings()
    if len(words) >= 3 or len(drawings) >= 5:
        return "digital_pdf"
    return "scanned_pdf"


def prepare_uploaded_document(
    staged_files: List[tuple[Path, str, str, Optional[str]]],
    work_dir: Path,
    orig_dir: Path,
) -> PreparedUploadDocument:
    """
    Preserve untouched originals in `orig_dir`, normalize inputs to PDF in `work_dir`,
    and record per-page raster/vector inputs for Stage 1 CV processing.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    orig_dir.mkdir(parents=True, exist_ok=True)

    converted_pdfs: List[Path] = []
    source_meta: List[Dict[str, object]] = []
    total_size = 0
    names: List[str] = []
    exts: List[str] = []

    for idx, (src_path, ext, safe_name, password) in enumerate(staged_files):
        total_size += src_path.stat().st_size if src_path.exists() else 0
        names.append(safe_name)
        exts.append(ext)
        pdf_part = validate_and_convert_to_pdf(src_path, ext, work_dir, password=password)
        converted_pdfs.append(pdf_part)
        source_meta.append({"src_path": src_path, "ext": ext, "name": safe_name})

    working_pdf = work_dir / "merged_working.pdf"
    merge_pdfs(converted_pdfs, working_pdf)

    pages: List[DocumentPageInput] = []
    page_counter = 1
    for item, part_pdf in zip(source_meta, converted_pdfs):
        src_path = Path(str(item["src_path"]))
        ext = str(item["ext"]).lower()
        if ext in ("jpg", "jpeg", "png"):
            bgr = load_bgr_with_exif(src_path)
            h, w = bgr.shape[:2]
            raw_copy = work_dir / f"source_page_{page_counter}.png"
            cv2.imwrite(str(raw_copy), bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            pages.append(
                DocumentPageInput(
                    page_number=page_counter,
                    source_type="image",
                    width=w,
                    height=h,
                    original_image_path=raw_copy,
                )
            )
            page_counter += 1
        elif ext == "pdf":
            with fitz.open(str(part_pdf)) as doc:
                for p_idx in range(doc.page_count):
                    page = doc[p_idx]
                    ptype = _classify_pdf_page(page)
                    raw_copy = work_dir / f"source_page_{page_counter}.png"
                    if ptype == "scanned_pdf":
                        pix = page.get_pixmap(matrix=fitz.Matrix(200 / 72.0, 200 / 72.0), alpha=False)
                        pix.save(str(raw_copy))
                        w, h = pix.width, pix.height
                    else:
                        w, h = int(round(page.rect.width)), int(round(page.rect.height))
                    pages.append(
                        DocumentPageInput(
                            page_number=page_counter,
                            source_type=ptype,
                            width=w,
                            height=h,
                            original_image_path=raw_copy if ptype == "scanned_pdf" else None,
                        )
                    )
                    page_counter += 1
        else:
            # Office documents converted via converter_service -> digital vector PDFs
            with fitz.open(str(part_pdf)) as doc:
                for p_idx in range(doc.page_count):
                    page = doc[p_idx]
                    pages.append(
                        DocumentPageInput(
                            page_number=page_counter,
                            source_type="digital_pdf",
                            width=int(round(page.rect.width)),
                            height=int(round(page.rect.height)),
                            original_image_path=None,
                        )
                    )
                    page_counter += 1

    return PreparedUploadDocument(
        filename=names[0] if len(names) == 1 else f"{names[0]} (+{len(names) - 1} more)",
        extension=exts[0] if len(exts) == 1 else "multi",
        file_size_bytes=total_size,
        total_pages=len(pages),
        working_pdf_path=working_pdf,
        pages=pages,
    )
