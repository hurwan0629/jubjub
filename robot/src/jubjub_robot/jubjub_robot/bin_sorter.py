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
# 665 요청 시 실측 펄스가 이 값 이하이면 집게 사이에 물체가 물린 것으로 판정 (빈손이면 보통 645~665)
GRIPPER_HELD_MAX_PULSE = 625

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

# 바구니별 팔 자세 2단계: (바구니 턱 위 안전높이 hover z≈18.7cm, 안쪽 중앙 집기 pick z≈12.0cm)
BIN_ARM_PULSES: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "left":  ((808, 553, 80, 138, 500), (808, 465, 36, 228, 500)),
    "right": ((192, 553, 80, 138, 500), (192, 465, 36, 228, 500)),
}

# 바구니 내부 3지점 스윕 (중앙 x=3.2cm / 앞쪽 x=6.2cm / 뒤쪽 x=0.2cm, 모두 y=±11.2cm, z=12.0cm)
BIN_PICK_SWEEP_PULSES: dict[str, dict[str, tuple[int, ...]]] = {
    "left": {
        "center": (808, 465, 36, 228, 500),
        "front":  (754, 446, 58, 225, 500),
        "rear":   (871, 474, 26, 229, 500),
    },
    "right": {
        "center": (192, 465, 36, 228, 500),
        "front":  (246, 446, 58, 225, 500),
        "rear":   (129, 474, 26, 229, 500),
    },
}

# 모의 실행 전용. 실제 배출은 마커 위치와 IK가 모두 확인된 경우만 허용한다.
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
    found = {} if ids is None else {int(i): c for i, c in zip(ids.flatten(), corners)}
    # The small, foreshortened labels near the edge often miss at 640x360.
    if not allowed.issubset(found):
        large = cv2.resize(bgr_image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        params = aruco.DetectorParameters() if hasattr(aruco, "DetectorParameters") else aruco.DetectorParameters_create()
        params.adaptiveThreshWinSizeStep = 4
        params.adaptiveThreshConstant = 10
        if hasattr(aruco, "ArucoDetector"):
            corners, ids, _ = aruco.ArucoDetector(dictionary, params).detectMarkers(large)
        else:
            corners, ids, _ = aruco.detectMarkers(large, dictionary, parameters=params)
        if ids is not None:
            for mid, corner in zip(ids.flatten(), corners):
                found.setdefault(int(mid), (corner + 0.5) / 2 - 0.5)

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
    for mid, corner in found.items():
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


def stable_drop_point(samples):
    """Require three separate readings within 2 cm of the median before clamping."""
    if len(samples) < 3:
        return None
    center = tuple(statistics.median(axis) for axis in zip(*samples))
    cluster = [p for p in samples if math.dist(p, center) <= 0.02]
    if len(cluster) < 3:
        return None
    point = tuple(statistics.median(axis) for axis in zip(*cluster))
    return clamp_to_arm_reach(point)


def bin_foreground(image):
    """Saturated non-blue material inside the hover view, excluding the blue basket."""
    import cv2

    h, w = image.shape[:2]
    roi = image[int(h*.2):int(h*.9), int(w*.16):int(w*.84)]
    hue, sat, val = cv2.split(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV))
    return (sat > 95) & (val > 85) & ((hue < 90) | (hue > 140))


def bin_change_visible(before, after):
    """Conservative same-hover comparison. No change is not a successful drop."""
    import cv2

    if before is None or after is None or before.shape != after.shape:
        return False
    color = bin_foreground(before).mean()
    if color >= 0.08:
        return bin_foreground(after).mean() < 0.6 * color
    # Clear and white objects lack a reliable hue. Reject nearly identical views.
    def gray(frame):
        h, w = frame.shape[:2]
        crop = frame[int(h*.25):int(h*.85), int(w*.2):int(w*.8)]
        return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (48, 32), interpolation=cv2.INTER_AREA)
    return np.mean(cv2.absdiff(gray(before), gray(after)) > 30) >= 0.08


