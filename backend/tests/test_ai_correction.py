from __future__ import annotations

import io
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as rl_canvas


def _make_photographed_sheet(
    *,
    bg_color=(45, 50, 55),
    paper_color=(245, 245, 240),
    shadow: bool = False,
) -> np.ndarray:
    canvas = np.full((900, 750, 3), bg_color, dtype=np.uint8)
    pts = np.array([[110, 85], [640, 125], [670, 800], [75, 775]], dtype=np.int32)
    cv2.fillPoly(canvas, [pts], paper_color)
    cv2.putText(canvas, "SMARTPRINT TEST", (170, 320), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (25, 25, 25), 3)
    cv2.putText(canvas, "Name: Kondri Akhil", (170, 400), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 25, 25), 2)
    cv2.line(canvas, (170, 460), (560, 475), (30, 30, 30), 3)

    if shadow:
        # Apply diagonal illumination gradient across the image
        yy, xx = np.mgrid[0:900, 0:750]
        factor = np.clip(0.55 + 0.45 * (xx / 750.0), 0.5, 1.0)[..., None]
        canvas = np.clip(canvas.astype(np.float32) * factor, 0, 255).astype(np.uint8)
    return canvas


def _make_tilted_page_image(angle_deg: float = 5.5) -> bytes:
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for y in range(140, 920, 60):
        draw.line([(90, y), (760, y)], fill=(15, 15, 15), width=4)
    tilted = img.rotate(angle_deg, expand=True, fillcolor=(40, 45, 50))
    buf = io.BytesIO()
    tilted.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_vector_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 12)
    y = 780
    for line in lines:
        c.drawString(50, y, line)
        y -= 22
    c.showPage()
    c.save()
    return buf.getvalue()


