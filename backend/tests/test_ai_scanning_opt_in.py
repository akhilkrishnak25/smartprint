from __future__ import annotations

import io
import math
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as rl_canvas

from app.services.cv_pipeline import (
    EnhancementOptions,
    classify_uploaded_page,
    enhance_document_image,
    fit_image_to_paper_canvas,
)
from tests.test_cv_stage1 import _make_synthetic_photo


def _jpeg_bytes(bgr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).save(buf, format="JPEG", quality=94)
    return buf.getvalue()


def _png_bytes(bgr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).save(buf, format="PNG")
    return buf.getvalue()


def _make_normal_photo(h: int = 800, w: int = 1000) -> np.ndarray:
    """Create a synthetic natural/colorful photograph (sky, grass, sun, no paper sheet)."""
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # Sky gradient (BGR)
    for y in range(h // 2):
        ratio = y / float(h // 2)
        img[y, :] = (int(230 - 60 * ratio), int(165 - 30 * ratio), int(80 + 40 * ratio))
    # Rolling green hills
    for y in range(h // 2, h):
        ratio = (y - h // 2) / float(h - h // 2)
        img[y, :] = (int(40 + 20 * ratio), int(135 - 35 * ratio), int(45 + 25 * ratio))
    cv2.circle(img, (int(w * 0.75), int(h * 0.22)), 65, (80, 220, 250), -1)
    # Add natural organic texture
    rng = np.random.default_rng(7)
    noise = rng.integers(-12, 13, size=(h, w, 3), dtype=np.int16)
    return np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def _make_screenshot_image(h: int = 720, w: int = 1280) -> np.ndarray:
    """Create a synthetic UI screenshot with flat solid panels and crisp axis-aligned text."""
    img = np.full((h, w, 3), (244, 246, 250), dtype=np.uint8)
    cv2.rectangle(img, (0, 0), (w, 64), (40, 45, 55), -1)
    cv2.rectangle(img, (0, 64), (240, h), (232, 236, 242), -1)
    cv2.rectangle(img, (280, 100), (1200, 320), (255, 255, 255), -1)
    cv2.rectangle(img, (280, 100), (1200, 320), (210, 215, 225), 2)
    cv2.putText(img, "SmartPrint Dashboard", (24, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
    cv2.putText(img, "Active Kiosk Status: Online", (310, 165), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (30, 40, 60), 2)
    return img


def _make_low_light_photo(h: int = 800, w: int = 700) -> np.ndarray:
    """Create a very dark low-light noisy photograph where document boundaries are ambiguous."""
    rng = np.random.default_rng(19)
    bg = rng.integers(8, 22, size=(h, w, 3), dtype=np.uint8)
    # Very faint dark-gray smudge without crisp edges
    cv2.circle(bg, (w // 2, h // 2), 180, (26, 27, 29), -1)
    return cv2.GaussianBlur(bg, (9, 9), 0)


def _make_well_defined_pdf(text: str = "Well Defined Digital PDF Layout") -> bytes:
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(60, 780, text)
    c.setFont("Helvetica", 11)
    c.drawString(60, 750, "Original layout, vector text, and page dimensions must remain untouched.")
    c.showPage()
    c.save()
    return buf.getvalue()


def test_case_1_normal_photo_remains_original_and_classified(client):
    """Case 1: Normal photograph should stay original and never be forced into scanning/cropping."""
    photo = _make_normal_photo()
    cls = classify_uploaded_page(photo)
    assert cls.document_type == "normal_photo"
    assert cls.recommended_mode == "original"

    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("vacation.jpg", _jpeg_bytes(photo), "image/jpeg")},
    )
    assert up.status_code == 200
    job = up.json()
    assert job["use_adjusted_version"] is False
    assert job["has_alignment_changes"] is False

    cv_res = client.get(f"/api/cv/jobs/{job['id']}", headers=hdr).json()
    p0 = cv_res["state"]["pages"][0]
    assert p0["processing_mode"] == "original"
    assert p0["classification"]["document_type"] == "normal_photo"
    assert p0["cropped"] is False
    assert p0["perspective_applied"] is False
    assert p0["enhancement"]["enabled"] is False
    assert p0["enhancement"]["mode"] == "original"
    assert cv_res["job"]["use_adjusted_version"] is False


def test_case_2_well_defined_pdf_remains_unchanged(client):
    """Case 2: Well-defined PDF should remain completely unchanged by default."""
    pdf_bytes = _make_well_defined_pdf("Invoice #9921 - Exact Vector Layout")
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("invoice.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    job = up.json()
    assert job["use_adjusted_version"] is False

    cv_res = client.get(f"/api/cv/jobs/{job['id']}", headers=hdr).json()
    p0 = cv_res["state"]["pages"][0]
    assert p0["classification"]["document_type"] == "well_defined_pdf"
    assert p0["source_type"] == "digital_pdf"
    assert p0["cropped"] is False
    assert p0["differs_from_original"] is False

    final_pdf = client.get(f"/api/documents/jobs/{job['id']}/final-preview.pdf", headers=hdr)
    assert final_pdf.status_code == 200
    with fitz.open(stream=final_pdf.content, filetype="pdf") as doc:
        assert "Invoice #9921" in doc[0].get_text()


def test_screenshot_and_scanned_doc_classification():
    """Intelligent classification recognizes screenshots & flatbed scans without forcing scan mode."""
    ss = _make_screenshot_image()
    cls_ss = classify_uploaded_page(ss)
    assert cls_ss.document_type == "screenshot"
    assert cls_ss.recommended_mode == "original"

    flatbed = np.full((1000, 750, 3), 248, dtype=np.uint8)
    cv2.putText(flatbed, "FLATBED SCAN", (90, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (20, 20, 20), 3)
    for y in range(220, 880, 60):
        cv2.line(flatbed, (80, y), (670, y), (30, 30, 30), 2)
    cls_scan = classify_uploaded_page(flatbed)
    assert cls_scan.document_type == "scanned_document"
    assert cls_scan.recommended_mode == "original"


def test_case_3_4_5_9_paper_photo_tilt_shadow_edge_crop_without_auto_enhancement(client):
    """
    Cases 3, 4, 5, 9:
    - Paper document photo with tilt & shadows is classified accurately.
    - Nothing runs until user selects Option 2.
    - Enabling Edge Detection alone detects corners WITHOUT cropping or enhancing.
    - Enabling Auto Crop + Perspective Correction crops & rectifies tilt WITHOUT enabling enhancement.
    """
    photo = _make_synthetic_photo(
        quad_norm=[[0.18, 0.12], [0.83, 0.16], [0.88, 0.87], [0.12, 0.85]],
        shadow=True,
    )
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("tilted_shadow_a4.jpg", _jpeg_bytes(photo), "image/jpeg")},
    ).json()
    job_id = up["id"]
    page_id = up["pages"][0]["id"]

    init_cv = client.get(f"/api/cv/jobs/{job_id}", headers=hdr).json()
    assert init_cv["state"]["pages"][0]["classification"]["document_type"] == "paper_document_photo"
    assert init_cv["state"]["pages"][0]["cropped"] is False

    # Case 9: Edge detection ONLY (auto_crop=False, enhancement=False) -> image appearance & size untouched
    edge_only = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": False,
            "perspective_correction": False,
            "enhancement_enabled": False,
        },
    )
    assert edge_only.status_code == 200
    p_edge = edge_only.json()["state"]["pages"][0]
    assert p_edge["edge_detected"] is True
    assert p_edge["cropped"] is False
    assert p_edge["enhancement"]["enabled"] is False

    raw_bytes = client.get(f"/api/cv/jobs/{job_id}/pages/{page_id}/image?kind=raw", headers=hdr).content
    enh_bytes = client.get(f"/api/cv/jobs/{job_id}/pages/{page_id}/image?kind=enhanced", headers=hdr).content
    raw_arr = cv2.imdecode(np.frombuffer(raw_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    enh_arr = cv2.imdecode(np.frombuffer(enh_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert np.array_equal(raw_arr, enh_arr), "Edge detection alone must NOT alter original image pixels!"

    # Cases 3, 4, 5: Enable Auto Crop + Perspective Correction -> crops tilted shadowed page, enhancement STILL OFF
    crop_only = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": True,
            "perspective_correction": True,
            "enhancement_enabled": False,
        },
    )
    assert crop_only.status_code == 200
    p_crop = crop_only.json()["state"]["pages"][0]
    assert p_crop["cropped"] is True
    assert p_crop["perspective_applied"] is True
    assert p_crop["enhancement"]["enabled"] is False
    assert p_crop["enhancement"]["mode"] == "original"


def test_case_6_8_low_light_fails_safely_and_supports_manual_crop(client):
    """
    Cases 6 & 8:
    - Low-light ambiguous photo must NOT crop randomly; keeps original and requests manual corners.
    - Manual crop works with 4 draggable corners, rotation, and reset.
    """
    dark = _make_low_light_photo()
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("low_light.png", _png_bytes(dark), "image/png")},
    ).json()
    job_id = up["id"]
    page_id = up["pages"][0]["id"]

    auto_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": True,
            "perspective_correction": True,
        },
    )
    assert auto_res.status_code == 200
    p_auto = auto_res.json()["state"]["pages"][0]
    assert p_auto["cropped"] is False
    assert p_auto["needs_manual_adjustment"] is True
    assert p_auto["reason"] is not None

    # Now user supplies manual 4 corners + rotation 90 deg
    man_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "manual_crop": True,
            "perspective_correction": True,
            "corners_norm": [[0.15, 0.15], [0.85, 0.15], [0.85, 0.85], [0.15, 0.85]],
            "rotation_deg": 90,
        },
    )
    assert man_res.status_code == 200
    p_man = man_res.json()["state"]["pages"][0]
    assert p_man["cropped"] is True
    assert p_man["method"] == "manual_4corner"
    assert p_man["rotation_deg"] == 90


