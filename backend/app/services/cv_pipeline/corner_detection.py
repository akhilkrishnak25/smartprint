from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.services.cv_pipeline.edge_detection import EdgeDetectionMaps, detect_document_edges
from app.services.cv_pipeline.perspective_correction import order_corners


@dataclass
class CornerDetectionResult:
    detected: bool
    confidence: float
    corners_norm: List[List[float]]  # [[x, y] * 4] in TL, TR, BR, BL normalized [0..1]
    corners_px: List[List[int]]      # pixel coordinates in original image space
    method: str
    needs_manual_adjustment: bool
    area_ratio: float
    reason: Optional[str] = None
    candidates_evaluated: int = 0
    notes: List[str] = field(default_factory=list)


def _interior_angles_deg(quad: np.ndarray) -> List[float]:
    angles: List[float] = []
    for i in range(4):
        p0 = quad[i]
        p1 = quad[(i - 1) % 4]
        p2 = quad[(i + 1) % 4]
        v1 = p1 - p0
        v2 = p2 - p0
        denom = float(np.linalg.norm(v1) * np.linalg.norm(v2)) + 1e-6
        cos_a = float(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0))
        angles.append(math.degrees(math.acos(cos_a)))
    return angles


def _precompute_strong_edges_dilated(edge_map: np.ndarray, grad_mag: np.ndarray) -> np.ndarray:
    grad_thresh = max(12.0, float(np.percentile(grad_mag, 78)))
    strong_edges = ((edge_map > 0) | (grad_mag >= grad_thresh)).astype(np.uint8)
    return cv2.dilate(strong_edges, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))


def _edge_support_ratio(quad: np.ndarray, dilated_edges: np.ndarray) -> float:
    """Measure what fraction of the candidate perimeter actually aligns with strong image edges."""
    h, w = dilated_edges.shape
    hits = 0
    total = 0
    for i in range(4):
        p0 = quad[i]
        p1 = quad[(i + 1) % 4]
        for t in np.linspace(0.05, 0.95, 32):
            x = int(round(p0[0] + (p1[0] - p0[0]) * t))
            y = int(round(p0[1] + (p1[1] - p0[1]) * t))
            if 0 <= x < w and 0 <= y < h:
                total += 1
                if dilated_edges[y, x] > 0:
                    hits += 1
    return float(hits) / float(max(1, total))


def _inside_outside_contrast(quad: np.ndarray, gray: np.ndarray) -> float:
    """Compare paper interior brightness/tone against surrounding outside border strip."""
    h, w = gray.shape
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask, [np.round(quad).astype(np.int32)], 255)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    inner = cv2.erode(mask, k)
    dilated = cv2.dilate(mask, k)
    ring_out = cv2.subtract(dilated, mask)
    ring_in = cv2.subtract(mask, inner)

    out_px = gray[ring_out > 0]
    in_px = gray[ring_in > 0]
    if out_px.size < 40 or in_px.size < 40:
        return 0.0
    diff = abs(float(np.median(in_px)) - float(np.median(out_px)))
    # Uniformity inside vs outside
    return min(1.0, diff / 42.0)


