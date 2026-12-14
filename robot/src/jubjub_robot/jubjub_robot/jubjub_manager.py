"""JubJub v2 patrol and 4-stage trash collection manager.

4-stage collection pipeline:
  1. Discover (_select_target): pick closest stable 3D track in odom frame.
  2. Approach (_approach_target): stop patrol, move to 22 cm standoff if > 30 cm.
  3. Confirm  (_confirm_for_pick): tilt camera 12 deg down, confirm in odom frame
              within 3.5 s, with 1 short re-approach if still > 30 cm (no 30-33 cm deadzone).
  4. Pick     (handle_detection): grasp via odom->base_footprint IK, check visual
              absence, deposit, or 1 diagonal 14 cm side retry if still visible.
"""

import asyncio
import base64
import logging
import math
import os
import time
from collections import deque
from enum import Enum
from uuid import uuid4

from .patrol_policy import PatrolPolicy
from .robot_ports import BinSorterPort, InputsPort, NavigatorPort, PickPort
from .robot_types import (
    LIDAR_FAULTS,
    PAUSABLE_MOTION_FAULTS,
    EndResult,
    ImageCandidate,
    JsonObject,
    MapTrack,
    NavigationResult,
    Pose,
    Stamp,
    Waypoint,
    XY,
)
from .server_adapter import ServerAdapter

logger = logging.getLogger(__name__)

VALID_MATERIALS = frozenset({"plastic", "can", "glass", "general"})

# Measured arm IK limit is 0.300 m (0.306 m fails). Approach targets 0.22 m so
# a 5 cm Nav2 arrival error still lands inside 0.27 m <= 0.30 m.
PICK_DISTANCE_M = 0.30
APPROACH_STANDOFF_M = 0.22
MAX_TARGET_DISTANCE_M = 1.0
MAX_DETOUR_M = 3.0

TRACK_STABLE_TOLERANCE_M = 0.12
CONFIRM_MATCH_TOLERANCE_M = 0.15
CONFIRM_TIMEOUT_S = 3.5
CONFIRM_MIN_CONFIDENCE = 0.40
REOBSERVE_CANCEL_TIMEOUT_S = 2.5
FLOOR_MAX_Z_M = 0.14
HELD_DISTANCE_M = 0.22
HELD_AREA_RATIO = 2.0
GRIPPER_OPEN_PULSE = 130
FAILED_TRACK_COOLDOWN_S = 15.0
PENDING_TRACK_TTL_S = 60.0
PENDING_TRACK_MAX_DISTANCE_M = 1.2
PENDING_TRACK_MAX_ITEMS = 5
POSE_RESET_WAIT_S = 3.0
POSE_RESET_DIST_M = 0.5
HOME_EXCLUSION_RADIUS_M = 0.90
MAX_TARGET_BBOX_AREA_RATIO = 0.50
# Camera-plane estimates, not physical dimensions. Broad floor objects and
# elevated, wide objects included shoes in patrols 305/306. Allow slim bottles.
MAX_PROJECTED_AREA_M2 = 0.028
ELEVATED_TARGET_Z_M = 0.105
ELEVATED_SHORT_EDGE_M = 0.11
HOME_SORT_YAW_RAD = math.pi  # map -X (origin left) facing ArUco sorting mat


class RobotState(str, Enum):
    """Local states; two active phases map to the server's working state."""

    IDLE = "idle"
    PATROLLING = "patrolling"
    PICKING = "picking"
    RETURNING = "returning"
    PAUSED = "paused"
    ERROR = "error"
    EMPTYING = "emptying"


def to_server_state(state: RobotState) -> str:
    """Convert the manager's detailed state to a server Status.state value."""
    if state in (RobotState.PATROLLING, RobotState.PICKING):
        return "working"
    return state.value


