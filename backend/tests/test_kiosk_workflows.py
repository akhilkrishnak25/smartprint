from __future__ import annotations

import io
from pathlib import Path

from docx import Document as DocxDocument
from pptx import Presentation

from tests.test_document_preservation import _make_pdf_bytes


def test_docx_and_pptx_upload_and_conversion(client):
    sess = client.post("/api/kiosk/session").json()["session_id"]

    # DOCX
    docx_doc = DocxDocument()
    docx_doc.add_heading("Kiosk DOCX Test", level=1)
    docx_doc.add_paragraph("Customer Name: Kondri Akhil Krishna")
    docx_buf = io.BytesIO()
    docx_doc.save(docx_buf)

    res_docx = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[
            (
                "files",
                (
                    "sample.docx",
                    docx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            )
        ],
    )
    assert res_docx.status_code == 200, res_docx.text
    assert res_docx.json()["total_pages"] >= 1

    # PPTX
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Slide 1 Title"
    slide.placeholders[1].text = "Bullet content preserved"
    pptx_buf = io.BytesIO()
    prs.save(pptx_buf)

    res_pptx = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[
            (
                "files",
                (
                    "slides.pptx",
                    pptx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ),
            )
        ],
    )
    assert res_pptx.status_code == 200, res_pptx.text
    assert res_pptx.json()["total_pages"] >= 1


