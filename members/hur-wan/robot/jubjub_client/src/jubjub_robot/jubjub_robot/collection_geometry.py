"""Measured camera presets and conservative bin clearance calculations (metres)."""
import math
import numpy as np

# FK: x=0.08462, z=0.23788, pitch=47.04deg. Original: x=0.10485, pitch=46.80deg.
TRAVEL_PULSES = (500, 795, 22, 112, 500)
# Same tip location, pitch 59.04deg: 12deg farther down, not vertical.
OBSERVE_PULSES = (500, 725, 62, 92, 500)
BIN_RIM_M = .17
BIN_MARGIN_M = .02
MAX_DEPOSIT_HEIGHT_M = .35
CONFIRM_SECONDS = 3.0


def bottom_extent(depth, bbox, intrinsic, grasp):
    """Conservative grip-to-lower-edge length; reject cropped/incoherent depth."""
    x1, y1, x2, y2 = bbox
    h, w = depth.shape
    if not (0 < x1 < x2 < w-1 and 0 < y1 < y2 < h-1):
        return None
    fx, fy, cx, cy = intrinsic[0], intrinsic[4], intrinsic[2], intrinsic[5]
    if not all(math.isfinite(v) for v in (*grasp, fx, fy, cx, cy)) or fx <= 0 or fy <= 0:
        return None
    xa, xb = x1 + (x2-x1)//4, x2 - (x2-x1)//4
    ya = y2 - max(2, (y2-y1)//10)
    region = depth[ya:y2, xa:xb]
    valid = np.isfinite(region) & (region > .05) & (abs(region-grasp[2]) <= .12)
    if not region.size or valid.mean() < .65:
        return None
    ys, xs = np.nonzero(valid)
    z = region[valid]
    points = np.column_stack(((xs+xa-cx)*z/fx, (ys+ya-cy)*z/fy, z))
    distance = float(np.percentile(np.linalg.norm(points-np.asarray(grasp), axis=1), 90))
    return distance if .005 <= distance <= .25 else None


def deposit_height(start_height, extent):
    if extent is None:
        return start_height
    if not math.isfinite(extent) or not 0 <= extent <= .25:
        raise ValueError('object_extent_invalid')
    height = max(start_height, BIN_RIM_M + BIN_MARGIN_M + extent)
    if height > MAX_DEPOSIT_HEIGHT_M:
        raise ValueError('deposit_clearance_unreachable')
    return height
