"""Inspect one live depth-based grasp candidate without moving the robot."""

import asyncio

import rclpy

from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.main import spin_ros
from jubjub_robot.robot_inputs import RobotInputs


async def inspect():
    manager = JubjubManager(None)
    node = RobotInputs(manager)
    manager.inputs = node
    spinning = asyncio.create_task(spin_ros(node))
    try:
        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            candidates = [track for track in manager.latest_tracks
                          if track["observed"] and node.is_track_fresh(track["last_seen"])
                          and node.candidate_for_track(track) is not None]
            if candidates:
                track = max(candidates, key=lambda item: item["confidence"])
                print(f"track={track['track_id']} bbox={track['bbox']} depth_ratio={track['depth_sample_ratio']:.2f}", flush=True)
                print(f"grasp={await node.grasp_point(track)}", flush=True)
                return
            await asyncio.sleep(.1)
        print("No paired live track and RGB frame in 15 seconds", flush=True)
    finally:
        spinning.cancel()
        await asyncio.gather(spinning, return_exceptions=True)
        node.destroy_node()


if __name__ == "__main__":
    rclpy.init()
    try:
        asyncio.run(inspect())
    finally:
        rclpy.try_shutdown()
