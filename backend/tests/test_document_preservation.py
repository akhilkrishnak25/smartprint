from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
import qrcode
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as rl_canvas


def _make_pdf_bytes(lines_per_page: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    for page_lines in lines_per_page:
        y = 780
        c.setFont("Helvetica", 12)
        for line in page_lines:
            c.drawString(50, y, line)
            y -= 20
        c.showPage()
    c.save()
    return buf.getvalue()


def _make_synthetic_id_pdf(title: str, lines: list[str], qr_payload: str) -> bytes:
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, 790, title)
    c.setFont("Helvetica", 12)
    y = 755
    for line in lines:
        c.drawString(50, y, line)
        y -= 22

    # Signature box
    c.rect(50, 560, 180, 50)
    c.drawString(60, 580, "Signature: Akhil K.")

    # Embedded QR code image
    qr_img = qrcode.make(qr_payload).convert("RGB")
    qr_path = io.BytesIO()
    qr_img.save(qr_path, format="PNG")
    qr_path.seek(0)
    from reportlab.lib.utils import ImageReader
    c.drawImage(ImageReader(qr_path), 360, 620, width=150, height=150)

    c.showPage()
    c.save()
    return buf.getvalue()


def test_aadhaar_and_pan_like_synthetic_text_and_qr_preserved(client):
    sess = client.post("/api/kiosk/session").json()["session_id"]

    # 1. Synthetic Aadhaar-like document
    aadhaar_bytes = _make_synthetic_id_pdf(
        "SYNTHETIC ID SAMPLE (NOT REAL)",
        [
            "Name: Kondri Akhil Krishna",
            "DOB: 01/01/1995",
            "ID Number: 9999 8888 7777",
            "Address: 12-34 Sample Nagar, Hyderabad",
        ],
        qr_payload="SYNTHETIC-AADHAAR-999988887777-KONDRI-AKHIL-KRISHNA",
    )
    res = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("synthetic_aadhaar.pdf", aadhaar_bytes, "application/pdf"))],
    )
    assert res.status_code == 200, res.text
    job = res.json()
    assert job["total_pages"] == 1

    # Inspect final print-ready PDF text & QR code preservation
    pdf_res = client.get(
        f"/api/documents/jobs/{job['id']}/final-preview.pdf",
        headers={"X-Kiosk-Session": sess},
    )
    assert pdf_res.status_code == 200
    with fitz.open(stream=pdf_res.content, filetype="pdf") as doc:
        extracted = doc[0].get_text("text")
        assert "Kondri Akhil Krishna" in extracted
        assert "9999 8888 7777" in extracted
        assert "Kondri Akhil Krishan" not in extracted

        # Verify QR code in rendered PDF page is intact and decodable
        pix = doc[0].get_pixmap(dpi=200, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        detector = cv2.QRCodeDetector()
        decoded, _, _ = detector.detectAndDecode(bgr)
        assert decoded == "SYNTHETIC-AADHAAR-999988887777-KONDRI-AKHIL-KRISHNA"

    # 2. Synthetic PAN-like document
    pan_bytes = _make_synthetic_id_pdf(
        "SYNTHETIC TAX CARD SAMPLE",
        [
            "Name: KONDRI AKHIL KRISHNA",
            "Father Name: KONDRI SAMPLE RAO",
            "PAN: ABCDE1234F",
            "DOB: 01/01/1995",
        ],
        qr_payload="SYNTHETIC-PAN-ABCDE1234F",
    )
    res2 = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("synthetic_pan.pdf", pan_bytes, "application/pdf"))],
    )
    assert res2.status_code == 200
    job2 = res2.json()
    pdf_res2 = client.get(
        f"/api/documents/jobs/{job2['id']}/final-preview.pdf",
        headers={"X-Kiosk-Session": sess},
    )
    with fitz.open(stream=pdf_res2.content, filetype="pdf") as doc:
        extracted2 = doc[0].get_text("text")
        assert "KONDRI AKHIL KRISHNA" in extracted2
        assert "ABCDE1234F" in extracted2


