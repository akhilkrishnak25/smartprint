from __future__ import annotations

import io
from pathlib import Path
from typing import List, Tuple

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image

from app.services.cv_pipeline import (
    A4_DPI,
    A4_HEIGHT_PX,
    A4_WIDTH_PX,
    EnhancementOptions,
    apply_perspective_correction,
    assess_document_quality,
    auto_crop_document,
    build_cv_print_ready_pdf,
    crop_with_manual_corners,
    detect_document_corners,
    detect_document_edges,
    enhance_document_image,
    fit_image_to_a4_canvas,
    inspect_pdf_pages,
)
from app.services.cv_pipeline.print_ready_generator import PrintPageInput


def _make_synthetic_photo(
    *,
    canvas_size: Tuple[int, int] = (1200, 900),  # (H, W)
    bg_color: Tuple[int, int, int] = (35, 32, 30),
    paper_color: Tuple[int, int, int] = (242, 240, 235),
    text_color: Tuple[int, int, int] = (25, 25, 25),
    quad_norm: List[List[float]] = None,
    shadow: bool = False,
    uneven_light: bool = False,
    blur_ksize: int = 0,
) -> np.ndarray:
    h, w = canvas_size
    bg = np.full((h, w, 3), bg_color, dtype=np.uint8)
    # Subtle table/surface texture so background isn't mathematically constant
    rng = np.random.default_rng(42)
    noise = rng.integers(-6, 7, size=(h, w, 1), dtype=np.int16)
    bg = np.clip(bg.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    # Create clean sheet with header, lines, and signature box
    pw, ph = 800, 1100
    sheet = np.full((ph, pw, 3), paper_color, dtype=np.uint8)
    cv2.putText(sheet, "SMARTPRINT OFFICIAL DOCUMENT", (60, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.15, text_color, 3)
    for y in range(200, 920, 65):
        cv2.line(sheet, (70, y), (720, y), text_color, 3)
    cv2.rectangle(sheet, (80, 960), (350, 1050), (30, 80, 180), 3)

    if quad_norm is None:
        quad_norm = [[0.14, 0.10], [0.86, 0.10], [0.86, 0.90], [0.14, 0.90]]

    src_pts = np.array([[0, 0], [pw - 1, 0], [pw - 1, ph - 1], [0, ph - 1]], dtype=np.float32)
    dst_pts = np.array([[q[0] * w, q[1] * h] for q in quad_norm], dtype=np.float32)
    M = cv2.getPerspectiveTransform(src_pts, dst_pts)
    warped_sheet = cv2.warpPerspective(sheet, M, (w, h), flags=cv2.INTER_LINEAR)

    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask, [np.round(dst_pts).astype(np.int32)], 255)
    comp = np.where(mask[:, :, None] > 0, warped_sheet, bg)

    if shadow:
        # Diagonal cast shadow across half of the document and border
        yy, xx = np.mgrid[0:h, 0:w]
        shad_mask = ((0.6 * xx + 0.8 * yy) > 0.55 * (w + h)).astype(np.float32)
        shad_mask = cv2.GaussianBlur(shad_mask, (45, 45), 0)
        factor = 1.0 - 0.42 * shad_mask[:, :, None]
        comp = np.clip(comp.astype(np.float32) * factor, 0, 255).astype(np.uint8)

    if uneven_light:
        yy, xx = np.mgrid[0:h, 0:w]
        grad = 0.55 + 0.45 * np.exp(-(((xx - 0.25 * w) ** 2 + (yy - 0.25 * h) ** 2) / (0.35 * max(h, w) ** 2)))
        comp = np.clip(comp.astype(np.float32) * grad[:, :, None], 0, 255).astype(np.uint8)

    if blur_ksize >= 3:
        comp = cv2.GaussianBlur(comp, (blur_ksize, blur_ksize), 0)

    return comp


def _corner_iou(pred_norm: List[List[float]], gt_norm: List[List[float]]) -> float:
    size = 400
    m1 = np.zeros((size, size), dtype=np.uint8)
    m2 = np.zeros((size, size), dtype=np.uint8)
    p1 = np.array([[int(round(x * size)), int(round(y * size))] for x, y in pred_norm], dtype=np.int32)
    p2 = np.array([[int(round(x * size)), int(round(y * size))] for x, y in gt_norm], dtype=np.int32)
    cv2.fillPoly(m1, [p1], 1)
    cv2.fillPoly(m2, [p2], 1)
    inter = int(np.count_nonzero(m1 & m2))
    union = int(np.count_nonzero(m1 | m2))
    return float(inter) / float(max(1, union))


def test_stage1_edge_and_corner_detection_scenarios():
    scenarios = [
        ("straight_white_on_dark", dict(quad_norm=[[0.12, 0.09], [0.88, 0.09], [0.88, 0.91], [0.12, 0.91]])),
        ("rotated_small_angle", dict(quad_norm=[[0.20, 0.08], [0.90, 0.16], [0.80, 0.92], [0.10, 0.84]])),
        ("angled_perspective_trapezoid", dict(quad_norm=[[0.22, 0.14], [0.78, 0.12], [0.90, 0.88], [0.10, 0.86]])),
        ("partial_image_occupancy", dict(quad_norm=[[0.26, 0.24], [0.74, 0.22], [0.76, 0.78], [0.24, 0.80]])),
        ("dark_paper_on_light_bg", dict(
            bg_color=(235, 234, 230),
            paper_color=(52, 55, 65),
            text_color=(230, 230, 235),
            quad_norm=[[0.15, 0.12], [0.85, 0.14], [0.87, 0.88], [0.13, 0.86]],
        )),
        ("shadowed_document", dict(quad_norm=[[0.15, 0.11], [0.86, 0.13], [0.85, 0.89], [0.14, 0.87]], shadow=True)),
        ("uneven_lighting", dict(quad_norm=[[0.14, 0.10], [0.86, 0.11], [0.88, 0.88], [0.12, 0.89]], uneven_light=True)),
    ]

    for name, kwargs in scenarios:
        gt = kwargs["quad_norm"]
        bgr = _make_synthetic_photo(**kwargs)
        maps = detect_document_edges(bgr)
        corners = detect_document_corners(bgr, maps=maps)
        assert corners.detected, f"{name}: failed to detect edges ({corners.reason})"
        iou = _corner_iou(corners.corners_norm, gt)
        assert iou >= 0.86, f"{name}: low IoU={iou:.3f}, method={corners.method}, pred={corners.corners_norm}"

        crop = auto_crop_document(bgr, corners)
        assert crop.cropped, f"{name}: expected crop to execute"
        # Cropped output must preserve sharp resolution and natural sheet proportions without stretching
        ch, cw = crop.image.shape[:2]
        assert ch > 300 and cw > 200
        a4_fit = fit_image_to_a4_canvas(crop.image)
        assert a4_fit.image.shape[:2] == (A4_HEIGHT_PX, A4_WIDTH_PX)
        assert a4_fit.width_px == 2480 and a4_fit.height_px == 3508 and a4_fit.dpi == 300
        # Aspect ratio of fitted content strictly matches cropped document without distortion
        src_ratio = float(cw) / float(ch)
        fit_ratio = float(a4_fit.content_width_px) / float(a4_fit.content_height_px)
        assert abs(src_ratio - fit_ratio) <= 0.01, f"{name}: aspect distorted ({src_ratio:.4f} vs {fit_ratio:.4f})"


def test_stage1_manual_crop_and_enhancements_and_quality():
    # Blurry & low-res dark image triggers helpful warnings without rejection
    low_blur = _make_synthetic_photo(
        canvas_size=(500, 400),
        bg_color=(20, 20, 20),
        paper_color=(95, 92, 90),
        blur_ksize=9,
    )
    corners = detect_document_corners(low_blur)
    q = assess_document_quality(low_blur, corner_result=corners)
    assert q.is_blurry
    assert q.is_low_resolution
    assert len(q.warnings) >= 2

    # Sharp full-res image manual crop + all 4 enhancement modes
    sharp = _make_synthetic_photo(
        quad_norm=[[0.20, 0.15], [0.82, 0.17], [0.86, 0.88], [0.16, 0.86]],
        shadow=True,
    )
    manual = crop_with_manual_corners(sharp, [[0.20, 0.15], [0.82, 0.17], [0.86, 0.88], [0.16, 0.86]])
    assert manual.cropped and manual.confidence == 1.0

    for mode in ("original", "color_enhanced", "grayscale", "black_white"):
        enh = enhance_document_image(
            manual.image,
            EnhancementOptions(mode=mode, brightness=10, contrast=1.15, denoise=(mode == "color_enhanced")),
        )
        assert enh.shape[:2] == manual.image.shape[:2]

    bw = enhance_document_image(manual.image, EnhancementOptions(mode="black_white"))
    unique_vals = len(np.unique(cv2.cvtColor(bw, cv2.COLOR_BGR2GRAY)))
    assert unique_vals <= 10, f"Black & white mode should produce binary/near-binary tones, got {unique_vals}"


def test_stage1_multipage_pdf_preservation_and_print_ready_pdf(tmp_path: Path):
    # Create a 2-page PDF: Page 1 digital vector text, Page 2 scanned raster page
    src_pdf = tmp_path / "mixed.pdf"
    doc = fitz.open()
    p1 = doc.new_page(width=595.28, height=841.89)
    p1.insert_text((72, 100), "Digital Vector Invoice Page 1 - Preserve Exact Layout", fontsize=14)
    p2 = doc.new_page(width=595.28, height=841.89)
    scan_bgr = _make_synthetic_photo(quad_norm=[[0.15, 0.12], [0.85, 0.12], [0.85, 0.88], [0.15, 0.88]])
    buf = cv2.imencode(".png", scan_bgr)[1].tobytes()
    p2.insert_image(p2.rect, stream=buf)
    doc.save(str(src_pdf))
    doc.close()

    inspected = inspect_pdf_pages(src_pdf)
    assert len(inspected) == 2
    assert inspected[0].is_digital_vector is True
    assert inspected[1].is_digital_vector is False

    # Prepare processed PNG for page 2 only; keep page 1 vector lossless
    cropped_p2 = auto_crop_document(scan_bgr)
    p2_png = tmp_path / "p2_enh.png"
    cv2.imwrite(str(p2_png), enhance_document_image(cropped_p2.image, EnhancementOptions(mode="color_enhanced")))

    out_pdf = tmp_path / "final_a4.pdf"
    build_cv_print_ready_pdf(
        source_pdf_path=src_pdf,
        output_pdf_path=out_pdf,
        pages=[
            PrintPageInput(page_number=1, user_rotation_deg=0, processed_image_path=None),
            PrintPageInput(page_number=2, user_rotation_deg=0, processed_image_path=p2_png),
        ],
        paper_size="A4",
        scaling="fit",
        orientation="auto",
        color_mode="color",
    )
    assert out_pdf.exists()
    with fitz.open(str(out_pdf)) as out_doc:
        assert out_doc.page_count == 2
        assert "Digital Vector Invoice" in out_doc[0].get_text()
        assert abs(out_doc[0].rect.width - 595.28) < 1.0


def test_stage1_api_workflow_end_to_end(client):
    # Create session and upload a real rotated/angled photo JPG
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()
    headers = {"X-Kiosk-Session": sess["session_id"]}

    photo = _make_synthetic_photo(
        quad_norm=[[0.18, 0.12], [0.84, 0.14], [0.88, 0.88], [0.14, 0.86]],
        shadow=True,
    )
    pil_img = Image.fromarray(cv2.cvtColor(photo, cv2.COLOR_BGR2RGB))
    img_bytes = io.BytesIO()
    pil_img.save(img_bytes, format="JPEG", quality=92)
    img_bytes.seek(0)

    up = client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("angled_note.jpg", img_bytes.getvalue(), "image/jpeg")},
    )
    assert up.status_code == 200, up.text
    job = up.json()
    job_id = job["id"]
    page_id = job["pages"][0]["id"]

    # Step 1: Fetch CV state (non-destructive analysis only by default; Option 1 Original active)
    cv_resp = client.get(f"/api/cv/jobs/{job_id}", headers=headers)
    assert cv_resp.status_code == 200, cv_resp.text
    cv_data = cv_resp.json()
    p0 = cv_data["state"]["pages"][0]
    assert p0["processing_mode"] == "original"
    assert p0["cropped"] is False
    assert p0["enhancement"]["mode"] == "original"
    assert "quality" in p0

    # User explicitly opts into auto edge + corner + crop + A4 fit (enhancement stays off!)
    opt_crop = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/crop",
        headers=headers,
        json={"auto": True, "paper_size": "A4"},
    )
    assert opt_crop.status_code == 200, opt_crop.text
    p0_cropped = opt_crop.json()["state"]["pages"][0]
    assert p0_cropped["edge_detected"] is True
    assert p0_cropped["cropped"] is True
    assert p0_cropped["enhancement"]["mode"] == "original"

    # Check visual assets exist (including full 2480x3508 300 DPI A4 raster)
    for kind in ("raw", "corners", "edges", "cropped", "enhanced", "a4", "original"):
        img_res = client.get(f"/api/cv/jobs/{job_id}/pages/{page_id}/image?kind={kind}", headers=headers)
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        if kind == "a4":
            pil_a4 = Image.open(io.BytesIO(img_res.content))
            assert pil_a4.size == (2480, 3508)
            assert tuple(round(d) for d in pil_a4.info.get("dpi", (0, 0))) == (300, 300)

    # Rotate 90 degrees via CV API -> keeps 2480x3508 A4 output & prevents double rotation
    rot_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/rotate",
        headers=headers,
        json={"delta_degrees": 90},
    )
    assert rot_res.status_code == 200
    rot_page = rot_res.json()["state"]["pages"][0]
    assert rot_page["rotation_deg"] == 90
    assert rot_page["a4_output"]["width_px"] == 2480
    assert rot_page["a4_output"]["height_px"] == 3508
    assert rot_res.json()["job"]["pages"][0]["user_rotation_deg"] == 0

    # Reset rotation back to 0 for remaining checks
    client.post(f"/api/cv/jobs/{job_id}/pages/{page_id}/rotate", headers=headers, json={"delta_degrees": 270})

    # Step 2: Apply manual 4-corner adjustment
    crop_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/crop",
        headers=headers,
        json={"auto": False, "corners_norm": [[0.18, 0.12], [0.84, 0.14], [0.88, 0.88], [0.14, 0.86]]},
    )
    assert crop_res.status_code == 200
    assert crop_res.json()["state"]["pages"][0]["method"] == "manual_4corner"

    # Step 3: Apply Color Enhanced + Brightness + Contrast + Denoise
    enh_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/enhance",
        headers=headers,
        json={
            "mode": "color_enhanced",
            "brightness": 12,
            "contrast": 1.15,
            "denoise": True,
            "clahe": True,
            "sharpen": True,
            "normalize_background": True,
        },
    )
    assert enh_res.status_code == 200
    assert enh_res.json()["state"]["pages"][0]["enhancement"]["mode"] == "color_enhanced"

    # Step 4: Final print-ready PDF download & existing final-preview.pdf both reflect updated CV output
    final_pdf = client.get(f"/api/cv/jobs/{job_id}/final-print.pdf?download=true", headers=headers)
    assert final_pdf.status_code == 200
    assert final_pdf.content.startswith(b"%PDF")

    doc_preview = client.get(f"/api/documents/jobs/{job_id}/final-preview.pdf", headers=headers)
    assert doc_preview.status_code == 200
    assert doc_preview.content.startswith(b"%PDF")

    # Step 5: Reset to original works & keeps original uncropped state
    rst = client.post(f"/api/cv/jobs/{job_id}/pages/{page_id}/reset", headers=headers)
    assert rst.status_code == 200
    assert rst.json()["state"]["pages"][0]["cropped"] is False


