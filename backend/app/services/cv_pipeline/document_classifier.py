from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Literal, Optional

import cv2
import numpy as np

from app.services.cv_pipeline.corner_detection import CornerDetectionResult, detect_document_corners
from app.services.cv_pipeline.edge_detection import EdgeDetectionMaps, detect_document_edges

DocumentCategory = Literal[
    "normal_photo",
    "paper_document_photo",
    "scanned_document",
    "screenshot",
    "well_defined_pdf",
    "scanned_pdf",
]


@dataclass
class DocumentClassification:
    document_type: DocumentCategory
    label: str
    confidence: float
    recommended_mode: Literal["original", "ai"]
    description: str
    is_digital_pdf: bool = False
    hints: List[str] = field(default_factory=list)


def _compute_flat_region_ratio(gray: np.ndarray) -> float:
    """Measure fraction of 3x3 patches that are pixel-exact flat (characteristic of digital screenshots)."""
    k = np.ones((3, 3), dtype=np.uint8)
    dil = cv2.dilate(gray, k)
    ero = cv2.erode(gray, k)
    diff = dil - ero
    return float(np.mean(diff <= 1))


def _compute_axis_aligned_edge_ratio(gray: np.ndarray) -> float:
    """Measure fraction of strong gradients that are strictly horizontal or vertical."""
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    mag = gx + gy
    thresh = max(30.0, float(np.percentile(mag, 85)))
    strong = mag >= thresh
    if int(np.count_nonzero(strong)) < 40:
        return 0.0
    gx_s = gx[strong]
    gy_s = gy[strong]
    axis_aligned = (gx_s <= 0.12 * gy_s) | (gy_s <= 0.12 * gx_s)
    return float(np.mean(axis_aligned))


def _interior_paper_likelihood(bgr: np.ndarray, corners_norm: List[List[float]]) -> tuple[float, float, float]:
    """
    Evaluate whether a candidate 4-corner region genuinely looks like a paper document
    (uniform paper substrate + readable text/line contrast) rather than an arbitrary
    photographic object (tree, wall, car, face, landscape).
    Returns (paper_score [0..1], interior_sat_median, border_contrast).
    """
    h, w = bgr.shape[:2]
    pts = np.array([[c[0] * (w - 1), c[1] * (h - 1)] for c in corners_norm], dtype=np.int32)
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask, [pts], 255)
    core = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)))
    ring_out = cv2.subtract(cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (19, 19))), mask)

    if int(np.count_nonzero(core)) < 150 or int(np.count_nonzero(ring_out)) < 100:
        return 0.0, 128.0, 0.0

    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    in_gray = gray[core > 0]
    out_gray = gray[ring_out > 0]
    in_sat = hsv[:, :, 1][core > 0]

    sat_med = float(np.median(in_sat))
    luma_med = float(np.median(in_gray))
    out_luma_med = float(np.median(out_gray))
    border_diff = abs(luma_med - out_luma_med)

    # Paper usually has low-to-moderate saturation OR strong uniform background luminance
    low_sat_ratio = float(np.mean(in_sat <= 68))
    # Dominant background mode (70th percentile brightness for light paper, or uniform dark paper)
    p30, p75 = np.percentile(in_gray, [30, 75])
    # Text/ink produces a crisp spread between ink and paper while paper itself has tight upper mode
    paper_bright_score = min(1.0, max(0.0, (float(p75) - 115.0) / 95.0))
    uniform_substrate = max(low_sat_ratio, 0.85 if float(np.std(in_gray)) < 48.0 else 0.0)

    # Strong chroma separation (e.g. white/cream paper on warm wood or dark desk)
    in_lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_in = np.median(in_lab[core > 0], axis=0)
    lab_out = np.median(in_lab[ring_out > 0], axis=0)
    lab_dist = float(np.linalg.norm(lab_in - lab_out))

    sep_score = min(1.0, max(border_diff / 35.0, lab_dist / 32.0))
    score = 0.42 * sep_score + 0.33 * uniform_substrate + 0.25 * max(paper_bright_score, 1.0 - min(1.0, sat_med / 110.0))
    return float(np.clip(score, 0.0, 1.0)), sat_med, border_diff


