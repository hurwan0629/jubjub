import unittest

import numpy as np

from jubjub_robot.grasp_surface import choose_grasp


class GraspSurfaceTest(unittest.TestCase):
    def test_selects_metric_width_on_raised_patch(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 250:390] = .48
        result = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                              [240, 80, 400, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNotNone(result)
        point, axis, width = result
        self.assertTrue(.08 <= width <= .10)
        self.assertAlmostEqual(point[2], .48, places=3)
        self.assertAlmostEqual(np.linalg.norm(axis), 1, places=3)

    def test_rejects_patch_narrower_than_requested_width(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 290:350] = .48
        result = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                              [280, 80, 360, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