class JubjubManager:
    """Accept server commands and run one patrol through injected robot interfaces."""

    def __init__(
        self,
        adapter: ServerAdapter,
        navigator: NavigatorPort | None = None,
        pick_executor: PickPort | None = None,
        inputs: InputsPort | None = None,
        *,
        bin_sorter: BinSorterPort | None = None,
        policy: PatrolPolicy | None = None,
        enable_2d_candidate: bool | None = None,
        enable_depth_refinement: bool | None = None,
    ) -> None:
        self.adapter = adapter
        self.policy = policy if policy is not None else PatrolPolicy.from_env()
        self.navigator = navigator
        self.pick_executor = pick_executor
        self.inputs = inputs
        self.bin_sorter = bin_sorter

        # Optional legacy paths (default OFF to avoid 5s synchronous ONNX stalls).
        self.enable_2d_candidate = (
            os.environ.get("JUBJUB_ENABLE_2D_CANDIDATE") == "1"
            if enable_2d_candidate is None
            else enable_2d_candidate
        )
        self.enable_depth_refinement = (
            os.environ.get("JUBJUB_ENABLE_DEPTH_REFINEMENT") == "1"
            if enable_depth_refinement is None
            else enable_depth_refinement
        )

        # Patrol state
        self.state = RobotState.IDLE
        self.patrol_id: int | None = None
        self.home: XY | None = None
        self.points: list[Waypoint] = []
        self.last_motion_pose: Pose | None = None
        self.stop_reason = "patrol_stop"
        self.pause_reason: str | None = None
        self.pause_deadline = 0.0
        self.paused_from: RobotState | None = None
        self.pause_action: str | None = None  # None | "pause" | "return" | "reset"
        self.pose_reset_wait_s = POSE_RESET_WAIT_S
        self.pose_reset_dist_m = POSE_RESET_DIST_M
        self.shutdown_requested = False

        # Async coordination
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        self.user_pause_event = asyncio.Event()
        self.user_resume_event = asyncio.Event()
        self.user_resume_event.set()
        self.perception_updated = asyncio.Event()
        self.patrol_task: asyncio.Task[None] | None = None
        self.event_tail: asyncio.Task[None] | None = None

        # Perception buffers
        self.latest_tracks: list[MapTrack] = []
        self.previous_track_frames: deque[list[MapTrack]] = deque(maxlen=8)
        self.image_size: tuple[int, int] | None = None
        self.camera_focal_px: tuple[float, float] | None = None
        self.latest_candidates: list[ImageCandidate] = []
        self.stable_candidates: list[ImageCandidate] = []
        self.last_image_attempt: ImageCandidate | None = None
        self.candidate_revision = 0

        # Collection state & tuning
        self.handled_tracks: set[int] = set()
        self.track_cooldowns: dict[int, float] = {}
        self.pending_tracks: dict[int, tuple[MapTrack, float]] = {}
        self.active_track_id: int | None = None
        self.max_target_distance_m = MAX_TARGET_DISTANCE_M
        self.pick_distance_m = PICK_DISTANCE_M
        self.approach_standoff_m = APPROACH_STANDOFF_M
        self.max_detour_m = MAX_DETOUR_M
        self.home_exclusion_radius_m = HOME_EXCLUSION_RADIUS_M
        self.home_sort_yaw: float | None = float(
            os.environ.get("JUBJUB_HOME_SORT_YAW", str(HOME_SORT_YAW_RAD))
        )
        self.confirm_timeout_s = CONFIRM_TIMEOUT_S
        self.cooldown_s = FAILED_TRACK_COOLDOWN_S
        self.detour_used_m = 0.0
        self.phase = "idle"
        self.phase_detail = "대기 중"

    # =========================================================================
    # Coordinate helpers (prefer odom to eliminate AMCL map-jump regressions)
    # =========================================================================

    @staticmethod
    def _has_odom_xy(track: MapTrack) -> bool:
        return (
            "odom_x" in track
            and "odom_y" in track
            and math.isfinite(track["odom_x"])
            and math.isfinite(track["odom_y"])
        )

    @staticmethod
    def _track_z(track: MapTrack) -> float:
        if "odom_z" in track and math.isfinite(track["odom_z"]):
            return track["odom_z"]
        return track["z"]

    def _robot_local_xy(self, track: MapTrack) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """Return (robot_xy, track_xy) in odom frame if available, else map frame."""
        if self.inputs is None:
            return None
        odom_pose = getattr(self.inputs, "odom_position", None)
        if self._has_odom_xy(track) and odom_pose is not None:
            return (odom_pose["x"], odom_pose["y"]), (track["odom_x"], track["odom_y"])
        pose = self.inputs.position
        if pose is None:
            return None
        return (pose["x"], pose["y"]), (track["x"], track["y"])

    def _distance_to(self, track: MapTrack) -> float | None:
        pair = self._robot_local_xy(track)
        if pair is None:
            return None
        return math.dist(pair[0], pair[1])

    @classmethod
    def _track_shift(cls, a: MapTrack, b: MapTrack) -> float:
        """Distance between two observations of a target, preferring odom frame."""
        if cls._has_odom_xy(a) and cls._has_odom_xy(b):
            return math.hypot(a["odom_x"] - b["odom_x"], a["odom_y"] - b["odom_y"])
        return math.hypot(a["x"] - b["x"], a["y"] - b["y"])

    # =========================================================================
    # Cooldown & handled-track bookkeeping
    # =========================================================================

    def _mark_cooldown(self, *track_ids: int) -> None:
        until = time.monotonic() + self.cooldown_s
        for tid in track_ids:
            self.track_cooldowns[tid] = until

    def _is_in_cooldown(self, track_id: int) -> bool:
        until = self.track_cooldowns.get(track_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            self.track_cooldowns.pop(track_id, None)
            return False
        return True

    # =========================================================================
    # Control flags, safety monitor & perception updates
    # =========================================================================

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(self, reason: str = "patrol_stop") -> None:
        if self.stop_requested:
            return
        self.stop_reason = reason
        self.stop_event.set()
        logger.info("stop_requested patrol_id=%s state=%s reason=%s", self.patrol_id, self.state.value, reason)

    def request_pause(self, reason: str) -> None:
        if not self.pause_event.is_set():
            self.pause_deadline = time.monotonic() + self.policy.recovery_timeout_s
        if self.pause_reason != reason:
            logger.warning("motion_paused patrol_id=%s reason=%s", self.patrol_id, reason)
        self.pause_reason = reason
        self.pause_event.set()

    def check_motion(self, reason: str | None, *, driving: bool) -> None:
        pose = getattr(self.inputs, "position", None)
        if pose is not None:
            self.last_motion_pose = pose
        if driving and (reason in PAUSABLE_MOTION_FAULTS or reason == "low_battery"):
            self.request_pause(reason)
        if (
            self.home is None
            or self.stop_requested
            or self.state not in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING)
            or reason == "pose_or_battery_unavailable"
        ):
            return
        voltage = getattr(self.inputs, "battery_voltage", None)
        if voltage is None or pose is None:
            return
        start, home = (pose["x"], pose["y"]), (self.home["x"], self.home["y"])
        distance = self.navigator.home_distance(start, home) if self.navigator is not None else math.dist(start, home)
        required = self.policy.required_home_voltage(distance)
        if reason == "low_battery" or voltage <= required:
            detail = f"Battery {voltage:.3f} V, home {distance:.2f} m requires {required:.3f} V"
            logger.warning("battery_return patrol_id=%s %s", self.patrol_id, detail)
            self.request_stop("low_battery")
            self.queue_error("low_battery", detail)

    def request_shutdown(self) -> None:
        self.shutdown_requested = True
        self.pause_action = "reset"
        self.request_stop()
        self.pause_event.set()
        self.user_pause_event.clear()
        self.user_resume_event.set()

    def update_tracks(self, tracks: list[MapTrack]) -> None:
        self.previous_track_frames.append(self.latest_tracks)
        self.latest_tracks = tracks
        self.perception_updated.set()

    def update_candidates(self, candidates: list[ImageCandidate]) -> None:
        previous = self.latest_candidates
        if self.last_image_attempt is not None:
            match = next((c for c in candidates if self._same_image_candidate(self.last_image_attempt, c)), None)
            if match is not None:
                self.last_image_attempt = match
        self.stable_candidates = [
            c
            for c in candidates
            if self._box_in_view(c["bbox"])
            and any(
                self._box_in_view(p["bbox"])
                and p["stamp"] != c["stamp"]
                and self._same_image_candidate(p, c)
                for p in previous
            )
        ]
        self.latest_candidates = candidates
        self.candidate_revision += 1
        self.perception_updated.set()

    @staticmethod
    def _stamp_ns(stamp: Stamp) -> int:
        return stamp["sec"] * 1_000_000_000 + stamp["nanosec"]

    def _same_image_candidate(self, prior: ImageCandidate, current: ImageCandidate) -> bool:
        age = self._stamp_ns(current["stamp"]) - self._stamp_ns(prior["stamp"])
        return (
            0 <= age <= 2_000_000_000
            and prior["class_id"] == current["class_id"]
            and self._box_overlap(prior["bbox"], current["bbox"]) >= 0.5
        )

    def _box_in_view(self, box: list[int]) -> bool:
        if self.image_size is None or len(box) != 4:
            return False
        width, height = self.image_size
        return 0 < box[0] < box[2] < width - 1 and 0 < box[1] < box[3] < height - 1

    def _observed_again(self, track: MapTrack) -> bool:
        if not self._box_in_view(track["bbox"]):
            return False
        now = self._stamp_ns(track["last_seen"])
        return any(
            prior["track_id"] == track["track_id"]
            and prior["observed"]
            and prior["material"] == track["material"]
            and 0 < now - self._stamp_ns(prior["last_seen"]) <= 2_000_000_000
            and self._box_in_view(prior["bbox"])
            and self._track_shift(prior, track) <= TRACK_STABLE_TOLERANCE_M
            and not self._is_excluded_target(prior)
            for frame in reversed(self.previous_track_frames)
            for prior in frame
        )

    @staticmethod
    def _box_overlap(a: list[int], b: list[int]) -> float:
        width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
        height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
        intersection = width * height
        area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
        area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
        return intersection / max(1, area_a + area_b - intersection)

    @classmethod
    def _box_near(cls, a: list[int], b: list[int]) -> bool:
        if cls._box_overlap(a, b) >= 0.25:
            return True
        center_a = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
        center_b = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        return math.dist(center_a, center_b) <= 1.5 * max(b[2] - b[0], b[3] - b[1])

    # =========================================================================
    # Server protocol helpers (unchanged contract)
    # =========================================================================

    def queue_event(self, kind: str, data: JsonObject) -> None:
        previous = self.event_tail

        async def deliver() -> None:
            if previous is not None:
                await previous
            await self.adapter.send_event(kind, data)

        self.event_tail = asyncio.create_task(deliver(), name=f"event:{kind}")

    def queue_error(self, code: str, detail: str) -> None:
        pose = self.inputs.position if self.inputs is not None else None
        if pose is None:
            logger.error("Cannot report %s without a measured map pose", code)
            return
        self.queue_event(
            "error",
            {
                "code": code,
                "patrol_id": self.patrol_id,
                "action": "returning",
                "position": {"x": pose["x"], "y": pose["y"]},
                "detail": detail,
            },
        )

    def status_data(self, position: Pose, battery_voltage: float) -> JsonObject:
        data = {
            "state": to_server_state(self.state),
            "patrol_id": self.patrol_id,
            "position": position,
            "battery_voltage": battery_voltage,
        }
        if os.environ.get("ROBOT_STATUS_SERVO_READY") == "1":
            data["servo_ready"] = bool(self.pick_executor and self.pick_executor.ready())
        return data

    def set_phase(self, phase: str, detail: str = "") -> None:
        self.phase = phase
        self.phase_detail = detail

    def debug_status(self) -> JsonObject:
        phase = self.phase
        detail = self.phase_detail
        if self.pause_event.is_set():
            if self.pause_reason in LIDAR_FAULTS:
                phase = "lidar_recovering"
                detail = f"라이다 복구 대기 중 ({self.pause_reason})"
            else:
                phase = "paused"
                detail = f"안전 일시정지 ({self.pause_reason or 'waiting'})"
        elif self.user_pause_event.is_set() or self.state == RobotState.PAUSED:
            phase = "paused"
            detail = "사용자 일시정지 중"
        elif self.state == RobotState.ERROR:
            phase = "error"
            detail = detail or "로봇 오류 정지"

        inputs = self.inputs
        battery = getattr(inputs, "battery_voltage", None)
        block_reason = inputs.motion_block_reason() if inputs is not None else None
        lidar_healthy = (
            None
            if inputs is None
            else bool(getattr(inputs, "lidar_healthy", True))
            and block_reason not in LIDAR_FAULTS
        )
        servo_ready = None if self.pick_executor is None else bool(self.pick_executor.ready())
        return {
            "robot_state": to_server_state(self.state),
            "phase": phase,
            "phase_detail": detail[:200],
            "telemetry": {
                "battery_voltage": round(float(battery), 3) if battery is not None else None,
                "lidar_healthy": lidar_healthy,
                "servo_ready": servo_ready,
                "motion_block_reason": block_reason,
            },
        }

    def reconcile_finished_patrol(self) -> bool:
        if (
            self.state != RobotState.ERROR
            or self.patrol_id is None
            or (self.navigator is not None and self.navigator.moving)
        ):
            return False
        logger.warning("Server already finished failed patrol_id=%s", self.patrol_id)
        self._clear_patrol(RobotState.ERROR)
        return True

    def _clear_patrol(self, state: RobotState) -> None:
        self.state = state
        self.set_phase("error" if state == RobotState.ERROR else "idle", "오류 정지" if state == RobotState.ERROR else "대기 중")
        self.patrol_id = None
        self.home = None
        self.points = []
        self.last_motion_pose = None
        self.active_track_id = None
        self.pause_reason = None
        self.paused_from = None
        self.pause_action = None
        self.pause_event.clear()
        self.user_pause_event.clear()
        self.user_resume_event.set()
        if self.inputs is not None:
            self.inputs.latest_plan = None
            reset_trail = getattr(self.inputs, "reset_trail", None)
            if callable(reset_trail):
                reset_trail(None)

    async def command_loop(self) -> None:
        while True:
            command = await self.adapter.server_commands.get()
            try:
                await self.handle_command(command)
            except Exception:
                logger.exception("Command failed; continuing to receive commands")

    async def handle_command(self, command: JsonObject) -> None:
        cmd_type = command["type"]
        prev_state = (self.state, self.paused_from, self.pause_action, self.stop_requested, self.stop_reason)
        if cmd_type == "pose_reset":
            await self.handle_pose_reset(command)
            return
        if cmd_type == "patrol_start":
            accepted, reason = await self.accept_start(command["data"])
        elif cmd_type == "patrol_stop":
            accepted, reason = await self.accept_stop(command["data"])
        elif cmd_type == "patrol_resume":
            accepted, reason = await self.accept_resume(command["data"])
        elif cmd_type == "patrol_return":
            accepted, reason = await self.accept_return(command["data"])
        else:
            accepted, reason = False, "unsupported_command"
        try:
            await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        except Exception:
            if accepted:
                if cmd_type == "patrol_start":
                    self._clear_patrol(RobotState.IDLE)
                elif cmd_type in ("patrol_stop", "patrol_resume", "patrol_return"):
                    self.state, self.paused_from, self.pause_action, was_stop, self.stop_reason = prev_state
                    if was_stop:
                        self.stop_event.set()
                    else:
                        self.stop_event.clear()
                    if self.pause_action == "pause":
                        self.user_pause_event.set()
                        self.user_resume_event.clear()
                    else:
                        self.user_pause_event.clear()
                        self.user_resume_event.set()
            raise
        logger.info(
            "command_processed type=%s message_id=%s accepted=%s reason=%s",
            cmd_type,
            command["message_id"],
            accepted,
            reason,
        )
        if accepted and cmd_type == "patrol_start":
            self.patrol_task = asyncio.create_task(self.run_patrol(), name=f"patrol:{self.patrol_id}")
            self.patrol_task.add_done_callback(self._patrol_done)

    def _patrol_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(
                "Patrol task failed; client remains running",
                exc_info=(type(error), error, error.__traceback__),
            )
            self.state = RobotState.ERROR

    async def accept_start(self, data: JsonObject) -> tuple[bool, str | None]:
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.IDLE:
            return False, "already_working"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.motion_ready():
            return False, "map_pose_lidar_or_battery_not_ready"
        try:
            patrol_id = data["patrol_id"]
            home = data["home"]
            points = data["points"]
            if type(patrol_id) is not int or patrol_id <= 0 or not isinstance(points, list):
                raise ValueError
            for point in [home, *points]:
                if not all(math.isfinite(float(point[key])) for key in ("x", "y")):
                    raise ValueError
            if len({point["seq"] for point in points}) != len(points):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return False, "invalid_patrol_route"

        self.patrol_id = patrol_id
        self.home = home
        self.points = sorted(points, key=lambda point: point["seq"])
        self.stop_reason = "patrol_stop"
        self.last_motion_pose = getattr(self.inputs, "position", None)
        self.stop_event.clear()
        self.pause_event.clear()
        self.pause_reason = None
        self.paused_from = None
        self.pause_action = None
        self.user_pause_event.clear()
        self.user_resume_event.set()
        self.handled_tracks.clear()
        self.track_cooldowns.clear()
        self.pending_tracks.clear()
        self.active_track_id = None
        self.detour_used_m = 0.0
        self.last_image_attempt = None
        self.previous_track_frames.clear()
        reset_trail = getattr(self.inputs, "reset_trail", None)
        if callable(reset_trail):
            reset_trail(patrol_id)
        self.state = RobotState.PATROLLING
        logger.info("Patrol accepted: %s", patrol_id)
        return True, None

    async def accept_stop(self, data: JsonObject) -> tuple[bool, str | None]:
        """Pause the active patrol in place (server transitions working/returning -> paused)."""
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state not in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING):
            return False, "not_working"
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        self.paused_from = (
            RobotState.RETURNING if self.state == RobotState.RETURNING else RobotState.PATROLLING
        )
        self.state = RobotState.PAUSED
        self.pause_action = "pause"
        self.user_resume_event.clear()
        self.user_pause_event.set()
        logger.info("patrol_paused patrol_id=%s from=%s", self.patrol_id, self.paused_from.value)
        return True, None

    async def accept_resume(self, data: JsonObject) -> tuple[bool, str | None]:
        """Resume a paused patrol back into working or returning."""
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.PAUSED:
            return False, "not_paused"
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.ready():
            return False, "localization_failed"
        block = self.inputs.motion_block_reason()
        if block is not None and not (block == "low_battery" and self.paused_from == RobotState.RETURNING):
            return False, "map_pose_lidar_or_battery_not_ready"
        self.state = self.paused_from or RobotState.PATROLLING
        self.paused_from = None
        self.pause_action = None
        self.user_pause_event.clear()
        self.user_resume_event.set()
        logger.info("patrol_resumed patrol_id=%s state=%s", self.patrol_id, self.state.value)
        return True, None

    async def accept_return(self, data: JsonObject) -> tuple[bool, str | None]:
        """Return to home station from a paused patrol (ends with patrol_end result=stopped)."""
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.PAUSED:
            return False, "not_paused"
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.ready():
            return False, "map_pose_lidar_or_battery_not_ready"
        block = self.inputs.motion_block_reason()
        if block is not None and block != "low_battery":
            return False, "map_pose_lidar_or_battery_not_ready"
        self.state = RobotState.RETURNING
        self.set_phase("returning", "사용자 복귀 명령")
        self.paused_from = None
        self.pause_action = "return"
        self.stop_reason = "patrol_stop"
        self.stop_event.set()
        self.user_pause_event.clear()
        self.user_resume_event.set()
        logger.info("patrol_return_requested patrol_id=%s", self.patrol_id)
        return True, None

    async def handle_pose_reset(self, command: JsonObject) -> None:
        """Publish /initialpose, wait for AMCL convergence, ACK first, then clear to IDLE."""
        data = command["data"]
        accepted = False
        reason: str | None = None
        if self.shutdown_requested:
            reason = "shutting_down"
        elif self.state in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING):
            reason = "moving"
        else:
            try:
                pos = data["position"]
                vals = []
                for k in ("x", "y", "yaw"):
                    v = pos[k]
                    if isinstance(v, bool):
                        raise ValueError
                    fv = float(v)
                    if not math.isfinite(fv):
                        raise ValueError
                    vals.append(fv)
                x, y, yaw = vals
            except (KeyError, TypeError, ValueError):
                reason = "invalid_pose"
            else:
                if self.navigator is not None and getattr(self.navigator, "moving", False):
                    await self.navigator.cancel()
                    wait_end = time.monotonic() + 1.0
                    while getattr(self.navigator, "moving", False) and time.monotonic() < wait_end:
                        await asyncio.sleep(0.05)
                    if getattr(self.navigator, "moving", False):
                        reason = "moving"
                set_initial_pose = getattr(self.inputs, "set_initial_pose", None) if self.inputs is not None else None
                if reason is None and not callable(set_initial_pose):
                    reason = "pose_reset_unavailable"
                if reason is None and self.inputs is not None and callable(set_initial_pose):
                    set_initial_pose(x, y, yaw)
                    await asyncio.sleep(min(0.2, self.pose_reset_wait_s))
                    deadline = time.monotonic() + self.pose_reset_wait_s
                    converged = False
                    while time.monotonic() < deadline:
                        if self.shutdown_requested:
                            reason = "shutting_down"
                            break
                        self.inputs.ready()
                        cur = self.inputs.position
                        if cur is not None and math.dist((cur["x"], cur["y"]), (x, y)) <= self.pose_reset_dist_m:
                            converged = True
                            break
                        await asyncio.sleep(0.1)
                    if reason is None:
                        if not converged:
                            reason = "localization_failed"
                        else:
                            if self.patrol_task is not None and not self.patrol_task.done():
                                self.pause_action = "reset"
                                self.user_pause_event.clear()
                                self.user_resume_event.set()
                                self.pause_event.set()
                                try:
                                    await asyncio.wait_for(asyncio.shield(self.patrol_task), 2.0)
                                except asyncio.TimeoutError:
                                    pass
                            accepted = True
        await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        logger.info(
            "command_processed type=pose_reset message_id=%s accepted=%s reason=%s",
            command["message_id"],
            accepted,
            reason,
        )
        if accepted:
            self._clear_patrol(RobotState.IDLE)

    # =========================================================================
    # Patrol loop & Nav2 movement wrappers
    # =========================================================================

    async def run_patrol(self) -> None:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        skipped = 0
        logger.info("patrol_started patrol_id=%s points=%s", self.patrol_id, len(self.points))
        try:
            if self.pick_executor is not None:
                await self._prepare_view(False)
            if self.inputs is not None and self.home is not None and self.patrol_id is not None:
                route = self.navigator.plan([(p["x"], p["y"]) for p in [*self.points, self.home]])
                self.inputs.latest_plan = (self.patrol_id, route)

            for point in self.points:
                if self.user_pause_event.is_set():
                    await self.user_resume_event.wait()
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if self.stop_requested:
                    break
                logger.info(
                    "waypoint_started patrol_id=%s seq=%s goal=(%s,%s)",
                    self.patrol_id,
                    point["seq"],
                    point["x"],
                    point["y"],
                )
                self.set_phase("patrolling", f"경유점 #{point['seq']} 이동 중")
                result = await self._visit_point(point)
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if result == NavigationResult.FAILED and not self.stop_requested:
                    logger.warning("waypoint_retry patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                    result = await self._visit_point(point)
                if self.shutdown_requested or self.pause_action == "reset":
                    return
                if self.stop_requested:
                    break
                if result == NavigationResult.CANCELED:
                    raise RuntimeError("Unexpected navigation cancellation")
                if result == NavigationResult.SUCCEEDED:
                    self.queue_event(
                        "point_arrived",
                        {"patrol_id": self.patrol_id, "seq": point["seq"], "result": "arrived"},
                    )
                else:
                    skipped += 1
                    self.queue_event(
                        "point_arrived",
                        {
                            "patrol_id": self.patrol_id,
                            "seq": point["seq"],
                            "result": "skipped",
                            "reason": "navigation_failed",
                        },
                    )

            if self.shutdown_requested or self.pause_action == "reset":
                return
            if self.stop_requested:
                await self.return_home("aborted" if self.stop_reason == "low_battery" else "stopped")
            elif self.points and skipped == len(self.points):
                self.queue_error("path_blocked", "All patrol points failed after retry")
                await self.return_home("aborted")
            else:
                await self.return_home("completed")
        except Exception as error:
            logger.exception("Patrol stopped patrol_id=%s", self.patrol_id)
            if not self.shutdown_requested and self.pause_action != "reset" and self.state != RobotState.ERROR:
                code = "return_failed" if self.state == RobotState.RETURNING else "device_failure"
                await self._finish_stopped(code, str(error) or type(error).__name__)

    async def return_home(self, end_result: EndResult) -> None:
        if self.shutdown_requested or self.pause_action == "reset":
            return
        if self.state != RobotState.PAUSED:
            self.state = RobotState.RETURNING
        self.set_phase("returning", "홈 복귀 중" if end_result == "completed" else f"복귀 중 ({end_result})")
        allow_return_collection = end_result == "completed" and not self.stop_requested
        logger.info(
            "return_started patrol_id=%s result=%s collection_allowed=%s",
            self.patrol_id,
            end_result,
            allow_return_collection,
        )
        if self.home is None or self.navigator is None:
            raise RuntimeError("No home point")
        home: Waypoint = {"seq": -1, "x": self.home["x"], "y": self.home["y"]}
        failures = 0
        while failures < 2 and not self.shutdown_requested and self.pause_action != "reset":
            result, target = await self._move_until_target(
                home,
                allow_collection=end_result == "completed" and not self.stop_requested,
                returning=True,
            )
            if self.shutdown_requested or self.pause_action == "reset":
                return
            if self.pause_action == "return":
                self.pause_action = None
                end_result = "stopped"
                continue
            if target is not None:
                if not self.stop_requested and not self.user_pause_event.is_set():
                    await self._approach_and_pick(target, home)
                    await self._collect_pending_targets(home)
                    logger.info("return_resumed patrol_id=%s", self.patrol_id)
                continue
            if result == NavigationResult.CANCELED:
                await self._finish_stopped("return_failed", "Home navigation canceled")
                return
            if result == NavigationResult.SUCCEEDED:
                if self.stop_requested:
                    end_result = "aborted" if self.stop_reason == "low_battery" else "stopped"
                if (
                    end_result in ("completed", "stopped")
                    and self.stop_reason != "low_battery"
                    and not self.shutdown_requested
                    and self.bin_sorter is not None
                    and self.bin_sorter.has_items()
                ):
                    self.set_phase("sorting_bins", "홈 도착 · ArUco 방향 정렬 및 분리배출 중")
                    try:
                        if self.home_sort_yaw is not None and self.navigator is not None:
                            align_res = await self.navigator.go_to(
                                home["x"], home["y"], yaw=self.home_sort_yaw
                            )
                            logger.info(
                                "home_bin_sort_align patrol_id=%s yaw=%.3f result=%s",
                                self.patrol_id,
                                self.home_sort_yaw,
                                align_res.value,
                            )
                            if align_res != NavigationResult.SUCCEEDED:
                                raise RuntimeError("home_alignment_failed")
                        if self.inputs is None or not await self.inputs.wait_stopped():
                            raise RuntimeError("home_stop_unconfirmed")
                        if (self.shutdown_requested or self.stop_reason == "low_battery"
                                or self.pause_action is not None or not self.inputs.motion_ready()):
                            raise RuntimeError("home_sort_interrupted")
                        sort_ok, sort_reason = await self.bin_sorter.empty_at_home()
                        logger.info(
                            "home_bin_sort_finished patrol_id=%s ok=%s reason=%s",
                            self.patrol_id,
                            sort_ok,
                            sort_reason,
                        )
                    except Exception:
                        logger.exception("home_bin_sort_failed patrol_id=%s", self.patrol_id)
                if self.event_tail is not None:
                    await self.event_tail
                await self.adapter.send_event("patrol_end", {"patrol_id": self.patrol_id, "result": end_result})
                self.event_tail = None
                self._clear_patrol(RobotState.IDLE)
                logger.info("Patrol ended: %s", end_result)
                return
            failures += 1
        if self.shutdown_requested or self.pause_action == "reset":
            return
        await self._finish_stopped("return_failed", "Navigation to home failed twice")

    async def _finish_stopped(self, code: str, detail: str) -> None:
        self.state = RobotState.ERROR
        if self.event_tail is not None:
            try:
                await self.event_tail
            except Exception:
                logger.exception("Earlier patrol event failed before terminal error")
        await self._report_error(code, detail, action="stopped")
        self._clear_patrol(RobotState.ERROR)

    async def _visit_point(self, point: Waypoint) -> NavigationResult:
        while not self.stop_requested and self.pause_action != "reset":
            result, target = await self._move_until_target(point)
            if self.stop_requested or self.pause_action == "reset":
                return result
            if target is None and result == NavigationResult.SUCCEEDED:
                target = self._select_target(point)
                if target is None and self.enable_2d_candidate:
                    target = self._select_image_candidate()
            if target is None:
                return result
            await self._approach_and_pick(target, point)
            await self._collect_pending_targets(point)
            if self.user_pause_event.is_set():
                await self.user_resume_event.wait()
            if self.stop_requested or self.pause_action == "reset":
                return NavigationResult.CANCELED
            logger.info("waypoint_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
        return NavigationResult.CANCELED

    async def _cancel_move(self, move_task: asyncio.Task[NavigationResult], reason: str) -> NavigationResult:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if not move_task.done():
            logger.info("move_cancel_requested patrol_id=%s reason=%s", self.patrol_id, reason)
            await self.navigator.cancel()
        try:
            result = await asyncio.wait_for(asyncio.shield(move_task), timeout=10.0)
        except asyncio.TimeoutError as error:
            raise RuntimeError("navigation_terminal_result_timeout") from error
        if self.inputs is None or not await self.inputs.wait_stopped():
            raise RuntimeError("navigation_stop_unconfirmed")
        logger.info("navigation_stop_verified reason=%s result=%s", reason, result.value)
        return result

    async def _move_until_target(
        self,
        point: Waypoint,
        *,
        allow_collection: bool = True,
        yaw: float | None = None,
        returning: bool = False,
        tracked: MapTrack | None = None,
    ) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        while not self.shutdown_requested and self.pause_action != "reset" and (returning or not self.stop_requested):
            if self.user_pause_event.is_set():
                logger.info("patrol_waiting_user_resume patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                await self.user_resume_event.wait()
            if self.shutdown_requested or self.pause_action == "reset":
                return NavigationResult.CANCELED, None
            if self.pause_action == "return":
                if returning:
                    return NavigationResult.PAUSED, None
                return NavigationResult.CANCELED, None
            inputs = self.inputs
            reason = inputs.motion_block_reason() if inputs is not None and not inputs.motion_ready() else None
            if reason is None and (returning or self.patrol_id is not None):
                if inputs is None:
                    reason = "pose_or_battery_unavailable"
                elif self.navigator is None or not self.navigator.ready():
                    reason = "navigation_not_ready"
            self.check_motion(reason, driving=True)
            if not returning and self.stop_requested:
                return NavigationResult.CANCELED, None
            if reason is not None and not self.pause_event.is_set():
                raise RuntimeError(f"Motion blocked: {reason}")
            if self.pause_event.is_set():
                remaining = self.pause_deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"{self.pause_reason} exceeded {self.policy.recovery_timeout_s:g}s recovery wait"
                    )
                if reason is not None:
                    await asyncio.sleep(min(0.1, remaining))
                    continue
                self.pause_reason = None
                self.pause_event.clear()
                logger.info("motion_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                if tracked is not None:
                    fresh = await self._observe_target(tracked, timeout=REOBSERVE_CANCEL_TIMEOUT_S, required_count=1)
                    if fresh is None:
                        return NavigationResult.FAILED, None
                    if yaw is None:
                        dist = self._distance_to(fresh)
                        pose = self.inputs.position
                        if dist is None or pose is None:
                            return NavigationResult.FAILED, None
                        if dist <= self.pick_distance_m:
                            return NavigationResult.SUCCEEDED, None
                        point = self._approach_point(point["seq"], pose, fresh)
                    else:
                        point = {
                            **point,
                            "x": point["x"] + fresh["x"] - tracked["x"],
                            "y": point["y"] + fresh["y"] - tracked["y"],
                        }
                        yaw = math.atan2(fresh["y"] - point["y"], fresh["x"] - point["x"])
                    tracked = fresh
            result, candidate = await self._move_once(point, allow_collection, yaw, returning)
            if result != NavigationResult.PAUSED:
                return result, candidate
        return NavigationResult.CANCELED, None

    async def _move_once(
        self,
        point: Waypoint,
        allow_collection: bool,
        yaw: float | None,
        returning: bool,
    ) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if self.shutdown_requested or self.pause_action == "reset" or (self.stop_requested and not returning):
            return NavigationResult.CANCELED, None
        navigation = (
            self.navigator.go_patrol(point["x"], point["y"])
            if (allow_collection or returning)
            else self.navigator.go_to(point["x"], point["y"], yaw)
        )
        move_task = asyncio.create_task(navigation, name=f"move:{self.patrol_id}:{point['seq']}")
        controls = [
            asyncio.create_task(self.pause_event.wait(), name="pause_wait"),
            asyncio.create_task(self.user_pause_event.wait(), name="user_pause_wait"),
        ]
        if not returning:
            controls.append(asyncio.create_task(self.stop_event.wait(), name="stop_wait"))
        try:
            while True:
                tracks_task = (
                    asyncio.create_task(self.perception_updated.wait(), name="perception_wait")
                    if allow_collection
                    else None
                )
                try:
                    waiters: set[asyncio.Task] = {move_task, *controls}
                    if tracks_task is not None:
                        waiters.add(tracks_task)
                    done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    if self.shutdown_requested or self.pause_action == "reset" or (self.stop_requested and not returning):
                        return await self._cancel_move(move_task, self.stop_reason), None
                    if self.user_pause_event.is_set():
                        final = await self._cancel_move(move_task, "patrol_stop_pause")
                        if final != NavigationResult.SUCCEEDED:
                            return NavigationResult.PAUSED, None
                        return final, None
                    if self.pause_event.is_set():
                        final = await self._cancel_move(move_task, self.pause_reason or "pause")
                        if final != NavigationResult.SUCCEEDED:
                            return NavigationResult.PAUSED, None
                        return final, None
                    if move_task in done:
                        if (
                            move_task.result() == NavigationResult.FAILED
                            and self.inputs is not None
                            and not self.inputs.motion_ready()
                        ):
                            reason = self.inputs.motion_block_reason()
                            if reason in PAUSABLE_MOTION_FAULTS:
                                self.request_pause(reason)
                                return NavigationResult.PAUSED, None
                        return move_task.result(), None
                    self.perception_updated.clear()
                    target = self._select_target(point)
                    if target is None and self.enable_2d_candidate:
                        target = self._select_image_candidate()
                    if target is None:
                        continue
                    result = await self._cancel_move(move_task, "collection")
                    if result == NavigationResult.CANCELED and (returning or not self.stop_requested):
                        return result, target
                    return result, None
                finally:
                    if tracks_task is not None:
                        tracks_task.cancel()
                        await asyncio.gather(tracks_task, return_exceptions=True)
        finally:
            for task in controls:
                task.cancel()
            await asyncio.gather(*controls, return_exceptions=True)
            if not move_task.done():
                try:
                    await self._cancel_move(move_task, "owner_cleanup")
                except Exception:
                    logger.exception("navigation_stop_unconfirmed; verify physical stop")
                    move_task.cancel()
                    await asyncio.gather(move_task, return_exceptions=True)
                    raise
            else:
                await asyncio.gather(move_task, return_exceptions=True)

    # =========================================================================
    # STAGE 1: Discover (_select_target)
    # =========================================================================

    def _collection_cost(self, target: MapTrack, point: Waypoint, pose: Pose, *, revisit: bool = False) -> float:
        """Charge only the detour to the base's standoff, never the arm's reach."""
        distance = self._distance_to(target)
        if not revisit and distance is not None and distance <= self.pick_distance_m:
            return 0.0
        here = (pose["x"], pose["y"])
        approach = self._approach_point(point["seq"], pose, target)
        via = (approach["x"], approach["y"])
        goal = (point["x"], point["y"])
        return max(0.0, math.dist(here, via) + math.dist(via, goal) - math.dist(here, goal))

    def _charge_approach(self, track_id: int, cost: float, before: Pose, succeeded: bool) -> None:
        # A rejected plan may have failed without moving. Cap failed attempts by
        # the out-and-back displacement, retaining the estimate if pose is lost.
        after = self.inputs.position if self.inputs is not None else None
        if not succeeded and after is not None:
            cost = min(cost, 2 * math.hypot(after["x"] - before["x"], after["y"] - before["y"]))
        self.detour_used_m += cost
        logger.info("approach_budget track_id=%s charged=%.3f used=%.3f limit=%.3f",
                    track_id, cost, self.detour_used_m, self.max_detour_m)

    def _is_excluded_target(self, track: MapTrack) -> bool:
        """Check each sighting before selection, revisit and close confirmation."""
        if not 0.0 <= self._track_z(track) <= FLOOR_MAX_Z_M:
            return True
        if self.home is not None and self.home_exclusion_radius_m > 0:
            home_dist = math.hypot(track["x"] - self.home["x"], track["y"] - self.home["y"])
            if home_dist <= self.home_exclusion_radius_m:
                return True
        bbox = track.get("bbox")
        if bbox is not None and self.image_size is not None:
            img_w, img_h = self.image_size
            if img_w > 0 and img_h > 0:
                w = max(0, bbox[2] - bbox[0])
                h = max(0, bbox[3] - bbox[1])
                if w * h / (img_w * img_h) >= MAX_TARGET_BBOX_AREA_RATIO:
                    return True
                depth = track.get("depth_m", 0.0)
                if self.camera_focal_px and math.isfinite(depth) and depth > 0:
                    fx, fy = self.camera_focal_px
                    width_m, height_m = w * depth / fx, h * depth / fy
                    if width_m * height_m >= MAX_PROJECTED_AREA_M2 or (
                        self._track_z(track) >= ELEVATED_TARGET_Z_M
                        and min(width_m, height_m) >= ELEVATED_SHORT_EDGE_M
                    ):
                        return True
        return False

    def _select_target(self, point: Waypoint) -> MapTrack | None:
        """Select the CLOSEST stable 3D floor track within reach and detour budget."""
        inputs = self.inputs
        if (
            self.stop_requested
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or inputs is None
            or not inputs.ready()
            or inputs.position is None
            or inputs.jpeg is None
            or time.monotonic() - inputs.jpeg_received_at > 5
            or time.monotonic() - inputs.tracks_received_at > 5
        ):
            return None
        pose = inputs.position
        candidates: list[tuple[float, float, MapTrack]] = []
        for track in self.latest_tracks:
            tid = track["track_id"]
            if (
                not track["observed"]
                or not inputs.is_track_fresh(track["last_seen"])
                or tid in self.handled_tracks
                or self._is_in_cooldown(tid)
                or not self._observed_again(track)
                or track["material"] not in VALID_MATERIALS
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))
                or self._is_excluded_target(track)
            ):
                continue
            distance = self._distance_to(track)
            if distance is None:
                continue
            cost = self._collection_cost(track, point, pose)
            if distance <= self.max_target_distance_m and self.detour_used_m + cost <= self.max_detour_m:
                candidates.append((distance, cost, track))
        if not candidates:
            return None
        distance, cost, track = min(candidates, key=lambda item: (item[0], item[1], item[2]["track_id"]))
        self.pending_tracks.pop(track["track_id"], None)
        others = [item[2] for item in candidates if item[2]["track_id"] != track["track_id"]]
        if others:
            self._remember_pending_tracks(others)
        logger.info(
            "target_selected stage=1 patrol_id=%s seq=%s track_id=%s material=%s distance=%.3f detour=%.3f",
            self.patrol_id,
            point["seq"],
            track["track_id"],
            track["material"],
            distance,
            cost,
        )
        return track

    def _remember_pending_tracks(self, tracks: list[MapTrack]) -> None:
        """Cache unselected stable tracks seen alongside the active target."""
        now = time.monotonic()
        for tid in list(self.pending_tracks):
            _, saved_at = self.pending_tracks[tid]
            if tid in self.handled_tracks or now - saved_at > PENDING_TRACK_TTL_S:
                self.pending_tracks.pop(tid, None)
        for track in tracks:
            tid = track["track_id"]
            if tid not in self.handled_tracks:
                self.pending_tracks[tid] = (dict(track), now)
        while len(self.pending_tracks) > PENDING_TRACK_MAX_ITEMS:
            oldest_tid = min(self.pending_tracks, key=lambda k: self.pending_tracks[k][1])
            self.pending_tracks.pop(oldest_tid, None)

    def _cache_visible_neighbors(self, active: MapTrack) -> None:
        """Cache other stable floor tracks visible during Stage 2/3 approach & confirmation."""
        inputs = self.inputs
        if inputs is None or not inputs.ready() or inputs.position is None:
            return
        neighbors: list[MapTrack] = []
        for track in self.latest_tracks:
            tid = track["track_id"]
            if (
                tid == active["track_id"]
                or not track["observed"]
                or not inputs.is_track_fresh(track["last_seen"])
                or tid in self.handled_tracks
                or self._is_in_cooldown(tid)
                or not self._observed_again(track)
                or track["material"] not in VALID_MATERIALS
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))
                or self._is_excluded_target(track)
            ):
                continue
            if self._track_shift(track, active) <= CONFIRM_MATCH_TOLERANCE_M:
                continue
            dist = self._distance_to(track)
            if dist is not None and dist <= PENDING_TRACK_MAX_DISTANCE_M:
                neighbors.append(track)
        if neighbors:
            self._remember_pending_tracks(neighbors)
            logger.info(
                "pending_neighbors_cached active_track=%s cached=%s",
                active["track_id"],
                [t["track_id"] for t in neighbors],
            )

    def _pop_pending_target(self, point: Waypoint) -> MapTrack | None:
        """Pop the closest valid remembered track within TTL, distance, and detour budget."""
        inputs = self.inputs
        if (
            self.stop_requested
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or inputs is None
            or not inputs.ready()
            or inputs.position is None
            or not self.pending_tracks
        ):
            return None
        now = time.monotonic()
        pose = inputs.position
        valid: list[tuple[float, float, int, MapTrack]] = []
        for tid, (track, saved_at) in list(self.pending_tracks.items()):
            if tid in self.handled_tracks or now - saved_at > PENDING_TRACK_TTL_S:
                self.pending_tracks.pop(tid, None)
                continue
            if self._is_in_cooldown(tid) or self._is_excluded_target(track):
                continue
            dist = self._distance_to(track)
            if dist is None or dist > PENDING_TRACK_MAX_DISTANCE_M:
                continue
            cost = self._collection_cost(track, point, pose, revisit=True)
            if self.detour_used_m + cost <= self.max_detour_m:
                valid.append((dist, cost, tid, track))
        if not valid:
            return None
        dist, cost, tid, track = min(valid, key=lambda item: (item[0], item[1], item[2]))
        self.pending_tracks.pop(tid, None)
        logger.info(
            "pending_target_selected patrol_id=%s seq=%s track_id=%s material=%s distance=%.3f detour=%.3f",
            self.patrol_id,
            point["seq"],
            tid,
            track["material"],
            dist,
            cost,
        )
        return track

    async def _collect_pending_targets(self, point: Waypoint) -> None:
        """Revisit recently remembered tracks that fell out of FOV while picking another target."""
        for _ in range(PENDING_TRACK_MAX_ITEMS):
            if self.stop_requested or self.user_pause_event.is_set() or self.pause_action is not None:
                return
            # Recheck before resuming Nav2. A neighbor can exit the view as soon as we turn.
            live = self._select_target(point)
            if live is not None:
                await self._approach_and_pick(live, point)
                if live["track_id"] not in self.handled_tracks:
                    self._mark_cooldown(live["track_id"])
                continue
            cached = self._pop_pending_target(point)
            if cached is None:
                return
            await self._approach_cached_and_pick(cached, point)

    async def _approach_cached_and_pick(self, cached: MapTrack, point: Waypoint) -> None:
        """Approach a remembered coordinate facing it, visually re-confirm, then pick."""
        inputs = self.inputs
        if (
            self.stop_requested
            or inputs is None
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or not inputs.ready()
            or inputs.position is None
        ):
            return
        pose = inputs.position.copy()
        cost = self._collection_cost(cached, point, pose, revisit=True)
        if self.detour_used_m + cost > self.max_detour_m:
            return
        self.active_track_id = cached["track_id"]
        try:
            goal = self._approach_point(point["seq"], pose, cached)
            if not self._approach_allowed(goal, cached["track_id"]):
                self._mark_cooldown(cached["track_id"])
                return
            yaw = math.atan2(cached["y"] - goal["y"], cached["x"] - goal["x"])
            dist = self._distance_to(cached) or 0.0
            logger.info(
                "pending_approach_started patrol_id=%s track_id=%s dist=%.3f goal=(%.3f,%.3f) yaw=%.3f",
                self.patrol_id,
                cached["track_id"],
                dist,
                goal["x"],
                goal["y"],
                yaw,
            )
            result, _ = await self._move_until_target(
                goal, allow_collection=False, yaw=yaw, tracked=cached
            )
            self._charge_approach(cached["track_id"], cost, pose, result == NavigationResult.SUCCEEDED)
            if result == NavigationResult.CANCELED and not self.stop_requested and self.pause_action != "reset":
                raise RuntimeError("Pending approach unexpectedly canceled")
            if result != NavigationResult.SUCCEEDED or self.stop_requested or self.pause_action == "reset":
                logger.warning("pending_approach_ended track_id=%s result=%s", cached["track_id"], result.value)
                self._mark_cooldown(cached["track_id"])
                return

            confirmed = await self._confirm_for_pick(cached, point["seq"])
            if confirmed is None or self.stop_requested:
                # Target was not physically seen at remembered coordinates -> mark handled, never blind-pick.
                logger.info("pending_target_absent_on_revisit track_id=%s", cached["track_id"])
                self.handled_tracks.add(cached["track_id"])
                return
            await self.handle_detection(confirmed)
        finally:
            self.active_track_id = None
            if not self.stop_requested:
                await self._prepare_view(False)

    def _select_image_candidate(self) -> ImageCandidate | None:
        inputs = self.inputs
        if (
            not self.enable_2d_candidate
            or self.stop_requested
            or inputs is None
            or not inputs.ready()
            or self.pick_executor is None
            or not self.pick_executor.ready()
        ):
            return None
        candidates = [
            c
            for c in self.stable_candidates
            if not c["has_depth"]
            and c["confidence"] >= 0.6
            and c["class_name"] in VALID_MATERIALS
            and inputs.is_track_fresh(c["stamp"])
        ]
        if len(candidates) != 1:
            return None
        if self.last_image_attempt is not None and self._same_image_candidate(self.last_image_attempt, candidates[0]):
            return None
        return candidates[0]

    # =========================================================================
    # STAGE 2: Approach (_approach_target) & STAGE 3: Confirm (_confirm_for_pick)
    # =========================================================================

    def _approach_point(self, seq: int, pose: Pose, target: MapTrack) -> Waypoint:
        dx, dy = target["x"] - pose["x"], target["y"] - pose["y"]
        dist = math.hypot(dx, dy)
        if dist <= self.approach_standoff_m:
            return {"seq": seq, "x": pose["x"], "y": pose["y"]}
        scale = 1.0 - self.approach_standoff_m / dist
        return {"seq": seq, "x": pose["x"] + dx * scale, "y": pose["y"] + dy * scale}

    async def refine_target(self, track: MapTrack) -> MapTrack | None:
        """Optional depth-model fallback (disabled by default to avoid 5s YOLO stall)."""
        inputs = self.inputs
        if inputs is None or not inputs.is_track_fresh(track["last_seen"]):
            return None
        if not self.enable_depth_refinement or track["depth_sample_ratio"] >= 0.65:
            return track
        candidate = inputs.candidate_for_track(track)
        refined = await inputs.refine_candidate(candidate) if candidate is not None else None
        if refined is None or math.dist((track["x"], track["y"]), (refined["x"], refined["y"])) > 0.15:
            return track
        logger.info(
            "depth_refined track_id=%s ratio=%.2f sensor=%.3f corrected=%.3f",
            track["track_id"],
            track["depth_sample_ratio"],
            track["depth_m"],
            refined["depth_m"],
        )
        return {**track, "x": refined["x"], "y": refined["y"], "z": refined["z"], "depth_m": refined["depth_m"]}

    async def _approach_and_pick(self, target: MapTrack | ImageCandidate, point: Waypoint) -> None:
        """Run the 4-stage pipeline: Approach -> Confirm (odom) -> Pick -> Restore."""
        inputs = self.inputs
        if (
            self.stop_requested
            or inputs is None
            or self.pick_executor is None
            or not self.pick_executor.ready()
            or not inputs.ready()
            or inputs.position is None
        ):
            return

        if "stamp" in target:
            # Legacy 2D image candidate path (only active if JUBJUB_ENABLE_2D_CANDIDATE=1)
            self.last_image_attempt = target
            current = await inputs.refine_candidate(target)
            if current is None:
                logger.info("stage2_skip reason=2d_refinement_failed")
                return
        else:
            current = next((t for t in self.latest_tracks if t["track_id"] == target["track_id"]), None)
            if (
                (current is None or not current["observed"] or not inputs.is_track_fresh(current["last_seen"])
                 or self._track_shift(current, target) > CONFIRM_MATCH_TOLERANCE_M)
                and inputs.motion_ready()
                and not self.stop_requested
            ):
                logger.info("stage2_reobserving_after_stop track_id=%s", target["track_id"])
                current = await self._observe_target(target, timeout=REOBSERVE_CANCEL_TIMEOUT_S, required_count=1)
            if current is None:
                logger.info("stage2_skip reason=target_lost_after_stop track_id=%s", target["track_id"])
                self._cache_visible_neighbors(target)
                self._mark_cooldown(target["track_id"])
                return

        if (
            not current["observed"]
            or not inputs.is_track_fresh(current["last_seen"])
            or current["material"] not in VALID_MATERIALS
            or not 0.5 <= current["confidence"] <= 1.0
            or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
            or self._is_excluded_target(current)
            or ("stamp" not in target and self._track_shift(current, target) > CONFIRM_MATCH_TOLERANCE_M)
        ):
            logger.info("stage2_skip reason=invalid_track track_id=%s", current["track_id"])
            self._mark_cooldown(current["track_id"])
            return

        pose = inputs.position
        distance = self._distance_to(current)
        if pose is None or distance is None:
            return
        cost = self._collection_cost(current, point, pose)
        if distance > self.max_target_distance_m or self.detour_used_m + cost > self.max_detour_m:
            logger.info(
                "stage2_skip reason=budget_exceeded track_id=%s dist=%.3f detour=%.3f",
                current["track_id"],
                distance,
                cost,
            )
            self._mark_cooldown(current["track_id"])
            return

        before = pose.copy()
        self.active_track_id = current["track_id"]
        try:
            # Stage 2: Approach to 22 cm standoff if farther than 30 cm
            if distance > self.pick_distance_m:
                ok = await self._approach_target(current, point["seq"], label="approach")
                self._charge_approach(current["track_id"], cost, before, ok)
                if not ok:
                    self._mark_cooldown(current["track_id"])
                    return

            if self.stop_requested:
                return
            self._cache_visible_neighbors(current)

            # Stage 3: Tilt camera 12 deg down, confirm in odom frame (+ 1 short re-approach if > 30 cm)
            confirmed = await self._confirm_for_pick(current, point["seq"])
            if confirmed is None or self.stop_requested:
                self._mark_cooldown(current["track_id"])
                return
            self._cache_visible_neighbors(confirmed)

            # Stage 4: Pick, verify visual absence, deposit (or 1 diagonal side retry)
            await self.handle_detection(confirmed)
        finally:
            self.active_track_id = None
            if not self.stop_requested:
                await self._prepare_view(False)

    def _approach_allowed(self, goal: Waypoint, track_id: int) -> bool:
        check = getattr(self.navigator, "approach_allowed", None)
        if check is not None and not check(goal["x"], goal["y"]):
            logger.info("approach_skip reason=blocked_goal track_id=%s goal=(%.3f,%.3f)",
                        track_id, goal["x"], goal["y"])
            return False
        return True

    async def _approach_target(self, target: MapTrack, seq: int, *, label: str) -> bool:
        inputs = self.inputs
        if inputs is None or inputs.position is None or not inputs.motion_ready():
            logger.info("%s_skip reason=motion_not_ready track_id=%s", label, target["track_id"])
            return False
        goal = self._approach_point(seq, inputs.position, target)
        if not self._approach_allowed(goal, target["track_id"]):
            return False
        dist = self._distance_to(target) or 0.0
        logger.info(
            "%s_started patrol_id=%s track_id=%s dist=%.3f goal=(%.3f,%.3f)",
            label,
            self.patrol_id,
            target["track_id"],
            dist,
            goal["x"],
            goal["y"],
        )
        self.set_phase("approaching", f"쓰레기 접근 중 (track={target['track_id']})")
        result, _ = await self._move_until_target(goal, allow_collection=False, tracked=target)
        if result == NavigationResult.CANCELED and not self.stop_requested:
            raise RuntimeError("Approach unexpectedly canceled")
        if result != NavigationResult.SUCCEEDED or self.stop_requested:
            logger.warning("approach_ended stage=%s track_id=%s result=%s", label, target["track_id"], result.value)
            return False
        return True

    async def _confirm_for_pick(self, target: MapTrack, seq: int) -> MapTrack | None:
        """Tilt camera down, confirm target in odom frame, allow 1 short re-approach if > 30 cm."""
        self.set_phase("confirming", f"정지 재확인 중 (track={target['track_id']})")
        await self._prepare_view(True)
        observed = await self._observe_target(
            target,
            timeout=self.confirm_timeout_s,
            required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE,
            allow_material_change=True,
        )
        if observed is None or self.stop_requested:
            logger.info("target_confirmation_failed stage=3 reason=timeout track_id=%s", target["track_id"])
            return None

        dist = self._distance_to(observed)
        if dist is None:
            return None
        if dist <= self.pick_distance_m:
            logger.info(
                "stage3_confirm_ok track_id=%s dist=%.3f reapproached=False",
                observed["track_id"],
                dist,
            )
            return observed

        # Distance > 30 cm (e.g. 30.1-33 cm deadzone in v1): do ONE short re-approach to 22 cm!
        if dist > self.max_target_distance_m or self.inputs is None or self.inputs.position is None:
            logger.info(
                "target_confirmation_failed stage=3 reason=too_far_to_reapproach track_id=%s dist=%.3f",
                observed["track_id"],
                dist,
            )
            return None

        travel = max(0.0, dist - self.approach_standoff_m)
        if self.detour_used_m + travel > self.max_detour_m:
            logger.info(
                "target_confirmation_failed stage=3 reason=detour_budget_exhausted track_id=%s dist=%.3f "
                "needed=%.3f remaining=%.3f",
                observed["track_id"],
                dist,
                travel,
                self.max_detour_m - self.detour_used_m,
            )
            return None

        logger.info(
            "approach_correction_started stage=3 track_id=%s dist=%.3f standoff=%.2f",
            observed["track_id"],
            dist,
            self.approach_standoff_m,
        )
        before = self.inputs.position.copy()
        await self._prepare_view(False)
        ok = await self._approach_target(observed, seq, label="approach_correction")
        self._charge_approach(observed["track_id"], travel, before, ok)
        if not ok or self.stop_requested:
            return None

        await self._prepare_view(True)
        final = await self._observe_target(
            observed,
            timeout=self.confirm_timeout_s,
            required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE,
            allow_material_change=True,
        )
        if final is None or self.stop_requested:
            logger.info("target_confirmation_failed stage=3 reason=reobserve_timeout track_id=%s", observed["track_id"])
            return None

        final_dist = self._distance_to(final)
        if final_dist is None or final_dist > self.pick_distance_m:
            logger.info(
                "target_confirmation_failed stage=3 reason=still_too_far track_id=%s before=%.3f after=%s",
                final["track_id"],
                dist,
                f"{final_dist:.3f}" if final_dist is not None else "None",
            )
            return None

        logger.info(
            "stage3_confirm_ok track_id=%s before=%.3f after=%.3f reapproached=True",
            final["track_id"],
            dist,
            final_dist,
        )
        return final

    async def _observe_target(
        self,
        reference: MapTrack,
        *,
        timeout: float = CONFIRM_TIMEOUT_S,
        required_count: int = 2,
        min_confidence: float = 0.5,
        allow_material_change: bool = False,
    ) -> MapTrack | None:
        """Wait for fresh observations of the same object in odom frame.

        Matches same track_id first; if tracker reassigned the ID, accepts a
        nearby track within CONFIRM_MATCH_TOLERANCE_M in odom frame. When
        allow_material_change is enabled (Stage 3), permits material flips under
        close-up glare and keeps the material from the higher-confidence sighting.
        """
        if self.inputs is None:
            return None
        last_stamp = self._stamp_ns(reference["last_seen"])
        for track in self.latest_tracks:
            if track["track_id"] == reference["track_id"]:
                last_stamp = max(last_stamp, self._stamp_ns(track["last_seen"]))

        matched_id: int | None = None
        count = 0
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline and not self.stop_requested:
            if self.inputs.ready():
                valid: list[MapTrack] = []
                for track in self.latest_tracks:
                    if not track["observed"] or not self.inputs.is_track_fresh(track["last_seen"]):
                        continue
                    if not min_confidence <= track["confidence"] <= 1.0:
                        continue
                    if allow_material_change:
                        if track["material"] not in VALID_MATERIALS:
                            continue
                    elif track["material"] != reference["material"]:
                        continue
                    if not all(math.isfinite(track[k]) for k in ("x", "y", "z")):
                        continue
                    if self._is_excluded_target(track) or self._track_shift(track, reference) > CONFIRM_MATCH_TOLERANCE_M:
                        continue
                    if self._stamp_ns(track["last_seen"]) <= last_stamp:
                        continue
                    valid.append(track)

                # Same ID still needs a consistent odom position (shoe -> desk leg in patrol 305).
                chosen = next((t for t in valid if t["track_id"] == reference["track_id"]), None)
                if chosen is None and valid:
                    chosen = min(valid, key=lambda t: self._track_shift(t, reference))

                if chosen is not None:
                    stamp = self._stamp_ns(chosen["last_seen"])
                    if chosen["track_id"] == matched_id:
                        count += 1
                    else:
                        matched_id = chosen["track_id"]
                        count = 1
                    last_stamp = stamp
                    if count >= required_count:
                        if allow_material_change and chosen["material"] != reference["material"]:
                            kept = (
                                reference["material"]
                                if reference["confidence"] > chosen["confidence"]
                                else chosen["material"]
                            )
                            logger.info(
                                "stage3_material_resolved track_id=%s ref=%s(%.2f) obs=%s(%.2f) kept=%s",
                                chosen["track_id"],
                                reference["material"],
                                reference["confidence"],
                                chosen["material"],
                                chosen["confidence"],
                                kept,
                            )
                            chosen = {**chosen, "material": kept, "material_changed": True}
                        elif reference.get("material_changed"):
                            chosen = {**chosen, "material_changed": True}
                        return chosen
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.perception_updated.clear()
            try:
                await asyncio.wait_for(self.perception_updated.wait(), timeout=min(0.05, remaining))
            except asyncio.TimeoutError:
                pass

        logger.info(
            "target_confirmation_timeout track_id=%s count=%s/%s latest=%s",
            reference["track_id"],
            count,
            required_count,
            [
                (
                    t["track_id"],
                    t["material"],
                    round(t["confidence"], 2),
                    round(self._distance_to(t) or -1.0, 3),
                )
                for t in self.latest_tracks[:5]
            ],
        )
        return None

    # =========================================================================
    # STAGE 4: Pick, visual check, deposit & diagonal side retry (maintained)
    # =========================================================================

    async def _side_retry_target(self, target: MapTrack) -> MapTrack | None:
        """Move diagonally 14 cm once, face the target, then observe in odom frame."""
        inputs = self.inputs
        if (
            inputs is None
            or self.navigator is None
            or not inputs.motion_ready()
            or inputs.position is None
            or self.pick_executor is None
            or self.stop_requested
        ):
            return None
        if not await self.pick_executor.verify_servos():
            return None
        pose = inputs.position.copy()
        forward = (math.cos(pose["yaw"]), math.sin(pose["yaw"]))
        left = (-forward[1], forward[0])
        relative = (target["x"] - pose["x"], target["y"] - pose["y"])
        target_side = relative[0] * left[0] + relative[1] * left[1]
        goal = None
        for side in ((-1, 1) if target_side >= 0 else (1, -1)):
            candidate = (
                pose["x"] + 0.04 * forward[0] + side * 0.14 * left[0],
                pose["y"] + 0.04 * forward[1] + side * 0.14 * left[1],
            )
            if 0.20 <= math.dist(candidate, (target["x"], target["y"])) <= self.pick_distance_m:
                waypoint: Waypoint = {"seq": -1, "x": candidate[0], "y": candidate[1]}
                if not self._approach_allowed(waypoint, target["track_id"]):
                    continue
                goal = candidate
                break
        if goal is None or self.detour_used_m + math.dist(goal, (pose["x"], pose["y"])) > self.max_detour_m:
            return None
        yaw = math.atan2(target["y"] - goal[1], target["x"] - goal[0])
        self.set_phase("side_retry", f"대각선 재시도 중 (track={target['track_id']})")
        logger.info("pick_side_retry_goal track_id=%s goal=(%.3f,%.3f) yaw=%.3f", target["track_id"], *goal, yaw)
        await self._prepare_view(False)
        result, _ = await self._move_until_target(
            {"seq": -1, "x": goal[0], "y": goal[1]},
            allow_collection=False,
            yaw=yaw,
            tracked=target,
        )
        inputs.ready()
        actual = inputs.position
        moved = math.dist((pose["x"], pose["y"]), (actual["x"], actual["y"])) if actual is not None else 0.0
        self.detour_used_m += moved
        if (
            result != NavigationResult.SUCCEEDED
            or actual is None
            or moved < 0.05
            or not inputs.motion_ready()
            or not 0.20 <= math.dist((actual["x"], actual["y"]), (target["x"], target["y"])) <= self.pick_distance_m
            or abs(math.remainder(actual["yaw"] - yaw, 2 * math.pi)) > math.radians(20)
        ):
            logger.info("pick_side_retry_not_ready track_id=%s result=%s moved=%.3f", target["track_id"], result.value, moved)
            return None
        await self._prepare_view(True)
        observed = await self._observe_target(
            target,
            timeout=self.confirm_timeout_s,
            required_count=2,
            min_confidence=CONFIRM_MIN_CONFIDENCE,
            allow_material_change=True,
        )
        if observed is None or not inputs.motion_ready():
            return None
        dist = self._distance_to(observed)
        if dist is None or not 0.20 <= dist <= self.pick_distance_m:
            return None
        return observed

    @staticmethod
    def _box_area(box: list[int]) -> int:
        return max(0, box[2] - box[0]) * max(0, box[3] - box[1])

    def _in_gripper_zone(self, box: list[int]) -> bool:
        """True when a box sits in the center gripper band (excluding left/right bins)."""
        if self.image_size is None:
            return True
        width, _ = self.image_size
        cx = (box[0] + box[2]) / 2.0
        return width * 0.25 <= cx <= width * 0.75

    def _looks_held_bbox(self, candidate_box: list[int], target_box: list[int]) -> bool:
        """True when a post-pick box looks enlarged/close-up in front of the center gripper."""
        if not self._in_gripper_zone(candidate_box):
            return False
        if self.image_size is not None and candidate_box[3] >= self.image_size[1] - 12:
            return True
        target_area = max(1, self._box_area(target_box))
        return self._box_area(candidate_box) >= target_area * HELD_AREA_RATIO

    async def _open_gripper_safe(self) -> None:
        """Release the gripper when a pick does not proceed to deposit."""
        move_gripper = getattr(self.pick_executor, "move_gripper", None)
        if move_gripper is None or self.stop_requested:
            return
        try:
            actual = await move_gripper(GRIPPER_OPEN_PULSE)
            logger.info("gripper_released_after_failed_pick actual=%s", actual)
        except Exception as error:
            logger.warning("gripper_release_failed: %s", error)

    async def _pick_visual_status(self, target: MapTrack) -> str:
        """Distinguish absent, held-in-gripper (<0.22m), and remaining floor target."""
        revision = self.candidate_revision
        absent = 0
        present_frames = 0
        held_frames = 0
        recent_floor: deque[bool] = deque(maxlen=5)
        refine_used = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not self.stop_requested:
            if self.candidate_revision != revision:
                revision = self.candidate_revision
                matches = [
                    c
                    for c in self.latest_candidates
                    if c["class_id"] == target["class_id"]
                    and c["confidence"] >= 0.5
                    and (
                        self._box_near(c["bbox"], target["bbox"])
                        or self._looks_held_bbox(c["bbox"], target["bbox"])
                    )
                ]
                present = False
                held = False
                for candidate in matches:
                    has_depth = candidate.get("has_depth")
                    depth_m = candidate.get("depth_m", 0.0)
                    if has_depth is True and depth_m > 0.0:
                        if depth_m < HELD_DISTANCE_M and self._in_gripper_zone(candidate["bbox"]):
                            held = True
                        elif depth_m >= HELD_DISTANCE_M and self._box_near(candidate["bbox"], target["bbox"]):
                            present = True
                    elif has_depth is False:
                        refined = None
                        if not refine_used and self.inputs is not None:
                            refine_used = True
                            refined = await self.inputs.refine_candidate(candidate)
                        if refined is not None and math.isfinite(refined["depth_m"]) and refined["depth_m"] > 0.0:
                            logger.info(
                                "pick_visual_refined track_id=%s depth_m=%.3f",
                                target["track_id"],
                                refined["depth_m"],
                            )
                            if refined["depth_m"] < HELD_DISTANCE_M and self._in_gripper_zone(candidate["bbox"]):
                                return "held"
                            if refined["depth_m"] >= HELD_DISTANCE_M and self._box_near(candidate["bbox"], target["bbox"]):
                                present = True
                        elif (
                            self._looks_held_bbox(candidate["bbox"], target["bbox"])
                            and candidate.get("depth_sample_ratio", 0.0) < 0.05
                        ):
                            held = True
                        elif self._box_near(candidate["bbox"], target["bbox"]):
                            present = True
                    else:
                        if self._box_near(candidate["bbox"], target["bbox"]):
                            present = True

                # Require a full window free of gripper evidence for the fallback.
                if held:
                    recent_floor.clear()
                else:
                    recent_floor.append(present)

                if held and not present:
                    held_frames += 1
                    absent = 0
                    present_frames = 0
                elif present:
                    present_frames += 1
                    absent = 0
                    held_frames = 0
                else:
                    absent += 1
                    present_frames = 0
                    held_frames = 0

                logger.info(
                    "pick_visual_check track_id=%s present=%s held=%s present_frames=%s held_frames=%s absent_frames=%s",
                    target["track_id"],
                    present,
                    held,
                    present_frames,
                    held_frames,
                    absent,
                )
                if held_frames >= 2:
                    return "held"
                if absent >= 2:
                    return "absent"
            await asyncio.sleep(0.05)
        if self.stop_requested:
            return "unknown"
        if held_frames >= 1 and present_frames == 0:
            return "held"
        if present_frames >= 2:
            return "present"
        # A single confidence dip just before timeout can break a long streak.
        if present_frames == 1 and len(recent_floor) == 5 and sum(recent_floor) >= 4:
            logger.info("pick_visual_floor_consensus track_id=%s present=4/5", target["track_id"])
            return "present"
        return "unknown"

    async def handle_detection(
        self,
        detection: MapTrack,
        image_candidate: ImageCandidate | None = None,
    ) -> None:
        """Report detection, pick using confirmed odom target, deposit, and report pick_result."""
        if self.inputs is None or self.pick_executor is None or self.inputs.jpeg is None:
            return
        detection_id = str(uuid4())
        logger.info(
            "pick_started stage=4 patrol_id=%s track_id=%s detection_id=%s",
            self.patrol_id,
            detection["track_id"],
            detection_id,
        )
        detection_event = {
            "detection_id": detection_id,
            "patrol_id": self.patrol_id,
            "material": detection["material"],
            "confidence": detection["confidence"],
            "position": {"x": detection["x"], "y": detection["y"]},
            "image": base64.b64encode(self.inputs.jpeg).decode("ascii"),
        }
        detection_saved = asyncio.create_task(
            self.adapter.send_event("detection", detection_event),
            name=f"detection:{detection_id}",
        )
        previous_state = self.state
        if previous_state != RobotState.RETURNING:
            self.state = RobotState.PICKING
        self.set_phase("picking", f"수거 진행 중 ({detection['material']}, track={detection['track_id']})")
        try:
            current: MapTrack | None = detection
            if self.enable_depth_refinement and current is not None:
                current = await self.refine_target(current)

            dist = self._distance_to(current) if current is not None else None
            if (
                self.stop_requested
                or current is None
                or not current["observed"]
                or not self.inputs.is_track_fresh(current["last_seen"])
                or not self.inputs.ready()
                or not self.pick_executor.ready()
                or current["material"] != detection["material"]
                or not CONFIRM_MIN_CONFIDENCE <= current["confidence"] <= 1.0
                or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
                or dist is None
                or dist > self.pick_distance_m
            ):
                success, reason = False, "target_not_ready"
                self._mark_cooldown(detection["track_id"])
            else:
                success, reason = False, "pick_failed"
                attempted_ids = {detection["track_id"], current["track_id"]}
                for attempt in range(2):
                    if self._is_excluded_target(current):
                        logger.info("pick_skip reason=excluded_target track_id=%s", current["track_id"])
                        success, reason = False, "target_not_ready"
                        break
                    grasp = await self.inputs.grasp_point(current)
                    pick_target = current
                    axis_angle = None
                    if grasp is not None:
                        position, axis_angle, width = grasp
                        pick_target = {**current, **position}
                        logger.info(
                            "grasp_surface track_id=%s point=(%.3f,%.3f,%.3f) width_m=%.3f axis_map_deg=%.1f",
                            current["track_id"],
                            position["x"],
                            position["y"],
                            position["z"],
                            width,
                            math.degrees(axis_angle) % 180,
                        )
                    elif current.get("material_changed"):
                        # #306: glass -> can on a slipper. Never blind-pick the box
                        # centre when both classification and grasp geometry disagree.
                        logger.info("pick_skip reason=material_change_no_grasp_surface track_id=%s",
                                    current["track_id"])
                        success, reason = False, "material_change_no_grasp_surface"
                        break
                    else:
                        logger.info("grasp_surface_fallback track_id=%s target=track_center", current["track_id"])

                    success, reason = await self.pick_executor.pick(pick_target, grasp_axis_map=axis_angle)
                    if not success:
                        break
                    visual_status = await self._pick_visual_status(current)
                    if visual_status in ("absent", "held"):
                        logger.info("pick_visual_confirmed track_id=%s status=%s", current["track_id"], visual_status)
                        success, reason = await self.pick_executor.deposit(current["material"])
                        if success:
                            self.handled_tracks.update(attempted_ids)
                            if self.bin_sorter is not None:
                                self.bin_sorter.record(current["material"])
                        break

                    logger.info("pick_visual_failed track_id=%s status=%s", current["track_id"], visual_status)
                    await self._open_gripper_safe()
                    success, reason = False, "visual_confirmation_failed"
                    if attempt or visual_status != "present" or self.stop_requested:
                        self.handled_tracks.update(attempted_ids)
                        break

                    retry = await self._side_retry_target(current)
                    if retry is None:
                        self.handled_tracks.update(attempted_ids)
                        break
                    current = retry
                    attempted_ids.add(current["track_id"])
                    logger.info("pick_side_retry_started track_id=%s attempt=%s", current["track_id"], attempt + 2)

                if not success and not (attempted_ids & self.handled_tracks):
                    self._mark_cooldown(*attempted_ids)

            result: JsonObject = {
                "detection_id": detection_id,
                "patrol_id": self.patrol_id,
                "result": "collected" if success else "failed",
            }
            if not success:
                result["reason"] = (reason or "pick_failed")[:1000]
            logger.info("pick_result_ready detection_id=%s result=%s reason=%s", detection_id, result["result"], reason)
            await detection_saved
            await self.adapter.send_event("pick_result", result)
            logger.info(
                "pick_finished stage=4 patrol_id=%s track_id=%s detection_id=%s success=%s reason=%s",
                self.patrol_id,
                detection["track_id"],
                detection_id,
                success,
                reason,
            )
        except asyncio.CancelledError:
            detection_saved.cancel()
            raise
        finally:
            self.state = previous_state
            await asyncio.gather(detection_saved, return_exceptions=True)

    async def _report_error(self, code: str, detail: str, action: str = "returning") -> None:
        pose = getattr(self.inputs, "position", None)
        if pose is None:
            pose = self.last_motion_pose
            detail += " (last measured map pose)"
        if pose is None:
            raise RuntimeError("Cannot report error without a measured pose")
        await self.adapter.send_event(
            "error",
            {
                "code": code,
                "patrol_id": self.patrol_id,
                "action": action,
                "position": {"x": pose["x"], "y": pose["y"]},
                "detail": detail[:2000],
            },
        )

    async def _prepare_view(self, observing: bool) -> None:
        if self.pick_executor is None or not await self.pick_executor.prepare_view(observing):
            raise RuntimeError("camera_observe_failed" if observing else "camera_travel_failed")
