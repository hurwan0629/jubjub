"""Make patrol decisions; the adapter owns WebSocket and ROS clients own actions."""

import asyncio
import base64
import logging
import math
import os
import time
from collections import deque
from enum import Enum
from uuid import uuid4

from .robot_types import PAUSABLE_MOTION_FAULTS, EndResult, ImageCandidate, JsonObject, MapTrack, NavigationResult, Pose, Stamp, XY, Waypoint
from .robot_ports import InputsPort, NavigatorPort, PickPort
from .server_adapter import ServerAdapter
from .patrol_policy import PatrolPolicy
from .collection_geometry import CONFIRM_SECONDS

logger = logging.getLogger(__name__)

# One local correction must exceed the largest pickup goal tolerance in use.
MIN_APPROACH_CORRECTION_M = 0.08


class RobotState(str, Enum):
    """Local states; two active phases map to the server's working state."""

    IDLE = "idle"
    PATROLLING = "patrolling"
    PICKING = "picking"
    RETURNING = "returning"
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
        *, policy: PatrolPolicy | None = None,
    ) -> None:
        """Keep the transport, action clients, and latest robot observations."""
        self.adapter = adapter
        self.policy = policy if policy is not None else PatrolPolicy.from_env()
        self.pause_deadline = 0.0
        self.stop_reason = "patrol_stop"
        self.last_motion_pose: Pose | None = None
        self.navigator = navigator
        self.pick_executor = pick_executor
        self.inputs = inputs
        self.state = RobotState.IDLE
        self.patrol_id: int | None = None
        self.home: XY | None = None
        self.points: list[Waypoint] = []
        self.latest_tracks: list[MapTrack] = []
        self.previous_track_frames: deque[list[MapTrack]] = deque(maxlen=8)
        self.image_size: tuple[int, int] | None = None
        self.last_image_attempt: ImageCandidate | None = None
        self.latest_candidates: list[ImageCandidate] = []
        self.stable_candidates: list[ImageCandidate] = []
        self.candidate_revision = 0
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        self.pause_reason: str | None = None
        self.shutdown_requested = False
        self.perception_updated = asyncio.Event()
        self.patrol_task: asyncio.Task[None] | None = None
        self.event_tail: asyncio.Task[None] | None = None
        self.handled_tracks: set[int] = set()
        self.active_track_id: int | None = None
        self.max_target_distance_m = 1.0
        self.pick_distance_m = 0.30
        self.max_detour_m = 3.0
        self.detour_used_m = 0.0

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
        if (self.home is None or self.stop_requested
                or self.state not in (RobotState.PATROLLING, RobotState.PICKING, RobotState.RETURNING)
                or reason == "pose_or_battery_unavailable"):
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
        self.request_stop()
        self.pause_event.set()

    def update_tracks(self, tracks: list[MapTrack]) -> None:
        """Remember the latest map-frame tracks from hurwan_robot_interfaces."""
        self.previous_track_frames.append(self.latest_tracks)
        self.latest_tracks = tracks
        self.perception_updated.set()

    def update_candidates(self, candidates: list[ImageCandidate]) -> None:
        previous = self.latest_candidates
        if self.last_image_attempt is not None:
            match = next((c for c in candidates if self._same_image_candidate(self.last_image_attempt, c)), None)
            if match is not None:
                self.last_image_attempt = match
        self.stable_candidates = [c for c in candidates if self._box_in_view(c["bbox"]) and any(
            self._box_in_view(p["bbox"])
            and p["stamp"] != c["stamp"] and self._same_image_candidate(p, c)
            for p in previous)]
        self.latest_candidates = candidates
        self.candidate_revision += 1
        self.perception_updated.set()

    @staticmethod
    def _stamp_ns(stamp: Stamp) -> int:
        return stamp["sec"] * 1_000_000_000 + stamp["nanosec"]

    def _same_image_candidate(self, prior: ImageCandidate, current: ImageCandidate) -> bool:
        age = self._stamp_ns(current["stamp"]) - self._stamp_ns(prior["stamp"])
        return (0 <= age <= 2_000_000_000 and prior["class_id"] == current["class_id"]
                and self._box_overlap(prior["bbox"], current["bbox"]) >= .5)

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
            prior["track_id"] == track["track_id"] and prior["observed"]
            and prior["material"] == track["material"]
            and 0 < now - self._stamp_ns(prior["last_seen"]) <= 2_000_000_000
            and self._box_in_view(prior["bbox"])
            and math.hypot(prior["x"] - track["x"], prior["y"] - track["y"]) <= .12
            for frame in reversed(self.previous_track_frames) for prior in frame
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
        if cls._box_overlap(a, b) >= .25:
            return True
        center_a = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
        center_b = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        return math.dist(center_a, center_b) <= 1.5 * max(b[2] - b[0], b[3] - b[1])

    def queue_event(self, kind: str, data: JsonObject) -> None:
        """Report waypoint results in order without blocking the next safe movement."""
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
        self.queue_event("error", {
            "code": code, "patrol_id": self.patrol_id, "action": "returning",
            "position": {"x": pose["x"], "y": pose["y"]}, "detail": detail,
        })

    def status_data(self, position: Pose, battery_voltage: float) -> JsonObject:
        """Build server status from a measured map pose and battery voltage."""
        data = {
            "state": to_server_state(self.state),
            "patrol_id": self.patrol_id,
            "position": position,
            "battery_voltage": battery_voltage,
        }
        # The current server rejects extra fields. Enable only after its schema accepts servo_ready.
        if os.environ.get("ROBOT_STATUS_SERVO_READY") == "1":
            data["servo_ready"] = bool(self.pick_executor and self.pick_executor.ready())
        return data

    def reconcile_finished_patrol(self) -> bool:
        """Accept the server's terminal task only after local motion has stopped."""
        if (self.state != RobotState.ERROR or self.patrol_id is None
            or (self.navigator is not None and self.navigator.moving)):
            return False
        logger.warning("Server already finished failed patrol_id=%s", self.patrol_id)
        self._clear_patrol(RobotState.ERROR)
        return True

    def _clear_patrol(self, state: RobotState) -> None:
        self.state = state
        self.patrol_id = None
        self.home = None
        self.points = []
        self.last_motion_pose = None
        self.active_track_id = None
        self.pause_reason = None
        self.pause_event.clear()

    async def command_loop(self) -> None:
        """Wait on the adapter queue while navigation runs in another task."""
        while True:
            command = await self.adapter.server_commands.get()
            try:
                await self.handle_command(command)
            except Exception:
                logger.exception("Command failed; continuing to receive commands")

    async def handle_command(self, command: JsonObject) -> None:
        """Dispatch one complete server message and ACK its message_id."""
        if command["type"] == "patrol_start":
            accepted, reason = await self.accept_start(command["data"])
        elif command["type"] == "patrol_stop":
            accepted, reason = await self.accept_stop(command["data"])
        else:
            accepted, reason = False, "unsupported_command"
        try:
            await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        except Exception:
            if accepted and command["type"] == "patrol_start":
                # No motion begins until the server command ACK has been sent.
                self.state = RobotState.IDLE
                self.patrol_id = None
                self.home = None
                self.points = []
            raise
        logger.info("command_processed type=%s message_id=%s accepted=%s reason=%s", command["type"], command["message_id"], accepted, reason)
        if accepted and command["type"] == "patrol_start":
            self.patrol_task = asyncio.create_task(self.run_patrol(), name=f"patrol:{self.patrol_id}")
            self.patrol_task.add_done_callback(self._patrol_done)

    def _patrol_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Patrol task failed; client remains running",
                         exc_info=(type(error), error, error.__traceback__))
            self.state = RobotState.ERROR

    async def accept_start(self, data: JsonObject) -> tuple[bool, str | None]:
        """Validate a new patrol and save its home and ordered route."""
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
            if (
                type(patrol_id) is not int
                or patrol_id <= 0
                or not isinstance(points, list)
            ):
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
        self.handled_tracks.clear()
        self.detour_used_m = 0.0
        self.last_image_attempt = None
        self.previous_track_frames.clear()
        self.state = RobotState.PATROLLING
        logger.info("Patrol accepted: %s", patrol_id)
        return True, None

    async def accept_stop(self, data: JsonObject) -> tuple[bool, str | None]:
        """Request a return home; the patrol task cancels its active navigation."""
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        # The navigation owner observes the event and performs goal cancellation.
        self.request_stop()
        return True, None

    async def run_patrol(self) -> None:
        """Visit points in order, report arrivals or skips, then return home."""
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
                if self.stop_requested:
                    break
                logger.info("waypoint_started patrol_id=%s seq=%s goal=(%s,%s)", self.patrol_id, point["seq"], point["x"], point["y"])
                result = await self._visit_point(point)
                if result == NavigationResult.FAILED and not self.stop_requested:
                    logger.warning("waypoint_retry patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                    result = await self._visit_point(point)
                if self.stop_requested:
                    break
                if result == NavigationResult.CANCELED:
                    raise RuntimeError("Unexpected navigation cancellation")
                if result == NavigationResult.SUCCEEDED:
                    self.queue_event(
                        "point_arrived",
                        {
                            "patrol_id": self.patrol_id,
                            "seq": point["seq"],
                            "result": "arrived",
                        },
                    )
                    # Collection is coordinated inside _visit_point().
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
            if self.shutdown_requested:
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
            if not self.shutdown_requested and self.state != RobotState.ERROR:
                code = "return_failed" if self.state == RobotState.RETURNING else "device_failure"
                await self._finish_stopped(code, str(error) or type(error).__name__)

    async def return_home(self, end_result: EndResult) -> None:
        """Navigate to the server's home point and report the final result."""
        if self.shutdown_requested:
            return
        self.state = RobotState.RETURNING
        logger.info("return_started patrol_id=%s result=%s collection_allowed=%s",
                    self.patrol_id, end_result, end_result == "completed" and not self.stop_requested)
        if self.home is None or self.navigator is None:
            raise RuntimeError("No home point")
        home: Waypoint = {"seq": -1, "x": self.home["x"], "y": self.home["y"]}
        failures = 0
        while failures < 2 and not self.shutdown_requested:
            result, target = await self._move_until_target(
                home, allow_collection=end_result == "completed" and not self.stop_requested, returning=True)
            if self.shutdown_requested:
                return
            if target is not None:
                if not self.stop_requested:
                    await self._approach_and_pick(target, home)
                    if "stamp" not in target:
                        self.handled_tracks.add(target["track_id"])
                    logger.info("return_resumed patrol_id=%s", self.patrol_id)
                continue
            if result == NavigationResult.CANCELED:
                await self._finish_stopped("return_failed", "Home navigation canceled")
                return
            if result == NavigationResult.SUCCEEDED:
                if self.stop_requested:
                    end_result = "aborted" if self.stop_reason == "low_battery" else "stopped"
                if self.event_tail is not None:
                    await self.event_tail
                await self.adapter.send_event(
                    "patrol_end", {"patrol_id": self.patrol_id, "result": end_result}
                )
                self.event_tail = None
                self._clear_patrol(RobotState.IDLE)
                logger.info("Patrol ended: %s", end_result)
                return
            failures += 1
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
        """Visit one waypoint, resuming the same waypoint after a collection."""
        while not self.stop_requested:
            result, target = await self._move_until_target(point)
            if self.stop_requested:
                return result
            if target is None and result == NavigationResult.SUCCEEDED:
                # A new observation may have arrived at the same time as the goal result.
                target = self._select_target(point) or self._select_image_candidate()
            if target is None:
                return result
            await self._approach_and_pick(target, point)
            logger.info("waypoint_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
        return NavigationResult.CANCELED

    async def _cancel_move(
        self, move_task: asyncio.Task[NavigationResult], reason: str
    ) -> NavigationResult:
        """Request Nav2 cancellation, then wait for its terminal action result."""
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
        self, point: Waypoint, *, allow_collection: bool = True, yaw: float | None = None,
        returning: bool = False, tracked: MapTrack | None = None,
    ) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        """Keep the logical destination while a sensor fault cancels a physical goal."""
        while not self.shutdown_requested and (returning or not self.stop_requested):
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
                    raise TimeoutError(f"{self.pause_reason} exceeded {self.policy.recovery_timeout_s:g}s recovery wait")
                if reason is not None:
                    await asyncio.sleep(min(.1, remaining))
                    continue
                self.pause_reason = None
                self.pause_event.clear()
                logger.info("motion_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                if tracked is not None:
                    fresh = await self._reobserve_approach(tracked)
                    if fresh is None:
                        return NavigationResult.FAILED, None
                    if yaw is None:
                        pose = self.inputs.position
                        if pose is None:
                            return NavigationResult.FAILED, None
                        if math.hypot(fresh["x"] - pose["x"], fresh["y"] - pose["y"]) <= self.pick_distance_m:
                            return NavigationResult.SUCCEEDED, None
                        point = self._approach_point(point["seq"], pose, fresh)
                    else:
                        point = {**point, "x": point["x"] + fresh["x"] - tracked["x"],
                                 "y": point["y"] + fresh["y"] - tracked["y"]}
                        yaw = math.atan2(fresh["y"] - point["y"], fresh["x"] - point["x"])
                    tracked = fresh
            result, candidate = await self._move_once(point, allow_collection, yaw, returning)
            if result != NavigationResult.PAUSED:
                return result, candidate
        return NavigationResult.CANCELED, None

    async def _move_once(self, point: Waypoint, allow_collection: bool, yaw: float | None,
                         returning: bool) -> tuple[NavigationResult, MapTrack | ImageCandidate | None]:
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        if self.shutdown_requested or (self.stop_requested and not returning):
            return NavigationResult.CANCELED, None
        if allow_collection or returning:
            navigation = self.navigator.go_patrol(point["x"], point["y"])
        else:
            navigation = self.navigator.go_to(point["x"], point["y"], yaw)
        move_task = asyncio.create_task(
            navigation,
            name=f"move:{self.patrol_id}:{point['seq']}",
        )
        controls = [asyncio.create_task(self.pause_event.wait(), name="pause_wait")]
        if not returning:
            controls.append(asyncio.create_task(self.stop_event.wait(), name="stop_wait"))
        try:
            while True:
                tracks_task = (
                    asyncio.create_task(self.perception_updated.wait(), name="perception_wait")
                    if allow_collection else None
                )
                try:
                    waiters: set[asyncio.Task] = {move_task, *controls}
                    if tracks_task is not None:
                        waiters.add(tracks_task)
                    done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    if self.shutdown_requested or (self.stop_requested and not returning):
                        return await self._cancel_move(move_task, self.stop_reason), None
                    if self.pause_event.is_set():
                        final = await self._cancel_move(move_task, self.pause_reason or "pause")
                        if final != NavigationResult.SUCCEEDED:
                            return NavigationResult.PAUSED, None
                        return final, None
                    if move_task in done:
                        if (move_task.result() == NavigationResult.FAILED and self.inputs is not None
                                and not self.inputs.motion_ready()):
                            reason = self.inputs.motion_block_reason()
                            if reason in PAUSABLE_MOTION_FAULTS:
                                self.request_pause(reason)
                                return NavigationResult.PAUSED, None
                        return move_task.result(), None
                    self.perception_updated.clear()
                    target = self._select_target(point) or self._select_image_candidate()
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

    def _collection_cost(self, target: MapTrack, point: Waypoint, pose: Pose) -> float:
        """Euclidean detour estimate, not measured travel or collision-free path."""
        here = (pose["x"], pose["y"])
        trash = (target["x"], target["y"])
        goal = (point["x"], point["y"])
        return max(0.0, math.dist(here, trash) + math.dist(trash, goal) - math.dist(here, goal))

    def _select_target(self, point: Waypoint) -> MapTrack | None:
        """Prefer the nearest visible candidate inside the remaining detour budget."""
        inputs = self.inputs
        if (self.stop_requested or self.pick_executor is None
            or not self.pick_executor.ready()
            or inputs is None
            or not inputs.ready()
            or inputs.position is None
            or inputs.jpeg is None
            or time.monotonic() - inputs.jpeg_received_at > 5
            or time.monotonic() - inputs.tracks_received_at > 5):
            return None
        pose = inputs.position
        candidates: list[tuple[float, float, MapTrack]] = []
        for track in self.latest_tracks:
            if (not track["observed"] or not inputs.is_track_fresh(track["last_seen"])
                or track["track_id"] in self.handled_tracks
                or not self._box_in_view(track["bbox"])
                or track["material"] not in ("plastic", "can", "glass", "general")
                or not 0.5 <= track["confidence"] <= 1.0
                or not all(math.isfinite(track[k]) for k in ("x", "y", "z"))):
                continue
            distance = math.dist((pose["x"], pose["y"]), (track["x"], track["y"]))
            cost = self._collection_cost(track, point, pose)
            if distance <= self.max_target_distance_m and self.detour_used_m + cost <= self.max_detour_m:
                candidates.append((cost, distance, track))
        if not candidates:
            return None
        cost, distance, track = min(candidates,
                                    key=lambda item: (item[1], item[0], item[2]["track_id"]))
        logger.info("target_selected patrol_id=%s seq=%s track_id=%s distance=%.3f detour=%.3f reobserved=%s policy=nearest",
                    self.patrol_id, point["seq"], track["track_id"], distance, cost, self._observed_again(track))
        return track

    def _select_image_candidate(self) -> ImageCandidate | None:
        inputs = self.inputs
        if (self.stop_requested or inputs is None or not inputs.ready()
            or self.pick_executor is None or not self.pick_executor.ready()):
            return None
        candidates = [c for c in self.stable_candidates
                      if not c["has_depth"] and c["confidence"] >= .6
                      and c["class_name"] in ("plastic", "can", "glass", "general")
                      and inputs.is_track_fresh(c["stamp"])]
        # A 2D box has no distance; pause only for an unambiguous candidate.
        if len(candidates) != 1:
            return None
        if self.last_image_attempt is not None and self._same_image_candidate(self.last_image_attempt, candidates[0]):
            return None
        return candidates[0]

    async def _wait_image_candidate(self, class_id: int, after: tuple[int, int],
                                    previous_box: list[int] | None = None, *,
                                    deadline: float | None = None) -> ImageCandidate | None:
        if deadline is None:
            deadline = time.monotonic() + CONFIRM_SECONDS
        while time.monotonic() < deadline and not self.stop_requested:
            inputs = self.inputs
            if inputs is not None and inputs.ready():
                matches = [c for c in self.latest_candidates
                           if c["class_id"] == class_id and c["confidence"] >= .5
                           and (previous_box is None or self._box_near(c["bbox"], previous_box))
                           and (c["stamp"]["sec"], c["stamp"]["nanosec"]) > after
                           and inputs.is_track_fresh(c["stamp"])]
                if len(matches) == 1:
                    return matches[0]
            await asyncio.sleep(.05)
        return None

    async def refine_target(self, track: MapTrack) -> MapTrack | None:
        """Use sensor depth above 65%, otherwise request one same-frame model fit."""
        inputs = self.inputs
        if inputs is None or not inputs.is_track_fresh(track["last_seen"]):
            return None
        if track["depth_sample_ratio"] >= .65:
            return track
        candidate = inputs.candidate_for_track(track)
        refined = await inputs.refine_candidate(candidate) if candidate is not None else None
        if refined is None or math.dist((track["x"], track["y"]),
                                        (refined["x"], refined["y"])) > .15:
            return None
        logger.info("depth_refined track_id=%s ratio=%.2f sensor=%.3f corrected=%.3f",
                    track["track_id"], track["depth_sample_ratio"], track["depth_m"], refined["depth_m"])
        return {**track, "x": refined["x"], "y": refined["y"], "z": refined["z"],
                "depth_m": refined["depth_m"]}

    @staticmethod
    def _approach_point(seq: int, pose: Pose, target: MapTrack) -> Waypoint:
        dx, dy = target["x"] - pose["x"], target["y"] - pose["y"]
        scale = 1 - .25 / math.hypot(dx, dy)
        return {"seq": seq, "x": pose["x"] + dx * scale, "y": pose["y"] + dy * scale}

    async def _reobserve_approach(self, target: MapTrack) -> MapTrack | None:
        """Wait while stationary for a new observation at the selected location."""
        deadline = time.monotonic() + CONFIRM_SECONDS
        def nearby():
            return [t for t in self.latest_tracks if t["observed"] and t["material"] == target["material"]
                    and .5 <= t["confidence"] <= 1 and self._box_in_view(t["bbox"])
                    and self.inputs.is_track_fresh(t["last_seen"])
                    and math.hypot(t["x"] - target["x"], t["y"] - target["y"]) <= .12]
        stamps = [t["last_seen"] for t in [target, *nearby()]]
        baseline = max((s["sec"], s["nanosec"]) for s in stamps)
        while not self.stop_requested and time.monotonic() < deadline:
            fresh = [t for t in nearby() if (t["last_seen"]["sec"], t["last_seen"]["nanosec"]) > baseline]
            same = next((t for t in fresh if t["track_id"] == target["track_id"]), None)
            if same is not None or len(fresh) == 1:
                return same if same is not None else fresh[0]
            await asyncio.sleep(.05)
        logger.info("approach_resume_target_lost track_id=%s", target["track_id"])
        return None

    async def _approach_and_pick(self, target: MapTrack | ImageCandidate, point: Waypoint) -> None:
        """Reobserve after stopping, approach, and confirm reach before picking."""
        inputs = self.inputs
        if (self.stop_requested or inputs is None or self.pick_executor is None
            or not self.pick_executor.ready() or not inputs.ready() or inputs.position is None):
            return
        image_candidate = "stamp" in target
        if image_candidate:
            self.last_image_attempt = target
            stamp = (target["stamp"]["sec"], target["stamp"]["nanosec"])
            candidate = await self._wait_image_candidate(target["class_id"], stamp, target["bbox"])
            current = await inputs.refine_candidate(candidate) if candidate is not None else None
            if current is None:
                logger.info("image_candidate_refinement_failed")
                return
        else:
            current = next((t for t in self.latest_tracks if t["track_id"] == target["track_id"]), None)
            if ((current is None or not current["observed"] or not inputs.is_track_fresh(current["last_seen"])
                    or not self._observed_again(current))
                    and inputs.motion_ready() and not self.stop_requested):
                logger.info("target_reobserving_after_cancel track_id=%s", target["track_id"])
                current = await self._reobserve_approach(target)
        track_id = current["track_id"] if current is not None else target["track_id"]
        if (current is None or not current["observed"]
            or not inputs.is_track_fresh(current["last_seen"])
            or current["material"] != (target["class_name"] if image_candidate else target["material"])
            or not 0.5 <= current["confidence"] <= 1.0
            or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))):
            logger.info("target_lost track_id=%s", track_id)
            return
        self.handled_tracks.add(track_id)
        if not image_candidate:
            self.handled_tracks.add(target["track_id"])
            current = await self.refine_target(current)
            if current is None:
                logger.info("target_depth_refinement_failed track_id=%s", track_id)
                return
        if (self.stop_requested or not inputs.motion_ready() or inputs.position is None
            or not inputs.is_track_fresh(current["last_seen"])):
            return
        pose = inputs.position
        cost = self._collection_cost(current, point, pose)
        distance = math.dist((pose["x"], pose["y"]), (current["x"], current["y"]))
        if distance > self.max_target_distance_m or self.detour_used_m + cost > self.max_detour_m:
            return
        self.detour_used_m += cost
        self.active_track_id = track_id
        try:
            if distance > self.pick_distance_m:
                approach = self._approach_point(point["seq"], pose, current)
                logger.info("approach_started patrol_id=%s track_id=%s goal=(%.3f,%.3f)",
                            self.patrol_id, track_id, approach["x"], approach["y"])
                result, _ = await self._move_until_target(approach, allow_collection=False, tracked=current)
                if result == NavigationResult.CANCELED and not self.stop_requested:
                    raise RuntimeError("Approach unexpectedly canceled")
                if result != NavigationResult.SUCCEEDED or self.stop_requested:
                    logger.warning("approach_ended track_id=%s result=%s", track_id, result.value)
                    return
            if self.stop_requested:
                return
            await self._prepare_view(True)
            if image_candidate:
                deadline = time.monotonic() + CONFIRM_SECONDS
                after = (current["last_seen"]["sec"], current["last_seen"]["nanosec"])
                first = await self._wait_image_candidate(current["class_id"], after, deadline=deadline)
                after = (first["stamp"]["sec"], first["stamp"]["nanosec"]) if first else after
                observed = await self._wait_image_candidate(current["class_id"], after, first["bbox"], deadline=deadline) if first else None
                confirmed = current if observed is not None else None
            else:
                observed = None
                if distance > self.pick_distance_m:
                    confirmed = await self._confirm_after_approach(current, point["seq"])
                else:
                    confirmed = await self._confirm_collection(current)
            if confirmed is None or self.stop_requested:
                logger.info("target_confirmation_failed track_id=%s", track_id)
                return
            await self.handle_detection(confirmed, image_candidate=observed)
        finally:
            self.active_track_id = None
            if not self.stop_requested:
                await self._prepare_view(False)

    async def _prepare_view(self, observing: bool) -> None:
        if self.pick_executor is None or not await self.pick_executor.prepare_view(observing):
            raise RuntimeError("camera_observe_failed" if observing else "camera_travel_failed")

    async def _confirm_collection(self, initial: MapTrack, *, after_approach: bool = False) -> MapTrack | None:
        """Check original and reassigned IDs within one three-second observation window."""
        deadline = time.monotonic() + CONFIRM_SECONDS
        same_track = asyncio.create_task(self._confirm_track(initial, after_approach=after_approach))
        tasks = {same_track, asyncio.create_task(self._confirm_nearby_track(initial))}
        pending = tasks.copy()
        try:
            while pending and not self.stop_requested:
                done, pending = await asyncio.wait(pending, timeout=max(0, deadline-time.monotonic()),
                                                   return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    break
                for task in done:
                    observed = task.result()
                    pose = self.inputs.position
                    if (observed is not None and pose is not None
                            and ((after_approach and task is same_track) or math.hypot(observed["x"]-pose["x"],
                                                            observed["y"]-pose["y"]) <= self.pick_distance_m)):
                        logger.info("target_confirmed track_id=%s source_id=%s budget_s=%.1f",
                                    observed["track_id"], initial["track_id"], CONFIRM_SECONDS)
                        return observed
            logger.info("target_confirmation_window_expired track_id=%s budget_s=%.1f",
                        initial["track_id"], CONFIRM_SECONDS)
            return None
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _pick_nearby(self) -> None:
        """Choose one recent, confident track when physical picking is enabled."""
        if (
            self.pick_executor is None
            or not self.pick_executor.ready()
            or self.inputs is None
        ):
            return
        if self.stop_requested or not self.inputs.ready():
            return
        if self.inputs.jpeg is None or self.inputs.position is None:
            return
        if time.monotonic() - self.inputs.jpeg_received_at > 5:
            return
        if time.monotonic() - self.inputs.tracks_received_at > 5:
            return
        pose = self.inputs.position
        for track in self.latest_tracks:
            if not track["observed"] or not self.inputs.is_track_fresh(track["last_seen"]):
                continue
            if track["track_id"] in self.handled_tracks:
                continue
            if not self._observed_again(track):
                continue
            if track["material"] not in ("plastic", "can", "glass", "general"):
                continue
            if not math.isfinite(track["confidence"]) or not 0.5 <= track["confidence"] <= 1.0:
                continue
            if not all(math.isfinite(track[key]) for key in ("x", "y", "z")):
                continue
            if math.dist((track["x"], track["y"]), (pose["x"], pose["y"])) > self.pick_distance_m:
                continue
            self.active_track_id = track["track_id"]
            try:
                confirmed = await self._confirm_track(track)
                if confirmed is None:
                    return
                self.handled_tracks.add(track["track_id"])
                await self.handle_detection(confirmed)
            finally:
                self.active_track_id = None
            break

    async def _confirm_after_approach(self, initial: MapTrack, seq: int) -> MapTrack | None:
        observed = await self._confirm_collection(initial, after_approach=True)
        if observed is None:
            return None
        pose = self.inputs.position
        if pose is None or self.stop_requested:
            return None
        distance = math.hypot(observed["x"] - pose["x"], observed["y"] - pose["y"])
        if distance <= self.pick_distance_m:
            return observed
        goal = self._approach_point(seq, pose, observed)
        travel = math.hypot(goal["x"] - pose["x"], goal["y"] - pose["y"])
        if (not self.inputs.motion_ready() or distance > self.max_target_distance_m
                or travel <= MIN_APPROACH_CORRECTION_M + 1e-6
                or self.detour_used_m + travel > self.max_detour_m):
            logger.info("approach_correction_skipped track_id=%s distance=%.3f travel=%.3f",
                        observed["track_id"], distance, travel)
            return None
        self.detour_used_m += travel
        logger.info("approach_correction_started track_id=%s distance=%.3f travel=%.3f",
                    observed["track_id"], distance, travel)
        await self._prepare_view(False)
        result, _ = await self._move_until_target(goal, allow_collection=False, tracked=observed)
        if result != NavigationResult.SUCCEEDED or self.stop_requested:
            logger.info("approach_correction_ended track_id=%s result=%s", observed["track_id"], result.value)
            return None
        await self._prepare_view(True)
        final = await self._confirm_collection(observed, after_approach=True)
        pose = self.inputs.position
        if final is None or pose is None or self.stop_requested:
            return None
        remaining = math.hypot(final["x"] - pose["x"], final["y"] - pose["y"])
        logger.info("approach_correction_checked track_id=%s before=%.3f after=%.3f",
                    final["track_id"], distance, remaining)
        return final if remaining <= self.pick_distance_m else None

    async def _confirm_track(self, initial: MapTrack, *, after_approach: bool = False) -> MapTrack | None:
        """Require two newer observations of the same target while stopped.

        This is only a perception gate, not proof that physical grasping is safe.
        """
        if self.inputs is None:
            return None
        seen = self._stamp_ns(initial["last_seen"])
        if after_approach:
            seen = max([seen] + [self._stamp_ns(t["last_seen"]) for t in self.latest_tracks
                                 if t["track_id"] == initial["track_id"]])
        previous_far = None
        count = 0
        deadline = time.monotonic() + CONFIRM_SECONDS
        while time.monotonic() < deadline and not self.stop_requested:
            if self.inputs.ready() and self.inputs.position is not None:
                pose = self.inputs.position
                for track in self.latest_tracks:
                    if track["track_id"] != initial["track_id"] or not track["observed"]:
                        continue
                    if track["material"] != initial["material"] or not 0.5 <= track["confidence"] <= 1.0:
                        continue
                    if not self.inputs.is_track_fresh(track["last_seen"]):
                        continue
                    if not all(math.isfinite(track[k]) for k in ("x", "y", "z")):
                        continue
                    stamp = self._stamp_ns(track["last_seen"])
                    if stamp <= seen:
                        continue
                    seen = stamp
                    xy = (track["x"], track["y"])
                    if math.dist(xy, (pose["x"], pose["y"])) > self.pick_distance_m:
                        if after_approach:
                            count = 0
                            if (0 <= track["z"] <= .09
                                    and math.dist(xy, (initial["x"], initial["y"])) <= .12):
                                if (previous_far is not None and stamp - previous_far[0] <= 2_000_000_000
                                        and math.dist(xy, previous_far[1]) <= .03):
                                    return track
                                previous_far = (stamp, xy)
                            else:
                                previous_far = None
                        continue
                    previous_far = None
                    count += 1
                    if count >= 2:
                        return track
            await asyncio.sleep(0.05)
        logger.info("target_confirmation_timeout track_id=%s observations=%s latest=%s",
                    initial["track_id"], count,
                    [(t["track_id"], round(t["confidence"], 2),
                      round(math.dist((t["x"], t["y"]), (self.inputs.position["x"], self.inputs.position["y"])), 3))
                     for t in self.latest_tracks[:5]] if self.inputs.position is not None else [])
        return None

    async def _confirm_nearby_track(self, initial: MapTrack) -> MapTrack | None:
        """Find the same floor target after its tracker ID may have changed."""
        if self.inputs is None:
            return None
        seen = (initial["last_seen"]["sec"], initial["last_seen"]["nanosec"])
        candidate_id = None
        count = 0
        deadline = time.monotonic() + CONFIRM_SECONDS
        while time.monotonic() < deadline and not self.stop_requested:
            if self.inputs.ready():
                matches = [track for track in self.latest_tracks
                           if track["observed"] and track["material"] == initial["material"]
                           and track["confidence"] >= .5
                           and self.inputs.is_track_fresh(track["last_seen"])
                           and (track["last_seen"]["sec"], track["last_seen"]["nanosec"]) > seen
                           and all(math.isfinite(track[k]) for k in ("x", "y", "z"))
                           and 0 <= track["z"] <= .09
                           and math.dist((track["x"], track["y"]),
                                         (initial["x"], initial["y"])) <= .12]
                if len(matches) == 1:
                    track = matches[0]
                    stamp = (track["last_seen"]["sec"], track["last_seen"]["nanosec"])
                    count = count + 1 if track["track_id"] == candidate_id else 1
                    candidate_id, seen = track["track_id"], stamp
                    if count >= 2:
                        return track
                elif len(matches) > 1:
                    count = 0
                else:
                    candidates = [candidate for candidate in self.latest_candidates
                                  if candidate["class_id"] == initial["class_id"]
                                  and candidate["confidence"] >= .5
                                  and self.inputs.is_track_fresh(candidate["stamp"])
                                  and (candidate["stamp"]["sec"], candidate["stamp"]["nanosec"]) > seen]
                    if len(candidates) == 1:
                        candidate = candidates[0]
                        stamp = (candidate["stamp"]["sec"], candidate["stamp"]["nanosec"])
                        count = count + 1 if candidate_id == "image" else 1
                        candidate_id, seen = "image", stamp
                        if count >= 2:
                            refined = await self.inputs.refine_candidate(candidate)
                            if (refined is not None and 0 <= refined["z"] <= .09
                                and math.dist((refined["x"], refined["y"]),
                                              (initial["x"], initial["y"])) <= .12):
                                return refined
                            count = 0
            await asyncio.sleep(.05)
        return None

    async def _side_retry_target(self, target: MapTrack) -> MapTrack | None:
        """Move diagonally once, face the target, then observe it again."""
        inputs = self.inputs
        if (inputs is None or self.navigator is None or not inputs.motion_ready()
            or inputs.position is None or self.pick_executor is None
            or self.stop_requested):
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
            candidate = (pose["x"] + .04 * forward[0] + side * .14 * left[0],
                         pose["y"] + .04 * forward[1] + side * .14 * left[1])
            if .20 <= math.dist(candidate, (target["x"], target["y"])) <= self.pick_distance_m:
                goal = candidate
                break
        if goal is None or self.detour_used_m + math.dist(goal, (pose["x"], pose["y"])) > self.max_detour_m:
            return None
        yaw = math.atan2(target["y"] - goal[1], target["x"] - goal[0])
        logger.info("pick_side_retry_goal track_id=%s goal=(%.3f,%.3f) yaw=%.3f",
                    target["track_id"], *goal, yaw)
        await self._prepare_view(False)
        result, _ = await self._move_until_target(
            {"seq": -1, "x": goal[0], "y": goal[1]}, allow_collection=False, yaw=yaw, tracked=target)
        inputs.ready()
        actual = inputs.position
        moved = (math.dist((pose["x"], pose["y"]), (actual["x"], actual["y"]))
                 if actual is not None else 0.0)
        self.detour_used_m += moved
        if (result != NavigationResult.SUCCEEDED or actual is None or moved < .05
            or not inputs.motion_ready()
            or not .20 <= math.dist((actual["x"], actual["y"]),
                                   (target["x"], target["y"])) <= self.pick_distance_m
            or abs(math.remainder(actual["yaw"] - yaw, 2 * math.pi)) > math.radians(20)):
            logger.info("pick_side_retry_not_ready track_id=%s result=%s moved=%.3f",
                        target["track_id"], result.value, moved)
            return None
        await self._prepare_view(True)
        observed = await self._confirm_collection(target)
        refined = await self.refine_target(observed) if observed is not None else None
        if (refined is None or inputs.position is None or not inputs.motion_ready()
            or not .20 <= math.dist((refined["x"], refined["y"]),
                                    (inputs.position["x"], inputs.position["y"])) <= self.pick_distance_m):
            return None
        self.handled_tracks.add(refined["track_id"])
        return refined

    async def _pick_visual_status(self, target: MapTrack) -> str:
        """Distinguish a visible floor target from two frames where it is absent."""
        revision = self.candidate_revision
        absent = 0
        present_frames = 0
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not self.stop_requested:
            if self.candidate_revision != revision:
                revision = self.candidate_revision
                present = any(
                    c["class_id"] == target["class_id"] and c["confidence"] >= .5
                    and self._box_near(c["bbox"], target["bbox"])
                    for c in self.latest_candidates)
                absent = 0 if present else absent + 1
                present_frames = present_frames + 1 if present else 0
                logger.info("pick_visual_check track_id=%s present=%s present_frames=%s absent_frames=%s",
                            target["track_id"], present, present_frames, absent)
                if absent >= 2:
                    return "absent"
            await asyncio.sleep(.05)
        return "present" if present_frames >= 2 and not self.stop_requested else "unknown"

    async def handle_detection(self, detection: MapTrack,
                               image_candidate: ImageCandidate | None = None) -> None:
        """Report the detection while picking, then send its result after the storage ACK."""
        if self.inputs is None or self.pick_executor is None or self.inputs.jpeg is None:
            return
        detection_id = str(uuid4())
        logger.info("detection_started patrol_id=%s track_id=%s detection_id=%s", self.patrol_id, detection["track_id"], detection_id)
        detection_event = {
            "detection_id": detection_id,
            "patrol_id": self.patrol_id,
            "material": detection["material"],
            "confidence": detection["confidence"],
            "position": {"x": detection["x"], "y": detection["y"]},
            "image": base64.b64encode(self.inputs.jpeg).decode("ascii"),
        }
        detection_saved = asyncio.create_task(
            self.adapter.send_event("detection", detection_event), name=f"detection:{detection_id}"
        )
        previous_state = self.state
        if previous_state != RobotState.RETURNING:
            self.state = RobotState.PICKING
        logger.info("pick_started patrol_id=%s track_id=%s detection_id=%s", self.patrol_id, detection["track_id"], detection_id)
        try:
            if image_candidate is not None:
                current = await self.inputs.refine_candidate(image_candidate)
                if (current is not None and math.dist(
                    (current["x"], current["y"]), (detection["x"], detection["y"])) > .15):
                    current = None
            else:
                raw = next((track for track in self.latest_tracks
                            if track["track_id"] == detection["track_id"]), None)
                if (raw is None or not raw["observed"]
                    or not self.inputs.is_track_fresh(raw["last_seen"])):
                    raw = await self._confirm_nearby_track(detection)
                current = await self.refine_target(raw) if raw is not None else None
            if (self.stop_requested or current is None or not current["observed"]
                or not self.inputs.is_track_fresh(current["last_seen"])
                or not self.inputs.ready() or self.inputs.position is None
                or not self.pick_executor.ready()
                or current["material"] != detection["material"]
                or not 0.5 <= current["confidence"] <= 1.0
                or not all(math.isfinite(current[k]) for k in ("x", "y", "z"))
                or math.dist((current["x"], current["y"]),
                             (self.inputs.position["x"], self.inputs.position["y"])) > self.pick_distance_m):
                success, reason = False, "target_not_ready"
            else:
                for attempt in range(2):
                    grasp = await self.inputs.grasp_point(current)
                    pick_target = current
                    axis_angle = None
                    if grasp is not None:
                        position, axis_angle, width = grasp
                        pick_target = {**current, **position}
                        logger.info("grasp_surface track_id=%s point=(%.3f,%.3f,%.3f) width_m=%.3f axis_map_deg=%.1f",
                                    current["track_id"], position["x"], position["y"], position["z"],
                                    width, math.degrees(axis_angle) % 180)
                    else:
                        logger.info("grasp_surface_fallback track_id=%s target=track_center servo5=ik_default",
                                    current["track_id"])
                    success, reason = await self.pick_executor.pick(pick_target, grasp_axis_map=axis_angle)
                    if not success:
                        break
                    visual_status = await self._pick_visual_status(current)
                    if visual_status == "absent":
                        extent = getattr(self.inputs, "grasp_extent_m", None)
                        success, reason = await self.pick_executor.deposit(current["material"], object_extent_m=extent)
                        break
                    logger.info("pick_visual_failed track_id=%s status=%s grasp_source=%s",
                                current["track_id"], visual_status, "surface" if grasp else "track_center")
                    success, reason = False, "visual_confirmation_failed"
                    if attempt or visual_status != "present" or self.stop_requested:
                        break
                    visible = await self._confirm_nearby_track(current)
                    if visible is None:
                        break
                    retry = await self._side_retry_target(visible)
                    if retry is None:
                        break
                    current = retry
                    logger.info("pick_side_retry_started track_id=%s attempt=%s",
                                current["track_id"], attempt + 2)
            result = {
                "detection_id": detection_id,
                "patrol_id": self.patrol_id,
                "result": "collected" if success else "failed",
            }
            if not success:
                result["reason"] = (reason or "pick_failed")[:1000]
            logger.info("pick_result_ready detection_id=%s result=%s reason=%s", detection_id, result["result"], reason)
            await detection_saved
            await self.adapter.send_event("pick_result", result)
            logger.info("pick_finished patrol_id=%s track_id=%s detection_id=%s success=%s reason=%s", self.patrol_id, detection["track_id"], detection_id, success, reason)
        except asyncio.CancelledError:
            detection_saved.cancel()
            raise
        finally:
            self.state = previous_state
            await asyncio.gather(detection_saved, return_exceptions=True)

    async def _report_error(
        self, code: str, detail: str, action: str = "returning"
    ) -> None:
        """Send a server error with the latest measured map position."""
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
