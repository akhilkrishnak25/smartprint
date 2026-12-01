from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pymupdf as fitz
from PIL import Image

from app.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class PrinterInfo:
    printer_name: str
    is_default: bool
    is_available: bool
    status: str  # online | offline | busy | paper_out | paper_jam | paused | error | unavailable
    message: str
    supports_color: bool
    supports_duplex: bool
    supported_paper_sizes: List[str]
    queue_length: int = 0


@dataclass
class SpoolJobInfo:
    spool_job_id: str
    document_name: str
    status: str  # submitted | processing | completed | failed | cancelled | unknown
    raw_status: str


class BasePrinterBackend(ABC):
    @abstractmethod
    def list_printers(self) -> List[PrinterInfo]:
        raise NotImplementedError

    @abstractmethod
    def get_printer_status(self, printer_name: Optional[str]) -> PrinterInfo:
        raise NotImplementedError

    @abstractmethod
    def list_queue(self, printer_name: Optional[str]) -> List[SpoolJobInfo]:
        raise NotImplementedError

    @abstractmethod
    def submit_pdf(
        self,
        *,
        printer_name: str,
        pdf_path: Path,
        job_title: str,
        copies: int,
        color_mode: str,
        print_side: str,
        paper_size: str,
    ) -> SpoolJobInfo:
        raise NotImplementedError

    @abstractmethod
    def get_job_status(self, printer_name: str, spool_job_id: str) -> SpoolJobInfo:
        raise NotImplementedError

    @abstractmethod
    def cancel_job(self, printer_name: str, spool_job_id: str) -> bool:
        raise NotImplementedError


