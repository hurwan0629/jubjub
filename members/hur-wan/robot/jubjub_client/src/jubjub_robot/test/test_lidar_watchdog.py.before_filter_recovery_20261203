import tempfile
import time
import unittest
import signal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jubjub_robot.lidar_watchdog import LidarWatchdog, lidar_driver_pids
from jubjub_robot.robot_inputs import RobotInputs


class TestLidarDriverSelection(unittest.TestCase):
    def test_only_sllidar_process_is_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, name in ((101, "sllidar_node"), (102, "controller"), (103, "sllidar_node_extra")):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "comm").write_text(name + "\n")
            self.assertEqual(lidar_driver_pids(proc), [101])

    def test_motion_requires_fresh_lidar_and_voltage(self):
        inputs = SimpleNamespace(
            ready=lambda: True, lidar_healthy=True,
            lidar_received_at=time.monotonic(), battery_voltage=9.6,
            MIN_MOTION_VOLTAGE=10.0,
        )
        self.assertFalse(RobotInputs.motion_ready(inputs))
        inputs.battery_voltage = 10.559
        self.assertTrue(RobotInputs.motion_ready(inputs))
        inputs.lidar_received_at -= 4.0
        self.assertFalse(RobotInputs.motion_ready(inputs))

    def test_stale_scan_restarts_only_driver_after_device_returns(self):
        watchdog = SimpleNamespace(
            last_raw_scan_at=0.0, last_scan_at=0.0, scan_timeout=2.0,
            started_at=0.0, last_restart_at=0.0, state=None,
            health_pub=Mock(), get_logger=lambda: Mock(),
            is_fresh=lambda seen, now: seen is not None and now - seen < 2.0,
        )
        with (patch("jubjub_robot.lidar_watchdog.time.monotonic", return_value=20.0),
              patch("jubjub_robot.lidar_watchdog.Path.exists", return_value=True),
              patch("jubjub_robot.lidar_watchdog.lidar_driver_pids", return_value=[101]),
              patch("jubjub_robot.lidar_watchdog.os.kill") as kill):
            LidarWatchdog.check_health(watchdog)
            kill.assert_called_once_with(101, signal.SIGTERM)