def classify_uploaded_page(
    bgr: np.ndarray,
    *,
    is_pdf: bool = False,
    is_digital_pdf: bool = False,
    maps: Optional[EdgeDetectionMaps] = None,
    corner_result: Optional[CornerDetectionResult] = None,
) -> DocumentClassification:
    """
    Non-destructively classify a page into one of six SmartPrint categories:
    - well_defined_pdf
    - scanned_pdf
    - screenshot
    - scanned_document
    - paper_document_photo
    - normal_photo

    Never modifies the image or triggers cropping/enhancement.
    """
    if is_pdf and is_digital_pdf:
        return DocumentClassification(
            document_type="well_defined_pdf",
            label="Well-Defined PDF",
            confidence=0.98,
            recommended_mode="original",
            description="Native vector PDF detected. Original layout, fonts, and page dimensions are preserved.",
            is_digital_pdf=True,
            hints=["Original Document mode recommended — no cropping or enhancement needed."],
        )

    # Downscale for fast, deterministic classification
    h, w = bgr.shape[:2]
    max_dim = 480
    if max(h, w) > max_dim:
        s = float(max_dim) / float(max(h, w))
        small = cv2.resize(bgr, (max(32, int(round(w * s))), max(32, int(round(h * s)))), interpolation=cv2.INTER_AREA)
    else:
        small = bgr

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]

    sh, sw = gray.shape
    band = max(3, min(sh, sw) // 30)
    border_px = np.concatenate([
        gray[:band, :].ravel(),
        gray[-band:, :].ravel(),
        gray[:, :band].ravel(),
        gray[:, -band:].ravel(),
    ])
    border_mean = float(np.mean(border_px))
    border_std = float(np.std(border_px))

    white_ratio = float(np.mean((gray >= 205) & (sat <= 45)))
    sat_mean = float(np.mean(sat))
    flat_ratio = _compute_flat_region_ratio(gray)
    axis_edge_ratio = _compute_axis_aligned_edge_ratio(gray)

    if is_pdf and not is_digital_pdf:
        # Scanned PDF page: classify as scanned_pdf, and note if perspective photo was embedded inside PDF
        return DocumentClassification(
            document_type="scanned_pdf",
            label="Scanned PDF",
            confidence=0.90,
            recommended_mode="original",
            description="PDF containing scanned/raster page image(s). Kept unchanged by default; AI scanning tools are optional.",
            is_digital_pdf=False,
            hints=["You can print as-is or open AI Document Processing to crop or enhance."],
        )

    # 1. Clean flatbed / digital scanned document (white/clean margins right up to image frame)
    if border_mean >= 225.0 and border_std < 22.0 and white_ratio >= 0.45 and sat_mean < 42.0:
        if flat_ratio >= 0.48 and axis_edge_ratio >= 0.78 and sat_mean >= 12.0:
            return DocumentClassification(
                document_type="screenshot",
                label="Screenshot",
                confidence=0.84,
                recommended_mode="original",
                description="Digital screen capture detected. Preserved at original quality and aspect ratio.",
                hints=["Original Document mode recommended — cropping or scan filters are disabled by default."],
            )
        return DocumentClassification(
            document_type="scanned_document",
            label="Scanned Document",
            confidence=0.88,
            recommended_mode="original",
            description="Clean scanned document detected without desk borders. Original framing preserved.",
            hints=["Original Document mode preserves full content; optional Image Enhancement is available if needed."],
        )

    # 2. Probe whether image contains an inset 4-corner paper document on a contrasting surface
    if maps is None:
        maps = detect_document_edges(bgr)
    if corner_result is None:
        corner_result = detect_document_corners(bgr, maps=maps)

    if (
        corner_result.detected
        and corner_result.method != "clean_canvas_full_frame"
        and corner_result.confidence >= 0.58
        and 0.10 <= corner_result.area_ratio <= 0.94
    ):
        paper_score, sat_med, border_diff = _interior_paper_likelihood(small, corner_result.corners_norm)
        if paper_score >= 0.52 and (sat_med < 95.0 or border_diff >= 20.0):
            return DocumentClassification(
                document_type="paper_document_photo",
                label="Paper Document Photo",
                confidence=round(min(0.96, 0.55 * corner_result.confidence + 0.45 * paper_score), 2),
                recommended_mode="ai",
                description="Photograph containing a paper document detected. Original is kept by default; optional AI Edge Detection & Crop are ready if you want them.",
                hints=["Optional: enable Automatic Edge Detection or Perspective Correction in AI Document Processing."],
            )

    # 3. Digital Screenshot (UI chrome, sharp axis-aligned edges, pixel-flat patches)
    if (flat_ratio >= 0.34 and axis_edge_ratio >= 0.70) or (flat_ratio >= 0.52 and axis_edge_ratio >= 0.55):
        return DocumentClassification(
            document_type="screenshot",
            label="Screenshot",
            confidence=round(min(0.95, 0.65 + 0.35 * flat_ratio), 2),
            recommended_mode="original",
            description="Screen capture detected. Kept untouched to preserve crisp UI text and colors.",
            hints=["Original Document mode recommended."],
        )

    # 4. Normal Photograph (never force into document-scanning mode)
    return DocumentClassification(
        document_type="normal_photo",
        label="Normal Photograph",
        confidence=0.86,
        recommended_mode="original",
        description="Normal photograph detected. Preserved in full original quality, color, and aspect ratio.",
        hints=["Original Document mode recommended — photo will not be auto-cropped or altered."],
    )
