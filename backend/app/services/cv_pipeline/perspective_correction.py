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


A4_ASPECT_RATIO = 297.0 / 210.0  # 1.41421356...


def _recover_projective_hw_ratio(
    quad: np.ndarray,
    img_shape: Tuple[int, int],
) -> float:
    """
    Recover the true physical height/width aspect ratio of a tilted planar rectangle
    using 3D camera projective geometry (Zhang's orthogonality constraints) with a
    conservative 1-point perspective foreshortening fallback so angled phone shots
    do not collapse portrait A4 pages into squashed squares, while non-A4 items
    keep their true proportions without stretching.
    """
    tl, tr, br, bl = [np.asarray(p, dtype=np.float64) for p in quad]
    top_w = float(np.linalg.norm(tr - tl))
    bot_w = float(np.linalg.norm(br - bl))
    left_h = float(np.linalg.norm(bl - tl))
    right_h = float(np.linalg.norm(br - tr))

    mean_w = max(1.0, 0.5 * (top_w + bot_w))
    mean_h = max(1.0, 0.5 * (left_h + right_h))
    mean_hw = mean_h / mean_w

    par_w = min(top_w, bot_w) / max(1.0, max(top_w, bot_w))
    par_h = min(left_h, right_h) / max(1.0, max(left_h, right_h))

    img_h, img_w = int(img_shape[0]), int(img_shape[1])
    cx, cy = img_w / 2.0, img_h / 2.0
    m1 = np.array([tl[0] - cx, tl[1] - cy, 1.0], dtype=np.float64)
    m2 = np.array([tr[0] - cx, tr[1] - cy, 1.0], dtype=np.float64)
    m4 = np.array([br[0] - cx, br[1] - cy, 1.0], dtype=np.float64)
    m3 = np.array([bl[0] - cx, bl[1] - cy, 1.0], dtype=np.float64)

    d2 = float(np.dot(m2, np.cross(m3, m4)))
    d3 = float(np.dot(m3, np.cross(m2, m4)))

    if abs(d2) > 1e-6 and abs(d3) > 1e-6:
        k2 = float(np.dot(m1, np.cross(m3, m4))) / d2
        k3 = float(np.dot(m1, np.cross(m2, m4))) / d3
        n2 = k2 * m2 - m1
        n3 = k3 * m3 - m1

        max_dim = float(max(img_w, img_h))
        denom = float(n2[2] * n3[2])
        # Only solve focal length from 2-point orthogonality when BOTH axes have real perspective convergence;
        # extreme asymmetry (e.g. level top/bottom edges in 1-point photos) makes cand_f2 amplify pixel noise.
        nz_min = min(abs(n2[2]), abs(n3[2]))
        nz_max = max(abs(n2[2]), abs(n3[2]), 1e-9)
        if nz_min >= 0.015 and (nz_min / nz_max) >= 0.05 and abs(denom) > 1e-5:
            cand_f2 = -float(n2[0] * n3[0] + n2[1] * n3[1]) / denom
            if (0.60 * max_dim) ** 2 <= cand_f2 <= (2.4 * max_dim) ** 2:
                w2 = float(n2[0] ** 2 + n2[1] ** 2 + cand_f2 * (n2[2] ** 2))
                h2 = float(n3[0] ** 2 + n3[1] ** 2 + cand_f2 * (n3[2] ** 2))
                if w2 > 1e-6 and h2 > 1e-6:
                    hw_2pt = math.sqrt(h2 / w2)
                    return float(np.clip(hw_2pt, 0.25, 4.0))

        # 1-point tilted perspective (e.g. top & bottom edges nearly horizontal, tapered width):
        # Use short-side invariant nominal phone focal length to recover foreshortened axis.
        if min(par_w, par_h) < 0.94:
            f2_nom = (1.28 * float(min(img_w, img_h))) ** 2
            w2 = float(n2[0] ** 2 + n2[1] ** 2 + f2_nom * (n2[2] ** 2))
            h2 = float(n3[0] ** 2 + n3[1] ** 2 + f2_nom * (n3[2] ** 2))
            if w2 > 1e-6 and h2 > 1e-6:
                hw_1pt = math.sqrt(h2 / w2)
                # Blend smoothly with mean_hw while compensating foreshortening
                hw_est = 0.35 * mean_hw + 0.65 * float(np.clip(hw_1pt, mean_hw * 0.75, mean_hw * 1.48))
                if 1.22 <= hw_est <= 1.62:
                    return A4_ASPECT_RATIO
                if 1.22 <= (1.0 / max(hw_est, 1e-6)) <= 1.62:
                    return 1.0 / A4_ASPECT_RATIO
                return float(np.clip(hw_est, 0.25, 4.0))

    return float(np.clip(mean_hw, 0.25, 4.0))


def _estimate_target_size(
    quad: np.ndarray,
    img_shape: Tuple[int, int],
    *,
    snap_to_a4: bool = False,
) -> Tuple[int, int]:
    """
    Estimate sharp target output dimensions from the four corners using 3D projective
    aspect recovery so tilted document photographs are neither squashed nor stretched.
    """
    tl, tr, br, bl = quad
    top_w = float(np.linalg.norm(tr - tl))
    bot_w = float(np.linalg.norm(br - bl))
    left_h = float(np.linalg.norm(bl - tl))
    right_h = float(np.linalg.norm(br - tr))

    max_w = max(top_w, bot_w)
    max_h = max(left_h, right_h)
    hw_ratio = _recover_projective_hw_ratio(quad, img_shape)

    if snap_to_a4:
        raw_aspect = max(hw_ratio, 1.0 / max(hw_ratio, 1e-6))
        if 1.0 <= raw_aspect <= 1.95:
            hw_ratio = A4_ASPECT_RATIO if hw_ratio >= 1.0 else (1.0 / A4_ASPECT_RATIO)

    if hw_ratio >= 1.0:
        out_h = max(max_h, max_w * hw_ratio)
        out_w = out_h / hw_ratio
    else:
        out_w = max(max_w, max_h / hw_ratio)
        out_h = out_w * hw_ratio

    # Cap extreme upscaling from tiny corner artifacts while keeping crisp resolution
    longest = max(out_w, out_h)
    max_allowed = float(max(2400, int(round(max(img_shape[:2]) * 1.6))))
    if longest > max_allowed:
        s = max_allowed / longest
        out_w *= s
        out_h *= s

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


def apply_bounding_box_crop(
    bgr: np.ndarray,
    corners_px: Iterable[Iterable[float]],
) -> np.ndarray:
    """
    Crop to the axis-aligned bounding box of the validated 4 corners without
    applying perspective warping. Preserves original pixel geometry and edges.
    """
    h, w = bgr.shape[:2]
    quad = order_corners(list(corners_px))
    x0 = max(0, min(w - 1, int(math.floor(float(np.min(quad[:, 0]))))))
    y0 = max(0, min(h - 1, int(math.floor(float(np.min(quad[:, 1]))))))
    x1 = max(x0 + 1, min(w, int(math.ceil(float(np.max(quad[:, 0])))) + 1))
    y1 = max(y0 + 1, min(h, int(math.ceil(float(np.max(quad[:, 1])))) + 1))
    if (x1 - x0) >= int(w * 0.985) and (y1 - y0) >= int(h * 0.985):
        return bgr.copy()
    return bgr[y0:y1, x0:x1].copy()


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
        flags=cv2.INTER_LANCZOS4,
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
