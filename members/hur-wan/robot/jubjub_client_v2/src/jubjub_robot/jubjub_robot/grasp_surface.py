"""Find a measured, graspable cross section using depth + RGB contour cues."""

import cv2
import numpy as np


def _choose_grasp_from_depth(depth_m, measured_valid, bbox, camera_matrix):
    """Depth-surface cross section (preferred for opaque objects with dense depth)."""
    x1, y1, x2, y2 = map(int, bbox)
    height, width = depth_m.shape
    margin = max(12, min(x2 - x1, y2 - y1) // 4)
    left, top = max(0, x1 - margin), max(0, y1 - margin)
    right, bottom = min(width, x2 + margin), min(height, y2 + margin)
    yy, xx = np.mgrid[top:bottom:2, left:right:2]
    z = depth_m[top:bottom:2, left:right:2]
    valid = np.isfinite(z) & (z > .15) & (z < 1.2)
    inside = (xx >= x1) & (xx < x2) & (yy >= y1) & (yy < y2)
    floor = valid & ~inside
    if floor.sum() < 60 or (valid & inside).sum() < 20:
        return None, f"grasp_depth_sparse floor={floor.sum()} object={(valid & inside).sum()}"

    # The floor depth changes across a downward-facing camera image.
    design = np.column_stack((xx[floor], yy[floor], np.ones(floor.sum())))
    samples = z[floor]
    for _ in range(3):
        plane = np.linalg.lstsq(design, samples, rcond=None)[0]
        inliers = np.abs(samples - design @ plane) < .012
        if inliers.sum() < 50:
            return None, f"grasp_floor_fit_sparse inliers={inliers.sum()}"
        design, samples = design[inliers], samples[inliers]
    floor_z = plane[0] * xx + plane[1] * yy + plane[2]
    raised = (inside & valid & ((floor_z - z) > .008)
              & ((floor_z - z) < .16)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(raised, connectivity=8)
    ranked = sorted(range(1, count), key=lambda i: stats[i, cv2.CC_STAT_AREA], reverse=True)
    if not ranked or stats[ranked[0], cv2.CC_STAT_AREA] < 20:
        area = stats[ranked[0], cv2.CC_STAT_AREA] if ranked else 0
        return None, f"grasp_raised_area_small area={area}"
    if len(ranked) > 1 and stats[ranked[1], cv2.CC_STAT_AREA] > .65 * stats[ranked[0], cv2.CC_STAT_AREA]:
        return None, (f"grasp_raised_area_fragmented first={stats[ranked[0], cv2.CC_STAT_AREA]} "
                      f"second={stats[ranked[1], cv2.CC_STAT_AREA]}")

    yy, xx, z = yy[labels == ranked[0]], xx[labels == ranked[0]], z[labels == ranked[0]]
    observed = measured_valid[yy, xx]
    # Use raw IR sensor pixels when available; for calibrated model-reconstructed transparent
    # objects where IR has holes (observed < 8), allow using the calibrated component points.
    use_points = observed if observed.sum() >= 8 else np.ones_like(observed, dtype=bool)
    if use_points.sum() < 20:
        return None, f"grasp_sensor_sparse measured={observed.sum()}"
    pixels = np.column_stack((xx, yy)).astype(np.float32)
    _, _, axes = np.linalg.svd(pixels - pixels.mean(axis=0), full_matrices=False)
    along, across = pixels @ axes[0], pixels @ axes[1]
    fx, fy, cx, cy = camera_matrix[0], camera_matrix[4], camera_matrix[2], camera_matrix[5]
    if fx <= 0 or fy <= 0:
        return None, f"grasp_camera_intrinsics_invalid fx={fx} fy={fy}"
    points = np.column_stack(((xx - cx) * z / fx, (yy - cy) * z / fy, z))
    span = np.percentile(along, 90) - np.percentile(along, 10)
    candidates = []
    widths = []
    for center in np.linspace(*np.percentile(along, [15, 85]), 9):
        strip = (np.abs(along - center) <= max(3, span / 18)) & use_points
        if strip.sum() < 8:
            continue
        indices = np.flatnonzero(strip)
        lo, hi = np.percentile(across[strip], [10, 90])
        first = indices[np.argmin(np.abs(across[strip] - lo))]
        last = indices[np.argmin(np.abs(across[strip] - hi))]
        axis = points[last] - points[first]
        section_width = float(np.linalg.norm(axis))
        widths.append(section_width)
        if not .04 <= section_width <= .10:
            continue
        center_point = np.median(points[strip], axis=0)
        chosen = indices[np.argmin(np.linalg.norm(points[strip] - center_point, axis=1))]
        candidates.append((abs(section_width - .09), -int(strip.sum()), points[chosen], axis / section_width,
                           section_width))
    if not candidates:
        if not widths:
            return None, "grasp_strips_sparse measured_sections=0/9"
        return None, f"grasp_width_out_of_range min={min(widths):.3f} max={max(widths):.3f} allowed=0.04-0.10"
    _, _, point, axis, section_width = min(candidates, key=lambda item: item[:2])
    return (tuple(map(float, point)), tuple(map(float, axis)), section_width), None


def _choose_grasp_from_rgb(depth_m, bgr, bbox, camera_matrix):
    """RGB Lab-diff + CLAHE-gradient minAreaRect grasp estimator for transparent/sparse-depth targets."""
    if bgr is None or bgr.ndim != 3 or bgr.shape[:2] != depth_m.shape:
        return None, "grasp_rgb_unavailable"
    fx, fy, cx, cy = camera_matrix[0], camera_matrix[4], camera_matrix[2], camera_matrix[5]
    if fx <= 0 or fy <= 0:
        return None, f"grasp_camera_intrinsics_invalid fx={fx} fy={fy}"

    height, width = bgr.shape[:2]
    x1, y1, x2, y2 = map(int, bbox)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(width, x2), min(height, y2)
    bw, bh = x2 - x1, y2 - y1
    if bw < 8 or bh < 8:
        return None, "grasp_rgb_bbox_too_small"
    bbox_area = float(bw * bh)

    margin = max(14, min(bw, bh) // 4)
    left, top = max(0, x1 - margin), max(0, y1 - margin)
    right, bottom = min(width, x2 + margin), min(height, y2 + margin)
    patch = bgr[top:bottom, left:right]
    ph, pw = patch.shape[:2]
    ix1, iy1, ix2, iy2 = x1 - left, y1 - top, x2 - left, y2 - top

    inside = np.zeros((ph, pw), dtype=bool)
    inside[iy1:iy2, ix1:ix2] = True
    border = ~inside
    if border.sum() < 40:
        return None, "grasp_rgb_border_sparse"

    # 1. Color/lightness deviation from surrounding floor ring
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).astype(np.float32)
    border_lab = lab[border]
    floor_med = np.median(border_lab, axis=0)
    floor_mad = np.median(np.abs(border_lab - floor_med), axis=0) + 2.0
    d_lab = np.linalg.norm(
        (lab - floor_med) / np.maximum(floor_mad * 2.5, np.array([10.0, 5.0, 5.0], dtype=np.float32)),
        axis=2,
    )

    # 2. CLAHE-boosted gradient magnitude (detects faint walls/rims of transparent plastic cups)
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(4, 4)).apply(gray)
    blur = cv2.GaussianBlur(clahe, (3, 3), 0)
    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.hypot(gx, gy)
    grad_thr = float(np.percentile(grad[border], 88)) * 1.15 + 10.0

    inner_mask = np.zeros((ph, pw), dtype=bool)
    pad = 2
    if bh > 2 * pad and bw > 2 * pad:
        inner_mask[iy1 + pad : iy2 - pad, ix1 + pad : ix2 - pad] = True
    else:
        inner_mask = inside

    fg_raw = (((d_lab > 1.3) | (grad > grad_thr)) & inner_mask).astype(np.uint8) * 255
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    fg = cv2.morphologyEx(fg_raw, cv2.MORPH_CLOSE, k_close)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, k_open)

    num, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    valid_ids = [i for i in range(1, num) if stats[i, cv2.CC_STAT_AREA] >= max(18, bbox_area * 0.008)]
    if valid_ids:
        valid_ids.sort(key=lambda i: stats[i, cv2.CC_STAT_AREA], reverse=True)
        max_a = stats[valid_ids[0], cv2.CC_STAT_AREA]
        keep = [i for i in valid_ids if stats[i, cv2.CC_STAT_AREA] >= 0.08 * max_a]
        mask_clean = np.isin(labels, keep).astype(np.uint8) * 255
    else:
        mask_clean = fg_raw

    pts_yx = np.argwhere(mask_clean > 0)
    if len(pts_yx) < 15:
        return None, f"grasp_rgb_foreground_sparse pixels={len(pts_yx)}"

    pts_xy = pts_yx[:, ::-1].astype(np.float32)
    rect = cv2.minAreaRect(pts_xy)
    (rcx, rcy), (rw, rh), _ = rect
    coverage = (rw * rh) / bbox_area
    if coverage < 0.35:
        # Coverage guard: avoid pinching only a small rim highlight on an upright cup.
        rcx, rcy = (ix1 + ix2) / 2.0, (iy1 + iy2) / 2.0
        box_pts = np.array([[ix1, iy1], [ix2, iy1], [ix2, iy2], [ix1, iy2]], dtype=np.float32)
    else:
        box_pts = cv2.boxPoints(rect)

    v0 = box_pts[1] - box_pts[0]
    v1 = box_pts[2] - box_pts[1]
    l0, l1 = float(np.linalg.norm(v0)), float(np.linalg.norm(v1))
    if l0 >= l1:
        short_vec, short_len = v1 / max(l1, 1e-6), l1
    else:
        short_vec, short_len = v0 / max(l0, 1e-6), l0

    cx_px = float(rcx + left)
    cy_px = float(rcy + top)

    # Sample merged depth (sensor + calibrated monocular depth) near the grasp center
    rad = max(8, int(short_len * 0.25))
    wy1, wy2 = max(0, int(cy_px) - rad), min(height, int(cy_px) + rad + 1)
    wx1, wx2 = max(0, int(cx_px) - rad), min(width, int(cx_px) + rad + 1)
    local_d = depth_m[wy1:wy2, wx1:wx2]
    local_valid = local_d[np.isfinite(local_d) & (local_d > .15) & (local_d < 1.2)]
    if local_valid.size >= 10:
        z_center = float(np.median(local_valid))
    else:
        box_d = depth_m[y1:y2, x1:x2]
        box_valid = box_d[np.isfinite(box_d) & (box_d > .15) & (box_d < 1.2)]
        if box_valid.size < 10:
            return None, "grasp_rgb_depth_missing"
        z_center = float(np.median(box_valid))

    # Project grasp center and jaw-pinch axis (short width) into 3D camera frame
    point_3d = (
        float((cx_px - cx) * z_center / fx),
        float((cy_px - cy) * z_center / fy),
        z_center,
    )
    axis_3d = np.array(
        [
            float(short_vec[0] * short_len * z_center / fx),
            float(short_vec[1] * short_len * z_center / fy),
            0.0,
        ],
        dtype=np.float64,
    )
    section_width = float(np.linalg.norm(axis_3d))
    if not .025 <= section_width <= .105:
        return None, f"grasp_rgb_width_out_of_range width={section_width:.3f} allowed=0.025-0.105"
    unit_axis = tuple(map(float, axis_3d / section_width))
    return (point_3d, unit_axis, section_width), None


def choose_grasp(depth_m, measured_valid, bbox, camera_matrix, bgr=None):
    """Return ((camera point, jaw axis, width in metres), reason).

    Uses depth surface geometry first, and seamlessly falls back to RGB CLAHE +
    minAreaRect inside the same call when depth on transparent objects is sparse.
    """
    result, depth_reason = _choose_grasp_from_depth(depth_m, measured_valid, bbox, camera_matrix)
    if result is not None or bgr is None:
        return result, depth_reason
    rgb_result, rgb_reason = _choose_grasp_from_rgb(depth_m, bgr, bbox, camera_matrix)
    if rgb_result is not None:
        return rgb_result, None
    return None, f"{depth_reason}; {rgb_reason}"
