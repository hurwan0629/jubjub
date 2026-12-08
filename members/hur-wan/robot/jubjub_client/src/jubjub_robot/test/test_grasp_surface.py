import unittest

import numpy as np

from jubjub_robot.grasp_surface import choose_grasp


class GraspSurfaceTest(unittest.TestCase):
    def test_selects_metric_width_on_raised_patch(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 250:390] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [240, 80, 400, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNotNone(result)
        self.assertIsNone(reason)
        point, axis, width = result
        self.assertTrue(.08 <= width <= .10)
        self.assertAlmostEqual(point[2], .48, places=3)
        self.assertAlmostEqual(np.linalg.norm(axis), 1, places=3)

    def test_selects_five_cm_section(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 280:360] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [270, 80, 370, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNotNone(result)
        self.assertIsNone(reason)
        self.assertTrue(.04 <= result[2] <= .06)

    def test_rejects_patch_narrower_than_four_cm(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 302:338] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [290, 80, 350, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNone(result)
        self.assertTrue(reason.startswith("grasp_width_out_of_range"), reason)


if __name__ == "__main__":
    unittest.main()