def test_edge_detection_varied_backgrounds_shadows_and_fallback():
    from app.services.ai_correction.edge_detector import detect_document_edges

    # 1. Dark desk background with perspective distortion
    sheet_dark = _make_photographed_sheet(bg_color=(35, 40, 45), shadow=False)
    res1 = detect_document_edges(sheet_dark)
    assert res1.detected is True
    assert res1.corners is not None and len(res1.corners) == 4
    assert res1.confidence >= 0.65

    # 2. Colored wooden/tan background with uneven shadow lighting
    sheet_shadow = _make_photographed_sheet(bg_color=(120, 145, 175), shadow=True)
    res2 = detect_document_edges(sheet_shadow)
    assert res2.detected is True
    assert res2.corners is not None and len(res2.corners) == 4

    # 3. Clean white digital page -> graceful fallback (never clips content)
    white_canvas = np.full((800, 600, 3), 255, dtype=np.uint8)
    cv2.putText(white_canvas, "Clean Page", (120, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    res3 = detect_document_edges(white_canvas)
    assert res3.detected is False
    assert res3.fallback_reason is not None

    # 4. Tiny / invalid buffer -> safe fallback without raising
    res_tiny = detect_document_edges(np.zeros((20, 20, 3), dtype=np.uint8))
    assert res_tiny.detected is False


def test_automatic_correction_and_all_enhancement_modes():
    from app.services.ai_correction.document_corrector import correct_document_image
    from app.services.ai_correction.image_enhancer import ENHANCEMENT_MODES, enhance_document_image

    sheet = _make_photographed_sheet(bg_color=(35, 35, 40), shadow=True)
    corr = correct_document_image(sheet, auto_detect_edges=True, auto_crop=True, auto_straighten=True)
    assert corr.edge_result.detected is True
    assert corr.cropped is True
    assert corr.perspective_applied is True
    assert corr.image.shape[0] > 300 and corr.image.shape[1] > 300

    for mode in ENHANCEMENT_MODES:
        out = enhance_document_image(corr.image, mode=mode)
        assert out.shape[:2] == corr.image.shape[:2]
        assert out.dtype == np.uint8

    # Black & White output should only contain 0 or 255 values
    bw = enhance_document_image(corr.image, mode="black_white")
    unique_vals = set(np.unique(bw).tolist())
    assert unique_vals.issubset({0, 255})


def test_ocr_spelling_and_protected_entity_safety():
    from app.services.ai_correction.ocr_corrector import (
        analyze_and_suggest_corrections,
        apply_suggestion_decisions,
    )

    sample = (
        "Name: Kondri Akhil Krishna\n"
        "DOB: 01/01/1995\n"
        "PAN: ABCDE1234F\n"
        "This documnt has a speling error for printing."
    )
    res = analyze_and_suggest_corrections(sample, source="pdf_vector_text", average_confidence=95.0)
    assert res.original_text == sample
    # Original text is preserved untouched until explicit user acceptance
    assert res.suggested_text == sample

    # Protected entities (names, DOB, PAN) MUST NOT be suggested for replacement
    non_prot_orig_words = {s.original_word for s in res.suggestions if not s.protected}
    assert "Kondri" not in non_prot_orig_words
    assert "Akhil" not in non_prot_orig_words
    assert "01/01/1995" not in non_prot_orig_words
    assert "ABCDE1234F" not in non_prot_orig_words
    assert "documnt" in non_prot_orig_words or "speling" in non_prot_orig_words

    # Accept one spelling suggestion and verify suggested_text updates while original_text stays unchanged
    res_dict = res.to_dict()
    target = next(s for s in res_dict["suggestions"] if not s["protected"] and s["selected_correction"])
    updated = apply_suggestion_decisions(
        res_dict,
        {target["id"]: {"action": "accept", "replacement": target["selected_correction"]}},
    )
    assert updated["original_text"] == sample
    assert target["selected_correction"] in updated["suggested_text"]

    # Reject restores original word
    rejected = apply_suggestion_decisions(updated, {target["id"]: {"action": "reject"}})
    assert rejected["suggested_text"] == sample


def test_api_ai_correction_workflow_reset_failure_fallback_and_admin_metrics(client):
    # 1. Create kiosk session and upload a tilted photographed image
    sess = client.post("/api/kiosk/session").json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}

    img_bytes = _make_tilted_page_image(5.0)
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files=[("files", ("scan_photo.jpg", img_bytes, "image/jpeg"))],
    )
    assert up.status_code == 200, up.text
    job = up.json()
    job_id = job["id"]
    page_id = job["pages"][0]["id"]

    # 2. Check AI status endpoint
    st = client.get("/api/ai-correction/status")
    assert st.status_code == 200
    assert st.json()["ai_correction_ready"] is True
    assert st.json()["cpu_only"] is True

    # 3. Apply AI correction (edge detection, crop, straighten, high_clarity)
    proc = client.post(
        f"/api/ai-correction/jobs/{job_id}/process",
        headers=hdr,
        json={
            "enabled": True,
            "auto_detect_edges": True,
            "auto_crop": True,
            "auto_straighten": True,
            "enhancement_mode": "high_clarity",
            "run_ocr": False,
        },
    )
    assert proc.status_code == 200, proc.text
    proc_data = proc.json()
    assert proc_data["state"]["status"] == "completed"
    assert proc_data["job"]["use_adjusted_version"] is True

    # Verify both original and adjusted previews remain accessible
    p_orig = client.get(f"/api/documents/jobs/{job_id}/pages/{page_id}/preview?version=original", headers=hdr)
    p_adj = client.get(f"/api/documents/jobs/{job_id}/pages/{page_id}/preview?version=adjusted", headers=hdr)
    assert p_orig.status_code == 200
    assert p_adj.status_code == 200

    # 4. Reset to original -> use_adjusted_version becomes False
    rst = client.post(f"/api/ai-correction/jobs/{job_id}/reset", headers=hdr)
    assert rst.status_code == 200
    assert rst.json()["job"]["use_adjusted_version"] is False
    assert rst.json()["state"]["status"] == "reset_original"

    # 5. Simulate AI processing failure -> graceful fallback to original, printing still works!
    with patch(
        "app.services.ai_correction.pipeline._process_pages_worker",
        side_effect=RuntimeError("Simulated AI crash"),
    ):
        fail_ai = client.post(
            f"/api/ai-correction/jobs/{job_id}/process",
            headers=hdr,
            json={
                "enabled": True,
                "auto_detect_edges": True,
                "auto_crop": True,
                "auto_straighten": True,
                "enhancement_mode": "auto_enhance",
                "run_ocr": False,
            },
        )
    assert fail_ai.status_code == 200
    assert fail_ai.json()["state"]["fallback_to_original"] is True
    assert fail_ai.json()["job"]["use_adjusted_version"] is False

    # Original document still prints cleanly through existing workflow!
    cfg_res = client.post(
        f"/api/jobs/{job_id}/settings",
        headers=hdr,
        json={
            "paper_size": "A4",
            "color_mode": "bw",
            "print_side": "single",
            "copies": 1,
            "scaling": "fit",
            "orientation": "auto",
            "page_selection_mode": "all",
        },
    )
    assert cfg_res.status_code == 200
    tx = client.post(f"/api/payments/jobs/{job_id}/initiate", headers=hdr, json={"method": "upi_qr"}).json()
    client.post(
        f"/api/payments/transactions/{tx['transaction_ref']}/test-action",
        headers=hdr,
        json={"outcome": "success"},
    )
    pr = client.post(f"/api/jobs/{job_id}/submit-print", headers=hdr)
    assert pr.status_code == 200
    assert pr.json()["status"] == "completed"

    # 6. Vector PDF OCR + accept/reject decision flow
    pdf_bytes = _make_vector_pdf(["Name: Akhil Krishna", "Documnt with speling mistake."])
    up2 = client.post(
        "/api/documents/upload",
        headers=hdr,
        files=[("files", ("ocr_doc.pdf", pdf_bytes, "application/pdf"))],
    ).json()
    ocr_res = client.post(
        f"/api/ai-correction/jobs/{up2['id']}/ocr",
        headers=hdr,
        json={"page_id": up2["pages"][0]["id"]},
    )
    assert ocr_res.status_code == 200, ocr_res.text
    ocr_payload = ocr_res.json()["state"]["pages"][0]["ocr"]
    assert "Akhil Krishna" in ocr_payload["original_text"]
    sug = next(s for s in ocr_payload["suggestions"] if not s["protected"] and s["selected_correction"])
    dec = client.post(
        f"/api/ai-correction/jobs/{up2['id']}/ocr/decision",
        headers=hdr,
        json={
            "page_id": up2["pages"][0]["id"],
            "decisions": {sug["id"]: {"action": "accept"}},
        },
    )
    assert dec.status_code == 200
    assert dec.json()["updated"] is True

    # 7. Admin dashboard AI metrics endpoint
    token = client.post(
        "/api/admin/login",
        json={"username": "testadmin", "password": "StrongTestPass!123"},
    ).json()["access_token"]
    metrics = client.get("/api/admin/ai-metrics", headers={"Authorization": f"Bearer {token}"})
    assert metrics.status_code == 200
    mdata = metrics.json()
    assert mdata["ai_correction_status"] == "active"
    assert mdata["documents_processed"] >= 2
    assert mdata["error_count"] >= 1


