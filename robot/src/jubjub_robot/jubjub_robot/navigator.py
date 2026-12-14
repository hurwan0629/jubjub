"""Own Nav2 actions for corridor patrols and precise pickup approaches."""

import asyncio
import math
import logging
from pathlib import Path
from typing import Any
from .corridor import STEP, TURN_FIRST, corridor_route, find_corridor
from .patrol_goal import ARRIVAL_TOLERANCE, approach_allowed, patrol_goal

from rclpy.task import Future as RosFuture
from rclpy.action.client import ClientGoalHandle
from .robot_inputs import RobotInputs
from .robot_types import NavigationResult, Pose


from action_msgs.msg import GoalStatus
from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import PoseStamped
from nav2_msgs.action import NavigateThroughPoses, NavigateToPose, Spin
from rclpy.action import ActionClient


logger = logging.getLogger(__name__)


async def await_ros_future(ros_future: RosFuture) -> Any:
    """Allow an rclpy future to be awaited from the asyncio command loop."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(value: Any, error: Exception | None = None) -> None:
        """Ignore a late ROS callback after asyncio cancellation."""
        if not future.done():
            if error is None:
                future.set_result(value)
            else:
                future.set_exception(error)

    def complete(done: RosFuture) -> None:
        """Forward the ROS result to the asyncio loop thread."""
        try:
            result = done.result()
        except Exception as error:  # noqa: BLE001 - ROS future may raise action-specific errors.
            loop.call_soon_threadsafe(settle, None, error)
        else:
            loop.call_soon_threadsafe(settle, result)

    ros_future.add_done_callback(complete)
    return await future


class Navigator:
    """Own at most one Nav2 goal, including the acceptance interval."""
    CANCEL_ACK_SECONDS = 5.0

    def __init__(self, node: RobotInputs) -> None:
        self.node = node
        self.tree_dir = Path(get_package_share_directory("jubjub_robot")) / "config"
        self.client = ActionClient(node, NavigateToPose, "navigate_to_pose")
        self.through = ActionClient(node, NavigateThroughPoses, "navigate_through_poses")
        self.spin = ActionClient(node, Spin, "spin")
        self.corridors = None
        self._corridor_grid = None
        self.goal_handle: ClientGoalHandle | None = None
        self.cancel_requested = False
        self._cancel_sent = False
        self._busy = False
        self._faulted = False
        self._cancel_lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self.distance_remaining: float | None = None
        self.estimated_time_remaining: float | None = None

    def ready(self) -> bool:
        return not self._faulted and self.client.server_is_ready() and self.through.server_is_ready()

    @property
    def moving(self) -> bool:
        return self._busy

    def on_feedback(self, message: Any) -> None:
        feedback = message.feedback
        self.distance_remaining = float(feedback.distance_remaining)
        duration = feedback.estimated_time_remaining
        self.estimated_time_remaining = duration.sec + duration.nanosec / 1e9

    def _locate_corridors(self, pose: Pose) -> None:
        self._corridor_grid = self.node.map_grid
        self.corridors = find_corridor(self._corridor_grid, pose["x"], pose["y"])

    def plan(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        pose = self.node.position
        if pose is None:
            self.corridors = self._corridor_grid = None
            return []
        origin = (pose["x"], pose["y"])
        self._locate_corridors(pose)
        route = [origin]
        for waypoint in points:
            destination = self._resolve_patrol_goal(route[-1], waypoint)
            if destination is None:
                break
            if destination != waypoint:
                route.append(destination)
            else:
                route.extend(corridor_route(self.corridors, route[-1], waypoint))
        return route

    def _resolve_patrol_goal(self, start, goal):
        cost = self.node.global_costmap
        if cost is not None and not self.node.is_fresh(cost.header.stamp):
            cost = None
        try:
            return patrol_goal(self.node.keepout_mask, cost, start, goal)
        except ValueError as error:
            logger.warning("patrol_grid_invalid: %s", error)
            return None

    def home_distance(self, start: tuple[float, float], home: tuple[float, float]) -> float:
        route = [start, *corridor_route(self.corridors, start, home)]
        return sum(math.dist(a, b) for a, b in zip(route, route[1:]))

    def _pose(self, x: float, y: float, yaw: float) -> PoseStamped:
        pose = PoseStamped()
        pose.header.frame_id = "map"
        pose.header.stamp = self.node.get_clock().now().to_msg()
        pose.pose.position.x, pose.pose.position.y = float(x), float(y)
        pose.pose.orientation.z = math.sin(yaw / 2)
        pose.pose.orientation.w = math.cos(yaw / 2)
        return pose

    async def go_patrol(self, x: float, y: float) -> NavigationResult:
        return await self._drive(x, y, None, patrol=True)

    async def go_to(self, x: float, y: float, yaw: float | None = None) -> NavigationResult:
        return await self._drive(x, y, yaw, patrol=False)

    def approach_allowed(self, x: float, y: float) -> bool:
        cost = self.node.global_costmap
        if cost is not None and not self.node.is_fresh(cost.header.stamp):
            cost = None
        try:
            return approach_allowed(self.node.keepout_mask, cost, (x, y))
        except ValueError as error:
            logger.warning("approach_grid_invalid: %s", error)
            return False

    async def _drive(self, x: float, y: float, yaw: float | None, *, patrol: bool) -> NavigationResult:
        client = self.through if patrol else self.client
        if self._busy or self._faulted or not client.server_is_ready() or not self.node.motion_ready():
            return NavigationResult.FAILED
        pose = self.node.position
        if pose is None or not all(math.isfinite(v) for v in (x, y)) or (yaw is not None and not math.isfinite(yaw)):
            return NavigationResult.FAILED

        self._busy = True
        self._idle.clear()
        self.cancel_requested = False
        self._cancel_sent = False
        self.distance_remaining = None
        self.estimated_time_remaining = None
        try:
            logger.info("navigation_started goal=(%.3f, %.3f) mode=%s", x, y, "patrol" if patrol else "pick")
            if not patrol:
                if yaw is None:
                    yaw = math.atan2(y - pose["y"], x - pose["x"])
                return await self._send(self.client, NavigateToPose.Goal(
                    pose=self._pose(x, y, yaw), behavior_tree=str(self.tree_dir / "pick_to_pose.xml")))
            if self.node.map_grid is not self._corridor_grid:
                self._locate_corridors(pose)
            requested = (x, y)
            destination = self._resolve_patrol_goal((pose["x"], pose["y"]), requested)
            if destination is None:
                logger.warning("patrol_goal_unavailable requested=%s", requested)
                return NavigationResult.FAILED
            if destination != requested:
                logger.info("patrol_goal_adjusted requested=%s destination=%s", requested, destination)
                # Let the global planner choose the route to the substitute, including corners.
                heading = math.atan2(destination[1] - pose["y"], destination[0] - pose["x"])
                goal = NavigateThroughPoses.Goal(poses=[self._pose(*destination, heading)])
                result = await self._send(self.through, goal)
                if result == NavigationResult.SUCCEEDED:
                    actual = self.node.position
                    if actual is None or math.dist((actual["x"], actual["y"]), destination) > ARRIVAL_TOLERANCE:
                        logger.warning("adjusted_goal_arrival_unconfirmed destination=%s", destination)
                        return NavigationResult.FAILED
                return result
            for wx, wy in corridor_route(self.corridors, (pose["x"], pose["y"]), (x, y)):
                result = await self._patrol_leg(wx, wy)
                if result != NavigationResult.SUCCEEDED:
                    return result
            return NavigationResult.SUCCEEDED
        except BaseException:
            # An unknown goal outcome must not permit a second motion goal.
            self._faulted = True
            logger.exception("navigation_outcome_unknown; verify physical stop")
            raise
        finally:
            self.goal_handle = None
            self._busy = False
            self._idle.set()

    async def _patrol_leg(self, x: float, y: float) -> NavigationResult:
        if self.cancel_requested:
            return NavigationResult.CANCELED
        pose = self.node.position
        if pose is None or not self.node.motion_ready() or not self.through.server_is_ready():
            return NavigationResult.FAILED
        dx, dy = x - pose["x"], y - pose["y"]
        yaw = math.atan2(dy, dx) if dx or dy else pose["yaw"]
        turn = (yaw - pose["yaw"] + math.pi) % (2 * math.pi) - math.pi
        if abs(math.degrees(turn)) > TURN_FIRST and self.spin.server_is_ready():
            spin = Spin.Goal(target_yaw=turn)
            spin.time_allowance.sec = 10
            result = await self._send(self.spin, spin)
            if self.cancel_requested or result == NavigationResult.CANCELED:
                return NavigationResult.CANCELED
            if result == NavigationResult.FAILED:
                logger.warning("patrol_pre_turn_failed; Nav2 will attempt the leg")
        if not self.node.motion_ready():
            return NavigationResult.FAILED
        count = max(1, int(math.hypot(dx, dy) / STEP))
        poses = [self._pose(pose["x"] + dx * i / count, pose["y"] + dy * i / count, yaw)
                 for i in range(1, count + 1)]
        logger.info("patrol_leg goal=(%.3f, %.3f) poses=%d", x, y, count)
        return await self._send(self.through, NavigateThroughPoses.Goal(poses=poses))

    async def _send(self, client, goal) -> NavigationResult:
        if self.cancel_requested:
            return NavigationResult.CANCELED
        self._cancel_sent = False
        feedback = None if client is self.spin else self.on_feedback
        handle = await await_ros_future(client.send_goal_async(goal, feedback_callback=feedback))
        if not handle.accepted:
            logger.warning("navigation_goal_rejected")
            return NavigationResult.FAILED
        self.goal_handle = handle
        try:
            if self.cancel_requested:
                await self.cancel()
            response = await await_ros_future(handle.get_result_async())
        finally:
            self.goal_handle = None
        result = {GoalStatus.STATUS_SUCCEEDED: NavigationResult.SUCCEEDED,
                  GoalStatus.STATUS_CANCELED: NavigationResult.CANCELED}.get(response.status, NavigationResult.FAILED)
        logger.info("navigation_finished result=%s ros_status=%s", result.value, response.status)
        return result

    async def cancel(self) -> None:
        """Request cancellation and leave the terminal result to the goal owner."""
        if not self._busy:
            return
        self.cancel_requested = True
        async with self._cancel_lock:
            handle = self.goal_handle
            if handle is not None and not self._cancel_sent:
                logger.info("navigation_cancel_requested")
                request = handle.cancel_goal_async()
                self._cancel_sent = True
                try:
                    response = await asyncio.wait_for(
                        await_ros_future(request), timeout=self.CANCEL_ACK_SECONDS
                    )
                except asyncio.TimeoutError:
                    # The request may already be executing. Its terminal result is
                    # owned by _send; the manager still requires that result and a stop.
                    logger.warning("navigation_cancel_ack_timeout; waiting for terminal result")
                    return
                if not response.goals_canceling:
                    logger.warning("navigation_cancel_not_accepted; waiting for final result")

    async def wait_idle(self) -> None:
        """Wait for the local goal owner; this alone is not physical-stop proof."""
        await self._idle.wait()
