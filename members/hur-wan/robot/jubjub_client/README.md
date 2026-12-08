# Jubjub robot workspace (ROS 2 Humble)

This source mirrors `~/jubjub_client/src` on the Jetson. The robot-side
startup files mirrored under `robot_host/` were updated on 2026-12-02.
Physical picking is disabled until its actuator limits and bin locations are
measured and verified.

## Packages

- `hurwan_robot_interfaces`: ament_cmake / rosidl custom messages.
- `jubjub_robot`: ament_python, with trash_detector, trash_tracker and client
  console scripts and the combined jubjub_robot.launch.py.

## Transfer and build

Copy this workspace's src directory into ~/jubjub_client/ on the Jetson.
Keep the existing flat scripts and ~/hurwan_ws as backups. Do not source
~/hurwan_ws when building this workspace: it has the older interface package.
Use a fresh terminal (zsh shown):

```zsh
source /opt/ros/humble/setup.zsh
source ~/ros2_ws/install/setup.zsh
cd ~/jubjub_client
colcon list
colcon build --symlink-install
source install/setup.zsh
ros2 pkg prefix hurwan_robot_interfaces
ros2 pkg prefix jubjub_robot
ros2 interface show hurwan_robot_interfaces/msg/TrashTrack
ros2 launch jubjub_robot jubjub_robot.launch.py --show-args
```

Use setup.bash instead for Bash. Check installed dependencies in the Jetson's
existing Python environment; do not reinstall torch/CUDA unnecessarily.
The server transport requires websockets>=14,<17.

```zsh
python3 -c 'import rclpy, cv_bridge, ultralytics; from websockets.asyncio.client import connect; from hurwan_robot_interfaces.msg import TrashTrackArray'
```

## Vendor startup (read-only inspection)

```zsh
systemctl status start_app_node.service --no-pager
systemctl is-enabled start_app_node.service
systemctl cat start_app_node.service
systemctl show start_app_node.service -p ExecStart -p FragmentPath -p MainPID
ros2 node list
ros2 topic list -t
ros2 action list -t
```

Inspect the actual service before stopping or starting anything. Sourcing
a workspace does not launch its nodes. Verify camera, battery, TF and
hardware ownership. Avoid duplicate detector, tracker, controller or TF publishers.

## Perception-only during mapping (no server client or motion request)

```zsh
ros2 launch jubjub_robot jubjub_robot.launch.py model_path:=/actual/path/best.pt start_client:=false debug:=true
```

```zsh
ros2 topic hz /trash_detections
ros2 topic echo /trash_tracks --once
ros2 topic hz /trash_debug/image
```

The debug image is available on ROS; the main client's synchronized WebSocket
debug sender is not running in this mode. The current server accepts
`debug_frame` when its robot debug setting is enabled.

## Real client

Before connecting, verify a valid map->base_footprint TF, correct battery
topic/type (previous snapshot: UInt16 millivolts), and server credentials.
For normal patrol, Nav2 must be active and server anchor points must match
the stored map. A connection can accept real motion commands; do not send
patrol_start during mapping. Live SLAM can supply the required map pose,
but a saved calibrated map is needed for consistent server patrol goals.

Set ROBOT_SERVER_URL, ROBOT_ID and ROBOT_TOKEN in the terminal environment
using the team's credential workflow, without committing tokens.

The client checks all six arm/gripper servo positions about every five seconds
and keeps that result locally for `PickExecutor.ready()`. Current `status` and
`hello` messages do not include servo readiness: the server rejects unknown
fields. After the server accepts a boolean `data.servo_ready` in both messages,
set `ROBOT_STATUS_SERVO_READY=1` in the client environment to include it.

```zsh
ros2 run tf2_ros tf2_echo map base_footprint
ros2 action info /navigate_to_pose
ros2 launch jubjub_robot jubjub_robot.launch.py model_path:=/actual/path/best.pt
```

Client logs: ~/jubjub_client/logs/jubjub.log. Use log_level:=DEBUG for
additional client diagnostics. ROS perception logs are separate.

Individual entry points:

```zsh
ros2 run jubjub_robot trash_detector --ros-args -p model_path:=/actual/path/best.pt
ros2 run jubjub_robot trash_tracker
ros2 run jubjub_robot client --log-level INFO
```

Do not run individual entry points alongside the combined launch.
PickExecutor.ready() remains False until the actual grasp/store interface
and physical safety conditions are verified. The client package was built on
the Jetson and unit tests passed without starting Nav2, client, or arm motion.
