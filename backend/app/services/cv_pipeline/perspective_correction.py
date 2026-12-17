from __future__ import annotations

import math
from typing import Iterable, List, Tuple

import cv2
import numpy as np


def order_corners(pts: np.ndarray | List[List[float]]) -> np.ndarray:
    """
    Order 4 quadrilateral vertices deterministically as:
    [top-left, top-right, bottom-right, bottom-left].
    """
    arr = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    # Sort by angle around centroid first to guarantee a non-self-intersecting cycle
    cx, cy = float(np.mean(arr[:, 0])), float(np.mean(arr[:, 1]))
    cyc = sorted(arr.tolist(), key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    cyc_arr = np.asarray(cyc, dtype=np.float32)

    # Rotate cyclic list so TL (minimum x + y) is index 0
    tl_idx = int(np.argmin(cyc_arr.sum(axis=1)))
    cyc_arr = np.roll(cyc_arr, -tl_idx, axis=0)

    # Ensure clockwise winding in image coordinates (y down): cross(p1-p0, p3-p0) > 0
    v1 = cyc_arr[1] - cyc_arr[0]
    v3 = cyc_arr[3] - cyc_arr[0]
    cross = float(v1[0] * v3[1] - v1[1] * v3[0])
    if cross < 0:
        # Reverse indices 1..3 so order is TL, TR, BR, BL
        cyc_arr = np.array([cyc_arr[0], cyc_arr[3], cyc_arr[2], cyc_arr[1]], dtype=np.float32)

    return cyc_arr


def _estimate_target_size(
    quad: np.ndarray,
    img_shape: Tuple[int, int],
) -> Tuple[int, int]:
    """
    Estimate natural aspect-preserving width/height from the four corners,
    using perspective-corrected focal estimation when trapezoid foreshortening exists.
    """
    tl, tr, br, bl = quad
    top_w = float(np.linalg.norm(tr - tl))
    bot_w = float(np.linalg.norm(br - bl))
    left_h = float(np.linalg.norm(bl - tl))
    right_h = float(np.linalg.norm(br - tr))

    out_w = max(top_w, bot_w)
    out_h = max(left_h, right_h)

    # Adjust aspect ratio slightly using geometric focal ratio for heavily tilted photos
    h_img, w_img = img_shape[:2]
    cx, cy = 0.5 * w_img, 0.5 * h_img
    if abs(top_w - bot_w) > 0.08 * out_w or abs(left_h - right_h) > 0.08 * out_h:
        # Blend max edge with average opposing edge to reduce vertical foreshortening
        w_blend = 0.65 * out_w + 0.35 * min(top_w, bot_w)
        h_blend = 0.65 * out_h + 0.35 * min(left_h, right_h)
        # Preserve longer side resolution while improving proportions
        if out_w >= out_h:
            ratio = h_blend / max(1.0, w_blend)
            out_h = out_w * ratio
        else:
            ratio = w_blend / max(1.0, h_blend)
            out_w = out_h * ratio

    return max(64, int(round(out_w))), max(64, int(round(out_h)))


def estimate_skew_angle(bgr: np.ndarray) -> float:
    """Estimate small tilt angle in [-10, +10] degrees using horizontal Hough lines."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    h, w = gray.shape
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 360.0, threshold=70, minLineLength=max(40, int(min(h, w) * 0.14)), maxLineGap=20
    )
    if lines is None or len(lines) < 3:
        return 0.0

    angles = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        if x1 == x2 and y1 == y2:
            continue
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
        if -10.0 <= ang <= 10.0:
            angles.append(ang)

    if len(angles) < 3:
        return 0.0
    med = float(np.median(angles))
    mad = float(np.median(np.abs(np.array(angles) - med)))
    if mad > 1.8 or abs(med) < 0.6:
        return 0.0
    return round(med, 2)


def apply_perspective_correction(
    bgr: np.ndarray,
    corners_px: Iterable[Iterable[float]],
    *,
    apply_small_deskew: bool = True,
) -> Tuple[np.ndarray, float]:
    """
    Warp quadrilateral region to a rectangular scanned sheet using ordered corners.
    Returns (corrected_bgr, residual_skew_deg).
    """
    quad = order_corners(list(corners_px))
    h, w = bgr.shape[:2]

    # If corners already span almost the full rectangular image frame cleanly, skip warp
    full_rect = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
    max_corner_shift = float(np.max(np.linalg.norm(quad - full_rect, axis=1)))
    if max_corner_shift < 0.015 * max(h, w):
        out = bgr.copy()
        skew = estimate_skew_angle(out) if apply_small_deskew else 0.0
        if apply_small_deskew and abs(skew) >= 0.7:
            cx, cy = w / 2.0, h / 2.0
            mat = cv2.getRotationMatrix2D((cx, cy), skew, 1.0)
            cos, sin = abs(mat[0, 0]), abs(mat[0, 1])
            nw, nh = int(math.ceil(h * sin + w * cos)), int(math.ceil(h * cos + w * sin))
            mat[0, 2] += nw / 2.0 - cx
            mat[1, 2] += nh / 2.0 - cy
            out = cv2.warpAffine(
                out, mat, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255)
            )
            return out, skew
        return out, 0.0

    dst_w, dst_h = _estimate_target_size(quad, (h, w))
    dst = np.array(
        [[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(quad, dst)
    warped = cv2.warpPerspective(
        bgr,
        matrix,
        (dst_w, dst_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    return warped, 0.0


def render_corner_overlay(
    bgr: np.ndarray,
    corners_norm: List[List[float]],
    confidence: float,
    max_dim: int = 900,
) -> np.ndarray:
    """Draw validated/predicted 4-corner quadrilateral overlay for Page 2 visualization."""
    h, w = bgr.shape[:2]
    scale = 1.0 if max(h, w) <= max_dim else float(max_dim) / float(max(h, w))
    vis = (
        cv2.resize(bgr, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else bgr.copy()
    )
    vh, vw = vis.shape[:2]
    pts = np.array(
        [[int(round(c[0] * (vw - 1))), int(round(c[1] * (vh - 1)))] for c in corners_norm],
        dtype=np.int32,
    )
    color = (34, 197, 94) if confidence >= 0.62 else (245, 158, 11)
    cv2.polylines(vis, [pts], isClosed=True, color=color, thickness=3, lineType=cv2.LINE_AA)
    labels = ["TL", "TR", "BR", "BL"]
    for idx, (x, y) in enumerate(pts):
        cv2.circle(vis, (int(x), int(y)), 7, color, -1, lineType=cv2.LINE_AA)
        cv2.circle(vis, (int(x), int(y)), 9, (255, 255, 255), 2, lineType=cv2.LINE_AA)
        cv2.putText(
            vis,
            labels[idx],
            (int(np.clip(x + 10, 4, vw - 28)), int(np.clip(y + 5, 16, vh - 8))),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            2,
            cv2.LINE_AA,
        )
    return vis