def _score_candidate(
    pts: np.ndarray,
    maps: EdgeDetectionMaps,
    source_name: str,
    dilated_edges: np.ndarray,
) -> Optional[Tuple[float, np.ndarray, float, str]]:
    h, w = maps.work_shape
    img_area = float(h * w)
    ordered = order_corners(pts.astype(np.float32))

    # Reject vertices outside generous frame bounds
    if (
        ordered[:, 0].min() < -0.02 * w
        or ordered[:, 1].min() < -0.02 * h
        or ordered[:, 0].max() > 1.02 * w
        or ordered[:, 1].max() > 1.02 * h
    ):
        return None

    ordered[:, 0] = np.clip(ordered[:, 0], 0.0, float(w - 1))
    ordered[:, 1] = np.clip(ordered[:, 1], 0.0, float(h - 1))

    if not cv2.isContourConvex(np.round(ordered).astype(np.int32)):
        return None

    area = float(cv2.contourArea(ordered))
    area_ratio = area / max(1.0, img_area)
    if area_ratio < 0.08 or area_ratio > 0.985:
        return None

    angles = _interior_angles_deg(ordered)
    if any(a < 42.0 or a > 138.0 for a in angles):
        return None

    top_w = float(np.linalg.norm(ordered[1] - ordered[0]))
    bot_w = float(np.linalg.norm(ordered[2] - ordered[3]))
    left_h = float(np.linalg.norm(ordered[3] - ordered[0]))
    right_h = float(np.linalg.norm(ordered[2] - ordered[1]))
    if min(top_w, bot_w, left_h, right_h) < 30.0:
        return None

    mean_w = 0.5 * (top_w + bot_w)
    mean_h = 0.5 * (left_h + right_h)
    aspect = max(mean_w, mean_h) / max(1.0, min(mean_w, mean_h))
    if aspect > 4.2:
        return None

    parallel_w = min(top_w, bot_w) / max(1.0, max(top_w, bot_w))
    parallel_h = min(left_h, right_h) / max(1.0, max(left_h, right_h))
    if min(parallel_w, parallel_h) < 0.42:
        return None

    # Compute genuine evidence scores
    max_angle_dev = max(abs(a - 90.0) for a in angles)
    angle_score = max(0.0, 1.0 - (max_angle_dev / 48.0))
    edge_support = _edge_support_ratio(ordered, dilated_edges)
    contrast_score = _inside_outside_contrast(ordered, maps.gray)

    # Discourage picking tiny sub-boxes inside a full sheet or border-hugging full-canvas noise
    if area_ratio > 0.955 and contrast_score < 0.25:
        return None
    area_score = min(1.0, area_ratio / 0.35) if area_ratio < 0.35 else 1.0
    parallel_score = 0.5 * (parallel_w + parallel_h)

    score = (
        0.38 * edge_support
        + 0.24 * contrast_score
        + 0.18 * angle_score
        + 0.12 * area_score
        + 0.08 * parallel_score
    )
    if source_name == "border_fg_mask":
        score += 0.03 * contrast_score

    # Require minimum real edge or foreground contrast evidence
    if edge_support < 0.30 and contrast_score < 0.35:
        return None

    return float(min(0.99, score)), ordered, area_ratio, source_name


def _hough_quad_candidate(maps: EdgeDetectionMaps) -> Optional[np.ndarray]:
    """Optional Hough line intersection candidate when a page corner is shadowed or broken."""
    h, w = maps.work_shape
    min_len = max(40, int(min(h, w) * 0.22))
    lines = cv2.HoughLinesP(
        maps.canny_edges, 1, np.pi / 180.0, threshold=70, minLineLength=min_len, maxLineGap=25
    )
    if lines is None or len(lines) < 4:
        return None

    horiz = []
    vert = []
    for seg in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = [float(v) for v in seg]
        ang = abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        if ang < 25.0 or ang > 155.0:
            horiz.append((x1, y1, x2, y2, 0.5 * (y1 + y2)))
        elif 65.0 < ang < 115.0:
            vert.append((x1, y1, x2, y2, 0.5 * (x1 + x2)))

    if len(horiz) < 2 or len(vert) < 2:
        return None

    top_line = min(horiz, key=lambda t: t[4])[:4]
    bot_line = max(horiz, key=lambda t: t[4])[:4]
    left_line = min(vert, key=lambda t: t[4])[:4]
    right_line = max(vert, key=lambda t: t[4])[:4]

    def _intersect(la, lb) -> Optional[Tuple[float, float]]:
        x1, y1, x2, y2 = la
        x3, y3, x4, y4 = lb
        denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(denom) < 1e-5:
            return None
        px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
        py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
        return (px, py)

    corners = [
        _intersect(top_line, left_line),
        _intersect(top_line, right_line),
        _intersect(bot_line, right_line),
        _intersect(bot_line, left_line),
    ]
    if any(c is None for c in corners):
        return None
    return np.array(corners, dtype=np.float32)


