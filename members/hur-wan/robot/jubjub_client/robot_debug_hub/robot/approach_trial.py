"""Select one live trash target and exercise the manager's approach-and-pick path."""
import argparse
import asyncio
import fcntl
import logging
import math
import os
import sys
import time
from pathlib import Path

import rclpy
from action_msgs.msg import GoalStatusArray
from nav2_msgs.srv import LoadMap

sys.path.insert(0, str(Path.home() / "jubjub_client/src/jubjub_robot"))

from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.main import spin_ros
from jubjub_robot.navigator import Navigator, await_ros_future
from jubjub_robot.pick_executor import PickExecutor
from jubjub_robot.robot_inputs import RobotInputs


class LocalEvents:
    def __init__(self):
        self.result = None

    async def send_event(self, kind, data):
        logging.info("local_event=%s track=%s result=%s",
                     kind, data.get("track_id", "—"), data.get("result", "—"))
        if kind == "pick_result":
            self.result = data


async def load_blank_map(node):
    """Center a fresh temporary map on the robot before a physical trial."""
    node.refresh_pose()
    pose = node.position
    if pose is None:
        raise RuntimeError("백지 지도 생성 전 로봇의 map 위치를 읽지 못했습니다")

    size, resolution = 200, 0.05
    origin_x = pose["x"] - size * resolution / 2
    origin_y = pose["y"] - size * resolution / 2
    directory = Path("/tmp/jubjub_blank_pick")
    directory.mkdir(exist_ok=True)
    image = directory / "map.pgm"
    image.write_bytes(b"P5\n200 200\n255\n" + bytes([255]) * (size * size))
    metadata = directory / "map.yaml"
    metadata.write_text(
        f"image: {image}\nmode: trinary\nresolution: {resolution}\n"
        f"origin: [{origin_x:.6f}, {origin_y:.6f}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n"
    )

    client = node.create_client(LoadMap, "/map_server/load_map")
    deadline = asyncio.get_running_loop().time() + 5.0
    while not client.service_is_ready() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.1)
    if not client.service_is_ready():
        raise RuntimeError("지도 로드 서비스가 준비되지 않았습니다")
    request = LoadMap.Request()
    request.map_url = str(metadata)
    response = await asyncio.wait_for(await_ros_future(client.call_async(request)), 10.0)
    if (response.result != LoadMap.Response.RESULT_SUCCESS
        or response.map.info.width != size or response.map.info.height != size
        or len(response.map.data) != size * size
        or any(cell != 0 for cell in response.map.data)):
        raise RuntimeError(f"백지 지도 로드 실패: result={response.result}")
    node.clear_tracks()
    node.latest_candidates = []
    node.candidate_frames.clear()
    node.manager.update_candidates([])
    logging.info("백지 지도 로드 완료: 로봇 위치=(%.3f, %.3f), 범위 x=[%.3f, %.3f], y=[%.3f, %.3f]",
                 pose["x"], pose["y"], origin_x, origin_x + size * resolution,
                 origin_y, origin_y + size * resolution)
    await asyncio.sleep(0.5)
    node.refresh_pose()
    if (node.position is None or math.dist((pose["x"], pose["y"]),
                                            (node.position["x"], node.position["y"])) > 0.3):
        raise RuntimeError("지도 교체 후 위치 추정이 크게 바뀌어 이동을 중단합니다")


