"""Hardware pick boundary. Motion stays disabled until actuator limits are verified."""
import asyncio
import logging
import math
import time

from geometry_msgs.msg import PointStamped
from kinematics_msgs.srv import SetRobotPose
from rclpy.time import Time
from ros_robot_controller_msgs.msg import GetBusServoCmd
from ros_robot_controller_msgs.srv import GetBusServoState
from servo_controller_msgs.msg import ServoPosition, ServosPosition
from tf2_geometry_msgs import do_transform_point
from tf2_ros import TransformException

from .navigator import await_ros_future
from .robot_types import MapTrack
from .collection_geometry import (
    DEPOSIT_LIFT_OUT_Z_M,
    OBSERVE_PULSES,
    TRAVEL_PULSES,
    compute_grasp_heights,
)
from std_msgs.msg import Bool


logger = logging.getLogger(__name__)


class PickExecutor:
    SERVO_IDS = (1, 2, 3, 4, 5, 10)
    FEEDBACK_MAX_AGE_SEC = 10.0

    def __init__(self, node) -> None:
        self.node = node
        self.servo_state_client = node.create_client(
            GetBusServoState, "/ros_robot_controller/bus_servo/get_state"
        )
        self.ik_client = node.create_client(SetRobotPose, "/kinematics/set_pose_target")
        # Set only after all required servo IDs and positions are valid; not after any reply.
        self._last_servo_feedback_at: float | None = None
        self.last_servo_positions: dict[int, int] = {}
        self._verify_lock = asyncio.Lock()

    def _base_pose(self):
        return getattr(self.node, "odom_position", None) or self.node.position

    async def _wait_pausable_motion_ready(self, timeout: float = 20.0) -> bool:
        """Wait briefly if motion is blocked only by a transient LiDAR recovery."""
        if self.node.motion_ready():
            return True
        deadline = time.monotonic() + timeout
        logged = False
        while time.monotonic() < deadline:
            if self.node.manager.stop_requested or getattr(self.node.manager, "shutdown_requested", False):
                return False
            reason = self.node.motion_block_reason()
            if reason is None:
                return True
            if reason not in ("lidar_unhealthy", "lidar_heartbeat_missing"):
                return False
            if not logged:
                logger.warning("prepare_view waiting for motion_ready: %s", reason)
                logged = True
            await asyncio.sleep(0.2)
        return self.node.motion_ready()

    async def prepare_view(self, observing: bool) -> bool:
        """Move only the arm while the base is stopped; retain the gripper state."""
        if getattr(self, '_observe_timer', None) is not None:
            self.node.destroy_timer(self._observe_timer)
            self._observe_pub.publish(Bool(data=False))
            self.node.destroy_publisher(self._observe_pub)
            self._observe_timer = None
        if (self.node.manager.stop_requested or not await self._wait_pausable_motion_ready()
                or not await self.node.wait_stopped()
                or not await self.verify_servos()):
            return False
        base_pose = self._base_pose()
        if base_pose is None:
            return False
        anchor = base_pose.copy()
        goals = OBSERVE_PULSES if observing else TRAVEL_PULSES
        ids = self.SERVO_IDS[:-1]
        pub = self.node.create_publisher(ServosPosition, '/servo_controller', 10)
        mode = self.node.create_publisher(Bool, '/jubjub/observing', 10)
        timer = None
        try:
            deadline = time.monotonic() + 2
            while not pub.get_subscription_count():
                if self.node.manager.stop_requested or time.monotonic() >= deadline:
                    return False
                await asyncio.sleep(.05)
            if self.node.manager.stop_requested or not await self._wait_pausable_motion_ready():
                return False
            changed = any(abs(self.last_servo_positions[i]-v) > 12 for i,v in zip(ids,goals))
            if changed:
                pub.publish(ServosPosition(duration=1.0, position_unit='pulse', position=[
                    ServoPosition(id=i, position=float(v)) for i,v in zip(ids,goals)]))
                await asyncio.sleep(1.3)
            measured = await self.read_servo_positions(ids)
            p = self._base_pose()
            if (measured is None or p is None or self.node.manager.stop_requested
                    or any(abs(measured[i]-v)>25 for i,v in zip(ids,goals))
                    or math.hypot(p['x']-anchor['x'],p['y']-anchor['y'])>.015
                    or abs(math.remainder(p['yaw']-anchor['yaw'],2*math.pi))>math.radians(3)):
                return False
            self.node.observation_after_ns = self.node.get_clock().now().nanoseconds
            self.node.manager.latest_tracks = []
            self.node.manager.previous_track_frames.clear()
            self.node.manager.latest_candidates = []
            self.node.manager.stable_candidates = []
            self.node.latest_candidates = []
            self.node.candidate_frames.clear()
            # Publish the observation mode for diagnostic recordings.
            mode.publish(Bool(data=observing))
            if observing:
                self._observe_pub = mode
                self._observe_timer = self.node.create_timer(.5, lambda: mode.publish(
                    Bool(data=not self.node.manager.stop_requested)))
                timer = self._observe_timer
            logger.info('camera_pose mode=%s pulses=%s fresh_after_ns=%s',
                        'observe' if observing else 'travel', goals, self.node.observation_after_ns)
            return True
        finally:
            self.node.destroy_publisher(pub)
            if timer is None:
                self.node.destroy_publisher(mode)


    def ready(self) -> bool:
        last = self._last_servo_feedback_at
        # Service discovery alone cannot prove that a disconnected servo replied.
        return (self.servo_state_client.service_is_ready() 
                and last is not None
                and time.monotonic() - last < self.FEEDBACK_MAX_AGE_SEC)

    async def read_servo_positions(self, servo_ids: tuple[int, ...]) -> dict[int, int] | None:
        """Read measured positions; the service's success flag alone is insufficient."""
        if not self.servo_state_client.service_is_ready():
            return None

        request = GetBusServoState.Request()
        request.cmd = [GetBusServoCmd(id=servo_id, get_position=1)
                       for servo_id in servo_ids]
        try:
            response = await asyncio.wait_for(
                await_ros_future(self.servo_state_client.call_async(request)),
                timeout=3.0,
            )
        except Exception as error:
            logger.warning("Servo position read failed: %s", error)
            return None

        if (response is None or not response.success or len(response.state) != len(servo_ids)
            or any(len(state.position) != 1
                   or not 0 <= state.position[0] <= 1000
                   for state in response.state)):
            logger.warning("Servo position read returned incomplete feedback")
            return None

        return {servo_id: state.position[0]
                for servo_id, state in zip(servo_ids, response.state)}

    async def verify_servos(self) -> bool:
        """Accept only fresh position replies from every arm and gripper servo."""
        async with self._verify_lock:
            positions = await self.read_servo_positions(self.SERVO_IDS)
            # Keep the previous result while the service call is in flight.
            if positions is None:
                self.last_servo_positions = {}
                self._last_servo_feedback_at = None
                return False
            self.last_servo_positions = positions
            self._last_servo_feedback_at = time.monotonic()
            return True

    async def move_gripper(self, pulse: int) -> int:
        """Command only ID 10 and return its measured position after the move."""
        if type(pulse) is not int or not 0 <= pulse <= 1000:
            raise ValueError("pulse must be an integer between 0 and 1000")
        pub = self.node.create_publisher(ServosPosition, "/servo_controller", 10)
        try:
            deadline = time.monotonic() + 3.0
            while pub.get_subscription_count() == 0:
                if time.monotonic() >= deadline:
                    raise RuntimeError("no subscriber on /servo_controller")
                await asyncio.sleep(0.05)
            if await self.read_servo_positions((10,)) is None:
                raise RuntimeError("no gripper feedback before move")
            pub.publish(ServosPosition(duration=1.0, position_unit="pulse",
                                       position=[ServoPosition(id=10, position=float(pulse))]))
            await asyncio.sleep(2.0)
            positions = await self.read_servo_positions((10,))
            if positions is None:
                raise RuntimeError("command sent; final gripper position unknown")
            return positions[10]
        finally:
            self.node.destroy_publisher(pub)

    async def check_pick_pose(self, track: MapTrack) -> tuple[bool, str | None]:
        """Check one tracked point against TF and IK without publishing motion."""
        # 1. 최신 track을 확인하고 map 좌표를 IK 기준 좌표로 옮긴다.
        if (not track["observed"] or not self.node.is_track_fresh(track["last_seen"])
            or not all(math.isfinite(track[key]) for key in ("x", "y", "z"))):
            return False, "target_not_ready"
        if not await self.verify_servos():
            return False, "servo_feedback_unavailable"
        # shortcut: base_footprint is the tentative IK frame; calibrate before arm motion.
        try:
            use_odom = all(k in track and math.isfinite(track[k]) for k in ("odom_x", "odom_y", "odom_z"))
            source_frame = "odom" if use_odom else "map"
            transform = self.node.tf_buffer.lookup_transform(
                "base_footprint", source_frame, Time()
            )
            source = PointStamped()
            source.header.frame_id = source_frame
            source.point.x = track["odom_x"] if use_odom else track["x"]
            source.point.y = track["odom_y"] if use_odom else track["y"]
            source.point.z = track["odom_z"] if use_odom else track["z"]
            target = do_transform_point(source, transform)
        except TransformException:
            return False, "arm_transform_unavailable"
        if not all(math.isfinite(value) for value in
                   (target.point.x, target.point.y, target.point.z)):
            return False, "target_not_ready"

        # 2. 접근/집기/후퇴 자세의 IK를 계   산한다. 현재는 목표점 한 개만 검증한다.
        if not self.ik_client.service_is_ready():
            return False, "ik_unavailable"
        request = SetRobotPose.Request()
        request.position = [target.point.x, target.point.y, target.point.z]
        # This pitch probes IK only; it is not a verified grasp orientation.
        request.pitch = 75.0
        request.pitch_range = [-180.0, 180.0]
        request.resolution = 5.0
        logger.info("track=%s map_m=(%.3f, %.3f, %.3f) base_footprint_m=(%.3f, %.3f, %.3f) requested_pitch_deg=%.1f",
                    track["track_id"], track["x"], track["y"], track["z"], *request.position, request.pitch)
        try:
            response = await asyncio.wait_for(
                await_ros_future(self.ik_client.call_async(request)), timeout=3.0
            )
        except Exception as error:
            logger.warning("Pick IK planning failed: %s", error)
            return False, "ik_unavailable"
        if (response is None or not response.success or len(response.pulse) != 5
            or any(not 0 <= pulse <= 1000 for pulse in response.pulse)):
            return False, "target_unreachable"

        logger.info("track=%s ik_pulses=%s ik_rpy=%s", track["track_id"], list(response.pulse), list(response.rpy))
        return True, None

    async def pick(self, track: MapTrack, grasp_axis_map: float | None = None) -> tuple[bool, str | None]:
        """바닥의 낮은 대상을 집고 팔을 물린 뒤 시각 확인을 맡긴다."""
        if (not track["observed"] or not self.node.is_track_fresh(track["last_seen"])
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))):
            return False, "target_not_ready"
        if grasp_axis_map is not None and not math.isfinite(grasp_axis_map):
            return False, "grasp_orientation_invalid"
        if not await self.verify_servos():
            return False, "servo_feedback_unavailable"
        if not self.node.motion_ready() or self.node.manager.stop_requested:
            return False, "motion_not_ready"
        base_pose = self._base_pose()
        if base_pose is None:
            return False, "motion_not_ready"
        anchor = base_pose.copy()
        arm_ids = self.SERVO_IDS[:-1]
        previous = [self.last_servo_positions[i] for i in arm_ids]

        def check_base():
            if self.node.manager.stop_requested or not self.node.motion_ready():
                raise RuntimeError("motion_not_ready")
            p = self._base_pose()
            if p is None:
                raise RuntimeError("motion_not_ready")
            yaw = math.remainder(p["yaw"] - anchor["yaw"], 2 * math.pi)
            if math.hypot(p["x"] - anchor["x"], p["y"] - anchor["y"]) > 0.015 or abs(yaw) > math.radians(3):
                raise RuntimeError("base_moved")

        def tip():
            t = self.node.tf_buffer.lookup_transform("base_footprint", "end_effector_link", Time())
            p = t.transform.translation
            return (p.x, p.y, p.z)

        from kinematics_msgs.srv import SetJointValue

        pub = None
        fk_client = None
        try:
            use_odom = all(k in track and math.isfinite(track[k]) for k in ("odom_x", "odom_y", "odom_z"))
            source_frame = "odom" if use_odom else "map"
            point = PointStamped()
            point.header.frame_id = source_frame
            point.point.x = track["odom_x"] if use_odom else track["x"]
            point.point.y = track["odom_y"] if use_odom else track["y"]
            point.point.z = track["odom_z"] if use_odom else track["z"]
            transform = self.node.tf_buffer.lookup_transform("base_footprint", source_frame, Time())
            p = do_transform_point(point, transform).point
            start = tip()
            if not all(math.isfinite(v) for v in (*start, p.x, p.y, p.z)):
                return False, "target_not_ready"
            if not (p.x > 0 and 0 <= p.z <= 0.14 and start[2] >= 0.10):
                return False, "outside_floor_pick_range"
            if not self.ik_client.service_is_ready():
                return False, "ik_unavailable"
            wrist_pulse = None
            axis_in_source = None
            if use_odom and "odom_axis" in track and math.isfinite(track["odom_axis"]):
                axis_in_source = track["odom_axis"]
            elif grasp_axis_map is not None:
                axis_in_source = grasp_axis_map
                if use_odom:
                    transform = self.node.tf_buffer.lookup_transform("base_footprint", "map", Time())
            if axis_in_source is not None:
                q = transform.transform.rotation
                base_from_source_yaw = math.atan2(2 * (q.w * q.z + q.x * q.y),
                                                  1 - 2 * (q.y * q.y + q.z * q.z))
                axis_base = axis_in_source + base_from_source_yaw
                arm_bearing = math.atan2(p.y, p.x)
                # shortcut: neutral jaws are assumed lateral to the arm; verify this on the robot before live use.
                wrist_angle = math.remainder(arm_bearing + math.pi / 2 - axis_base, math.pi)
                wrist_pulse = round(500 + math.degrees(wrist_angle) * 1000 / 240)
                logger.info("track=%s grasp_wrist frame=%s axis_src_deg=%.1f axis_base_deg=%.1f "
                            "arm_bearing_deg=%.1f servo5_pulse=%d",
                            track["track_id"], source_frame, math.degrees(axis_in_source),
                            math.degrees(axis_base), math.degrees(arm_bearing), wrist_pulse)
            # 실측 관절의 FK와 로봇 TF의 팔끝 좌표 차이를 IK 목표에도 반영한다.
            fk_client = self.node.create_client(SetJointValue, "/kinematics/set_joint_value_target")
            fk = await asyncio.wait_for(await_ros_future(fk_client.call_async(
                SetJointValue.Request(joint_value=[float(v) for v in previous]))), 3.0)
            if fk is None or not fk.success or not fk.solution:
                return False, "fk_unavailable"
            model = fk.pose.position
            offset = tuple(a - b for a, b in zip(start, (model.x, model.y, model.z)))
            if not all(math.isfinite(v) for v in offset):
                return False, "fk_unavailable"

            # 물체 표면 높이(p.z)에서 1.5 cm 아래 몸통을 목표로 하되 [2.5 cm, 6.5 cm]로 안전 제한한다.
            hover_z, grasp_z = compute_grasp_heights(p.z)
            hover = (p.x, p.y, hover_z)
            grasp = (p.x, p.y, grasp_z)
            start_goals = tuple(previous)
            plan = []
            logger.info("track=%s pick_plan target_base=%s hover_z=%.3f grasp_z=%.3f tip_start=%s fk_offset=%s servo_pulses=%s",
                        track["track_id"], (p.x, p.y, p.z), hover_z, grasp_z, start, offset, previous)
            for step, xyz in enumerate((hover, grasp), 1):
                request = SetRobotPose.Request(position=[v - d for v, d in zip(xyz, offset)], pitch=75.0,
                                               pitch_range=[-180.0, 180.0], resolution=1.0)
                result = await asyncio.wait_for(await_ros_future(self.ik_client.call_async(request)), 3.0)
                if result is None or not result.success or len(result.pulse) != len(arm_ids):
                    logger.warning("track=%s ik_failed step=%s/2 tip_base=%s ik_position=%s pitch=%.1f "
                                   "success=%s pulse_count=%s pulses=%s",
                                   track["track_id"], step, xyz, list(request.position), request.pitch,
                                   None if result is None else result.success,
                                   None if result is None else len(result.pulse),
                                   None if result is None else list(result.pulse))
                    return False, "target_unreachable"
                goals = tuple(result.pulse[:4]) + (wrist_pulse if wrist_pulse is not None else result.pulse[4],)
                if any(not 2 <= v <= 998 for v in goals):
                    logger.warning("track=%s joint_limit step=%s/2 tip_base=%s goals=%s",
                                   track["track_id"], step, xyz, goals)
                    return False, "joint_limit"
                logger.info("track=%s ik_planned step=%s/2 rpy=%s pulses=%s",
                            track["track_id"], step, list(result.rpy), goals)
                plan.append((xyz, goals))

            pub = self.node.create_publisher(ServosPosition, "/servo_controller", 10)
            lifting = False

            async def move(step):
                nonlocal previous
                xyz, goals = step
                if self.node.manager.stop_requested:
                    raise RuntimeError("motion_not_ready")
                if not pub.get_subscription_count():
                    raise RuntimeError("servo_controller_unavailable")
                # 10% faster than original (down: 1.5/1.0 -> 1.35/0.9, lift: 2.5/3.0 -> 2.25/2.7)
                duration = (2.25 if xyz == hover else 2.7) if lifting else (0.9 if xyz == grasp else 1.35)
                pub.publish(ServosPosition(duration=duration, position_unit="pulse", position=[
                    ServoPosition(id=i, position=float(v)) for i, v in zip(arm_ids, goals)]))
                await asyncio.sleep(duration + 0.4)
                measured = await self.read_servo_positions(arm_ids)
                if measured is None or any(abs(measured[i] - v) > 20 for i, v in zip(arm_ids, goals)):
                    raise RuntimeError("arm_position_unconfirmed")
                previous = [measured[i] for i in arm_ids]
                actual_tip = tip()
                logger.info("track=%s base_xyz=%s tip_actual=%s tip_error_m=%.4f arm_actual=%s",
                            track["track_id"], xyz, actual_tip, math.dist(actual_tip, xyz), previous)

            if self.node.manager.stop_requested:
                raise RuntimeError("motion_not_ready")
            if not self.node.is_track_fresh(track["last_seen"]):
                return False, "target_not_ready"
            if not 105 <= await self.move_gripper(130) <= 155:
                return False, "gripper_not_open"
            for step in plan:
                await move(step)
            if self.node.manager.stop_requested:
                raise RuntimeError("motion_not_ready")
            closed = await self.move_gripper(665)
            logger.info("track=%s gripper_closed requested=665 actual=%s", track["track_id"], closed)
            lifting = True
            await move(plan[0])
            await move((start, start_goals))
            logger.info("track=%s arm_retracted_for_visual_check", track["track_id"])
            if closed <= 155:
                return False, "gripper_not_closed"
            return True, None
        except TransformException:
            return False, "arm_transform_unavailable"
        except asyncio.TimeoutError:
            return False, "kinematics_timeout"
        except RuntimeError as error:
            logger.warning("track=%s pick stopped: %s", track["track_id"], error)
            return False, str(error)
        finally:
            if pub is not None:
                self.node.destroy_publisher(pub)
            if fk_client is not None:
                self.node.destroy_client(fk_client)

    async def deposit(self, material: str) -> tuple[bool, str | None]:
        """집은 물체를 재질에 맞는 차체 측면에 놓고 시작 자세로 돌아온다."""
        if material not in ("general", "glass", "can", "plastic"):
            return False, "unknown_material"
        if not await self.verify_servos():
            return False, "servo_feedback_unavailable"
        if not self.node.motion_ready() or self.node.manager.stop_requested:
            return False, "motion_not_ready"
        if not self.ik_client.service_is_ready():
            return False, "ik_unavailable"

        from kinematics_msgs.srv import SetJointValue

        base_pose = self._base_pose()
        if base_pose is None:
            return False, "motion_not_ready"
        anchor = base_pose.copy()
        arm_ids = self.SERVO_IDS[:-1]
        start_goals = tuple(self.last_servo_positions[i] for i in arm_ids)
        fk_client = None
        pub = None

        def check_base(require_ready=True):
            if self.node.manager.stop_requested or (require_ready and not self.node.motion_ready()):
                raise RuntimeError("motion_not_ready")
            pose = self._base_pose()
            if pose is None:
                raise RuntimeError("motion_not_ready")
            yaw = math.remainder(pose["yaw"] - anchor["yaw"], 2 * math.pi)
            if (math.hypot(pose["x"] - anchor["x"], pose["y"] - anchor["y"]) > 0.015
                    or abs(yaw) > math.radians(3)):
                raise RuntimeError("base_moved")

        try:
            t = self.node.tf_buffer.lookup_transform("base_footprint", "end_effector_link", Time())
            tip = t.transform.translation
            start = (tip.x, tip.y, tip.z)
            if not all(math.isfinite(v) for v in start) or start[2] < 0.23:
                return False, "deposit_pose_not_ready"

            fk_client = self.node.create_client(SetJointValue, "/kinematics/set_joint_value_target")
            fk = await asyncio.wait_for(await_ros_future(fk_client.call_async(
                SetJointValue.Request(joint_value=[float(v) for v in start_goals]))), 3.0)
            if fk is None or not fk.success or not fk.solution:
                return False, "fk_unavailable"
            model = fk.pose.position
            offset = tuple(a - b for a, b in zip(start, (model.x, model.y, model.z)))
            if not all(math.isfinite(v) for v in offset):
                return False, "fk_unavailable"

            # shortcut: IK does not check chassis or bin collisions; confirm the side path on the robot before enabling.
            # Jetrover Mecanum URDF: wheel x=+/-0.097513, y=+/-0.112129 m.
            side = 1 if material in ("can", "plastic") else -1
            side_y = side * 0.1121295
            beside = (max(start[0], 0.10), side_y, start[2])
            front_wheel_x, rear_wheel_x = 0.097513, -0.097513
            drop_x = front_wheel_x + (rear_wheel_x - front_wheel_x) / 3
            drop = (drop_x, side_y, start[2])
            lift_out = (drop_x, side_y, start[2] + DEPOSIT_LIFT_OUT_Z_M)
            beside_high = (beside[0], side_y, start[2] + DEPOSIT_LIFT_OUT_Z_M)
            plan = []
            for xyz in (beside, drop):
                request = SetRobotPose.Request(
                    position=[v - d for v, d in zip(xyz, offset)],
                    pitch=60.0, pitch_range=[60.0, 60.0], resolution=1.0,
                )
                result = await asyncio.wait_for(await_ros_future(self.ik_client.call_async(request)), 3.0)
                if (result is None or not result.success or len(result.pulse) != len(arm_ids)
                        or any(not 2 <= pulse <= 998 for pulse in result.pulse)):
                    return False, "deposit_unreachable"
                plan.append((xyz, tuple(result.pulse)))

            async def plan_optional_high(xyz):
                req = SetRobotPose.Request(
                    position=[v - d for v, d in zip(xyz, offset)],
                    pitch=60.0, pitch_range=[45.0, 65.0], resolution=2.0,
                )
                res = await asyncio.wait_for(await_ros_future(self.ik_client.call_async(req)), 3.0)
                if (res is not None and res.success and len(res.pulse) == len(arm_ids)
                        and all(2 <= pulse <= 998 for pulse in res.pulse)):
                    return (xyz, tuple(res.pulse))
                return None

            lift_step = await plan_optional_high(lift_out)
            beside_return_step = await plan_optional_high(beside_high) if lift_step is not None else None
            if lift_step is None:
                logger.warning("deposit lift_out IK unavailable at %s; returning via beside directly", lift_out)
            elif beside_return_step is None:
                logger.warning("deposit beside_high IK unavailable at %s; falling back to beside", beside_high)
            else:
                # Traverse the raised return poses in reverse, then descend over the bin.
                plan = [beside_return_step, lift_step, plan[1]]
            logger.info("deposit_plan material=%s side=%s start=%s beside=%s drop=%s lift_out=%s beside_high=%s pulses=%s",
                        material, "left" if side > 0 else "right", start, beside, drop,
                        lift_out if lift_step is not None else None,
                        beside_high if beside_return_step is not None else None,
                        [goals for _, goals in plan])

            pub = self.node.create_publisher(ServosPosition, "/servo_controller", 10)

            async def wait_return_ready():
                deadline = time.monotonic() + 20.0
                waiting = False
                while not self.node.manager.stop_requested:
                    reason = self.node.motion_block_reason()
                    if reason is None:
                        return
                    if not waiting:
                        logger.warning("deposit return waiting for motion_ready: %s", reason)
                        waiting = True
                    if time.monotonic() >= deadline:
                        raise RuntimeError("deposit_return_timeout")
                    await asyncio.sleep(0.2)
                raise RuntimeError("motion_not_ready")

            async def move(xyz, goals, returning=False):
                if returning:
                    await wait_return_ready()
                else:
                    if self.node.manager.stop_requested:
                        raise RuntimeError("motion_not_ready")
                if not pub.get_subscription_count():
                    raise RuntimeError("servo_controller_unavailable")
                check_base(require_ready=False)
                # Carrying trash: 10% faster (2.5 -> 2.25s); empty-arm return: 60% faster (2.5 -> 1.0s)
                duration = 1.0 if returning else 2.25
                pub.publish(ServosPosition(duration=duration, position_unit="pulse", position=[
                    ServoPosition(id=i, position=float(v)) for i, v in zip(arm_ids, goals)]))
                await asyncio.sleep(duration + (0.3 if returning else 0.4))
                if returning:
                    await wait_return_ready()
                measured = await self.read_servo_positions(arm_ids)
                check_base(require_ready=False)
                if measured is None or any(abs(measured[i] - v) > 20 for i, v in zip(arm_ids, goals)):
                    raise RuntimeError("arm_position_unconfirmed")
                logger.info("deposit_arm target=%s measured=%s", xyz, measured)

            for step in plan:
                await move(*step)
            # Thin plastic read 643–647 on floor pickup. The bin sweep has a different threshold.
            feedback = await self.read_servo_positions((10,))
            held = feedback.get(10) if feedback else None
            check_base(require_ready=False)
            logger.info("deposit_before_release side=%s actual_pulse=%s", side, held)
            opened = await self.move_gripper(130)
            logger.info("deposit_released side=%s actual_pulse=%s", side, opened)
            if not 105 <= opened <= 155:
                return False, "deposit_gripper_not_open"
            if lift_step is not None:
                await move(*lift_step, returning=True)
            await move(*(beside_return_step or plan[0]), returning=True)
            await move(start, start_goals, returning=True)
            if held is None:
                return False, "deposit_grip_unconfirmed"
            if held <= 155 or held >= 655:
                return False, "deposit_grip_lost"
            return True, None
        except TransformException:
            return False, "arm_transform_unavailable"
        except asyncio.TimeoutError:
            return False, "kinematics_timeout"
        except RuntimeError as error:
            logger.warning("deposit stopped material=%s: %s", material, error)
            return False, str(error)
        finally:
            if pub is not None:
                self.node.destroy_publisher(pub)
            if fk_client is not None:
                self.node.destroy_client(fk_client)