class WindowsSpoolerPrinterBackend(BasePrinterBackend):
    """Real Windows Print Spooler integration via pywin32 (win32print + win32ui GDI)."""

    def _import_win32(self):
        import win32con
        import win32print
        import win32ui
        from PIL import ImageWin
        return win32print, win32ui, win32con, ImageWin

    def _decode_printer_status(self, status_flags: int, attributes: int, win32print) -> tuple[str, bool, str]:
        if attributes & getattr(win32print, "PRINTER_ATTRIBUTE_WORK_OFFLINE", 0x00000400):
            return "offline", False, "Printer is set to Work Offline in Windows."
        if status_flags & getattr(win32print, "PRINTER_STATUS_OFFLINE", 0x00000080):
            return "offline", False, "Printer is offline."
        if status_flags & getattr(win32print, "PRINTER_STATUS_PAPER_JAM", 0x00000008):
            return "paper_jam", False, "Printer reports a paper jam."
        if status_flags & getattr(win32print, "PRINTER_STATUS_PAPER_OUT", 0x00000010):
            return "paper_out", False, "Printer is out of paper."
        if status_flags & getattr(win32print, "PRINTER_STATUS_DOOR_OPEN", 0x00400000):
            return "error", False, "Printer cover/door is open."
        if status_flags & getattr(win32print, "PRINTER_STATUS_ERROR", 0x00000002):
            return "error", False, "Printer reports a hardware error."
        if status_flags & getattr(win32print, "PRINTER_STATUS_PAUSED", 0x00000001):
            return "paused", False, "Printer queue is paused."
        if status_flags & (
            getattr(win32print, "PRINTER_STATUS_BUSY", 0x00000200)
            | getattr(win32print, "PRINTER_STATUS_PRINTING", 0x00000400)
        ):
            return "busy", True, "Printer is currently busy printing."
        return "online", True, "Printer is ready."

    def list_printers(self) -> List[PrinterInfo]:
        try:
            win32print, _, win32con, _ = self._import_win32()
        except Exception as exc:
            logger.error("pywin32 unavailable: %s", exc)
            return []

        try:
            default_name = win32print.GetDefaultPrinter()
        except Exception:
            default_name = ""

        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        printers_raw = win32print.EnumPrinters(flags, None, 2)
        results: List[PrinterInfo] = []

        for p in printers_raw:
            name = p.get("pPrinterName", "")
            status_str, is_avail, msg = self._decode_printer_status(
                int(p.get("Status", 0)), int(p.get("Attributes", 0)), win32print
            )
            devmode = p.get("pDevMode")
            supports_color = True
            supports_duplex = False
            if devmode is not None:
                fields = int(getattr(devmode, "Fields", 0) or 0)
                if fields & getattr(win32con, "DM_DUPLEX", 0x00001000):
                    supports_duplex = bool(int(getattr(devmode, "Duplex", 1) or 1) > 1)
                if fields & getattr(win32con, "DM_COLOR", 0x00000800):
                    supports_color = bool(int(getattr(devmode, "Color", 2) or 2) == getattr(win32con, "DMCOLOR_COLOR", 2))

            results.append(
                PrinterInfo(
                    printer_name=name,
                    is_default=(name == default_name),
                    is_available=is_avail,
                    status=status_str,
                    message=msg,
                    supports_color=supports_color,
                    supports_duplex=supports_duplex,
                    supported_paper_sizes=["A4", "A3", "Letter", "Legal"],
                    queue_length=int(p.get("cJobs", 0)),
                )
            )
        return results

    def get_printer_status(self, printer_name: Optional[str]) -> PrinterInfo:
        printers = self.list_printers()
        if not printers:
            return PrinterInfo(
                printer_name=printer_name or "No Printer Configured",
                is_default=False,
                is_available=False,
                status="unavailable",
                message="No physical or virtual Windows printers detected on this system.",
                supports_color=True,
                supports_duplex=False,
                supported_paper_sizes=["A4", "Letter"],
                queue_length=0,
            )

        if printer_name:
            for p in printers:
                if p.printer_name == printer_name:
                    return p
            # Requested printer missing -> report offline/unavailable honestly
            return PrinterInfo(
                printer_name=printer_name,
                is_default=False,
                is_available=False,
                status="offline",
                message=f"Configured printer '{printer_name}' was not found in Windows Print Spooler.",
                supports_color=True,
                supports_duplex=False,
                supported_paper_sizes=["A4", "Letter"],
                queue_length=0,
            )

        for p in printers:
            if p.is_default:
                return p
        return printers[0]

    def _decode_spool_job_status(self, status_bits: int, win32print) -> tuple[str, str]:
        if status_bits & (
            getattr(win32print, "JOB_STATUS_ERROR", 0x0002)
            | getattr(win32print, "JOB_STATUS_BLOCKED_DEVQ", 0x0200)
            | getattr(win32print, "JOB_STATUS_PAPEROUT", 0x0040)
        ):
            return "failed", f"Spooler error flags: {status_bits}"
        if status_bits & getattr(win32print, "JOB_STATUS_DELETED", 0x0100):
            return "cancelled", "Cancelled in spooler"
        if status_bits & (
            getattr(win32print, "JOB_STATUS_COMPLETE", 0x1000)
            | getattr(win32print, "JOB_STATUS_PRINTED", 0x0080)
        ):
            return "completed", "Confirmed printed by spooler"
        if status_bits & (
            getattr(win32print, "JOB_STATUS_PRINTING", 0x0010)
            | getattr(win32print, "JOB_STATUS_SPOOLING", 0x0008)
        ):
            return "processing", "Spooling / printing"
        return "submitted", f"Queued (flags={status_bits})"

    def list_queue(self, printer_name: Optional[str]) -> List[SpoolJobInfo]:
        info = self.get_printer_status(printer_name)
        if info.status == "unavailable":
            return []
        try:
            win32print, _, _, _ = self._import_win32()
            h = win32print.OpenPrinter(info.printer_name)
            try:
                jobs = win32print.EnumJobs(h, 0, -1, 1)
                out: List[SpoolJobInfo] = []
                for j in jobs:
                    st, raw = self._decode_spool_job_status(int(j.get("Status", 0)), win32print)
                    out.append(
                        SpoolJobInfo(
                            spool_job_id=str(j.get("JobId")),
                            document_name=str(j.get("pDocument", "")),
                            status=st,
                            raw_status=raw,
                        )
                    )
                return out
            finally:
                win32print.ClosePrinter(h)
        except Exception as exc:
            logger.warning("Failed to list Windows print queue: %s", exc)
            return []

    def submit_pdf(
        self,
        *,
        printer_name: str,
        pdf_path: Path,
        job_title: str,
        copies: int,
        color_mode: str,
        print_side: str,
        paper_size: str,
    ) -> SpoolJobInfo:
        win32print, win32ui, win32con, ImageWin = self._import_win32()
        status_info = self.get_printer_status(printer_name)
        if not status_info.is_available:
            raise RuntimeError(status_info.message)

        h_printer = win32print.OpenPrinter(printer_name)
        try:
            props = win32print.GetPrinter(h_printer, 2)
            devmode = props.get("pDevMode")
            if devmode is not None:
                devmode.Copies = max(1, copies)
                devmode.Color = win32con.DMCOLOR_MONOCHROME if color_mode == "bw" else win32con.DMCOLOR_COLOR
                if print_side == "double" and status_info.supports_duplex:
                    devmode.Duplex = win32con.DMDUP_VERTICAL
                else:
                    devmode.Duplex = win32con.DMDUP_SIMPLEX
                paper_map = {
                    "A4": win32con.DMPAPER_A4,
                    "A3": win32con.DMPAPER_A3,
                    "Letter": win32con.DMPAPER_LETTER,
                    "Legal": win32con.DMPAPER_LEGAL,
                }
                if paper_size in paper_map:
                    devmode.PaperSize = paper_map[paper_size]

            hdc = win32ui.CreateDC()
            hdc.CreatePrinterDC(printer_name)
            try:
                printable_w = hdc.GetDeviceCaps(win32con.HORZRES)
                printable_h = hdc.GetDeviceCaps(win32con.VERTRES)

                doc = fitz.open(str(pdf_path))
                try:
                    hdc.StartDoc(job_title)
                    try:
                        # If driver doesn't apply devmode copies reliably, handle via copy loop only if copies == 1;
                        # otherwise honor driver Copies OR emit explicit copies when virtual PDF printer is used.
                        for _copy_idx in range(max(1, copies)):
                            for page in doc:
                                pix = page.get_pixmap(dpi=220, colorspace=fitz.csGRAY if color_mode == "bw" else fitz.csRGB, alpha=False)
                                mode = "L" if pix.n == 1 else "RGB"
                                img = Image.frombytes(mode, [pix.width, pix.height], pix.samples).convert("RGB")
                                hdc.StartPage()
                                dib = ImageWin.Dib(img)
                                scale = min(printable_w / max(img.width, 1), printable_h / max(img.height, 1))
                                dst_w = int(img.width * scale)
                                dst_h = int(img.height * scale)
                                x0 = max(0, (printable_w - dst_w) // 2)
                                y0 = max(0, (printable_h - dst_h) // 2)
                                dib.draw(hdc.GetHandleOutput(), (x0, y0, x0 + dst_w, y0 + dst_h))
                                hdc.EndPage()
                        hdc.EndDoc()
                    except Exception:
                        hdc.AbortDoc()
                        raise
                finally:
                    doc.close()
            finally:
                hdc.DeleteDC()

            # Inspect spooler for matching document job ID
            spool_id = ""
            jobs = win32print.EnumJobs(h_printer, 0, -1, 1)
            for j in reversed(jobs):
                if j.get("pDocument") == job_title:
                    spool_id = str(j.get("JobId"))
                    break

            return SpoolJobInfo(
                spool_job_id=spool_id or f"win-{uuid.uuid4().hex[:8]}",
                document_name=job_title,
                status="submitted",
                raw_status="Submitted to Windows Print Spooler",
            )
        finally:
            win32print.ClosePrinter(h_printer)

    def get_job_status(self, printer_name: str, spool_job_id: str) -> SpoolJobInfo:
        try:
            win32print, _, _, _ = self._import_win32()
            h = win32print.OpenPrinter(printer_name)
            try:
                if spool_job_id.isdigit():
                    try:
                        job = win32print.GetJob(h, int(spool_job_id), 1)
                        st, raw = self._decode_spool_job_status(int(job.get("Status", 0)), win32print)
                        return SpoolJobInfo(spool_job_id, str(job.get("pDocument", "")), st, raw)
                    except Exception:
                        # Spooler often removes jobs immediately once sent to printer without bidirectional driver
                        p_info = self.get_printer_status(printer_name)
                        if p_info.status in ("paper_out", "paper_jam", "error", "offline"):
                            return SpoolJobInfo(spool_job_id, "", "failed", p_info.message)
                        return SpoolJobInfo(
                            spool_job_id,
                            "",
                            "unknown",
                            "Job left Windows Print Spooler; hardware completion confirmation depends on printer driver.",
                        )
                return SpoolJobInfo(spool_job_id, "", "unknown", "Non-numeric spooler ID")
            finally:
                win32print.ClosePrinter(h)
        except Exception as exc:
            return SpoolJobInfo(spool_job_id, "", "unknown", str(exc))

    def cancel_job(self, printer_name: str, spool_job_id: str) -> bool:
        try:
            win32print, _, _, _ = self._import_win32()
            if not spool_job_id.isdigit():
                return False
            h = win32print.OpenPrinter(printer_name)
            try:
                win32print.SetJob(h, int(spool_job_id), 0, None, win32print.JOB_CONTROL_CANCEL)
                return True
            finally:
                win32print.ClosePrinter(h)
        except Exception as exc:
            logger.warning("Cancel Windows spool job failed: %s", exc)
            return False


class CupsPrinterBackend(BasePrinterBackend):
    """Linux/macOS CUPS integration via lpstat, lp, and cancel."""

    def list_printers(self) -> List[PrinterInfo]:
        if not shutil.which("lpstat"):
            return []
        default_name = ""
        d_proc = subprocess.run(["lpstat", "-d"], capture_output=True, text=True, check=False)
        if d_proc.returncode == 0 and ":" in d_proc.stdout:
            default_name = d_proc.stdout.split(":", 1)[1].strip()

        p_proc = subprocess.run(["lpstat", "-p"], capture_output=True, text=True, check=False)
        if p_proc.returncode != 0:
            return []

        printers: List[PrinterInfo] = []
        for line in p_proc.stdout.splitlines():
            if not line.startswith("printer "):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            name = parts[1]
            lower = line.lower()
            if "disabled" in lower or "offline" in lower:
                st, avail, msg = "offline", False, line.strip()
            elif "printing" in lower:
                st, avail, msg = "busy", True, line.strip()
            else:
                st, avail, msg = "online", True, line.strip()

            printers.append(
                PrinterInfo(
                    printer_name=name,
                    is_default=(name == default_name),
                    is_available=avail,
                    status=st,
                    message=msg,
                    supports_color=True,
                    supports_duplex=False,
                    supported_paper_sizes=["A4", "A3", "Letter", "Legal"],
                )
            )
        return printers

    def get_printer_status(self, printer_name: Optional[str]) -> PrinterInfo:
        printers = self.list_printers()
        if not printers:
            return PrinterInfo(
                printer_name=printer_name or "No CUPS Printer",
                is_default=False,
                is_available=False,
                status="unavailable",
                message="No CUPS printers found.",
                supports_color=True,
                supports_duplex=False,
                supported_paper_sizes=["A4", "Letter"],
            )
        if printer_name:
            for p in printers:
                if p.printer_name == printer_name:
                    return p
        return next((p for p in printers if p.is_default), printers[0])

    def list_queue(self, printer_name: Optional[str]) -> List[SpoolJobInfo]:
        if not shutil.which("lpstat"):
            return []
        cmd = ["lpstat", "-o"] + ([printer_name] if printer_name else [])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            return []
        jobs = []
        for line in proc.stdout.splitlines():
            parts = line.split()
            if parts:
                jobs.append(SpoolJobInfo(spool_job_id=parts[0], document_name=line, status="processing", raw_status=line))
        return jobs

    def submit_pdf(
        self,
        *,
        printer_name: str,
        pdf_path: Path,
        job_title: str,
        copies: int,
        color_mode: str,
        print_side: str,
        paper_size: str,
    ) -> SpoolJobInfo:
        cmd = [
            "lp",
            "-d", printer_name,
            "-t", job_title,
            "-n", str(max(1, copies)),
            "-o", f"media={paper_size}",
            "-o", "sides=two-sided-long-edge" if print_side == "double" else "sides=one-sided",
            str(pdf_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "CUPS lp submission failed")
        # Parse "request id is Printer-123 (1 file(s))"
        spool_id = proc.stdout.strip()
        for token in proc.stdout.split():
            if "-" in token and token.split("-")[-1].isdigit():
                spool_id = token
                break
        return SpoolJobInfo(spool_job_id=spool_id, document_name=job_title, status="submitted", raw_status=proc.stdout.strip())

    def get_job_status(self, printer_name: str, spool_job_id: str) -> SpoolJobInfo:
        queue = self.list_queue(printer_name)
        for j in queue:
            if j.spool_job_id == spool_job_id:
                return j
        proc = subprocess.run(["lpstat", "-W", "completed", "-o", printer_name], capture_output=True, text=True, check=False)
        if spool_job_id in proc.stdout:
            return SpoolJobInfo(spool_job_id, "", "completed", "Confirmed in CUPS completed jobs")
        return SpoolJobInfo(spool_job_id, "", "unknown", "Job not in active or completed CUPS list")

    def cancel_job(self, printer_name: str, spool_job_id: str) -> bool:
        proc = subprocess.run(["cancel", spool_job_id], capture_output=True, text=True, check=False)
        return proc.returncode == 0


class VirtualTestPrinterBackend(BasePrinterBackend):
    """
    Explicitly configured virtual backend ONLY for automated test suites and CI
    (`KIOSK_PRINTER_BACKEND=virtual`). Never used automatically in production.
    """

    def __init__(self) -> None:
        self._jobs: Dict[str, SpoolJobInfo] = {}
        self.simulated_status: str = "online"

    def list_printers(self) -> List[PrinterInfo]:
        return [
            PrinterInfo(
                printer_name="Virtual Test Printer (Automated Testing)",
                is_default=True,
                is_available=(self.simulated_status in ("online", "busy")),
                status=self.simulated_status,
                message=f"Virtual test printer status: {self.simulated_status}",
                supports_color=True,
                supports_duplex=True,
                supported_paper_sizes=["A4", "A3", "Letter", "Legal"],
                queue_length=sum(1 for j in self._jobs.values() if j.status in ("submitted", "processing")),
            )
        ]

    def get_printer_status(self, printer_name: Optional[str]) -> PrinterInfo:
        return self.list_printers()[0]

    def list_queue(self, printer_name: Optional[str]) -> List[SpoolJobInfo]:
        return list(self._jobs.values())

    def submit_pdf(
        self,
        *,
        printer_name: str,
        pdf_path: Path,
        job_title: str,
        copies: int,
        color_mode: str,
        print_side: str,
        paper_size: str,
    ) -> SpoolJobInfo:
        if self.simulated_status not in ("online", "busy"):
            raise RuntimeError(f"Virtual printer unavailable ({self.simulated_status})")
        spool_id = f"virt-{uuid.uuid4().hex[:8]}"
        info = SpoolJobInfo(
            spool_job_id=spool_id,
            document_name=job_title,
            status="completed",
            raw_status=f"Virtual print completed at {datetime.now(timezone.utc).isoformat()}",
        )
        self._jobs[spool_id] = info
        return info

    def get_job_status(self, printer_name: str, spool_job_id: str) -> SpoolJobInfo:
        return self._jobs.get(
            spool_job_id,
            SpoolJobInfo(spool_job_id, "", "unknown", "Virtual job not found"),
        )

    def cancel_job(self, printer_name: str, spool_job_id: str) -> bool:
        if spool_job_id in self._jobs:
            self._jobs[spool_job_id].status = "cancelled"
            return True
        return False


_virtual_singleton = VirtualTestPrinterBackend()


def get_printer_backend() -> BasePrinterBackend:
    mode = get_settings().printer_backend.lower()
    if mode == "virtual":
        return _virtual_singleton
    if mode == "windows" or (mode == "auto" and sys.platform == "win32"):
        return WindowsSpoolerPrinterBackend()
    if mode == "cups" or (mode == "auto" and sys.platform != "win32"):
        return CupsPrinterBackend()
    return WindowsSpoolerPrinterBackend() if sys.platform == "win32" else CupsPrinterBackend()