async def run(execute):
    logging.info("집기 코드: %s", sys.modules[PickExecutor.__module__].__file__)
    events = LocalEvents()
    manager = JubjubManager(events)
    node = RobotInputs(manager)
    manager.inputs = node
    manager.navigator = Navigator(node)
    manager.pick_executor = PickExecutor(node)
    navigation_active = False

    def on_navigation(message):
        nonlocal navigation_active
        navigation_active = any(goal.status in (1, 2, 3) for goal in message.status_list)

    node.create_subscription(GoalStatusArray, "/navigate_to_pose/_action/status", on_navigation, 10)
    spinning = asyncio.create_task(spin_ros(node))
    try:
        if execute:
            deadline = asyncio.get_running_loop().time() + 5.0
            while not node.motion_ready() and asyncio.get_running_loop().time() < deadline:
                if navigation_active:
                    raise RuntimeError("다른 Nav2 이동이 진행 중입니다")
                await asyncio.sleep(0.2)
            if navigation_active or not node.motion_ready():
                raise RuntimeError("백지 지도 로드 전 로봇의 이동 준비 상태를 확인하지 못했습니다")
            await load_blank_map(node)

        deadline = asyncio.get_running_loop().time() + 12.0
        target = None
        point = None
        while asyncio.get_running_loop().time() < deadline:
            if navigation_active:
                raise RuntimeError("다른 Nav2 이동이 진행 중입니다")
            if not manager.pick_executor.ready():
                await manager.pick_executor.verify_servos()
            if node.motion_ready() and manager.pick_executor.ready() and manager.navigator.ready():
                pose = node.position
                point = {"seq": 0, "x": pose["x"], "y": pose["y"]}
                target = manager._select_target(point)
                if target is not None:
                    break
            await asyncio.sleep(0.2)
        if target is None:
            raise RuntimeError(
                "12초 안에 접근 가능한 관측 대상이 없습니다; "
                f"motion={node.motion_block_reason() or 'ready'} "
                f"servo={manager.pick_executor.ready()} nav={manager.navigator.ready()} "
                f"pose={node.position} battery={node.battery_voltage} "
                f"battery_age={time.monotonic() - node.battery_received_at:.1f}s "
                f"servo_service={manager.pick_executor.servo_state_client.service_is_ready()} "
                f"map_tracks={len(manager.latest_tracks)} "
                f"image_candidates={len(manager.latest_candidates)} "
                f"jpeg_age={time.monotonic() - node.jpeg_received_at:.1f}s"
            )

        distance = math.dist((node.position["x"], node.position["y"]),
                             (target["x"], target["y"]))
        logging.info("selected track=%s class=%s confidence=%.2f distance=%.3fm z=%.3fm depth_ratio=%.2f",
                     target["track_id"], target["class_name"], target["confidence"],
                     distance, target["z"], target["depth_sample_ratio"])

        if not execute:
            logging.info("선택 확인 완료. 실제 이동·집기에는 --execute를 지정하세요")
            return
        if not -0.03 <= target["z"] <= 0.25:
            raise RuntimeError("대상 높이가 바닥 집기 범위를 벗어났습니다")
        if navigation_active or not node.motion_ready():
            raise RuntimeError("이동 시작 직전 준비 상태가 바뀌었습니다")

        async def guard_travel():
            while True:
                if manager.navigator.moving:
                    reason = node.motion_block_reason()
                    if reason:
                        logging.warning("접근 중지: %s", reason)
                        manager.request_stop()
                        await manager.navigator.cancel()
                        return
                await asyncio.sleep(0.05)

        guard = asyncio.create_task(guard_travel())
        logging.info("manager._approach_and_pick 시작")
        try:
            await manager._approach_and_pick(target, point)
        finally:
            guard.cancel()
            await asyncio.gather(guard, return_exceptions=True)
        if events.result is None:
            raise RuntimeError("대상 재확인 또는 접근 단계에서 종료됨; 로봇 로그를 확인하세요")
        if events.result["result"] != "collected":
            raise RuntimeError(events.result.get("reason", "pick_failed"))
        logging.info("집기와 측면 수집 동작 완료")
    finally:
        if manager.navigator.moving:
            await manager.navigator.cancel()
            await asyncio.wait_for(manager.navigator.wait_idle(), timeout=10.0)
        spinning.cancel()
        await asyncio.gather(spinning, return_exceptions=True)
        node.destroy_node()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="실제 차체 접근과 팔 집기 실행")
    args = parser.parse_args()
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    os.environ["RCUTILS_CONSOLE_OUTPUT_FORMAT"] = "[{severity}] [{name}]: {message}"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s KST %(levelname)s %(message)s", force=True)
    with Path(__file__).with_name("pick_trial.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rclpy.init(args=["--ros-args", "-r", "jubjub_robot_inputs:__node:=jubjub_approach_trial"])
        try:
            asyncio.run(run(args.execute))
        except Exception as error:
            logging.error("%s: %s", type(error).__name__, error)
            parser.exit(1)
        finally:
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
