"""Require fresh odometry showing sustained low speed and negligible displacement."""
import math
import threading
from collections import deque


class StopMonitor:
    def __init__(self):
        self.samples = deque(maxlen=150)
        self.lock = threading.Lock()

    def update(self, stamp, received, x, y, yaw, vx, vy, wz):
        with self.lock:
            if not all(math.isfinite(v) for v in (received, x, y, yaw, vx, vy, wz)):
                self.samples.clear()
                return
            if self.samples and stamp <= self.samples[-1][0]:
                return
            self.samples.append((stamp, received, x, y, yaw, vx, vy, wz))

    def stopped(self, since, now):
        with self.lock:
            recent = [s for s in self.samples if s[1] >= max(since, now-.65)]
        if (len(recent) < 3 or now-recent[-1][1] > .25
                or recent[-1][1]-recent[0][1] < .5
                or any(b[1]-a[1] > .25 for a,b in zip(recent,recent[1:]))):
            return False
        first = recent[0]
        return all(math.hypot(s[5], s[6]) <= .02 and abs(s[7]) <= .05
                   and math.hypot(s[2]-first[2], s[3]-first[3]) <= .01
                   and abs(math.remainder(s[4]-first[4], 2*math.pi)) <= .02
                   for s in recent)