def detect_document_corners(
    bgr: np.ndarray,
    maps: Optional[EdgeDetectionMaps] = None,
) -> CornerDetectionResult:
    """
    Identify validated four corners of a photographed paper sheet.
    Returns normalized [0..1] coordinates plus pixel coordinates in the original image.
    """
    orig_h, orig_w = bgr.shape[:2]
    if maps is None:
        maps = detect_document_edges(bgr)

    work_h, work_w = maps.work_shape
    img_area = float(work_h * work_w)

    # Check if image is already an un-bordered clean white scan/digital image
    gray_full_border = np.concatenate(
        [maps.gray[0, :], maps.gray[-1, :], maps.gray[:, 0], maps.gray[:, -1]]
    )
    white_canvas = float(np.mean(gray_full_border)) > 238.0 and float(np.std(gray_full_border)) < 18.0

    map_sources = [
        ("morph_closed", maps.morph_closed),
        ("illumination_canny", maps.illumination_canny),
        ("border_fg_mask", maps.border_fg_mask),
        ("adaptive_mask", maps.adaptive_mask),
    ]

    dilated_edges = _precompute_strong_edges_dilated(maps.canny_edges, maps.grad_mag)
    best: Optional[Tuple[float, np.ndarray, float, str]] = None
    evaluated = 0

    for src_name, binary in map_sources:
        contours, _ = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        contours = sorted(contours, key=cv2.contourArea, reverse=True)[:10]

        for cnt in contours:
            c_area = cv2.contourArea(cnt)
            if c_area < 0.07 * img_area:
                continue
            hull = cv2.convexHull(cnt)
            peri = cv2.arcLength(hull, True)
            if peri < 60:
                continue

            for eps_mult in (0.015, 0.02, 0.03, 0.045):
                approx = cv2.approxPolyDP(hull, eps_mult * peri, True)
                evaluated += 1
                if len(approx) == 4:
                    scored = _score_candidate(approx.reshape(4, 2), maps, src_name, dilated_edges)
                    if scored and (best is None or scored[0] > best[0]):
                        best = scored
                    break

            # MinAreaRect fallback for slightly rounded paper corners on high-contrast masks
            if src_name == "border_fg_mask":
                rect = cv2.minAreaRect(hull)
                box = cv2.boxPoints(rect)
                evaluated += 1
                scored = _score_candidate(box, maps, f"{src_name}_rect", dilated_edges)
                if scored:
                    # Slight penalty vs true approxPolyDP unless edge support is strong
                    adjusted = (scored[0] * 0.95, scored[1], scored[2], scored[3])
                    if best is None or adjusted[0] > best[0]:
                        best = adjusted

    hough_quad = _hough_quad_candidate(maps)
    if hough_quad is not None:
        evaluated += 1
        scored = _score_candidate(hough_quad, maps, "hough_lines", dilated_edges)
        if scored and (best is None or scored[0] > best[0]):
            best = scored

    # Default inset corners in case manual adjustment is needed
    fallback_norm = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    fallback_px = [[0, 0], [orig_w - 1, 0], [orig_w - 1, orig_h - 1], [0, orig_h - 1]]

    if white_canvas and (best is None or best[0] < 0.72):
        # Clean white digital/flatbed image: full canvas is already the page
        return CornerDetectionResult(
            detected=True,
            confidence=0.88,
            corners_norm=fallback_norm,
            corners_px=fallback_px,
            method="clean_canvas_full_frame",
            needs_manual_adjustment=False,
            area_ratio=1.0,
            reason=None,
            candidates_evaluated=evaluated,
            notes=["Clean border detected; full page preserved without destructive cropping."],
        )

    if best is None or best[0] < 0.50:
        conf = round(best[0], 3) if best else 0.0
        return CornerDetectionResult(
            detected=False,
            confidence=conf,
            corners_norm=fallback_norm if best is None else [
                [round(float(p[0] / work_w), 5), round(float(p[1] / work_h), 5)] for p in best[1]
            ],
            corners_px=fallback_px if best is None else [
                [
                    int(np.clip(round(p[0] / maps.scale), 0, orig_w - 1)),
                    int(np.clip(round(p[1] / maps.scale), 0, orig_h - 1)),
                ]
                for p in best[1]
            ],
            method="low_confidence_fallback",
            needs_manual_adjustment=True,
            area_ratio=round(best[2], 3) if best else 1.0,
            reason="Document boundaries were unclear or low confidence; adjust corners manually if needed.",
            candidates_evaluated=evaluated,
            notes=["Automatic crop withheld to prevent cutting content."],
        )

    score, quad_work, area_ratio, method = best
    norm = [
        [
            round(float(np.clip(pt[0] / float(work_w), 0.0, 1.0)), 5),
            round(float(np.clip(pt[1] / float(work_h), 0.0, 1.0)), 5),
        ]
        for pt in quad_work
    ]
    px = [
        [
            int(np.clip(round(pt[0] / maps.scale), 0, orig_w - 1)),
            int(np.clip(round(pt[1] / maps.scale), 0, orig_h - 1)),
        ]
        for pt in quad_work
    ]

    return CornerDetectionResult(
        detected=True,
        confidence=round(score, 3),
        corners_norm=norm,
        corners_px=px,
        method=method,
        needs_manual_adjustment=score < 0.62,
        area_ratio=round(area_ratio, 3),
        reason=None if score >= 0.62 else "Moderate boundary confidence; please verify four corners.",
        candidates_evaluated=evaluated,
        notes=[f"Detected valid 4-corner sheet via {method} ({round(score * 100)}% confidence)."],
    )
