# Windows Public Kiosk Deployment Guide

Browser-level fullscreen restrictions alone are **not sufficient** for an unattended public PC. Follow this guide to lock down Windows so customers can only interact with the SmartPrint Kiosk UI and cannot reach the Windows desktop, Task Manager, File Explorer, or other applications.

## 1. Create Dedicated Accounts
1. Keep an **Administrator account** (protected with a strong password/PIN) for maintenance, printer servicing, and Windows updates.
2. Create a **Standard (non-admin) Kiosk User account**, e.g. `SmartPrintKiosk`.
   - Do NOT add `SmartPrintKiosk` to the Administrators group.
   - Do NOT store admin credentials on the kiosk user's desktop.

## 2. Run SmartPrint Backend as a Background Service
Run the FastAPI server under a service account (or NSSM / Windows Task Scheduler at startup with `SYSTEM` or dedicated service user) so the kiosk browser never has access to the terminal window:
- Program: `C:\SmartPrint\backend\.venv\Scripts\python.exe`
- Arguments: `-m uvicorn app.main:app --host 127.0.0.1 --port 8000`
- Start in: `C:\SmartPrint\backend`
- Ensure `C:\SmartPrint\backend\data` and `C:\SmartPrint\backend\storage` are writable by the service account, and **deny read/write access** to `SmartPrintKiosk` on the database and storage folders.

## 3. Configure Windows Assigned Access (Kiosk Mode)
On Windows 10/11 Pro, Enterprise, or Education:
1. Open **Settings → Accounts → Family & other users → Set up a kiosk (Assigned Access)**.
2. Click **Get started**, name the kiosk, and select the `SmartPrintKiosk` standard account.
3. Choose **Microsoft Edge** as the kiosk app.
4. Select **Digital / Interactive signage** (fullscreen, no address bar, no tabs, no settings menu) or **Public browser** with idle reset.
5. Set the kiosk URL to: `http://127.0.0.1:8000/`

Alternatively, launch Edge manually in kiosk shell mode via `scripts\launch_kiosk_browser.ps1`:
```powershell
msedge.exe --kiosk http://127.0.0.1:8000/ --edge-kiosk-type=fullscreen --no-first-run --inprivate --disable-pinch
```

## 4. Restrict Keyboard Shortcuts & System Navigation (OS Policies)
Apply Group Policy (`gpedit.msc` under **User Configuration** scoped to `SmartPrintKiosk`) or Windows Shell Launcher:
- **Disable Task Manager**: `User Configuration → Administrative Templates → System → Ctrl+Alt+Del Options → Remove Task Manager = Enabled`.
- **Disable Lock / Switch User / Sign Out (optional per site policy)**: `Ctrl+Alt+Del Options`.
- **Disable Command Prompt & Run Dialog**:
  - `Administrative Templates → System → Prevent access to the command prompt = Enabled`
  - `Administrative Templates → Start Menu and Taskbar → Remove Run menu from Start Menu = Enabled`
- **Disable Registry Editing Tools**: `Prevent access to registry editing tools = Enabled`.
- **Disable Explorer Shortcut Keys (`Win+R`, `Win+E`, etc.)**: `Administrative Templates → Windows Components → File Explorer → Turn off Windows Key hotkeys = Enabled`.
- **Replace Explorer Shell (Optional Single-App Shell)**: Use Windows Shell Launcher v2 (MDM / Provisioning Package) to launch `msedge.exe --kiosk http://127.0.0.1:8000/` instead of `explorer.exe` for `SmartPrintKiosk`.

## 5. Protect the Admin Portal (`/admin`)
- The customer kiosk UI contains **zero links** to `/admin`.
- Restrict `/admin` further by either:
  - Accessing `/admin` only from an authorized staff machine over a private management VLAN/firewall rule, OR
  - Logging into the Windows Administrator account on the kiosk PC during maintenance.
- Always configure a strong `KIOSK_SECRET_KEY` in `backend/.env` and change the default/initial admin password if prompted.

## 6. Windows Firewall
- Allow inbound port `8000` only if staff access `/admin` remotely over LAN; otherwise bind strictly to `127.0.0.1` (`--host 127.0.0.1`).
