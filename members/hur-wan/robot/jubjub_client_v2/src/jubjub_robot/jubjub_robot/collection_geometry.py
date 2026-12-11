"""Retained camera arm presets; travel orientation and downward observation view."""
# Shifted +3.0 cm forward in X vs previous (0.0846 m) so side collection bins clear the camera FOV.
# FK: x=0.11416, z=0.23657, pitch=47.04deg. (Previous: (500, 795, 22, 112, 500) at x=0.08462)
TRAVEL_PULSES = (500, 747, 13, 167, 500)
# Same tip location, pitch 59.04deg: 12deg farther down, not vertical.
# FK: x=0.11389, z=0.23668, pitch=59.04deg. (Previous: (500, 725, 62, 92, 500) at x=0.08451)
OBSERVE_PULSES = (500, 677, 66, 134, 500)


def compute_grasp_heights(target_z: float) -> tuple[float, float]:
    """Compute (hover_z, grasp_z) from measured target surface height (base_footprint m)."""
    grasp_z = min(0.065, max(0.025, float(target_z) - 0.015))
    hover_z = max(0.085, grasp_z + 0.055)
    return hover_z, grasp_z
