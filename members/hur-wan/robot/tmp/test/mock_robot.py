"""Run the actual adapter and manager against the local test server, without ROS."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jubjub_manager import JubjubManager
from robot_types import DebugFrame, MapTrack, Pose, Stamp
from server_adapter import ServerAdapter

logger = logging.getLogger(__name__)


class MockInputs:
    def __init__(self) -> None:
        self.position: Pose = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.battery_voltage: float = 11.48
        self.jpeg: bytes | None = None
        self.jpeg_received_at: float = time.monotonic()
        self.tracks_received_at: float = time.monotonic()

    def ready(self) -> bool:
        return True

    def is_track_fresh(self, stamp: Stamp) -> bool:
        return abs(time.time() - stamp["sec"] - stamp["nanosec"] / 1e9) <= 5.0


class MockNavigator:
    def __init__(self, inputs: MockInputs) -> None:
        self.inputs = inputs
        self.cancelled = asyncio.Event()

    def ready(self) -> bool:
        return True

    async def go_to(self, x: float, y: float) -> bool:
        self.cancelled.clear()
        logger.info("SIM MOVE %.2f %.2f", x, y)
        try:
            await asyncio.wait_for(self.cancelled.wait(), timeout=0.3)
            return False
        except asyncio.TimeoutError:
            self.inputs.position.update(x=x, y=y)
            return True

    async def cancel(self) -> None:
        self.cancelled.set()


class MockPickExecutor:
    def ready(self) -> bool:
        return True

    async def pick(self, track: MapTrack) -> tuple[bool, str | None]:
        logger.info("SIM PICK track=%d", track["track_id"])
        await asyncio.sleep(0.1)
        return True, None


async def main(port: int, image_path: Path | None) -> None:
    adapter = ServerAdapter(f"ws://127.0.0.1:{port}", 1, "test-only")
    inputs = MockInputs()
    navigator = MockNavigator(inputs)
    manager = JubjubManager(adapter, navigator, MockPickExecutor(), inputs)
    hello = manager.status_data(inputs.position, inputs.battery_voltage)
    hello["pending_count"] = 0

    async def telemetry() -> None:
        while True:
            if adapter.ready:
                await adapter.send_status(manager.status_data(inputs.position, inputs.battery_voltage))
                if image_path is not None:
                    now = time.time_ns()
                    frame: DebugFrame = {
                        "stamp": {"sec": now // 10**9, "nanosec": now % 10**9},
                        "frame_id": "odom", "image_frame_id": "mock_camera",
                        "jpeg": image_path.read_bytes(), "tracks": [],
                    }
                    await adapter.send_debug_frame(frame, manager.active_track_id)
            await asyncio.sleep(1.0)

    tasks = [asyncio.create_task(adapter.run(hello)),
             asyncio.create_task(manager.command_loop()),
             asyncio.create_task(telemetry())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        if manager.patrol_task is not None:
            tasks.append(manager.patrol_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--image", type=Path, help="Optional JPEG for debug telemetry")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(main(args.port, args.image))
    except KeyboardInterrupt:
        pass
