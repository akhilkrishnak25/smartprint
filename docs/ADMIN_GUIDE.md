# SmartPrint Admin Usage Guide

## 1. Provisioning & Login
1. Create an admin account from the server terminal:
   ```powershell
   .\scripts\create_admin.ps1 -Username kioskadmin -Email admin@yourdomain.com
   ```
2. Navigate to `http://127.0.0.1:8000/admin` from an authorized session.
3. Sign in with your username/email and password. You can change your password at any time under **Settings & Security**.

## 2. Daily Operations
- **Dashboard**: Monitor today's revenue, job counts (successful / failed / pending), printed pages, and live printer status.
- **Pricing**: Update B&W and Color base rates, paper multipliers (`A4`, `A3`, `Letter`, `Legal`), single/double-sided multipliers, additional copy multiplier, minimum payment, copy limit, max upload MB, and max pages. Changes take effect immediately for new quotes.
- **Printer**: Select the active physical printer, inspect the live OS queue, and send an admin test print.

## 3. Handling Failed or Partial Prints
- Open **Print Jobs** and search by Job ID or filter by status (`failed`) and date.
- **Retry without double-charging**: If the customer's payment is `paid` and temporary files are still within retention, click **Retry** to re-submit to the printer without charging again.
- **Manual Refund / Credit**: If a job partially printed or failed after file retention expired, verify the physical tray, click **Refund**, enter the refund amount and reason, and settle via your payment provider dashboard. All refund records are logged in `audit_logs`.

## 4. Reports & Maintenance
- Under **Reports**, view daily/weekly/monthly revenue, color vs B&W counts, and export full operational metadata via **Export Jobs CSV** (customer document contents are never stored or exported).
- Under **Settings & Security**, toggle **Kiosk Maintenance Mode** during paper/toner refills, configure session timeouts (`session_timeout_seconds`), file retention (`file_retention_minutes`), and switch between `TEST PAYMENT MODE` and `Live UPI Gateway`.