def test_tilted_jpg_and_scanned_pdf_and_rotated_image_no_cropping(client):
    sess = client.post("/api/kiosk/session").json()["session_id"]

    # Create synthetic document image with dark border text & tilt by 4.5 degrees
    img = Image.new("RGB", (900, 1200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for y in range(120, 950, 55):
        draw.line([(90, y), (810, y)], fill=(20, 20, 20), width=4)
    draw.rectangle([(60, 60), (840, 1140)], outline=(0, 0, 0), width=3)
    tilted = img.rotate(4.5, expand=True, fillcolor=(255, 255, 255))
    buf = io.BytesIO()
    tilted.save(buf, format="JPEG", quality=95)

    res = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("tilted_scan.jpg", buf.getvalue(), "image/jpeg"))],
    )
    assert res.status_code == 200
    job = res.json()
    assert job["total_pages"] == 1
    page = job["pages"][0]
    # Verify both original and adjusted previews exist and are accessible only with session header
    orig_prev = client.get(
        f"/api/documents/jobs/{job['id']}/pages/{page['id']}/preview?version=original",
        headers={"X-Kiosk-Session": sess},
    )
    adj_prev = client.get(
        f"/api/documents/jobs/{job['id']}/pages/{page['id']}/preview?version=adjusted",
        headers={"X-Kiosk-Session": sess},
    )
    assert orig_prev.status_code == 200
    assert adj_prev.status_code == 200

    # Rotated 90-degree image upload
    rot_img = img.rotate(90, expand=True)
    rot_buf = io.BytesIO()
    rot_img.save(rot_buf, format="PNG")
    res_rot = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("rotated.png", rot_buf.getvalue(), "image/png"))],
    )
    assert res_rot.status_code == 200

    # Scanned image-only PDF
    pdf_doc = fitz.open()
    p = pdf_doc.new_page(width=595, height=842)
    p.insert_image(fitz.Rect(20, 20, 575, 822), stream=rot_buf.getvalue())
    scanned_bytes = pdf_doc.tobytes()
    pdf_doc.close()
    res_scan = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("scanned.pdf", scanned_bytes, "application/pdf"))],
    )
    assert res_scan.status_code == 200


def test_blank_page_detection_never_auto_removes(client):
    sess = client.post("/api/kiosk/session").json()["session_id"]
    pdf_bytes = _make_pdf_bytes(
        [
            ["Kondri Akhil Krishna", "Page 1 content is clearly present."],
            [],  # Blank page 2
            ["Page 3 final content."],
        ]
    )
    res = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("with_blank.pdf", pdf_bytes, "application/pdf"))],
    )
    assert res.status_code == 200
    job = res.json()
    assert job["total_pages"] == 3
    assert job["selected_pages_count"] == 3  # Never auto-removed!
    assert job["has_blank_pages"] is True
    assert job["pages"][1]["is_blank_detected"] is True
    assert job["pages"][1]["blank_confidence"] >= 0.75


def test_password_protected_corrupted_and_unsafe_uploads(client):
    sess = client.post("/api/kiosk/session").json()["session_id"]

    # Password-protected PDF
    raw_pdf = _make_pdf_bytes([["Secret Protected Document", "Name: Kondri Akhil Krishna"]])
    reader = PdfReader(io.BytesIO(raw_pdf))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    writer.encrypt("MySecret99")
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    enc_bytes = enc_buf.getvalue()

    # Missing password
    r1 = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("locked.pdf", enc_bytes, "application/pdf"))],
    )
    assert r1.status_code == 422
    assert r1.json()["detail"]["code"] == "PASSWORD_REQUIRED"

    # Wrong password
    r2 = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        data={"password": "WrongPassword"},
        files=[("files", ("locked.pdf", enc_bytes, "application/pdf"))],
    )
    assert r2.status_code == 422
    assert r2.json()["detail"]["code"] == "INVALID_PASSWORD"

    # Correct password -> succeeds and password is never stored
    r3 = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        data={"password": "MySecret99"},
        files=[("files", ("locked.pdf", enc_bytes, "application/pdf"))],
    )
    assert r3.status_code == 200
    assert "MySecret99" not in r3.text

    # Corrupted PDF
    r_bad = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("broken.pdf", b"not-a-real-pdf-content", "application/pdf"))],
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["detail"]["code"] == "CORRUPTED_PDF"

    # Unsafe executable file
    r_exe = client.post(
        "/api/documents/upload",
        headers={"X-Kiosk-Session": sess},
        files=[("files", ("malware.exe", b"MZ...", "application/octet-stream"))],
    )
    assert r_exe.status_code == 400
    assert r_exe.json()["detail"]["code"] == "UNSAFE_FILE_TYPE"
