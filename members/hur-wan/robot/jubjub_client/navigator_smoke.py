"""Manual hardware smoke test. Run on Jetson with Nav2 already active."""
import argparse
import asyncio
import logging
import math
import signal
import time

import rclpy
from rclpy.signals import SignalHandlerOptions

from jubjub_robot.navigator import Navigator
from jubjub_robot.robot_inputs import RobotInputs


class TrackSink:
    def update_tracks(self, tracks):
        pass


async def spin_ros(node):
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.01)
        await asyncio.sleep(0)


async def main(x, y):
    # Keep ROS alive while handling Ctrl+C and waiting for the action result.
    rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    inputs = None
    spin_task = None
    stop_task = None
    goal_task = None
    navigator = None
    try:
        inputs = RobotInputs(TrackSink())
        navigator = Navigator(inputs)
        spin_task = asyncio.create_task(spin_ros(inputs))
        deadline = time.monotonic() + 20
        while not (inputs.ready() and navigator.ready()):
            if stop.is_set():
                return
            if spin_task.done():
                spin_task.result()
                raise RuntimeError("ROS spin stopped")
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Not ready: pose={inputs.position}, "
                    f"battery={inputs.battery_voltage}, nav={navigator.ready()}"
                )
            await asyncio.sleep(0.1)

        print(f"Ready: pose={inputs.position}, battery={inputs.battery_voltage}")
        if x is None:
            print("Readiness check only; no motion requested.")
            return
        if stop.is_set():
            return

        print(f"Goal (map): ({x}, {y})")
        goal_task = asyncio.create_task(navigator.go_to(x, y))
        stop_task = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait(
            {goal_task, stop_task, spin_task},
            timeout=30,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if goal_task in done:
            print("Result:", goal_task.result())
        elif spin_task in done:
            spin_task.result()
            raise RuntimeError("ROS spin stopped during navigation")
        else:
            print("Stop requested or 30 s timeout; requesting action cancellation.")
    finally:
        if goal_task is not None and not goal_task.done():
            try:
                await asyncio.wait_for(navigator.cancel(), timeout=6)
                result = await asyncio.wait_for(asyncio.shield(goal_task), timeout=10)
                print("Final result:", result)
            except Exception:
                logging.exception("Action outcome unknown; use physical stop and verify")
                goal_task.cancel()
        tasks = [t for t in (goal_task, stop_task, spin_task) if t is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if inputs is not None:
            inputs.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("x", type=float, nargs="?")
    parser.add_argument("y", type=float, nargs="?")
    args = parser.parse_args()
    if (args.x is None) != (args.y is None):
        parser.error("Supply both x and y, or neither for readiness only.")
    if args.x is not None and not all(map(math.isfinite, (args.x, args.y))):
        parser.error("Coordinates must be finite.")
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main(args.x, args.y))
