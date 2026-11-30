# Jubjub robot client — Jetson / ROS 2 Humble

This directory contains the real robot client. It is not a validated physical
deployment. No new mock is included in this revision; the older test/ files
are retained as historical tests and may need adapting to NavigationResult.

## 1. Copy and build

Copy the Python files and hurwan_robot_interfaces/ to the Jetson. Keep the
robot's existing vendor ROS workspace unchanged. From the copied directory:

```bash
source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash
mkdir -p ~/jubjub_robot_ws/src
cp -r hurwan_robot_interfaces ~/jubjub_robot_ws/src/
cd ~/jubjub_robot_ws
colcon build --symlink-install --packages-select hurwan_robot_interfaces
source install/setup.bash
ros2 interface show hurwan_robot_interfaces/msg/TrashTrack
```

If the destination package already exists, inspect it and reconcile the
definitions before copying; do not blindly overwrite a live workspace.
Source the same vendor and overlay environments in every terminal. Do not
set a different ROS_DOMAIN_ID or ROS_LOCALHOST_ONLY from the real robot.
Check the actual values first.

```bash
echo "$ROS_DOMAIN_ID $ROS_LOCALHOST_ONLY"
python3 -c 'import rclpy, cv_bridge, ultralytics, websockets; from nav2_msgs.action import NavigateToPose; from hurwan_robot_interfaces.msg import TrashTrackArray; print(websockets.__version__)'
python3 -c 'from websockets.asyncio.client import connect'
```

The transport uses websockets>=14,<17. Verify the installed version and
Python/CUDA environment before changing dependencies. Do not reinstall
Jetson PyTorch or CUDA as part of this deployment.

## 2. Check existing hardware and navigation

Read-only discovery:

```bash
systemctl status start_app_node.service
systemctl cat start_app_node.service
ros2 node list
ros2 topic list -t
ros2 action list -t
ros2 service list -t
ros2 topic info /ros_robot_controller/battery -v
ros2 topic info /depth_cam/rgb/image_raw -v
ros2 topic info /depth_cam/depth/image_raw -v
ros2 topic info /depth_cam/rgb/camera_info -v
ros2 topic info /depth_cam/rgb/image_raw/compressed -v
ros2 run tf2_ros tf2_echo odom base_footprint
```

Verify that the actual battery message type is UInt16 and millivolts
(the snapshot used that contract). Check camera alignment and TF timestamps.

If no map is available, after checking for duplicate vendor bringup nodes,
use the manufacturer's mapping launch, manually map a clear environment,
and save the map. Confirm launch arguments on the robot first.

```bash
ros2 launch slam slam.launch.py --show-args
ros2 launch navigation navigation.launch.py --show-args
# Start mapping only after checking existing automatic startup:
ros2 launch slam slam.launch.py
# In a separate terminal, while mapping is running:
cd ~/ros2_ws/src/slam/maps
ros2 run nav2_map_server map_saver_cli -f jubjub_map --ros-args -p map_subscribe_transient_local:=true
```

After mapping, stop its launch and any manual velocity publisher.
Use the saved map for navigation; do not run two map->odom authorities.

```bash
ros2 launch navigation navigation.launch.py map:=jubjub_map
# Optional visualization / initial pose:
ros2 launch navigation rviz_navigation.launch.py
```

Set the correct initial pose in RViz; verify the action server, active
lifecycle, TF and motor command ownership:

```bash
ros2 action info /navigate_to_pose
ros2 lifecycle get /bt_navigator
ros2 run tf2_ros tf2_echo map base_footprint
ros2 topic info /controller/cmd_vel -v
ros2 topic info /cmd_vel -v
```

Use two verified geo/map anchor pairs on this same map in the server.
Do not start a mission with an uncalibrated map or unsafe surroundings.

## 3. Run the actual client

In separate terminals with the overlay sourced, from the copied client
directory (replace the model path with the real model):

```bash
python3 trash_detector.py --ros-args -p model_path:=/actual/path/best.pt
python3 trash_tracker.py
ros2 topic echo /trash_tracks --once
```

Set ROBOT_SERVER_URL (full ws/wss endpoint), ROBOT_ID and ROBOT_TOKEN
in the main process environment using the team's credential workflow.
Do not commit tokens or include them in logs.

```bash
python3 main.py --log-level INFO
tail -f logs/jubjub.log
```

A valid server hello requires map pose and battery data; allow initial
localization to converge before launching. A patrol command can start
real motion. Keep the physical stop control accessible and first test
short safe waypoints, then a server stop, then return home.

## 4. Runtime map

```text
trash_detector -> /trash_detections -> trash_tracker -> /trash_tracks
                                              |
                                      RobotInputs.on_tracks
                                              |
                                      manager.update_tracks
                                      tracks_updated.set()

ServerAdapter.receive_loop -> server_commands -> manager.command_loop
                                                     |
                                                 run_patrol
                                                     |
                                                 _visit_point
                                                     |
                                              _move_until_target
                                             /        |          \
                                        move_task  tracks_wait  stop_wait
                                                     |
                                             _approach_and_pick
```

The Navigator returns SUCCEEDED, FAILED, or CANCELED. Manager owns normal
patrol cancellation via a stop Event. A terminal Nav2 result does not by
itself certify that the robot is physically stopped. On cancellation
timeout or an unknown goal outcome, stop testing and verify the physical
robot before issuing more commands.

Collection selection and resume logic are implemented but gated by
PickExecutor.ready(). PickExecutor intentionally returns False: there
is no verified end-to-end grasp/store action, frame/calibration or safety
contract. No collection success is fabricated. The proposed 1 m target
range, 2 m estimated detour budget, 3 attempts, and 0.20 m stand-off are
provisional, not hardware-validated. Do not enable physical collection
without verifying arm reach, collision clearance and safe stopping.

Read-only arm discovery:

```bash
ros2 launch kinematics kinematics_node.launch.py --show-args
ros2 service list -t | grep -E 'pick|kinematics'
ros2 action list -t
find ~/ros2_ws/src -iname '*pick*'
```

Previous snapshot: kinematics/set_pose_target solves IK, and the arm and
gripper expose FollowJointTrajectory actions. Neither proves a complete
pick-and-store action. Inspect its actual type and implementation first.

## 5. Logs and debug frames

Main logs include time, level, PID, asyncio task name, module/function/line,
and mission/message/track identifiers where available. Log file rotation
is 5 MB with 3 backups; use --log-level DEBUG when needed. ROS nodes have
their own ROS logging. Do not dump raw WebSocket payloads or credentials.

Debug frames now use the synchronized frame Event rather than 1-second
polling. The newest matching image and tracks are sent as soon as the
network sender is available; this is not a lossless stream.

The production server previously rejected debug_frame. Leave debug off
unless its protocol has been explicitly updated and verified. For a
compatible endpoint, run Detector with -p debug:=true and main.py --debug.

## 6. Verification status

This revision is edited in the local VS Code workspace. No physical run
or colcon build has been performed by the editor. Validate ROS imports,
custom messages, TF, action readiness, server authentication and navigation
on the Jetson. No automatic installation, service restart, or motor/arm
command was performed. The old tests have not been updated or executed.