def test_full_print_workflow_pricing_payment_cleanup_and_admin(client):
    # 1. Admin login & configure dynamic pricing
    login_res = client.post(
        "/api/admin/login",
        json={"username": "testadmin", "password": "StrongTestPass!123"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    admin_hdr = {"Authorization": f"Bearer {token}"}

    # Set dynamic pricing: B&W = 3.00, Color = 12.00, A4 = 1.0, Double = 0.8
    upd_price = client.put(
        "/api/admin/pricing",
        headers=admin_hdr,
        json={
            "bw_price_per_page": "3.00",
            "color_price_per_page": "12.00",
            "double_sided_multiplier": "0.800",
            "min_payment_amount": "3.00",
            "max_page_count": 10,
        },
    )
    assert upd_price.status_code == 200

    # 2. Customer creates session and uploads a 5-page PDF
    sess = client.post("/api/kiosk/session").json()["session_id"]
    sess_hdr = {"X-Kiosk-Session": sess}

    # Verify page count limit (> 10 pages rejected)
    too_many = _make_pdf_bytes([[f"Page {i}"] for i in range(1, 13)])
    r_limit = client.post(
        "/api/documents/upload",
        headers=sess_hdr,
        files=[("files", ("large.pdf", too_many, "application/pdf"))],
    )
    assert r_limit.status_code == 400
    assert r_limit.json()["detail"]["code"] == "TOO_MANY_PAGES"

    five_page_pdf = _make_pdf_bytes([[f"Page {i} - Kondri Akhil Krishna"] for i in range(1, 6)])
    up_res = client.post(
        "/api/documents/upload",
        headers=sess_hdr,
        files=[("files", ("report.pdf", five_page_pdf, "application/pdf"))],
    )
    assert up_res.status_code == 200
    job = up_res.json()
    job_id = job["id"]
    assert job["total_pages"] == 5

    # Cross-session privacy isolation: another session MUST NOT access this job
    other_sess = client.post("/api/kiosk/session").json()["session_id"]
    iso_res = client.get(f"/api/documents/jobs/{job_id}", headers={"X-Kiosk-Session": other_sess})
    assert iso_res.status_code == 404

    # 3. Exclude page 5 from print job (original must stay intact)
    keep_ids = [p["id"] for p in job["pages"][:4]]
    sel_res = client.put(
        f"/api/documents/jobs/{job_id}/pages",
        headers=sess_hdr,
        json={"selected_page_ids": keep_ids, "use_adjusted_version": False},
    )
    assert sel_res.status_code == 200
    assert sel_res.json()["selected_pages_count"] == 4
    assert sel_res.json()["total_pages"] == 5

    # 4. Apply print settings: 4 pages * 2 copies * Color (12.00) * A4 (1.0) * Single (1.0) = 96.00
    set_res = client.post(
        f"/api/jobs/{job_id}/settings",
        headers=sess_hdr,
        json={
            "paper_size": "A4",
            "color_mode": "color",
            "print_side": "single",
            "copies": 2,
            "scaling": "fit",
            "orientation": "auto",
            "page_selection_mode": "selected",
        },
    )
    assert set_res.status_code == 200
    assert set_res.json()["quote"]["total_cost"] == "96.00"

    # 5. Cannot submit print BEFORE payment verification
    unpaid_print = client.post(f"/api/jobs/{job_id}/submit-print", headers=sess_hdr)
    assert unpaid_print.status_code == 402

    # 6. Initiate payment, simulate failure, retry, verify
    pay1 = client.post(
        f"/api/payments/jobs/{job_id}/initiate",
        headers=sess_hdr,
        json={"method": "upi_qr"},
    )
    assert pay1.status_code == 200
    tx1 = pay1.json()["transaction_ref"]

    fail_res = client.post(
        f"/api/payments/transactions/{tx1}/test-action",
        headers=sess_hdr,
        json={"outcome": "failed"},
    )
    assert fail_res.status_code == 200
    assert fail_res.json()["status"] == "failed"

    # Retry creates new transaction
    pay2 = client.post(
        f"/api/payments/jobs/{job_id}/initiate",
        headers=sess_hdr,
        json={"method": "upi_qr"},
    )
    assert pay2.status_code == 200
    tx2 = pay2.json()["transaction_ref"]
    assert tx2 != tx1

    ok_res = client.post(
        f"/api/payments/transactions/{tx2}/test-action",
        headers=sess_hdr,
        json={"outcome": "success"},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["status"] == "verified"

    # Duplicate verification on old tx1 is blocked
    dup_res = client.post(
        f"/api/payments/transactions/{tx1}/test-action",
        headers=sess_hdr,
        json={"outcome": "success"},
    )
    assert dup_res.status_code == 400

    # 7. Submit print job after payment verification
    pr_res = client.post(f"/api/jobs/{job_id}/submit-print", headers=sess_hdr)
    assert pr_res.status_code == 200
    assert pr_res.json()["status"] == "completed"

    # Submitting again returns completed without duplicate printing
    pr_dup = client.post(f"/api/jobs/{job_id}/submit-print", headers=sess_hdr)
    assert pr_dup.status_code == 200
    assert pr_dup.json()["status"] == "completed"

    # Verify temporary files were cleaned up after completion
    prev_after = client.get(
        f"/api/documents/jobs/{job_id}/pages/{keep_ids[0]}/preview?version=original",
        headers=sess_hdr,
    )
    assert prev_after.status_code == 410

    # 8. Receipt QR & PDF work without exposing original document
    rcpt = client.get(f"/api/payments/jobs/{job_id}/receipt", headers=sess_hdr)
    assert rcpt.status_code == 200
    assert rcpt.json()["amount_paid"] == "96.00"
    rcpt_pdf = client.get(f"/api/payments/jobs/{job_id}/receipt.pdf", headers=sess_hdr)
    assert rcpt_pdf.status_code == 200
    assert rcpt_pdf.content.startswith(b"%PDF")

    # 9. Session reset clears session folder completely
    reset_res = client.post("/api/kiosk/session/reset", headers=sess_hdr)
    assert reset_res.status_code == 200
    from app.config import get_settings
    assert not (get_settings().sessions_path / sess).exists()

    # 10. Admin reports & CSV export
    dash = client.get("/api/admin/dashboard", headers=admin_hdr)
    assert dash.status_code == 200
    assert dash.json()["successful_jobs_today"] >= 1

    csv_res = client.get("/api/admin/reports/export.csv", headers=admin_hdr)
    assert csv_res.status_code == 200
    assert job_id in csv_res.text


def test_failed_print_retry_without_double_charge_and_refund(client):
    from app.services.printer_service import get_printer_backend

    login_res = client.post(
        "/api/admin/login",
        json={"username": "testadmin", "password": "StrongTestPass!123"},
    )
    token = login_res.json()["access_token"]
    admin_hdr = {"Authorization": f"Bearer {token}"}

    sess = client.post("/api/kiosk/session").json()["session_id"]
    sess_hdr = {"X-Kiosk-Session": sess}
    pdf_bytes = _make_pdf_bytes([["Retry Test Page"]])
    job = client.post(
        "/api/documents/upload",
        headers=sess_hdr,
        files=[("files", ("retry.pdf", pdf_bytes, "application/pdf"))],
    ).json()
    job_id = job["id"]

    client.post(
        f"/api/jobs/{job_id}/settings",
        headers=sess_hdr,
        json={"paper_size": "A4", "color_mode": "bw", "print_side": "single", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
    )
    tx = client.post(f"/api/payments/jobs/{job_id}/initiate", headers=sess_hdr, json={"method": "upi_qr"}).json()
    client.post(f"/api/payments/transactions/{tx['transaction_ref']}/test-action", headers=sess_hdr, json={"outcome": "success"})

    # Simulate paper_out during print submission
    backend = get_printer_backend()
    backend.simulated_status = "paper_out"
    fail_print = client.post(f"/api/jobs/{job_id}/submit-print", headers=sess_hdr)
    assert fail_print.status_code == 503

    # Restore printer online and admin retries without charging twice
    backend.simulated_status = "online"
    retry_res = client.post(f"/api/admin/jobs/{job_id}/retry", headers=admin_hdr)
    assert retry_res.status_code == 200
    assert retry_res.json()["status"] == "completed"

    # Admin records manual refund
    refund_res = client.post(
        f"/api/admin/jobs/{job_id}/refund",
        headers=admin_hdr,
        json={"amount": "3.00", "reason": "Paper alignment check"},
    )
    assert refund_res.status_code == 200
    assert refund_res.json()["refunded"] is True


def test_perspective_correction_and_cleanup_cycle_and_windows_spooler_probe(client):
    import sys
    import cv2
    import numpy as np
    from app.database import SessionLocal
    from app.services.cleanup_service import run_cleanup_cycle
    from app.services.document_processor import _try_perspective_correction
    from app.services.printer_service import WindowsSpoolerPrinterBackend

    # 1. Perspective correction on a photographed white sheet over a dark desk
    canvas = np.full((800, 700, 3), 35, dtype=np.uint8)
    pts = np.array([[120, 90], [580, 130], [620, 710], [80, 690]], dtype=np.int32)
    cv2.fillPoly(canvas, [pts], (255, 255, 255))
    cv2.putText(canvas, "TEST DOC", (200, 350), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 3)
    warped, applied = _try_perspective_correction(canvas)
    assert applied is True
    assert warped.shape[0] > 400 and warped.shape[1] > 350

    # 2. Cleanup cycle runs cleanly without error
    db = SessionLocal()
    try:
        cleaned = run_cleanup_cycle(db)
        assert isinstance(cleaned, int)
    finally:
        db.close()

    # 3. On Windows, verify real WindowsSpoolerPrinterBackend probes OS printers cleanly
    if sys.platform == "win32":
        win_backend = WindowsSpoolerPrinterBackend()
        printers = win_backend.list_printers()
        assert isinstance(printers, list)
        status_info = win_backend.get_printer_status(None)
        assert status_info.status in {
            "online", "offline", "busy", "paper_out", "paper_jam", "paused", "error", "unavailable"
        }