def test_case_7_multiple_document_sizes_maintain_proportions():
    """Case 7: A4, A3, A5, Letter, and custom mm maintain aspect ratio without distortion."""
    img = np.full((1200, 850, 3), (240, 240, 240), dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (810, 1160), (20, 20, 20), 4)
    src_ratio = 850.0 / 1200.0

    for size in ("A4", "A3", "A5", "Letter"):
        fit = fit_image_to_paper_canvas(img, paper_size=size, dpi=150)
        fit_ratio = float(fit.content_width_px) / float(fit.content_height_px)
        assert abs(src_ratio - fit_ratio) < 0.015, f"{size} distorted aspect ratio"

    custom = fit_image_to_paper_canvas(img, paper_size="custom", custom_width_mm=180, custom_height_mm=260, dpi=150)
    custom_ratio = float(custom.content_width_px) / float(custom.content_height_px)
    assert abs(src_ratio - custom_ratio) < 0.015
    assert custom.width_mm == 180 and custom.height_mm == 260


def test_case_10_11_independent_enhancement_and_reset_to_original(client):
    """
    Cases 10 & 11:
    - Enhancement controls (brightness, contrast, sharpness, noise reduction, grayscale, document clarity)
      work independently without forcing cropping.
    - Reset restores exact untouched original and sets use_adjusted_version=False.
    """
    # Unit verification: neutral options return identical pixel array
    sample = _make_synthetic_photo(quad_norm=[[0.15, 0.12], [0.85, 0.12], [0.85, 0.88], [0.15, 0.88]])
    untouched = enhance_document_image(sample, EnhancementOptions())
    assert np.array_equal(sample, untouched)

    # Grayscale only
    gray_only = enhance_document_image(sample, EnhancementOptions(mode="original", grayscale=True))
    assert np.array_equal(gray_only[:, :, 0], gray_only[:, :, 2])

    # Sharpness only
    sharp_only = enhance_document_image(sample, EnhancementOptions(mode="original", sharpness=0.8))
    assert not np.array_equal(sample, sharp_only)

    # API test: enhancement only (no crop!) then reset
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("doc.png", _png_bytes(sample), "image/png")},
    ).json()
    job_id = up["id"]
    page_id = up["pages"][0]["id"]

    enh_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "enhancement_enabled": True,
            "enhancement": {
                "enabled": True,
                "mode": "original",
                "brightness": 15,
                "contrast": 1.2,
                "sharpness": 0.6,
                "denoise": True,
                "grayscale": True,
                "document_clarity": True,
            },
        },
    )
    assert enh_res.status_code == 200
    p_enh = enh_res.json()["state"]["pages"][0]
    assert p_enh["cropped"] is False
    assert p_enh["enhancement"]["enabled"] is True
    assert p_enh["enhancement"]["grayscale"] is True
    assert enh_res.json()["job"]["use_adjusted_version"] is True

    # Case 11: Reset processing -> restores original
    rst = client.post(f"/api/cv/jobs/{job_id}/reset", headers=hdr)
    assert rst.status_code == 200
    assert rst.json()["job"]["use_adjusted_version"] is False
    assert rst.json()["job"]["has_alignment_changes"] is False
    assert rst.json()["state"]["pages"][0]["processing_mode"] == "original"
    assert rst.json()["state"]["pages"][0]["enhancement"]["enabled"] is False


