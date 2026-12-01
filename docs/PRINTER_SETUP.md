# Printer Setup & Hardware Verification Guide

SmartPrint Kiosk uses real OS print subsystems—never dummy printer status in production.

## 1. Windows Setup (Windows Print Spooler)
1. Connect your physical printer via USB or Ethernet/Wi-Fi and install the **manufacturer's full Windows driver** (avoid generic class drivers if you need accurate paper-out, paper-jam, color, or duplex reporting).
2. Open **Windows Settings → Bluetooth & devices → Printers & scanners**:
   - Confirm the printer appears and can print a Windows Test Page.
   - Set it as the **Default printer** (or select it inside the SmartPrint Admin Portal under **Printer**).
   - Disable "Let Windows manage my default printer" so Windows does not switch to "Microsoft Print to PDF" unexpectedly.
3. Verify capabilities in SmartPrint:
   - Open `/admin` → **Printer**.
   - Inspect detected printers, color/duplex flags, and current spooler queue.
   - Click **Send Test Print** to verify physical output before opening to customers.

### Windows Hardware Status Notes
- Windows `win32print` reports `online`, `busy`, `offline`, `paper_out`, `paper_jam`, `paused`, and `error` based on what the installed printer driver exposes via Windows Print Spooler.
- Some low-cost USB/GDI drivers remove a job from the Windows spooler immediately upon buffering to printer RAM without returning a final `JOB_STATUS_PRINTED` flag. When this occurs, SmartPrint honestly marks `printer_status` as `unknown` rather than falsely claiming hardware confirmation, and allows the admin to verify/retry without charging twice.
- **Do not claim duplex, A3, paper-out, or paper-jam detection works on a given printer model until tested against that physical printer.**

## 2. Linux Setup (CUPS)
1. Install CUPS and printer drivers:
   ```bash
   sudo apt update && sudo apt install -y cups libreoffice-core
   sudo usermod -aG lpadmin $USER
   ```
2. Add the printer in CUPS (`http://localhost:631` or `lpadmin`) and verify:
   ```bash
   lpstat -d
   lpstat -p
   ```
3. Set `KIOSK_PRINTER_BACKEND=cups` (or `auto`) in `backend/.env`.
4. Test printing via `/admin` → **Printer → Send Test Print**.

## 3. Automated Test Mode Only
For CI or developer machines without a physical printer, set `KIOSK_PRINTER_BACKEND=virtual`. Never use `virtual` in a live public kiosk.
