"""Home ArUco 2-bin sorting (ID 0: plastic/can left bin, ID 3: general/glass right bin).

Physical layout (24x24 cm zones on the floor):
- Each 50x50 mm DICT_4X4_50 marker sits flat near the far (top) edge of its zone,
  with its printed label facing the robot (-Y in OpenCV ArUco marker frame).
- Drop center = marker local (0, -MARKER_TO_DROP_M, +DROP_HEIGHT_Z_M), transformed
  into base_footprint via TF and clamped within safe arm reach.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import sys
import time
from typing import Iterable

import numpy as np

from .collection_geometry import SCAN_PULSES, TRAVEL_PULSES

logger = logging.getLogger(__name__)

# ===== 현장 실측 튜닝 상수 (필요 시 여기 숫자만 조정) =====
MARKER_SIZE_M = 0.05          # 인쇄 마커 검은 사각형 한 변 (50 mm)
MARKER_TO_DROP_M = 0.11       # 마커 중심 → 글씨 쪽(-Y, 투하 구역 중앙) 거리 (11 cm)
DROP_HEIGHT_Z_M = 0.13        # 바닥 위 투하 높이 (+Z, 13 cm)
MIN_DROP_Z_M = 0.12           # 바닥/테두리 충돌 방지 최소 투하 높이
MAX_ARM_REACH_M = 0.285       # 팔 최대 도달 안전 클램핑 반경 (실측 한계 30 cm)
MAX_ITEMS_PER_BIN = 5

GRIPPER_OPEN_PULSE = 130
GRIPPER_CLOSE_PULSE = 665

# 2종 마커 매핑: 좌측 바구니(plastic/can) -> ID 0, 우측 바구니(general/glass) -> ID 3
BIN_OF: dict[str, str] = {
    "plastic": "left",
    "can": "left",
    "general": "right",
    "glass": "right",
}
MARKER_FOR_SIDE: dict[str, int] = {
    "left": 0,   # ID 0: 플라스틱
    "right": 3,  # ID 3: 일반 쓰레기
}

# 바구니별 팔 자세 2단계: (바구니 턱 위 안전높이 hover z≈18.7cm, 안쪽 집기 pick z≈12.0cm)
BIN_ARM_PULSES: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "left":  ((808, 553, 80, 138, 500), (808, 465, 36, 228, 500)),
    "right": ((192, 553, 80, 138, 500), (192, 465, 36, 228, 500)),
}

# 마커 미탐지 또는 IK 실패 시 사용할 안전 고정 투하 자세
FALLBACK_DROP_PULSES: dict[str, tuple[int, ...]] = {
    "left":  (620, 352, 255, 206, 500),
    "right": (380, 352, 255, 206, 500),
}
# ============================================================


def clamp_to_arm_reach(
    xyz: tuple[float, float, float],
    *,
    max_reach: float = MAX_ARM_REACH_M,
    min_z: float = MIN_DROP_Z_M,
) -> tuple[float, float, float]:
    """Keep target inside horizontal arm reach while preserving bearing and safe z."""
    x, y, z = (float(xyz[0]), float(xyz[1]), float(xyz[2]))
    radial = math.hypot(x, y)
    if radial > max_reach and radial > 1e-6:
        scale = max_reach / radial
        x *= scale
        y *= scale
    return (x, y, max(min_z, z))


def detect_markers_drop_points_cam(
    bgr_image: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    *,
    target_ids: Iterable[int] = (0, 3),
    marker_size_m: float = MARKER_SIZE_M,
    drop_offset_m: float = MARKER_TO_DROP_M,
    drop_height_m: float = DROP_HEIGHT_Z_M,
) -> dict[int, tuple[float, float, float]]:
    """Detect DICT_4X4_50 markers and compute each drop center in camera optical frame."""
    import cv2

    allowed = set(target_ids)
    aruco = cv2.aruco
    dictionary = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
    if hasattr(aruco, "ArucoDetector"):
        detector = aruco.ArucoDetector(dictionary, aruco.DetectorParameters())
        corners, ids, _ = detector.detectMarkers(bgr_image)
    else:
        corners, ids, _ = aruco.detectMarkers(bgr_image, dictionary)
    if ids is None or len(ids) == 0:
        return {}

    half = marker_size_m / 2.0
    # OpenCV ArUco corner order: TL, TR, BR, BL (+X right, +Y up/far, +Z out of marker)
    obj_pts = np.array(
        [
            [-half, half, 0.0],
            [half, half, 0.0],
            [half, -half, 0.0],
            [-half, -half, 0.0],
        ],
        dtype=np.float64,
    )
    local_drop = np.array([[0.0], [-drop_offset_m], [drop_height_m]], dtype=np.float64)
    pnp_flag = getattr(cv2, "SOLVEPNP_IPPE_SQUARE", cv2.SOLVEPNP_ITERATIVE)

    results: dict[int, tuple[float, float, float]] = {}
    for corner, raw_id in zip(corners, ids.flatten()):
        mid = int(raw_id)
        if mid not in allowed:
            continue
        img_pts = corner.reshape(4, 2).astype(np.float64)
        ok, rvec, tvec = cv2.solvePnP(obj_pts, img_pts, camera_matrix, dist_coeffs, flags=pnp_flag)
        if not ok:
            continue
        rot, _ = cv2.Rodrigues(rvec)
        cam_pt = (rot @ local_drop + tvec.reshape(3, 1)).flatten()
        if all(math.isfinite(float(v)) for v in cam_pt) and float(cam_pt[2]) > 0.05:
            results[mid] = (float(cam_pt[0]), float(cam_pt[1]), float(cam_pt[2]))
    return results


class BinSorter:
    """Empty left (plastic/can) and right (general/glass) side bins at home using ArUco."""

    def __init__(self, node, *, dry_run: bool = False) -> None:
        self.node = node
        self.dry_run = dry_run
        self.bins: dict[str, list[str]] = {"left": [], "right": []}
        self.drop_points_base: dict[int, tuple[float, float, float]] = {}
        self.fk_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._rgb_msg = None
        self._cam_info = None
        self._subs_ready = False
        self._servo_pub = None
        self._ik_client = None
        self._fk_client = None

    def record(self, material: str) -> None:
        """Record a collected item into its corresponding side bin."""
        side = BIN_OF.get(material)
        if side is not None:
            self.bins[side].append(material)
            logger.info("bin_sorter_recorded material=%s side=%s count=%s", material, side, len(self.bins[side]))

    def has_items(self) -> bool:
        return any(self.bins.values())

    def clear(self) -> None:
        for side in self.bins:
            self.bins[side].clear()

    def _ensure_ros_io(self) -> None:
        if self._subs_ready:
            return
        from kinematics_msgs.srv import SetJointValue, SetRobotPose
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import CameraInfo, Image
        from servo_controller_msgs.msg import ServosPosition

        self.node.create_subscription(
            Image,
            "/depth_cam/rgb/image_raw",
            lambda msg: setattr(self, "_rgb_msg", msg),
            qos_profile_sensor_data,
        )
        self.node.create_subscription(
            CameraInfo,
            "/depth_cam/rgb/camera_info",
            lambda msg: setattr(self, "_cam_info", msg),
            qos_profile_sensor_data,
        )
        self._servo_pub = self.node.create_publisher(ServosPosition, "/servo_controller", 10)
        self._ik_client = self.node.create_client(SetRobotPose, "/kinematics/set_pose_target")
        self._fk_client = self.node.create_client(SetJointValue, "/kinematics/set_joint_value_target")
        self._subs_ready = True

    async def _move_steps(self, *steps: tuple[int | tuple[int, ...], float]) -> bool:
        from servo_controller_msgs.msg import ServoPosition, ServosPosition

        for target, duration in steps:
            pairs = [(10, target)] if isinstance(target, int) else list(zip((1, 2, 3, 4, 5), target))
            if self.dry_run:
                logger.info("bin_sorter_dry_move pairs=%s duration=%.1f", pairs, duration)
                continue
            self._ensure_ros_io()
            deadline = time.monotonic() + 2.0
            while self._servo_pub.get_subscription_count() == 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if self._servo_pub.get_subscription_count() == 0:
                logger.warning("bin_sorter: /servo_controller subscriber unavailable")
                return False
            self._servo_pub.publish(
                ServosPosition(
                    duration=float(duration),
                    position_unit="pulse",
                    position=[ServoPosition(id=sid, position=float(val)) for sid, val in pairs],
                )
            )
            await asyncio.sleep(duration + 0.4)
        return True

    async def _calibrate_fk_offset(self, pose_pulses: tuple[int, ...]) -> None:
        if self.dry_run:
            return
        from kinematics_msgs.srv import SetJointValue
        from rclpy.time import Time
        from tf2_ros import TransformException

        from .navigator import await_ros_future

        self._ensure_ros_io()
        if not self._fk_client.service_is_ready():
            return
        try:
            tf = self.node.tf_buffer.lookup_transform("base_footprint", "end_effector_link", Time())
            tip = tf.transform.translation
            fk = await asyncio.wait_for(
                await_ros_future(
                    self._fk_client.call_async(SetJointValue.Request(joint_value=[float(v) for v in pose_pulses]))
                ),
                timeout=2.5,
            )
            if fk is not None and fk.success and fk.solution:
                m = fk.pose.position
                offset = (tip.x - m.x, tip.y - m.y, tip.z - m.z)
                if all(math.isfinite(v) for v in offset):
                    self.fk_offset = offset
                    logger.info("bin_sorter_fk_offset=(%.4f,%.4f,%.4f)", *offset)
        except (TransformException, asyncio.TimeoutError, Exception) as exc:
            logger.warning("bin_sorter FK offset skipped: %s", exc)

    async def scan_markers(self, timeout_s: float = 3.0) -> dict[int, tuple[float, float, float]]:
        """Scan ArUco ID 0 and ID 3 over multiple frames and return median base_footprint drop points."""
        from cv_bridge import CvBridge
        from geometry_msgs.msg import PointStamped
        from rclpy.time import Time
        from tf2_geometry_msgs import do_transform_point
        from tf2_ros import TransformException

        self._ensure_ros_io()
        bridge = CvBridge()
        samples: dict[int, list[tuple[float, float, float]]] = {}
        deadline = time.monotonic() + timeout_s

        while time.monotonic() < deadline:
            rgb = self._rgb_msg
            info = self._cam_info
            if rgb is not None and info is not None:
                try:
                    bgr = bridge.imgmsg_to_cv2(rgb, desired_encoding="bgr8")
                    k = np.array(info.k, dtype=np.float64).reshape(3, 3)
                    d = np.array(info.d, dtype=np.float64) if len(info.d) else np.zeros(5, dtype=np.float64)
                    cam_pts = detect_markers_drop_points_cam(bgr, k, d, target_ids=MARKER_FOR_SIDE.values())
                    if cam_pts:
                        src_frame = rgb.header.frame_id or "depth_cam_color_optical_frame"
                        tf = self.node.tf_buffer.lookup_transform("base_footprint", src_frame, Time())
                        for mid, (cx, cy, cz) in cam_pts.items():
                            pt = PointStamped()
                            pt.header.frame_id = src_frame
                            pt.point.x, pt.point.y, pt.point.z = cx, cy, cz
                            base_pt = do_transform_point(pt, tf).point
                            if all(math.isfinite(v) for v in (base_pt.x, base_pt.y, base_pt.z)):
                                clamped = clamp_to_arm_reach((base_pt.x, base_pt.y, base_pt.z))
                                samples.setdefault(mid, []).append(clamped)
                except (TransformException, Exception) as exc:
                    logger.debug("bin_sorter_scan_frame_error: %s", exc)
            if all(len(samples.get(mid, ())) >= 3 for mid in MARKER_FOR_SIDE.values()):
                break
            await asyncio.sleep(0.15)

        resolved: dict[int, tuple[float, float, float]] = {}
        for mid, pts in samples.items():
            resolved[mid] = (
                statistics.median(p[0] for p in pts),
                statistics.median(p[1] for p in pts),
                statistics.median(p[2] for p in pts),
            )
            logger.info("bin_sorter_marker_found id=%s samples=%s drop_base=(%.3f,%.3f,%.3f)", mid, len(pts), *resolved[mid])
        self.drop_points_base = resolved
        return resolved

    async def _drop_to_side(self, side: str) -> tuple[bool, str | None]:
        marker_id = MARKER_FOR_SIDE[side]
        drop_xyz = self.drop_points_base.get(marker_id)
        drop_pulses: tuple[int, ...] | None = None

        if drop_xyz is not None and not self.dry_run:
            from kinematics_msgs.srv import SetRobotPose

            from .navigator import await_ros_future

            self._ensure_ros_io()
            if self._ik_client.service_is_ready():
                req = SetRobotPose.Request(
                    position=[v - o for v, o in zip(drop_xyz, self.fk_offset)],
                    pitch=60.0,
                    pitch_range=[45.0, 75.0],
                    resolution=2.0,
                )
                try:
                    res = await asyncio.wait_for(await_ros_future(self._ik_client.call_async(req)), timeout=2.5)
                    if res is not None and res.success and len(res.pulse) == 5 and all(2 <= p <= 998 for p in res.pulse):
                        drop_pulses = tuple(int(round(p)) for p in res.pulse)
                        logger.info("bin_sorter_drop_ik side=%s marker=%s xyz=(%.3f,%.3f,%.3f) pulses=%s", side, marker_id, *drop_xyz, drop_pulses)
                except Exception as exc:
                    logger.warning("bin_sorter_drop_ik_failed side=%s err=%s", side, exc)

        if drop_pulses is None:
            drop_pulses = FALLBACK_DROP_PULSES[side]
            logger.info("bin_sorter_drop_fallback side=%s marker=%s pulses=%s", side, marker_id, drop_pulses)

        hover, _ = BIN_ARM_PULSES[side]
        ok = await self._move_steps(
            (drop_pulses, 1.8),
            (GRIPPER_OPEN_PULSE, 0.8),
            (hover, 1.5),
        )
        return (True, None) if ok else (False, "servo_unavailable")

    async def empty_at_home(self, sides: list[str] | None = None) -> tuple[bool, str | None]:
        """Scan ID 0 / ID 3 markers from TRAVEL view and empty recorded items from side bins."""
        targets = sides if sides is not None else [s for s in ("left", "right") if self.bins[s]]
        if not targets:
            return True, None
        logger.info("bin_sorter_started sides=%s counts=%s", targets, {s: len(self.bins[s]) for s in targets})
        try:
            if not await self._move_steps((SCAN_PULSES, 1.5)):
                return False, "servo_unavailable"
            await self._calibrate_fk_offset(SCAN_PULSES)
            if not self.dry_run:
                await self.scan_markers(timeout_s=3.0)

            for side in targets:
                count = min(MAX_ITEMS_PER_BIN, max(1, len(self.bins[side])) if sides is not None else len(self.bins[side]))
                hover, pick = BIN_ARM_PULSES[side]
                for idx in range(count):
                    logger.info("bin_sorter_item side=%s index=%s/%s marker=%s", side, idx + 1, count, MARKER_FOR_SIDE[side])
                    ok = await self._move_steps(
                        (GRIPPER_OPEN_PULSE, 0.8),
                        (hover, 1.5),
                        (pick, 1.2),
                        (GRIPPER_CLOSE_PULSE, 0.9),
                        (hover, 1.6),
                    )
                    if not ok:
                        return False, "servo_unavailable"
                    ok, err = await self._drop_to_side(side)
                    if not ok:
                        return False, err
                self.bins[side].clear()
            logger.info("bin_sorter_finished ok=True")
            return True, None
        finally:
            await self._move_steps((TRAVEL_PULSES, 1.5))


async def _cli_main() -> None:
    """Standalone test CLI: python3 -m jubjub_robot.bin_sorter [--scan-only] [--dry-run] [--side left|right]."""
    import rclpy
    from rclpy.node import Node
    from tf2_ros import Buffer, TransformListener

    args = sys.argv[1:]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    rclpy.init()
    node = Node("jubjub_bin_sorter_cli")
    node.tf_buffer = Buffer()
    node._tf_listener = TransformListener(node.tf_buffer, node)
    sorter = BinSorter(node, dry_run="--dry-run" in args)

    async def spin():
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.05)
            await asyncio.sleep(0)

    spin_task = asyncio.create_task(spin())
    try:
        if "--scan-only" in args:
            await sorter._move_steps((SCAN_PULSES, 1.5))
            pts = await sorter.scan_markers(timeout_s=4.0)
            print("스캔 결과 (base_footprint m):", pts)
        else:
            sides = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--side" and args[i + 1] in BIN_ARM_PULSES]
            res = await sorter.empty_at_home(sides=sides or ["left", "right"])
            print("분리배출 결과:", res)
    finally:
        spin_task.cancel()
        await asyncio.gather(spin_task, return_exceptions=True)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    asyncio.run(_cli_main())