def test_case_12_13_print_original_pdf_and_print_processed_image_workflows(client):
    """
    Cases 12 & 13:
    - Case 12: Print original PDF works cleanly end-to-end with use_adjusted_version=False.
    - Case 13: Print processed image works cleanly end-to-end with user-approved use_adjusted_version=True.
    """
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}

    # Case 12: Original PDF -> Settings -> Pay -> Print
    pdf_bytes = _make_well_defined_pdf("Case 12 Original PDF Print")
    job_pdf = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("orig.pdf", pdf_bytes, "application/pdf")},
    ).json()
    assert job_pdf["use_adjusted_version"] is False

    s1 = client.post(
        f"/api/jobs/{job_pdf['id']}/settings",
        headers=hdr,
        json={"paper_size": "A4", "color_mode": "bw", "print_side": "single", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
    )
    assert s1.status_code == 200
    tx1 = client.post(f"/api/payments/jobs/{job_pdf['id']}/initiate", headers=hdr, json={"method": "test"}).json()
    v1 = client.post(f"/api/payments/transactions/{tx1['transaction_ref']}/test-action", headers=hdr, json={"outcome": "success"})
    assert v1.status_code == 200
    pr1 = client.post(f"/api/jobs/{job_pdf['id']}/submit-print", headers=hdr)
    assert pr1.status_code == 200
    assert pr1.json()["status"] == "completed"

    # Case 13: Processed Image -> Apply -> Settings -> Pay -> Print
    photo = _make_synthetic_photo(quad_norm=[[0.15, 0.12], [0.85, 0.14], [0.86, 0.88], [0.14, 0.86]], shadow=True)
    job_img = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("scan_photo.jpg", _jpeg_bytes(photo), "image/jpeg")},
    ).json()
    img_job_id = job_img["id"]
    img_page_id = job_img["pages"][0]["id"]

    proc = client.post(
        f"/api/cv/jobs/{img_job_id}/pages/{img_page_id}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": True,
            "perspective_correction": True,
            "paper_size": "A4",
            "enhancement_enabled": True,
            "enhancement": {"enabled": True, "mode": "color_enhanced"},
            "apply_to_print": True,
        },
    )
    assert proc.status_code == 200
    assert proc.json()["job"]["use_adjusted_version"] is True

    app_res = client.post(f"/api/cv/jobs/{img_job_id}/apply", headers=hdr)
    assert app_res.status_code == 200
    assert app_res.json()["job"]["use_adjusted_version"] is True

    s2 = client.post(
        f"/api/jobs/{img_job_id}/settings",
        headers=hdr,
        json={"paper_size": "A4", "color_mode": "color", "print_side": "single", "copies": 1, "scaling": "fit", "orientation": "auto", "page_selection_mode": "all"},
    )
    assert s2.status_code == 200
    tx2 = client.post(f"/api/payments/jobs/{img_job_id}/initiate", headers=hdr, json={"method": "test"}).json()
    v2 = client.post(f"/api/payments/transactions/{tx2['transaction_ref']}/test-action", headers=hdr, json={"outcome": "success"})
    assert v2.status_code == 200
    pr2 = client.post(f"/api/jobs/{img_job_id}/submit-print", headers=hdr)
    assert pr2.status_code == 200
    assert pr2.json()["status"] == "completed"


