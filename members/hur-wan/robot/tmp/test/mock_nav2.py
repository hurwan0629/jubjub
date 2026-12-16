"""Fake NavigateToPose action server. No motor, costmap or physical motion."""
from __future__ import annotations

import os
import time
from threading import Lock

import rclpy
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.action.server import ServerGoalHandle
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node


class MockNav2(Node):
    def __init__(self) -> None:
        super().__init__("mock_nav2")
        self.lock = Lock()
        self.active = False
        self.server = ActionServer(
            self, NavigateToPose, "navigate_to_pose", self.execute,
            goal_callback=self.accept, cancel_callback=self.cancel,
            callback_group=ReentrantCallbackGroup(),
        )

    def accept(self, request: NavigateToPose.Goal) -> GoalResponse:
        with self.lock:
            if self.active:
                return GoalResponse.REJECT
            self.active = True
        return GoalResponse.ACCEPT

    def cancel(self, handle: ServerGoalHandle) -> CancelResponse:
        return CancelResponse.ACCEPT

    def execute(self, handle: ServerGoalHandle) -> NavigateToPose.Result:
        result = NavigateToPose.Result()
        try:
            pose = handle.request.pose.pose.position
            self.get_logger().info(f"SIM goal x={pose.x:.2f} y={pose.y:.2f}")
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if handle.is_cancel_requested:
                    handle.canceled()
                    return result
                time.sleep(0.05)
            if handle.is_cancel_requested:
                handle.canceled()
            else:
                handle.succeed()
            return result
        finally:
            with self.lock:
                self.active = False


def main() -> None:
    if os.environ.get("ROS_LOCALHOST_ONLY") != "1" or os.environ.get("ROS_DOMAIN_ID") != "42":
        raise RuntimeError("Set ROS_LOCALHOST_ONLY=1 and ROS_DOMAIN_ID=42")
    rclpy.init()
    node = MockNav2()
    executor = MultiThreadedExecutor(num_threads=2)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.server.destroy()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
