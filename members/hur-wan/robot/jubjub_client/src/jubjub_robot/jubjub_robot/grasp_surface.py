"""Find a measured, graspable cross section in one aligned depth crop."""

import cv2
import numpy as np


def choose_grasp(depth_m, measured_valid, bbox, camera_matrix):
    """Return ((camera point, jaw axis, width in metres), reason)."""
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
              & ((floor_z - z) < .12)).astype(np.uint8)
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
    if observed.sum() < 8:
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
        strip = (np.abs(along - center) <= max(3, span / 18)) & observed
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
