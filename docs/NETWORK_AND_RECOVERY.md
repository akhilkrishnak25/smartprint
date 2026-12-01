# Network, Multi-Kiosk & Recovery Guide

## 1. Customer 4G/5G Mobile Connectivity Architecture (No Customer Wi-Fi)
- **Customers use their own 4G/5G mobile internet**—do NOT provide customer Wi-Fi or embed local LAN IP addresses in QR codes.
- Each kiosk displays a **permanent QR code** containing the public HTTPS URL and Kiosk ID (e.g., `https://your-domain.onrender.com/m?kiosk=KIOSK-01`).
- Set `KIOSK_PUBLIC_BASE_URL` (or deploy on Render where `RENDER_EXTERNAL_URL` is injected automatically).
- On the customer's smartphone, opening `/m?kiosk=KIOSK-01` creates a temporary isolated `CustomerSession` bound strictly to `KIOSK-01` (`sessionStorage` preserves session/job resume across 4G/5G drops).

## 2. Outbound Kiosk Controller Communication (Windows PC / Raspberry Pi)
- The kiosk PC or Raspberry Pi maintains **its own internet connection** (Ethernet, shop Wi-Fi, or LTE dongle) and requires **zero inbound public ports**.
- It connects **outbound** to the cloud backend over HTTPS + persistent WebSockets (`/api/agent/ws`, `/api/agent/heartbeat`, `/api/agent/next-job`, `/api/agent/jobs/{id}/document`, `/api/agent/jobs/{id}/status`) using a unique per-kiosk device credential (`X-Agent-Token`).
- Register additional kiosks (`KIOSK-02`, etc.) in `/admin` → **Kiosks & QR** to generate per-kiosk device tokens and permanent QR stickers.

## 3. Connectivity Failure & Payment Protection
- **Customer 4G/5G disconnects**: Job and payment state live in PostgreSQL; reopening the mobile tab automatically resumes live SSE/polling job tracking.
- **Kiosk controller offline when customer pays**: Payment verification succeeds and places the job safely in `print_queue` (`waiting`); the customer sees `"Waiting for Kiosk Controller to reconnect"` and printing starts automatically upon reconnect.
- **Document download drop**: `pc_agent.py` retries downloads up to 3 times; if unreachable, reports `download_failed` so the paid job returns to `queued` without double-charging.

## 4. Database Backup & Crash Recovery
- PostgreSQL (Render Managed) or SQLite (local WAL `backend/data/kiosk.db`).
- On startup, `recover_interrupted_jobs()` checks `print_queue` and restores interrupted jobs safely.
