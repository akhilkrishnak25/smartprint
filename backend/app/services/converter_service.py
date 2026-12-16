from __future__ import annotations

import io
import logging
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import List, Optional

import pymupdf as fitz
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

logger = logging.getLogger(__name__)

DANGEROUS_EXTENSIONS = {
    "exe", "msi", "bat", "cmd", "ps1", "vbs", "js", "jse", "wsf", "scr",
    "com", "pif", "sh", "bash", "dll", "sys", "reg", "hta", "jar", "py",
}


class DocumentValidationError(Exception):
    def __init__(self, code: str, user_message: str):
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message


class PasswordRequiredError(DocumentValidationError):
    def __init__(self):
        super().__init__(
            "PASSWORD_REQUIRED",
            "This PDF is password-protected. Please enter the document password to continue.",
        )


class InvalidPasswordError(DocumentValidationError):
    def __init__(self):
        super().__init__(
            "INVALID_PASSWORD",
            "The password entered for this PDF is incorrect. Please check and try again.",
        )


def sanitize_filename(filename: str) -> str:
    base = Path(filename).name.strip() or "document"
    cleaned = "".join(ch if (ch.isalnum() or ch in "._- ") else "_" for ch in base)
    return cleaned[:180] or "document"


def validate_file_extension(filename: str, allowed_extensions: List[str]) -> str:
    ext = Path(filename).suffix.lower().lstrip(".")
    if not ext or ext in DANGEROUS_EXTENSIONS:
        raise DocumentValidationError(
            "UNSAFE_FILE_TYPE",
            "This file type is not permitted for security reasons.",
        )
    allowed = {e.lower().lstrip(".") for e in allowed_extensions}
    if ext not in allowed:
        raise DocumentValidationError(
            "UNSUPPORTED_FORMAT",
            f"Unsupported file format '.{ext}'. Allowed formats: {', '.join(sorted(allowed)).upper()}.",
        )
    return ext


def _find_soffice() -> Optional[str]:
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found
    for win_path in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(win_path).exists():
            return win_path
    return None


def _is_low_memory_container() -> bool:
    """Detect memory-constrained containers (e.g. 512MB Render free tier) to avoid LibreOffice OOM kills."""
    for cgroup_file in (
        Path("/sys/fs/cgroup/memory.max"),
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ):
        try:
            if cgroup_file.exists():
                raw = cgroup_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    limit_mb = int(raw) / (1024 * 1024)
                    if 64 <= limit_mb <= 850:
                        return True
        except Exception:
            pass
    return False


