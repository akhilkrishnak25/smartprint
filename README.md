# SmartPrint — Public Document Printing Kiosk

A production-oriented, self-service public document-printing kiosk built for single-PC deployment (Windows Print Spooler or Linux CUPS) with strict **document content preservation** and **customer privacy cleanup**.

## Key Capabilities

1. **Dual-Mode Customer Platform (Shared Backend & Centralized Queue)**:
   - **Mode 1 — USB + Touchscreen (`/`)**: Safely detects removable USB drives, restricts browsing strictly to removable storage (never executes or deletes USB originals), lets customers select supported documents, preview alignment, pay, print, and safely eject USB.
   - **Mode 2 — QR Code + 4G/5G Mobile (`/m?kiosk=KIOSK-01`)**: Kiosk displays a permanent QR code pointing to the hosted HTTPS web app (`https://<domain>/m?kiosk=<KIOSK_ID>`). Customers use their own 4G/5G mobile internet (no Wi-Fi or app install needed) and complete upload, alignment preview, print settings, payment, and **real-time SSE queue tracking** on their phone.
   - **Multi-Kiosk Outbound Controller (`pc_agent.py`)**: Each Windows PC or Raspberry Pi kiosk connects outbound over HTTPS + WebSockets (`/api/agent/ws`) using a unique per-kiosk device token—zero inbound ports required.
   - **Centralized Print Queue**: Single FIFO/priority queue (`print_queue`) served sequentially by a single-printer worker (`queue_worker.py`) with restart recovery and admin pause/resume.

2. **Strict Document Content Preservation (Geometric Processing Only)**:
   - Powered by **OpenCV**, **PyMuPDF**, **Pillow**, and **pypdf**.
   - **Never** runs generative AI, OCR text rewriting, or image inpainting. Customer names, Aadhaar/PAN numbers, addresses, QR codes, barcodes, signatures, logos, and photos remain untouched.
   - Vector PDF content is preserved directly (`set_rotation` / `show_pdf_page`).
   - Provides 90/180/270 orientation correction, small-angle deskew (with expanded non-cropping canvas), high-confidence photographed perspective warp, margin analysis, page fitting (`A4`, `A3`, `Letter`, `Legal`), and blank-page detection (always prompts customer confirmation; never auto-deletes).
   - Always preserves the original file and lets customers toggle **Original Document** vs **Alignment-Adjusted**.

2. **Full Customer Kiosk Workflow (10 Screens)**:
   - Welcome (printer status, starting price from DB, supported formats, language switch, help modal)
   - Upload (drag & drop, browse, multi-file merge, validation, progress bar, password-protected PDF prompt without storing passwords)
   - Processing, Document Preview & Page Management (zoom, rotate, select/deselect, reorder, exclude blank pages, final PDF inspection)
   - Print Settings (filtered by real printer capabilities), Dynamic Cost Summary, Payment (UPI QR + explicit **TEST PAYMENT MODE**), Live Printing Progress, Digital Receipt (QR + PDF download + receipt print), and Error/Retry.

3. **Security, Privacy & Cleanup**:
   - Unique isolated temporary directory per session under `backend/storage/sessions/<session_id>/`.
   - Protected preview/PDF routes authenticated with `X-Kiosk-Session` (no static public exposure).
   - Automatic file deletion on print completion, cancellation, inactivity timeout, abandonment, and startup.

4. **Admin Dashboard (`/admin`)**:
   - Secure PBKDF2-HMAC-SHA256 authentication + HMAC-SHA256 bearer tokens (no hardcoded passwords).
   - Live metrics, dynamic pricing configuration, OS printer selection & test print, job search/filter/retry/cancel/manual refund, revenue reports & CSV export, system/security settings, and audit logs.

## Project Structure

- `backend/` — FastAPI app, SQLAlchemy models (8 tables in SQLite WAL), geometric processor, printer & payment services, pytest suite
- `frontend/` — React + TypeScript + Vite + Tailwind CSS + Lucide Icons
- `scripts/` — PowerShell helpers (`start_kiosk.ps1`, `create_admin.ps1`, `launch_kiosk_browser.ps1`)
- `docs/` — [ARCHITECTURE.md](docs/ARCHITECTURE.md), [WINDOWS_DEPLOYMENT.md](docs/WINDOWS_DEPLOYMENT.md), [PRINTER_SETUP.md](docs/PRINTER_SETUP.md), [ADMIN_GUIDE.md](docs/ADMIN_GUIDE.md), [NETWORK_AND_RECOVERY.md](docs/NETWORK_AND_RECOVERY.md)

## Quick Start (Windows PC)

### 1. Backend Setup
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and set a strong random KIOSK_SECRET_KEY
```

### 2. Initialize SQLite Database & Create Admin User
```powershell
.\.venv\Scripts\python.exe -m app.cli init-db
.\.venv\Scripts\python.exe -m app.cli create-admin --username admin --email admin@example.com
```

> **Future PostgreSQL Migration**: Set `KIOSK_DATABASE_URL="postgresql+psycopg://user:pass@host:5432/smartprint"` and run `app.cli init-db` (or attach Alembic to `app.database.Base.metadata`). No SQLite-only column types are used.

### 3. Build Frontend & Run Application
```powershell
cd ..\frontend
npm install
npm run build
cd ..
.\scripts\start_kiosk.ps1
```
Open:
- Customer Kiosk UI: `http://127.0.0.1:8000/`
- Admin Portal: `http://127.0.0.1:8000/admin`

### 4. Development Mode (Hot Reload)
Run backend and frontend separately:
```powershell
# Terminal 1
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000

# Terminal 2
cd frontend
npm run dev
```
Open `http://localhost:5173/` (Vite proxies `/api/*` to port 8000).

### 5. Optional LibreOffice Support for `.docx` / `.pptx`
For highest-fidelity Office rendering, install LibreOffice (`soffice`) on the kiosk PC. If LibreOffice is not installed, the backend automatically uses its built-in Python `python-docx`/`python-pptx` + `reportlab` PDF converter.

## Running Automated Tests
```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```
