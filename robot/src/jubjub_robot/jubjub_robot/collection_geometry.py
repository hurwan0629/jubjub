"""Retained camera arm presets; travel orientation and downward observation view."""
# Higher, wider patrol view: ~6.3 cm higher tip and ~10 deg shallower pitch than 47 deg scan view.
# FK: x=0.1402, z_tip=0.3004, z_wrist=0.3723, pitch=37.92 deg.
TRAVEL_PULSES = (500, 688, 112, 167, 500)
# Proven 47 deg floor-scan view kept for home ArUco marker scanning (ID 0 / ID 3 near robot front).
# FK: x=0.11416, z=0.23657, pitch=47.04 deg.
SCAN_PULSES = (500, 747, 13, 167, 500)
# Same tip location as SCAN_PULSES, pitch 59.04 deg: 12 deg farther down, not vertical.
# FK: x=0.11389, z=0.23668, pitch=59.04 deg.
OBSERVE_PULSES = (500, 677, 66, 134, 500)
# Vertical clearance lift after releasing an item into the side bin before moving back to front.
DEPOSIT_LIFT_OUT_Z_M = 0.04


def compute_grasp_heights(target_z: float) -> tuple[float, float]:
    """Compute (hover_z, grasp_z) from measured target surface height (base_footprint m)."""
    grasp_z = min(0.065, max(0.025, float(target_z) - 0.015))
    hover_z = max(0.085, grasp_z + 0.055)
    return hover_z, grasp_z