def detect_bin_sweep_order(bgr_image: np.ndarray | None, side: str) -> list[str]:
    """Inspect bin-hover ROI and order ('center', 'front', 'rear') toward the largest foreground blob.

    In left-bin view, image-right corresponds to robot-front (+X); in right-bin view, image-left is +X.
    Falls back to ['center', 'front', 'rear'] if no clear foreground contour is found.
    """
    default_order = ["center", "front", "rear"]
    if bgr_image is None or bgr_image.size == 0:
        return default_order
    try:
        import cv2

        # Prefer a colored object over the bright rim and perforations of the basket.
        color = bin_foreground(bgr_image)
        if color.mean() >= 0.08:
            center = np.nonzero(color)[1].mean() / color.shape[1]
            bias = (center - .5) if side == "left" else (.5 - center)
            if abs(bias) <= .14:
                return default_order
            return ["front", "center", "rear"] if bias > 0 else ["rear", "center", "front"]

        h, w = bgr_image.shape[:2]
        # Focus on the central basket opening (avoid edges/floor outside the bin)
        x0, x1 = int(w * 0.20), int(w * 0.80)
        y0, y1 = int(h * 0.25), int(h * 0.85)
        roi = bgr_image[y0:y1, x0:x1]
        if roi.size == 0:
            return default_order

        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        # Mask out the blue plastic basket walls (H ~ 95..135, S > 45) and very dark slots (V < 55)
        blue_mask = cv2.inRange(hsv, np.array([92, 42, 40]), np.array([138, 255, 255]))
        dark_mask = cv2.inRange(hsv, np.array([0, 0, 0]), np.array([180, 255, 55]))
        # Foreground = bright/high-contrast non-blue regions inside the basket
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 45, 130)
        bright = cv2.inRange(gray, 165, 255)
        fg = cv2.bitwise_or(cv2.dilate(edges, np.ones((5, 5), np.uint8), iterations=1), bright)
        fg = cv2.bitwise_and(fg, cv2.bitwise_not(cv2.bitwise_or(blue_mask, dark_mask)))

        contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = roi.shape[0] * roi.shape[1] * 0.025
        valid = [c for c in contours if cv2.contourArea(c) >= min_area]
        if not valid:
            return default_order
        largest = max(valid, key=cv2.contourArea)
        m = cv2.moments(largest)
        if m["m00"] <= 1e-6:
            return default_order
        cx_norm = (m["m10"] / m["m00"]) / float(roi.shape[1])  # 0.0 (left) .. 1.0 (right)
        # Left bin camera faces +Y -> right side of image is robot +X (front); right bin is opposite
        front_bias = (cx_norm - 0.5) if side == "left" else (0.5 - cx_norm)
        if front_bias > 0.14:
            return ["front", "center", "rear"]
        if front_bias < -0.14:
            return ["rear", "center", "front"]
        return default_order
    except Exception:
        return default_order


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
        self._servo_state_client = None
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
        from ros_robot_controller_msgs.srv import GetBusServoState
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
        self._servo_state_client = self.node.create_client(
            GetBusServoState, "/ros_robot_controller/bus_servo/get_state"
        )
        self._ik_client = self.node.create_client(SetRobotPose, "/kinematics/set_pose_target")
        self._fk_client = self.node.create_client(SetJointValue, "/kinematics/set_joint_value_target")
        self._subs_ready = True

    async def _read_gripper_pulse(self) -> int | None:
        """Read actual servo #10 (gripper) pulse to verify whether an item was gripped."""
        if self.dry_run or self.node is None:
            return None
        try:
            from ros_robot_controller_msgs.msg import GetBusServoCmd
            from ros_robot_controller_msgs.srv import GetBusServoState

            from .navigator import await_ros_future

            self._ensure_ros_io()
            if not self._servo_state_client.service_is_ready():
                return None
            req = GetBusServoState.Request(cmd=[GetBusServoCmd(id=10, get_position=1)])
            res = await asyncio.wait_for(
                await_ros_future(self._servo_state_client.call_async(req)), timeout=1.5
            )
            if res is not None and res.success and res.state and res.state[0].position:
                return int(res.state[0].position[0])
        except Exception as exc:
            logger.debug("bin_sorter_gripper_read_skipped: %s", exc)
        return None

    def _current_bgr_frame(self) -> np.ndarray | None:
        if self.dry_run or self._rgb_msg is None:
            return None
        try:
            from cv_bridge import CvBridge

            return CvBridge().imgmsg_to_cv2(self._rgb_msg, desired_encoding="bgr8")
        except Exception:
            return None

    async def _fresh_hover_frame(self):
        if self.dry_run:
            return None
        prior = self._rgb_msg
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            if self._rgb_msg is not None and (prior is None or self._rgb_msg.header.stamp != prior.header.stamp):
                return self._current_bgr_frame()
            await asyncio.sleep(0.04)
        return None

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

    async def scan_markers(self, timeout_s: float = 3.0, target_ids=None) -> dict[int, tuple[float, float, float]]:
        """Scan ArUco ID 0 and ID 3 over multiple frames and return median base_footprint drop points."""
        from cv_bridge import CvBridge
        from geometry_msgs.msg import PointStamped
        from rclpy.time import Time
        from tf2_geometry_msgs import do_transform_point
        from tf2_ros import TransformException

        self._ensure_ros_io()
        bridge = CvBridge()
        samples: dict[int, list[tuple[float, float, float]]] = {}
        wanted = set(MARKER_FOR_SIDE.values() if target_ids is None else target_ids)
        seen = set()
        prior = self._rgb_msg
        deadline = time.monotonic() + timeout_s

        while time.monotonic() < deadline:
            rgb = self._rgb_msg
            info = self._cam_info
            if rgb is not None and rgb is not prior and info is not None:
                stamp = (rgb.header.stamp.sec, rgb.header.stamp.nanosec)
                if stamp in seen:
                    await asyncio.sleep(0.04)
                    continue
                seen.add(stamp)
                try:
                    bgr = bridge.imgmsg_to_cv2(rgb, desired_encoding="bgr8")
                    k = np.array(info.k, dtype=np.float64).reshape(3, 3)
                    d = np.array(info.d, dtype=np.float64) if len(info.d) else np.zeros(5, dtype=np.float64)
                    cam_pts = detect_markers_drop_points_cam(bgr, k, d, target_ids=wanted)
                    if cam_pts:
                        src_frame = rgb.header.frame_id or "depth_cam_color_optical_frame"
                        tf = self.node.tf_buffer.lookup_transform("base_footprint", src_frame, Time())
                        for mid, (cx, cy, cz) in cam_pts.items():
                            pt = PointStamped()
                            pt.header.frame_id = src_frame
                            pt.point.x, pt.point.y, pt.point.z = cx, cy, cz
                            base_pt = do_transform_point(pt, tf).point
                            if all(math.isfinite(v) for v in (base_pt.x, base_pt.y, base_pt.z)):
                                samples.setdefault(mid, []).append((base_pt.x, base_pt.y, base_pt.z))
                except (TransformException, Exception) as exc:
                    logger.debug("bin_sorter_scan_frame_error: %s", exc)
            if all(stable_drop_point(samples.get(mid, ())) is not None for mid in wanted):
                break
            await asyncio.sleep(0.15)

        resolved: dict[int, tuple[float, float, float]] = {}
        for mid in wanted:
            pts = samples.get(mid, [])
            point = stable_drop_point(pts)
            if point is None:
                logger.warning("bin_sorter_marker_unconfirmed id=%s samples=%s", mid, len(pts))
                continue
            resolved[mid] = point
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
            if not self.dry_run:
                return False, "drop_pose_unconfirmed"
            drop_pulses = FALLBACK_DROP_PULSES[side]
            logger.info("bin_sorter_drop_fallback side=%s marker=%s pulses=%s", side, marker_id, drop_pulses)

        hover, _ = BIN_ARM_PULSES[side]
        ok = await self._move_steps(
            (drop_pulses, 1.5),
            (GRIPPER_OPEN_PULSE, 0.6),
            (hover, 1.1),
        )
        return (True, None) if ok else (False, "servo_unavailable")

    async def empty_at_home(self, sides: list[str] | None = None) -> tuple[bool, str | None]:
        """Scan ID 0 / ID 3 markers from SCAN view and empty recorded items with vision-guided sweep."""
        targets = sides if sides is not None else [s for s in ("left", "right") if self.bins[s]]
        if not targets:
            return True, None
        logger.info("bin_sorter_started sides=%s counts=%s", targets, {s: len(self.bins[s]) for s in targets})
        incomplete = []
        self.drop_points_base = {}
        try:
            if not await self._move_steps((SCAN_PULSES, 1.3)):
                return False, "servo_unavailable"
            await self._calibrate_fk_offset(SCAN_PULSES)
            if not self.dry_run:
                wanted = {MARKER_FOR_SIDE[side] for side in targets}
                points = await self.scan_markers(timeout_s=3.0, target_ids=wanted)
                self.drop_points_base = points
                missing = wanted - points.keys()
                if missing:
                    # The left marker can be clipped in the lowered scan view.
                    if not await self._move_steps((TRAVEL_PULSES, 1.3)):
                        return False, "servo_unavailable"
                    extra = await self.scan_markers(timeout_s=2.0, target_ids=missing)
                    self.drop_points_base = {**points, **extra}

            for side in targets:
                if not self.dry_run and MARKER_FOR_SIDE[side] not in self.drop_points_base:
                    incomplete.append(side + ":marker_unconfirmed")
                    continue
                count = min(MAX_ITEMS_PER_BIN, max(1, len(self.bins[side])) if sides is not None else len(self.bins[side]))
                hover, _ = BIN_ARM_PULSES[side]
                sweep_map = BIN_PICK_SWEEP_PULSES[side]
                for idx in range(count):
                    logger.info("bin_sorter_item side=%s index=%s/%s marker=%s", side, idx + 1, count, MARKER_FOR_SIDE[side])
                    ok = await self._move_steps(
                        (GRIPPER_OPEN_PULSE, 0.6),
                        (hover, 1.3),
                    )
                    if not ok:
                        return False, "servo_unavailable"
                    before = await self._fresh_hover_frame()
                    if before is None and not self.dry_run:
                        incomplete.append(side + ":camera_unavailable")
                        break
                    order = detect_bin_sweep_order(before, side)
                    gripped = False
                    for slot_name in order:
                        pick_pose = sweep_map[slot_name]
                        ok = await self._move_steps(
                            (pick_pose, 1.0),
                            (GRIPPER_CLOSE_PULSE, 0.7),
                            (hover, 1.2),
                        )
                        if not ok:
                            return False, "servo_unavailable"
                        actual_grip = await self._read_gripper_pulse()
                        logger.info(
                            "bin_sorter_grasp_check side=%s slot=%s actual_pulse=%s threshold=%s",
                            side,
                            slot_name,
                            actual_grip,
                            GRIPPER_HELD_MAX_PULSE,
                        )
                        if actual_grip is None and not self.dry_run:
                            await self._move_steps((GRIPPER_OPEN_PULSE, 0.6))
                            return False, "gripper_feedback_unavailable"
                        if actual_grip is None or 155 < actual_grip <= GRIPPER_HELD_MAX_PULSE:
                            if not self.dry_run:
                                lifted = await self._fresh_hover_frame()
                                # A caught rim can hide the colored item instead of lifting it.
                                color = bin_foreground(before).mean()
                                if lifted is None or (color >= 0.08 and bin_foreground(lifted).mean() < .4 * color):
                                    logger.warning("bin_sorter_grasp_occluded side=%s slot=%s", side, slot_name)
                                    if not await self._move_steps((GRIPPER_OPEN_PULSE, 0.6)):
                                        return False, "servo_unavailable"
                                    if lifted is None:
                                        return False, "camera_unavailable"
                                    continue
                            gripped = True
                            break
                        # Empty jaw: release and try the next position inside the bin
                        logger.info("bin_sorter_empty_grasp side=%s slot=%s retrying_next_slot", side, slot_name)
                        if not await self._move_steps((GRIPPER_OPEN_PULSE, 0.5)):
                            return False, "servo_unavailable"
                    if not gripped:
                        logger.info("bin_sorter_bin_empty_early side=%s item=%s/%s", side, idx + 1, count)
                        incomplete.append(side + ":grasp_unconfirmed")
                        break
                    ok, err = await self._drop_to_side(side)
                    if not ok:
                        if err == "drop_pose_unconfirmed":
                            await self._move_steps((GRIPPER_OPEN_PULSE, 0.6))
                        return False, err
                    if not self.dry_run:
                        after = await self._fresh_hover_frame()
                        if not bin_change_visible(before, after):
                            logger.warning("bin_sorter_drop_unconfirmed side=%s item=%s", side, idx+1)
                            incomplete.append(side + ":drop_unconfirmed")
                            break
                    if self.bins[side]:
                        self.bins[side].pop()
                if self.bins[side] and not any(reason.startswith(side + ":") for reason in incomplete):
                    incomplete.append(side + ":item_limit")
            logger.info("bin_sorter_finished ok=%s incomplete=%s", not incomplete, incomplete)
            return not incomplete, ",".join(incomplete) or None
        finally:
            await self._move_steps((TRAVEL_PULSES, 1.3))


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
