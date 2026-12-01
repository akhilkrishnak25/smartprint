# Network, Backup & Recovery Guide

## 1. Local Wi-Fi Connectivity for Mobile QR Mode (Initial Version)
- Connect the Windows Kiosk PC to your local router / dedicated kiosk Wi-Fi hotspot (`KIOSK_WIFI_NETWORK_NAME` in `backend/.env`).
- Smartphones must connect to the **same local Wi-Fi network**.
- SmartPrint automatically detects the PC's LAN IPv4 address (`detect_lan_ip()`) and encodes `http://<LAN_IP>:8000/m?qr=<signed_token>&kiosk=KIOSK-01` into the QR code on the kiosk welcome screen.
- You can override the mobile URL explicitly via `KIOSK_PUBLIC_BASE_URL=http://192.168.1.50:8000` in `backend/.env`.
- **Important**: A smartphone on cellular mobile data cannot reach a private LAN IP (`192.168.x.x`) directly. To support cellular-data access later, deploy the shared backend behind a public HTTPS reverse proxy or VPN/relay and point `KIOSK_PUBLIC_BASE_URL` to that public origin while keeping a dedicated Kiosk PC worker polling the queue.
- Ensure Windows Firewall permits **inbound TCP port 8000** on Private/Domain networks when Mobile QR customers connect over Wi-Fi (restrict `/admin` by firewall/auth as documented in `WINDOWS_DEPLOYMENT.md`).

## 2. Database Backup & Recovery
- SQLite database location: `backend/data/kiosk.db` (WAL mode).
- To take a consistent live backup without stopping the server:
  ```powershell
  .\backend\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('backend/data/kiosk.db'); dst=sqlite3.connect('backend/data/kiosk_backup.db'); src.backup(dst); dst.close(); src.close()"
  ```
- Temporary customer documents live in `backend/storage/sessions/` and are automatically deleted after printing/expiration; they do **not** need to be backed up.

## 3. Crash & Restart Recovery
- On startup, `recover_interrupted_jobs()` inspects `print_queue` and `print_jobs`:
  - Paid jobs in `payment_successful` without a queue record are re-enqueued automatically.
  - Jobs stuck in `printing` during an unexpected power loss are checked against the OS spooler and safely returned to `waiting` (or confirmed completed) so paid customer jobs are never silently lost.