def test_two_stage_preview_only_then_full_res_apply_and_lazy_multipage_pdf(client):
    """
    Verify two-stage preview pipeline:
    - Stage 1 (`preview_only=True`) updates live preview fast and sets `preview_stale=True`.
    - `POST /api/cv/jobs/{id}/apply` promotes stale pages to full resolution (`preview_stale=False`)
      so print output never uses low-res preview.
    - Multi-page PDF initializes page 1 eagerly and lazily initializes pages 2..N on demand.
    """
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    hdr = {"X-Kiosk-Session": sess}

    photo = _make_synthetic_photo(quad_norm=[[0.15, 0.12], [0.85, 0.12], [0.85, 0.88], [0.15, 0.88]])
    up = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("two_stage.jpg", _jpeg_bytes(photo), "image/jpeg")},
    ).json()
    jid, pid = up["id"], up["pages"][0]["id"]

    # Stage 1 live preview
    p1 = client.post(
        f"/api/cv/jobs/{jid}/pages/{pid}/process",
        headers=hdr,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": True,
            "perspective_correction": True,
            "preview_only": True,
        },
    )
    assert p1.status_code == 200
    assert p1.json()["state"]["pages"][0]["preview_stale"] is True
    assert p1.json()["state"]["pages"][0]["cropped"] is True

    # Apply promotes to full-resolution Stage 2
    app_res = client.post(f"/api/cv/jobs/{jid}/apply", headers=hdr)
    assert app_res.status_code == 200
    assert app_res.json()["state"]["pages"][0]["preview_stale"] is False
    assert app_res.json()["job"]["use_adjusted_version"] is True

    # Multi-page PDF lazy initialization check
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    for i in range(4):
        c.drawString(60, 780, f"Lazy PDF Page {i+1}")
        c.showPage()
    c.save()
    up_pdf = client.post(
        "/api/documents/upload",
        headers=hdr,
        files={"files": ("lazy4.pdf", buf.getvalue(), "application/pdf")},
    ).json()
    cv_pdf = client.get(f"/api/cv/jobs/{up_pdf['id']}", headers=hdr).json()
    pages_state = cv_pdf["state"]["pages"]
    assert pages_state[0]["lazy_initialized"] is True
    assert pages_state[1]["lazy_initialized"] is False
    # Accessing page 3 image initializes page 3 on demand
    p3_id = up_pdf["pages"][2]["id"]
    img3 = client.get(f"/api/cv/jobs/{up_pdf['id']}/pages/{p3_id}/image?kind=original&display=true", headers=hdr)
    assert img3.status_code == 200

