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

## 순찰 복구 시간과 배터리 예산

주행 중 라이다가 끊기면 진행 중인 Nav2 목표를 취소하고 정지한다. 기본 30초 안에 복구되면 같은 경유점이나 홈을 다시 요청한다. 쓰레기에 접근 중이었다면 새 관측도 확인한다. 시간이 지나면 그 자리에서 오류를 보고하고 순찰을 종료한다. 이동할 수 없는 경유점은 한 번 재시도하고 다음 지점으로 넘어간다. 전부 실패하면 `path_blocked`를 보고하고 복귀한다. 정상 완주와 앱의 명시적 중단도 기존과 같이 홈으로 돌아간다.

`~/.config/jubjub/robot.env`에서 다음 값을 설정하면 다음 클라이언트 시작 때 적용된다.

```bash
export JUBJUB_MOTION_RECOVERY_SECONDS=30
export JUBJUB_RETURN_VOLTS_PER_M=0.047
```

주행 전과 주행 중 현재 전압이 `10.0 V + 홈까지 거리(m) × 소모율(V/m)` 이하이면 복귀한다. 10.0 V 미만이면 기존 주행 차단이 홈 이동에도 적용된다. 이 버전은 현재 지도 좌표와 홈 사이의 직선거리를 사용한다. 장애물을 따라 우회하면 실제 주행거리가 더 길 수 있다.
초기 소모율은 순찰 #84의 오도메트리 1.376 m와 정지 전압 차이 0.064 V에서 구했다. 이동 전후 각각 5초를 제외한 10초간의 중앙값은 10.349 V와 10.285 V였다. 정지·회전 소비와 전압 강하가 섞인 짧은 시험값이므로 장거리·다른 배터리에서는 다시 측정한다.

계산식을 교체할 때는 `patrol_policy.py`의 `PatrolPolicy.required_home_voltage(distance_m)`를 재정의하고 `JubjubManager(..., policy=...)`로 전달한다. 반환값은 홈에 도착하기 위해 현재 필요한 최소 전압(V)이다. 경유점 처리와 Nav2 취소·재개 코드는 이 계산식에 의존하지 않는다.
