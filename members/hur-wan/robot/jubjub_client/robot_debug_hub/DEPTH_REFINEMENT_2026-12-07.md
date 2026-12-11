# 깊이 보정 연결 기록 (2026-12-07)

## 현재 흐름

1. `trash_detector.py`가 RGB·센서 깊이를 동기화하고 YOLO 상자와 `depth_sample_ratio`를 `/trash_detections`로 발행한다. 최근 프레임 12개만 메모리에 보관하며 디스크에는 저장하지 않는다.
2. `trash_tracker.py`가 깊이와 TF가 있는 탐지를 `odom`의 `/trash_tracks`로 만든다. TF가 몇십 ms 늦으면 같은 촬영 시각으로 최대 0.15초 재시도한다.
3. `RobotInputs`는 탐지 상자·시각·좌표계 등 작은 후보 정보만 보관한다. 원래 서버 전송용 JPEG 1개 외에 RGB/깊이 영상을 추가로 저장하지 않는다.
4. `JubjubManager`는 유효 깊이 비율이 65% 미만인 3D track 또는 안정적으로 두 번 관측한 깊이 없는 2D 후보를 만났을 때 주행을 멈춘다. 새 탐지 프레임을 받은 뒤 `RobotInputs.refine_candidate()`를 `await`한다.
5. 같은 `trash_detector` 프로세스의 `/jubjub/refine_depth` 서비스가 해당 촬영 시각의 프레임을 찾고 `indoor_small.onnx`를 요청할 때만 로드한다. 센서와 모델의 유효 픽셀로 상대 깊이를 미터로 맞추고, 센서의 빈 픽셀만 모델 값으로 채운다. 보정값은 카메라 좌표로 응답한다.
6. `RobotInputs`가 응답 좌표를 촬영 시각의 TF로 `map` 좌표로 바꾼다. 매니저는 거리·우회 한도·새 관측을 다시 확인한 뒤 기존 접근/집기 흐름으로 넘긴다. `/lab` 토픽은 추가하지 않았다.
7. PC 디버그 화면의 깊이 보정 버튼도 같은 서비스를 요청한다. 별도 `depth_view.py`는 이제 모델을 로드하지 않는다.

`has_depth=False`는 센서 깊이가 없거나 유효 픽셀이 30% 미만인 경우다. 30~65%는 `has_depth=True`이지만 보정 요청 대상이다. 65% 이상은 기존 센서값을 쓴다. `RefineDepth.srv`는 `jubjub_client/src/hurwan_robot_interfaces/srv/`에 있다.

## 적용 파일

- `jubjub_client/src/jubjub_robot/jubjub_robot/`: `trash_detector.py`, `trash_tracker.py`, `depth_calibration.py`, `robot_inputs.py`, `robot_ports.py`, `robot_types.py`, `jubjub_manager.py`.
- `jubjub_client/src/hurwan_robot_interfaces/`: `srv/RefineDepth.srv`, `CMakeLists.txt`, `package.xml`.
- `robot_debug_hub/robot/depth_view.py`: 디버그 화면에서 동일 서비스 사용.
- `jubjub_client/robot_host/hurwan_ws/scripts/start_client.sh`: `ros2_ws` 설정을 명시적으로 불러오도록 수정. 재빌드 후 ROS 설정 체인에서 `kinematics_msgs`가 빠져 서비스가 재시작하던 문제를 복구했다.

## 실측·검증

- 로봇에서 `colcon build --packages-select hurwan_robot_interfaces jubjub_robot` 성공. 새 인터페이스를 `ros2 interface show hurwan_robot_interfaces/srv/RefineDepth`로 확인.
- 로봇과 PC에서 깊이 보정 흐름 테스트 3개 통과. PC에서 순찰 회귀 테스트 6개 통과.
- 디버그 화면의 실제 탐지 프레임으로 보정 요청 성공: 기준점 3,441개, 센서/모델 맞춤 오차 중앙값 0.0102m, 상자 2개와 모델 영상 반환. 첫 요청 전체 소요 약 3.7초.
- 요청 후 `jubjub_client.service`가 2분 이상 실행 중이며 탐지·추적·클라이언트 프로세스가 살아 있었다. 로봇 가용 RAM 약 593MiB, swap 사용 약 760MiB, detector RSS 약 1,325MiB.
- 이 검증에서 차체·팔·집게를 움직이지 않았다. 자동 순찰에서 보정 후보가 실제 집기까지 이어지는 경로는 아직 실물 시험하지 않았다.

## 재현 명령

```bash
source /home/ubuntu/ros2_ws/install/setup.bash
source /home/ubuntu/jubjub_client/install/setup.bash
ros2 interface show hurwan_robot_interfaces/srv/RefineDepth
ros2 service list -t | grep /jubjub/refine_depth
ros2 topic echo /trash_detections --once
systemctl status jubjub_client.service --no-pager
journalctl -u jubjub_client.service -n 60 --no-pager
```

PC 디버깅 화면은 `robot_debug_hub/start.ps1`로 실행하며, 깊이 보정 버튼이 이 서비스를 호출한다. 로봇의 기존 파일 백업은 `/home/ubuntu/jubjub_backups/20261207_refine/`에 있다. 새 서비스는 결과를 거부할 때 `success=false`와 `reason`을 돌려준다. 센서 기준점 부족, 맞춤 오차 3cm 초과, 프레임 만료, TF 실패 시 집기에는 사용하지 않는다.
