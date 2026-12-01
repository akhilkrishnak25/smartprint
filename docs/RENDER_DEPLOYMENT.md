# Deploying SmartPrint Kiosk on Render + PostgreSQL + Windows Kiosk PC

## Architecture on Render
Because Render hosts the web backend and PostgreSQL database in the cloud while your physical printer sits on your shop's Windows PC:

```
Customer Phone (4G/5G/Wi-Fi) ──┐
                               ├──► Render Web Service (Docker) ──► Render PostgreSQL
Kiosk Touchscreen Browser ─────┘               ▲
                                               │ HTTPS polling (X-Agent-Token)
Shop Windows Kiosk PC (pc_agent.py) ───────────┘
        │
        ▼
Windows Print Spooler ──► Physical Printer
```

## Step 1: Security Note on Database Credentials
- **Never commit** your PostgreSQL URL/password into Git or `.env.example`.
- Paste your Render Internal Database URL **only** inside Render Dashboard → Service → **Environment**.
- SmartPrint automatically converts `postgresql://...` (or `postgres://...`) to SQLAlchemy's `postgresql+psycopg://...` dialect.

## Step 2: Deploy to Render
1. Push this repository to GitHub/GitLab.
2. In Render Dashboard, choose **New → Blueprint** (uses [render.yaml](../render.yaml)) OR **New → Web Service** using the [Dockerfile](../Dockerfile).
3. Configure these Environment Variables in Render:
   - `KIOSK_DATABASE_URL`: your Render PostgreSQL **Internal Database URL**
   - `KIOSK_SECRET_KEY`: random 64-char hex string (auto-generated in Blueprint)
   - `KIOSK_AGENT_TOKEN`: random secret token shared with your shop Kiosk PC (auto-generated in Blueprint)
   - `KIOSK_PRINTER_BACKEND`: `remote_agent`
   - `KIOSK_PAYMENT_MODE`: `test` (until live UPI gateway webhook is configured)
   - `KIOSK_BOOTSTRAP_ADMIN_USERNAME`, `KIOSK_BOOTSTRAP_ADMIN_EMAIL`, `KIOSK_BOOTSTRAP_ADMIN_PASSWORD`: set once to create your initial admin account on first boot (remove password env var afterwards or rotate via `/admin`).
4. Wait for Render build & deploy. Render automatically sets `RENDER_EXTERNAL_URL` so the QR code on `/` automatically points to `https://your-service.onrender.com/m?qr=...`.

## Step 3: Connect Your Windows Kiosk PC to Render
On the physical shop Windows PC connected to your printer:
1. Ensure local setup is installed (`backend/.venv`).
2. Start the Print Agent (points to your Render URL and `KIOSK_AGENT_TOKEN`):
   ```powershell
   .\backend\.venv\Scripts\python.exe -m app.pc_agent `
     --server https://your-service.onrender.com `
     --kiosk-id KIOSK-01 `
     --token YOUR_KIOSK_AGENT_TOKEN
   ```
3. Open the Kiosk Touchscreen browser in fullscreen pointed at `https://your-service.onrender.com/`.
4. Verify in `https://your-service.onrender.com/admin` → **Printer** that the PC Agent heartbeat reports your physical printer status (`online`).
