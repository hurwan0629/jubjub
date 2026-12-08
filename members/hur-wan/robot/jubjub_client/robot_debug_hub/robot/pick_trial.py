"""Run the installed PickExecutor for one currently observed track."""
import argparse
import asyncio
import fcntl
import logging
from pathlib import Path

import rclpy
from action_msgs.msg import GoalStatusArray

from jubjub_robot.main import spin_ros
from jubjub_robot.pick_executor import PickExecutor
from jubjub_robot.robot_inputs import RobotInputs


class TrackSelection:
    def __init__(self, track_id):
        self.track_id = track_id
        self.current = None
        self.observed_ids = []
        self.stop_requested = False

    def update_tracks(self, tracks):
        self.observed_ids = [track["track_id"] for track in tracks if track["observed"]]
        self.current = next((track for track in tracks
                             if track["observed"] and track["track_id"] == self.track_id), None)

    def update_candidates(self, candidates):
        pass

    def on_navigation(self, message):
        if any(goal.status in (1, 2, 3) for goal in message.status_list):
            self.stop_requested = True


async def run(track_id, execute):
    selection = TrackSelection(track_id)
    node = RobotInputs(selection)
    for action in ("navigate_to_pose", "navigate_through_poses", "follow_waypoints"):
        node.create_subscription(GoalStatusArray, f"/{action}/_action/status",
                                 selection.on_navigation, 10)
    spinning = asyncio.create_task(spin_ros(node))
    try:
        executor = PickExecutor(node)
        deadline = asyncio.get_running_loop().time() + 10.0
        while asyncio.get_running_loop().time() < deadline:
            track = selection.current
            if track is not None and node.is_track_fresh(track["last_seen"]):
                print(f"track={track_id} class={track['class_name']} depth={track['depth_m']:.3f} "
                      f"map_xyz=({track['x']:.3f},{track['y']:.3f},{track['z']:.3f})", flush=True)
                if selection.stop_requested:
                    raise RuntimeError("navigation_active")
                if execute:
                    if not node.motion_ready():
                        raise RuntimeError(node.motion_block_reason() or "motion_not_ready")
                    print("실물 집기 시작", flush=True)
                    ok, reason = await executor.pick(track)
                else:
                    print("TF·서보·IK 확인만 실행", flush=True)
                    ok, reason = await executor.check_pick_pose(track)
                if not ok:
                    raise RuntimeError(reason or "pick_failed")
                print("집기 동작 완료" if execute else "집기 자세 계산 가능", flush=True)
                return
            await asyncio.sleep(0.05)
        raise RuntimeError(f"fresh map track {track_id} 없음; 현재 관측 ID={selection.observed_ids}")
    finally:
        spinning.cancel()
        await asyncio.gather(spinning, return_exceptions=True)
        node.destroy_node()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--track-id", type=int, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.track_id < 0:
        parser.error("track ID는 0 이상이어야 합니다")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with Path(__file__).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rclpy.init(args=["--ros-args", "-r", "jubjub_robot_inputs:__node:=jubjub_dashboard_pick_test"])
        try:
            asyncio.run(run(args.track_id, args.execute))
        except Exception as error:
            parser.exit(1, f"{type(error).__name__}: {error}\n")
        finally:
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