def test_tesseract_ocr_path_deskew_and_edge_overlay():
    from app.services.ai_correction.document_corrector import straighten_page
    from app.services.ai_correction.edge_detector import detect_document_edges, draw_edge_overlay
    from app.services.ai_correction.ocr_corrector import run_ocr_and_spellcheck

    # 1. Straighten tilted text lines
    canvas = np.full((800, 700, 3), 255, dtype=np.uint8)
    for y in range(150, 650, 50):
        cv2.line(canvas, (80, y), (620, y), (15, 15, 15), 4)
    h, w = canvas.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2, h / 2), 4.0, 1.0)
    tilted = cv2.warpAffine(canvas, mat, (w, h), borderValue=(255, 255, 255))
    straightened, angle = straighten_page(tilted)
    assert abs(angle) >= 2.0
    assert straightened.shape[0] >= h and straightened.shape[1] >= w

    # 2. Edge overlay draws safely
    sheet = _make_photographed_sheet()
    edges = detect_document_edges(sheet)
    assert edges.detected is True
    overlay = draw_edge_overlay(sheet, edges.corners)
    assert overlay.shape == sheet.shape
    assert not np.array_equal(overlay, sheet)

    # 3. Tesseract OCR path (mocked pytesseract when binary absent; real fallback check when absent)
    with patch("app.services.ai_correction.ocr_corrector.configure_tesseract_cmd", return_value="/usr/bin/tesseract"), \
         patch("pytesseract.image_to_data", return_value={"text": ["Name:", "Akhil", "documnt"], "conf": ["95", "92", "58"]}), \
         patch("pytesseract.image_to_string", return_value="Name: Akhil documnt"):
        res = run_ocr_and_spellcheck(sheet)
        assert res.status == "completed"
        assert res.source == "tesseract_ocr"
        assert "Akhil" in res.original_text
        assert any(s.original_word == "documnt" for s in res.suggestions)

    # 4. Graceful unavailable status when Tesseract binary missing and no vector text
    with patch("app.services.ai_correction.ocr_corrector.configure_tesseract_cmd", return_value=None):
        res_unavail = run_ocr_and_spellcheck(sheet)
        assert res_unavail.status == "unavailable"
        assert res_unavail.error_message is not None
