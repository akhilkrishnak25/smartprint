# Smart Public Document Printing Kiosk — Architecture

## 1. System Overview
Local-first, single-PC public printing kiosk with strict customer privacy and geometric-only document alignment.

- **Frontend**: React 19 + TypeScript + Vite + Tailwind CSS + Lucide Icons
- **Backend**: Python FastAPI + Uvicorn + SQLAlchemy 2.0 + SQLite (WAL mode, PostgreSQL-compatible schema)
- **Document Processing (Geometric Only)**:
  - OpenCV (`opencv-python-headless`) for orientation heuristics, Hough/contour skew detection, adaptive blank-page detection, and 4-point contour perspective warp.
  - PyMuPDF (`fitz`) + `pypdf` for vector-preserving PDF rotation/scaling/fitting, encrypted PDF validation, and protected page thumbnail/preview rendering.
  - Pillow (`PIL`) for safe image format validation and conversion.
  - `python-docx` + `python-pptx` + `reportlab` (plus optional LibreOffice `soffice` headless when installed) for local DOCX/PPTX-to-PDF conversion.
- **Printing**:
  - Windows Print Spooler (`win32print` + GDI PDF page printing via `win32ui`/PyMuPDF DIB) on Windows.
  - CUPS (`lp`, `lpstat`, `cancel`) on Linux.
  - Explicit `virtual` backend available only for automated testing (`KIOSK_PRINTER_BACKEND=virtual`).
- **Payments**:
  - Pluggable `BasePaymentProvider` with `TestPaymentProvider` (explicitly labeled test mode) and `UPIPaymentProvider` / gateway-ready verification flow. Print jobs are released ONLY after backend transaction verification inside an atomic DB transaction.
- **Security & Privacy**:
  - Per-session isolated temp directories under `storage/sessions/<session_id>/`.
  - Protected document/preview endpoints requiring session ownership header/token (zero static file exposure).
  - Automatic cleanup on completion, cancellation, timeout, failure, and server startup.
  - Kiosk browser lockdown + Windows Assigned Access / Kiosk Mode deployment scripts & policies.