def _convert_office_with_libreoffice(input_path: Path, out_dir: Path) -> Optional[Path]:
    if _is_low_memory_container():
        logger.info("Low-memory container detected; using lightweight Python Office converter for %s.", input_path.name)
        return None
    soffice = _find_soffice()
    if not soffice:
        return None
    try:
        proc = subprocess.run(
            [soffice, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", str(out_dir), str(input_path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        expected = out_dir / f"{input_path.stem}.pdf"
        if proc.returncode == 0 and expected.exists() and expected.stat().st_size > 0:
            return expected
        logger.warning("LibreOffice conversion exited %s: %s", proc.returncode, proc.stderr)
    except Exception as exc:
        logger.warning("LibreOffice conversion failed, using Python fallback: %s", exc)
    return None


def _convert_docx_fallback(input_path: Path, output_pdf: Path) -> None:
    from docx import Document

    doc = Document(str(input_path))
    c = rl_canvas.Canvas(str(output_pdf), pagesize=A4)
    width, height = A4
    margin_x = 18 * mm
    y = height - 20 * mm
    line_height = 5.5 * mm
    max_chars = 90

    c.setFont("Helvetica", 11)
    has_content = False

    def write_line(text: str, bold: bool = False, size: int = 11):
        nonlocal y, has_content
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        words = text.split()
        if not words:
            y -= line_height * 0.6
            if y < 20 * mm:
                c.showPage()
                y = height - 20 * mm
            return
        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if len(candidate) > max_chars:
                c.drawString(margin_x, y, line)
                has_content = True
                y -= line_height
                if y < 20 * mm:
                    c.showPage()
                    c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
                    y = height - 20 * mm
                line = word
            else:
                line = candidate
        if line:
            c.drawString(margin_x, y, line)
            has_content = True
            y -= line_height
            if y < 20 * mm:
                c.showPage()
                c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
                y = height - 20 * mm

    for para in doc.paragraphs:
        style_name = (para.style.name or "").lower() if para.style else ""
        is_heading = "heading" in style_name or "title" in style_name
        write_line(para.text, bold=is_heading, size=13 if is_heading else 11)

    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip().replace("\n", " ") for cell in row.cells)
            if row_text.strip(" |"):
                write_line(row_text, bold=False, size=10)

    if not has_content:
        c.drawString(margin_x, y, " ")
    c.save()


def _convert_pptx_fallback(input_path: Path, output_pdf: Path) -> None:
    from pptx import Presentation

    prs = Presentation(str(input_path))
    c = rl_canvas.Canvas(str(output_pdf), pagesize=(A4[1], A4[0]))  # Landscape slides
    width, height = A4[1], A4[0]
    margin_x = 20 * mm

    if len(prs.slides) == 0:
        c.setFont("Helvetica", 12)
        c.drawString(margin_x, height - 25 * mm, "(Empty presentation)")
        c.save()
        return

    for idx, slide in enumerate(prs.slides, start=1):
        y = height - 24 * mm
        c.setFont("Helvetica-Bold", 15)
        title_text = slide.shapes.title.text.strip() if slide.shapes.title and slide.shapes.title.text else f"Slide {idx}"
        c.drawString(margin_x, y, title_text[:95])
        y -= 12 * mm
        c.setFont("Helvetica", 11)

        for shape in slide.shapes:
            if not shape.has_text_frame or shape == slide.shapes.title:
                continue
            for paragraph in shape.text_frame.paragraphs:
                text = paragraph.text.strip()
                if not text:
                    continue
                for start in range(0, len(text), 95):
                    c.drawString(margin_x + 4 * mm, y, text[start:start + 95])
                    y -= 6.5 * mm
                    if y < 18 * mm:
                        break
        c.setFont("Helvetica", 9)
        c.drawRightString(width - margin_x, 10 * mm, f"Slide {idx} of {len(prs.slides)}")
        c.showPage()
    c.save()


def validate_and_convert_to_pdf(
    input_path: Path,
    extension: str,
    working_dir: Path,
    password: Optional[str] = None,
) -> Path:
    """
    Validate file integrity (magic bytes, structure, encryption) and produce an
    unencrypted PDF copy in `working_dir`. Never stores passwords.
    """
    working_dir.mkdir(parents=True, exist_ok=True)
    out_pdf = working_dir / f"{input_path.stem}_working.pdf"

    if extension == "pdf":
        with open(input_path, "rb") as f:
            header = f.read(1024)
        if b"%PDF" not in header:
            raise DocumentValidationError(
                "CORRUPTED_PDF",
                "The uploaded PDF file appears to be corrupted or invalid.",
            )
        try:
            doc = fitz.open(str(input_path))
        except Exception as exc:
            raise DocumentValidationError(
                "CORRUPTED_PDF",
                "Unable to open this PDF. The file may be corrupted.",
            ) from exc

        needs_rewrite = False
        try:
            if doc.needs_pass:
                if not password:
                    raise PasswordRequiredError()
                auth_ok = doc.authenticate(password)
                if not auth_ok:
                    raise InvalidPasswordError()
                needs_rewrite = True

            if doc.page_count == 0:
                raise DocumentValidationError("CORRUPTED_PDF", "This PDF has no readable pages.")

            # Touch first page rect to ensure the page tree is structurally readable
            _ = doc[0].rect

            if needs_rewrite:
                # Save a fast unencrypted working copy without expensive stream recompression
                doc.save(str(out_pdf), deflate=False, garbage=0)
        except DocumentValidationError:
            raise
        except Exception as exc:
            raise DocumentValidationError(
                "CORRUPTED_PDF",
                "Failed to read PDF pages. The file may be damaged.",
            ) from exc
        finally:
            doc.close()

        if not needs_rewrite:
            shutil.copy2(input_path, out_pdf)

        return out_pdf

    if extension in {"jpg", "jpeg", "png"}:
        try:
            with Image.open(input_path) as raw_img:
                if extension in {"jpg", "jpeg"}:
                    try:
                        raw_img.draft("RGB", (2400, 2400))
                    except Exception:
                        pass
                # Apply EXIF orientation tag safely without altering content
                img = ImageOps.exif_transpose(raw_img)
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    if img.mode == "P":
                        img = img.convert("RGBA")
                    bg.paste(img, mask=img.split()[-1] if "A" in img.getbands() else None)
                    rgb_img = bg
                elif img.mode != "RGB":
                    rgb_img = img.convert("RGB")
                else:
                    rgb_img = img

                # Cap oversized phone camera photos (>2400px) to ~220+ DPI A4 ceiling for fast processing
                max_dim = 2400
                w_px, h_px = rgb_img.size
                if max(w_px, h_px) > max_dim:
                    scale = max_dim / float(max(w_px, h_px))
                    rgb_img = rgb_img.resize(
                        (max(64, int(round(w_px * scale))), max(64, int(round(h_px * scale)))),
                        Image.Resampling.LANCZOS,
                    )

                # Embed image cleanly into a PDF page sized to its aspect ratio at 150 DPI equivalent
                dpi = raw_img.info.get("dpi", (150, 150))
                dpi_x = dpi[0] if isinstance(dpi, tuple) and dpi[0] >= 72 else 150
                dpi_y = dpi[1] if isinstance(dpi, tuple) and dpi[1] >= 72 else 150
                pt_w = max(72.0, rgb_img.width * 72.0 / dpi_x)
                pt_h = max(72.0, rgb_img.height * 72.0 / dpi_y)

                buf = io.BytesIO()
                if extension == "png" and max(rgb_img.size) <= 1600:
                    rgb_img.save(buf, format="PNG", compress_level=1)
                else:
                    rgb_img.save(buf, format="JPEG", quality=92)

                doc = fitz.open()
                page = doc.new_page(width=pt_w, height=pt_h)
                page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), stream=buf.getvalue())
                doc.save(str(out_pdf), deflate=False, garbage=0)
                doc.close()
                return out_pdf
        except DocumentValidationError:
            raise
        except Exception as exc:
            raise DocumentValidationError(
                "CORRUPTED_IMAGE",
                "The uploaded image appears to be corrupted or unreadable.",
            ) from exc

    if extension in {"docx", "pptx"}:
        try:
            with zipfile.ZipFile(input_path, "r") as zf:
                names = set(zf.namelist())
                expected = "word/document.xml" if extension == "docx" else "ppt/presentation.xml"
                if expected not in names:
                    raise DocumentValidationError(
                        "CORRUPTED_OFFICE_FILE",
                        f"The uploaded .{extension.upper()} file is invalid or damaged.",
                    )
        except DocumentValidationError:
            raise
        except Exception as exc:
            raise DocumentValidationError(
                "CORRUPTED_OFFICE_FILE",
                f"Unable to read .{extension.upper()} file. Please verify it is not corrupted.",
            ) from exc

        converted = _convert_office_with_libreoffice(input_path, working_dir)
        if converted:
            shutil.move(str(converted), str(out_pdf))
            return out_pdf

        try:
            if extension == "docx":
                _convert_docx_fallback(input_path, out_pdf)
            else:
                _convert_pptx_fallback(input_path, out_pdf)
            return out_pdf
        except Exception as exc:
            raise DocumentValidationError(
                "CONVERSION_FAILED",
                f"Could not convert .{extension.upper()} document to PDF.",
            ) from exc

    raise DocumentValidationError("UNSUPPORTED_FORMAT", f"Unsupported format '.{extension}'.")


def merge_pdfs(pdf_paths: List[Path], merged_output: Path) -> Path:
    if len(pdf_paths) == 1:
        shutil.copy2(pdf_paths[0], merged_output)
        return merged_output
    merged = fitz.open()
    try:
        for p in pdf_paths:
            with fitz.open(str(p)) as part:
                merged.insert_pdf(part)
            fitz.TOOLS.store_shrink(100)
        merged.save(str(merged_output), deflate=False, garbage=0)
    finally:
        merged.close()
    return merged_output
