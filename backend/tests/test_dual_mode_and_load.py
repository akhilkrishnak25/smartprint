from __future__ import annotations

import hashlib
import hmac
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as rl_canvas


def _pdf_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 12)
    c.drawString(50, 780, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_usb_mode_security_browse_import_and_eject(client, tmp_path):
    from app.config import get_settings

    usb_dir = tmp_path / "usb_stick"
    usb_dir.mkdir()
    (usb_dir / "notes.pdf").write_bytes(_pdf_bytes("USB Document Kondri Akhil Krishna"))
    (usb_dir / "payload.exe").write_bytes(b"MZ_UNSAFE")
    sub = usb_dir / "FolderA"
    sub.mkdir()
    (sub / "slide.pdf").write_bytes(_pdf_bytes("Subfolder PDF"))

    import os
    os.environ["KIOSK_USB_TEST_ROOT"] = str(usb_dir)
    get_settings.cache_clear()
    try:
        sess = client.post("/api/kiosk/session", json={"source_mode": "usb"}).json()["session_id"]
        hdr = {"X-Kiosk-Session": sess}

        drives = client.get("/api/usb/drives", headers=hdr).json()
        assert len(drives) == 1
        drive_id = drives[0]["drive_id"]

        browse = client.get(f"/api/usb/browse?drive_id={drive_id}", headers=hdr).json()
        names = [e["name"] for e in browse["entries"]]
        assert "notes.pdf" in names
        assert "FolderA" in names
        assert "payload.exe" not in names  # Unsupported/unsafe hidden

        # Path traversal outside USB root is strictly blocked
        esc = client.get(f"/api/usb/browse?drive_id={drive_id}&path=../../", headers=hdr)
        assert esc.status_code == 403

        # Import USB file without modifying USB original
        imp = client.post(
            "/api/usb/import",
            headers=hdr,
            json={"drive_id": drive_id, "file_paths": ["notes.pdf"]},
        )
        assert imp.status_code == 200, imp.text
        job = imp.json()
        assert job["source_mode"] == "usb"
        assert (usb_dir / "notes.pdf").exists()

        # Safe eject
        ej = client.post("/api/usb/eject", headers=hdr, json={"drive_id": drive_id})
        assert ej.status_code == 200
        assert ej.json()["ejected"] is True
    finally:
        os.environ.pop("KIOSK_USB_TEST_ROOT", None)
        get_settings.cache_clear()


def test_qr_mobile_session_expiry_and_webhook_idempotency(client):
    import os
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import CustomerSession

    os.environ["KIOSK_WEBHOOK_SECRET"] = "webhook-secret-xyz"
    get_settings.cache_clear()

    # 1. Create QR token and exchange for mobile session
    qr_data = client.post("/api/kiosk/qr-session").json()
    ex = client.post(
        "/api/kiosk/qr-exchange",
        json={"qr_token": qr_data["qr_token"], "kiosk_id": qr_data["kiosk_id"]},
    )
    assert ex.status_code == 200, ex.text
    mob_sess = ex.json()["session_id"]
    assert ex.json()["source_mode"] == "mobile"

    # Tampered QR token rejected
    bad_ex = client.post("/api/kiosk/qr-exchange", json={"qr_token": "tampered.0000"})
    assert bad_ex.status_code == 401

    # Expired QR token rejected
    qr_exp = client.post("/api/kiosk/qr-session").json()
    db = SessionLocal()
    try:
        row = db.query(CustomerSession).filter(CustomerSession.status == "pending_qr").order_by(CustomerSession.created_at.desc()).first()
        row.qr_expires_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        db.commit()
    finally:
        db.close()
    exp_ex = client.post("/api/kiosk/qr-exchange", json={"qr_token": qr_exp["qr_token"]})
    assert exp_ex.status_code == 401

    # 2. Mobile upload -> settings -> initiate payment -> duplicate webhook callbacks
    mob_hdr = {"X-Kiosk-Session": mob_sess}
    job = client.post(
        "/api/documents/upload",
        headers=mob_hdr,
        files=[("files", ("mobile_doc.pdf", _pdf_bytes("Mobile QR Print Test"), "application/pdf"))],
    ).json()
    assert job["source_mode"] == "mobile"

    client.post(
        f"/api/jobs/{job['id']}/settings",
        headers=mob_hdr,
        json={"paper_size": "A4", "color_mode": "bw", "print_side": "single", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
    )
    tx = client.post(f"/api/payments/jobs/{job['id']}/initiate", headers=mob_hdr, json={"method": "upi_qr"}).json()

    wh_body = json.dumps(
        {
            "transaction_ref": tx["transaction_ref"],
            "provider_payment_id": "PG-PAY-UNIQ-1001",
            "status": "verified",
        }
    ).encode("utf-8")
    sig = hmac.new(b"webhook-secret-xyz", wh_body, hashlib.sha256).hexdigest()

    # Invalid signature blocked
    bad_wh = client.post("/api/payments/webhook", content=wh_body, headers={"Content-Type": "application/json", "X-Webhook-Signature": "bad"})
    assert bad_wh.status_code == 401

    # Valid webhook #1 verifies & queues
    w1 = client.post("/api/payments/webhook", content=wh_body, headers={"Content-Type": "application/json", "X-Webhook-Signature": sig})
    assert w1.status_code == 200
    assert w1.json()["status"] == "verified"

    # Duplicate webhook #2 is idempotent and never double-queues or fails
    w2 = client.post("/api/payments/webhook", content=wh_body, headers={"Content-Type": "application/json", "X-Webhook-Signature": sig})
    assert w2.status_code == 200
    assert w2.json()["status"] == "verified"

    # 3. Check SSE live status stream returns data event
    with client.stream("GET", f"/api/events/jobs/{job['id']}?session_id={mob_sess}") as s_res:
        assert s_res.status_code == 200
        first_line = next(s_res.iter_lines())
        assert first_line.startswith("data:")
        payload = json.loads(first_line.replace("data:", "", 1).strip())
        assert payload["job_id"] == job["id"]


def test_concurrent_20_customers_and_centralized_queue_and_restart_recovery(client):
    from app.database import SessionLocal
    from app.models import PrintJob, PrintQueueItem
    from app.services.queue_worker import process_next_queue_item, recover_interrupted_jobs

    pdf_payload = _pdf_bytes("Concurrent Load Customer Page")

    def customer_flow(idx: int):
        mode = "usb" if idx % 2 == 0 else "mobile"
        s = client.post("/api/kiosk/session", json={"source_mode": mode}).json()["session_id"]
        hdr = {"X-Kiosk-Session": s}
        up = client.post(
            "/api/documents/upload",
            headers=hdr,
            files=[("files", (f"doc_{idx}.pdf", pdf_payload, "application/pdf"))],
        )
        assert up.status_code == 200, up.text
        jid = up.json()["id"]

        st = client.post(
            f"/api/jobs/{jid}/settings",
            headers=hdr,
            json={"paper_size": "A4", "color_mode": "bw", "print_side": "single", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
        )
        assert st.status_code == 200

        tx = client.post(f"/api/payments/jobs/{jid}/initiate", headers=hdr, json={"method": "upi_qr"}).json()
        ver = client.post(
            f"/api/payments/transactions/{tx['transaction_ref']}/test-action",
            headers=hdr,
            json={"outcome": "success"},
        )
        assert ver.status_code == 200
        return s, jid

    t0 = time.perf_counter()
    # Run 20 concurrent customer sessions (10 USB + 10 Mobile) uploading, configuring, and paying simultaneously
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(customer_flow, range(20)))
    elapsed = time.perf_counter() - t0
    assert len(results) == 20
    assert elapsed < 30.0  # Sanity performance bound

    # Verify all 20 paid jobs entered the centralized queue cleanly and can be cancelled/processed FIFO
    sess_0, job_0 = results[0]
    status_0 = client.get(f"/api/jobs/{job_0}/status", headers={"X-Kiosk-Session": sess_0}).json()
    assert status_0["queue_position"] is not None

    # Customer 19 cancels before printing
    sess_19, job_19 = results[19]
    c_res = client.post(f"/api/jobs/{job_19}/cancel", headers={"X-Kiosk-Session": sess_19})
    assert c_res.status_code == 200
    assert c_res.json()["status"] == "cancelled"

    # Simulate PC restart recovery with an interrupted 'printing' queue item
    db = SessionLocal()
    try:
        item = db.query(PrintQueueItem).filter(PrintQueueItem.print_job_id == job_0).first()
        item.status = "printing"
        db.commit()
        rec_count = recover_interrupted_jobs(db)
        assert rec_count >= 1
        db.refresh(item)
        assert item.status == "waiting"

        # Process queue sequentially through single-printer worker
        processed = 0
        while process_next_queue_item(db):
            processed += 1
        assert processed >= 19
    finally:
        db.close()

    # Admin dashboard & queue summary reflect both USB and Mobile traffic
    token = client.post("/api/admin/login", json={"username": "testadmin", "password": "StrongTestPass!123"}).json()["access_token"]
    dash = client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {token}"}).json()
    assert dash["usb_jobs_count"] >= 10
    assert dash["mobile_jobs_count"] >= 10


def test_postgres_url_normalization_and_remote_agent_workflow(client):
    import os
    from app.config import get_settings
    from app.database import normalize_database_url

    assert normalize_database_url("postgresql://user:pw@dpg-host/db") == "postgresql+psycopg://user:pw@dpg-host/db"
    assert normalize_database_url("postgres://user:pw@dpg-host/db") == "postgresql+psycopg://user:pw@dpg-host/db"

    os.environ["KIOSK_AGENT_TOKEN"] = "agent-secret-token-123"
    os.environ["KIOSK_PRINTER_BACKEND"] = "remote_agent"
    get_settings.cache_clear()
    try:
        # Unauthorized token rejected
        bad_hb = client.post("/api/agent/heartbeat", json={"printer_name": "P1", "status": "online", "is_available": True, "message": "ok"})
        assert bad_hb.status_code == 401

        hdr_agent = {"X-Agent-Token": "agent-secret-token-123"}
        hb = client.post(
            "/api/agent/heartbeat",
            headers=hdr_agent,
            json={
                "kiosk_id": "KIOSK-01",
                "printer_name": "HP LaserJet Pro",
                "status": "online",
                "is_available": True,
                "message": "Ready",
                "supports_color": False,
                "supports_duplex": True,
                "supported_paper_sizes": ["A4", "Letter"],
            },
        )
        assert hb.status_code == 200

        cfg = client.get("/api/kiosk/config").json()
        assert cfg["printer"]["printer_name"] == "HP LaserJet Pro"
        assert cfg["printer"]["supports_duplex"] is True

        # Customer creates and pays for mobile job; remote_agent leaves it queued for agent pickup
        sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
        hdr = {"X-Kiosk-Session": sess}
        job = client.post(
            "/api/documents/upload",
            headers=hdr,
            files=[("files", ("cloud_job.pdf", _pdf_bytes("Cloud Remote Agent Print"), "application/pdf"))],
        ).json()
        client.post(
            f"/api/jobs/{job['id']}/settings",
            headers=hdr,
            json={"paper_size": "A4", "color_mode": "bw", "print_side": "double", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
        )
        tx = client.post(f"/api/payments/jobs/{job['id']}/initiate", headers=hdr, json={"method": "upi_qr"}).json()
        client.post(f"/api/payments/transactions/{tx['transaction_ref']}/test-action", headers=hdr, json={"outcome": "success"})

        # Agent claims job, downloads print-ready PDF, and reports completion
        claim = client.get("/api/agent/next-job?kiosk_id=KIOSK-01", headers=hdr_agent).json()
        assert claim["job"]["id"] == job["id"]

        doc_res = client.get(f"/api/agent/jobs/{job['id']}/document", headers=hdr_agent)
        assert doc_res.status_code == 200
        assert doc_res.content.startswith(b"%PDF")

        done = client.post(
            f"/api/agent/jobs/{job['id']}/status",
            headers=hdr_agent,
            json={"printer_status": "completed", "os_spool_job_id": "42"},
        )
        assert done.status_code == 200
        assert done.json()["job_status"] == "completed"
    finally:
        from app.database import SessionLocal
        from app.models import PrinterSettings
        db = SessionLocal()
        try:
            cfg = db.query(PrinterSettings).first()
            if cfg:
                cfg.printer_name = "Default System Printer"
                cfg.supports_color = True
                cfg.supports_duplex = False
                cfg.supported_paper_sizes = ["A4", "A3", "Letter", "Legal"]
                db.commit()
        finally:
            db.close()
        os.environ["KIOSK_PRINTER_BACKEND"] = "virtual"
        os.environ.pop("KIOSK_AGENT_TOKEN", None)
        get_settings.cache_clear()
