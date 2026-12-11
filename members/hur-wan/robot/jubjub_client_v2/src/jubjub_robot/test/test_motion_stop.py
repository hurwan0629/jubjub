import unittest
from jubjub_robot.motion_stop import StopMonitor


class StopTest(unittest.TestCase):
    def samples(self, speed=0., drift=0.):
        monitor = StopMonitor()
        for i in range(7):
            monitor.update(i+1, 10+i*.1, i*drift, 0., 0., speed, 0., 0.)
        return monitor

    def test_requires_sustained_fresh_stationary_samples(self):
        monitor = self.samples()
        self.assertTrue(monitor.stopped(10., 10.61))
        self.assertFalse(monitor.stopped(10.3, 10.61))
        self.assertFalse(monitor.stopped(10., 11.))

    def test_velocity_or_displacement_prevents_stop_confirmation(self):
        self.assertFalse(self.samples(speed=.04).stopped(10., 10.61))
        self.assertFalse(self.samples(drift=.003).stopped(10., 10.61))

    def test_duplicate_stamps_cannot_extend_stationary_window(self):
        monitor = StopMonitor()
        for i in range(7):
            monitor.update(1, 10+i*.1, 0., 0., 0., 0., 0., 0.)
        self.assertFalse(monitor.stopped(10., 10.61))

    def test_gap_and_nonfinite_feedback_are_not_stop_proof(self):
        monitor = StopMonitor()
        for i,t in enumerate((10.,10.1,10.6)):
            monitor.update(i+1,t,0.,0.,0.,0.,0.,0.)
        self.assertFalse(monitor.stopped(10.,10.61))
        monitor = self.samples()
        monitor.update(8,10.61,0.,0.,0.,float('nan'),0.,0.)
        self.assertFalse(monitor.stopped(10.,10.62))
