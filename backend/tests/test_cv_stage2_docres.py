from __future__ import annotations

import io
import cv2
from PIL import Image

from app.services.cv_pipeline.docres_service import (
    DOCRES_SUPPORTED_TASKS,
    probe_docres_capabilities,
    run_docres_enhancement,
)
from tests.test_cv_stage1 import _make_synthetic_photo


def test_docres_capability_probe_honest_reporting():
    caps = probe_docres_capabilities()
    assert caps.fallback_mode == "opencv_stage1"
    assert set(DOCRES_SUPPORTED_TASKS) == set(caps.supported_tasks)
    if not caps.available:
        assert caps.reason is not None and len(caps.reason) > 0


def test_docres_all_tasks_local_execution_or_honest_fallback():
    img = _make_synthetic_photo(
        quad_norm=[[0.15, 0.12], [0.85, 0.12], [0.85, 0.88], [0.15, 0.88]],
        shadow=True,
    )
    caps = probe_docres_capabilities()
    for task in ("deshadowing", "dewarping", "deblurring", "appearance", "binarization", "end2end"):
        res = run_docres_enhancement(img, task=task)  # type: ignore[arg-type]
        assert res.image is not None and res.image.shape[0] > 100
        if not caps.available:
            assert res.executed_engine == "opencv_fallback"
            assert res.fallback_used is True


def test_stage2_docres_comparison_select_output_and_print_handoff(client):
    sess = client.post("/api/kiosk/session", json={"source_mode": "mobile"}).json()
    headers = {"X-Kiosk-Session": sess["session_id"]}

    status_res = client.get("/api/cv/docres/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert "available" in status_data
    assert status_data["fallback_mode"] == "opencv_stage1"

    photo = _make_synthetic_photo(
        quad_norm=[[0.16, 0.11], [0.84, 0.13], [0.86, 0.87], [0.14, 0.89]],
        shadow=True,
    )
    buf = io.BytesIO()
    Image.fromarray(cv2.cvtColor(photo, cv2.COLOR_BGR2RGB)).save(buf, format="JPEG", quality=92)
    up = client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("stage2_test.jpg", buf.getvalue(), "image/jpeg")},
    )
    assert up.status_code == 200
    job = up.json()
    job_id = job["id"]
    page_id = job["pages"][0]["id"]

    # Stage 1 enhance first
    enh = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/enhance",
        headers=headers,
        json={"mode": "color_enhanced", "brightness": 5, "contrast": 1.1, "denoise": False},
    )
    assert enh.status_code == 200

    # Stage 2 DocRes task
    dr = client.post(
        f"/api/cv/jobs/{job_id}/pages/{page_id}/docres",
        headers=headers,
        json={"task": "deshadowing"},
    )
    assert dr.status_code == 200, dr.text
    p0 = dr.json()["state"]["pages"][0]
    assert p0["docres"]["task"] == "deshadowing"
    assert p0["docres"]["executed_engine"] in ("docres", "opencv_fallback")

    # Visual assets for Original, Stage 1 OpenCV, and Stage 2 DocRes all render
    for kind in ("raw", "opencv", "docres"):
        img_res = client.get(f"/api/cv/jobs/{job_id}/pages/{page_id}/image?kind={kind}", headers=headers)
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"

    # Compare & select output -> docres -> opencv -> original -> docres
    for choice in ("docres", "original", "opencv", "docres"):
        sel = client.post(
            f"/api/cv/jobs/{job_id}/pages/{page_id}/select-output",
            headers=headers,
            json={"choice": choice},
        )
        assert sel.status_code == 200
        assert sel.json()["state"]["pages"][0]["selected_output"] == choice

    # Verify seamless handoff to existing Print Settings & Test Payment & Print Queue
    settings_res = client.post(
        f"/api/jobs/{job_id}/settings",
        headers=headers,
        json={
            "paper_size": "A4",
            "color_mode": "color",
            "print_side": "single",
            "copies": 1,
            "scaling": "fit",
            "orientation": "auto",
            "page_selection_mode": "all",
        },
    )
    assert settings_res.status_code == 200, settings_res.text
    pay_res = client.post(
        f"/api/payments/jobs/{job_id}/initiate",
        headers=headers,
        json={"method": "test"},
    )
    assert pay_res.status_code == 200, pay_res.text
    tx_ref = pay_res.json()["transaction_ref"]
    verify_res = client.post(
        f"/api/payments/transactions/{tx_ref}/test-action",
        headers=headers,
        json={"outcome": "success"},
    )
    assert verify_res.status_code == 200, verify_res.text
    job_after = client.get(f"/api/documents/jobs/{job_id}", headers=headers)
    assert job_after.status_code == 200
    assert job_after.json()["payment_status"] == "paid"
