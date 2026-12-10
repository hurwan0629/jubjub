import unittest

import numpy as np

from jubjub_robot.collection_geometry import bottom_extent, deposit_height


class ClearanceTest(unittest.TestCase):
    def test_rim_clearance_and_unknown_measurement(self):
        self.assertEqual(deposit_height(.24, None), .24)
        self.assertAlmostEqual(deposit_height(.24, .10), .29)
        self.assertEqual(deposit_height(.24, .02), .24)
        with self.assertRaisesRegex(ValueError, "unreachable"):
            deposit_height(.24, .20)

    def test_metric_extent_rejects_cropped_or_missing_bottom(self):
        depth = np.full((100, 100), .5)
        intrinsic = [100, 0, 50, 0, 100, 50, 0, 0, 1]
        extent = bottom_extent(depth, [30, 30, 70, 70], intrinsic, (0, 0, .5))
        self.assertGreater(extent, .08)
        self.assertLess(extent, .12)
        self.assertIsNone(bottom_extent(depth, [30, 30, 70, 100], intrinsic, (0, 0, .5)))
        depth[66:70] = np.nan
        self.assertIsNone(bottom_extent(depth, [30, 30, 70, 70], intrinsic, (0, 0, .5)))