def test_a4_canvas_fitting_preserves_aspect_without_stretching():
    # Non-A4 aspect ratios (wide receipt 1200x500, narrow slip 450x1400, square card 800x800)
    for w, h in ((1200, 500), (450, 1400), (800, 800)):
        img = np.full((h, w, 3), (20, 90, 180), dtype=np.uint8)
        cv2.rectangle(img, (20, 20), (w - 20, h - 20), (0, 0, 0), 4)
        res = fit_image_to_a4_canvas(img)
        assert res.image.shape == (A4_HEIGHT_PX, A4_WIDTH_PX, 3)
        assert res.dpi == A4_DPI
        # Aspect ratio strictly preserved
        assert abs((res.content_width_px / res.content_height_px) - (w / h)) < 0.01
        # Centered symmetrically on white background
        right_pad = A4_WIDTH_PX - (res.x_offset_px + res.content_width_px)
        bottom_pad = A4_HEIGHT_PX - (res.y_offset_px + res.content_height_px)
        assert abs(res.x_offset_px - right_pad) <= 1
        assert abs(res.y_offset_px - bottom_pad) <= 1
        # Outer white margin must be pure white (255, 255, 255)
        if res.y_offset_px >= 5:
            assert tuple(int(v) for v in res.image[2, A4_WIDTH_PX // 2]) == (255, 255, 255)
        if res.x_offset_px >= 5:
            assert tuple(int(v) for v in res.image[A4_HEIGHT_PX // 2, 2]) == (255, 255, 255)


def test_tilted_blue_tinted_wooden_table_a4_scan_removes_cast_and_white_bars(client):
    """
    Reproduce Screenshot 1-3: steeply tilted A4 sheet on a wooden table with
    blue color cast and small text. Verifies:
    1. 3D projective aspect recovery avoids squashing A4 into a square (no excessive top/bottom bars)
    2. Color Enhanced default neutralizes blue tint (B-R cast removed) and boosts contrast
    3. Final A4 canvas is 2480x3508 @ 300 DPI with the sheet filling the A4 frame naturally.
    """
    import math

    img_w, img_h = 900, 1500
    bg = np.full((img_h, img_w, 3), (155, 185, 205), dtype=np.uint8)  # Warm wooden desk BGR
    pw, ph = 840, 1188  # True A4 1 : 1.4142
    sheet = np.full((ph, pw, 3), (228, 204, 188), dtype=np.uint8)  # Blue-tinted paper BGR [228,204,188]
    cv2.putText(sheet, "GMRIT University Project Abstract", (55, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.05, (65, 65, 72), 2)
    for y in range(180, 1080, 48):
        cv2.putText(sheet, "Small 8pt body text line for readability check 12345.", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (70, 72, 78), 1)
    cv2.rectangle(sheet, (60, 1090), (260, 1150), (190, 95, 30), 2)  # Blue logo/box

    # Project 3D tilted A4 sheet (pitch=42 deg, roll=4 deg, yaw=4 deg)
    f = 1250.0
    p_rad, r_rad, y_rad = map(math.radians, (42.0, 4.0, 4.0))
    Rx = np.array([[1, 0, 0], [0, math.cos(p_rad), -math.sin(p_rad)], [0, math.sin(p_rad), math.cos(p_rad)]])
    Ry = np.array([[math.cos(y_rad), 0, math.sin(y_rad)], [0, 1, 0], [-math.sin(y_rad), 0, math.cos(y_rad)]])
    Rz = np.array([[math.cos(r_rad), -math.sin(r_rad), 0], [math.sin(r_rad), math.cos(r_rad), 0], [0, 0, 1]])
    c3 = np.array([[-105, -148.5, 0], [105, -148.5, 0], [105, 148.5, 0], [-105, 148.5, 0]], dtype=np.float64)
    cam = ((c3 @ Rz.T) @ Ry.T) @ Rx.T + np.array([0.0, 45.0, 430.0])
    dst_pts = np.array([[f * c[0] / c[2] + img_w / 2, f * c[1] / c[2] + img_h / 2] for c in cam], dtype=np.float32)

    src_pts = np.array([[0, 0], [pw - 1, 0], [pw - 1, ph - 1], [0, ph - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(src_pts, dst_pts)
    warped = cv2.warpPerspective(sheet, M, (img_w, img_h))
    mask = np.zeros((img_h, img_w), dtype=np.uint8)
    cv2.fillPoly(mask, [np.round(dst_pts).astype(np.int32)], 255)
    comp = np.where(mask[:, :, None] > 0, warped, bg)

    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()["session_id"]
    headers = {"X-Kiosk-Session": sess}
    buf = io.BytesIO()
    Image.fromarray(cv2.cvtColor(comp, cv2.COLOR_BGR2RGB)).save(buf, format="JPEG", quality=92)
    up = client.post("/api/documents/upload", headers=headers, files={"files": ("wooden_blue.jpg", buf.getvalue(), "image/jpeg")})
    assert up.status_code == 200
    job = up.json()
    job_id = job["id"]
    page_id = job["pages"][0]["id"]

    # Step 1: Initial inspection preserves original (no automatic AI processing)
    init_res = client.get(f"/api/cv/jobs/{job_id}", headers=headers)
    assert init_res.status_code == 200
    assert init_res.json()["state"]["pages"][0]["processing_mode"] == "original"

    # Step 2: User explicitly enables auto crop + perspective + A4 + color_enhanced
    cv_res = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/process",
        headers=headers,
        json={
            "processing_mode": "ai",
            "edge_detection": True,
            "auto_crop": True,
            "perspective_correction": True,
            "paper_size": "A4",
            "enhancement_enabled": True,
            "enhancement": {"enabled": True, "mode": "color_enhanced"},
        },
    )
    assert cv_res.status_code == 200
    p0 = cv_res.json()["state"]["pages"][0]
    assert p0["edge_detected"] is True
    assert p0["enhancement"]["mode"] == "color_enhanced"
    assert p0["quality"]["is_low_contrast"] is False

    # A4 output fills height cleanly (no large white bars above/below)
    a4_meta = p0["a4_output"]
    assert a4_meta["width_px"] == 2480 and a4_meta["height_px"] == 3508
    assert a4_meta["content_height_px"] >= 3100, f"Excessive vertical white margin: content_h={a4_meta['content_height_px']}"

    # Verify blue cast is neutralized on paper background
    a4_img_res = client.get(f"/api/cv/jobs/{job_id}/pages/{page_id}/image?kind=a4", headers=headers)
    assert a4_img_res.status_code == 200
    a4_bgr = cv2.imdecode(np.frombuffer(a4_img_res.content, dtype=np.uint8), cv2.IMREAD_COLOR)
    med_paper = np.median(a4_bgr[350:550, 300:700].reshape(-1, 3), axis=0)
    assert abs(float(med_paper[0]) - float(med_paper[2])) < 14.0, f"Blue cast persisted: {med_paper}"
    assert float(np.mean(med_paper)) > 232.0, f"Paper too dark: {med_paper}"


def test_1point_tilted_phone_photo_does_not_overshoot_aspect():
    """
    Regression test for real 720x1280 1-point perspective phone photo where top/bottom edges
    are nearly horizontal (tiny n2[2] ~ 0.003). Must recover A4 (~1.414) instead of ~2.14.
    """
    from app.services.cv_pipeline.perspective_correction import _recover_projective_hw_ratio

    quad = np.array([[122, 483], [544, 480], [680, 1126], [2, 1134]], dtype=np.float32)
    hw = _recover_projective_hw_ratio(quad, (1280, 720))
    assert abs(hw - 1.4142) < 0.05, f"Expected A4 ~1.4142, got {hw:.4f}"
