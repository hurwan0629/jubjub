# JubJub Robot (`JetRover Mecanum` · ROS 2 Humble)

Hiwonder **JetRover Mecanum** (Jetson Orin Nano, 5축 로봇팔 + 그리퍼, RGB-D 카메라, 2D LiDAR) 위에서 동작하는 자율 순찰·쓰레기 수거·홈 ArUco 분리배출 ROS 2 워크스페이스입니다.

## 폴더 구조

```text
robot/
├─ src/
│  ├─ jubjub_robot/               # 메인 ROS 2 패키지 (클라이언트, 인식, 추적, 네비게이션, 집기, 분리배출)
│  │  ├─ config/                  # Nav2 / TEB 파라미터, BT 프로필
│  │  ├─ launch/                  # jubjub_robot.launch.py (detector + tracker + client 통합 기동)
│  │  ├─ jubjub_robot/            # 핵심 파이썬 모듈
│  │  │  ├─ main.py               # asyncio + rclpy 진입점 (status / command / motion_safety / debug 루프)
│  │  │  ├─ jubjub_manager.py     # 순찰·4단계 수거·복귀 상태 머신
│  │  │  ├─ server_adapter.py     # 서버 WebSocket 프로토콜 (live-path, debug_frame, ACK/재연결)
│  │  │  ├─ navigator.py          # Nav2 Action 래퍼 및 비용지도 기반 목표점 선정
│  │  │  ├─ pick_executor.py      # odom/base_footprint 기반 FK 보정·IK 집기·옆 바구니 적재
│  │  │  ├─ bin_sorter.py         # 홈 복귀 후 ArUco(ID 0/3) 2구역 분리배출 + 단독 테스트 CLI
│  │  │  ├─ trash_detector.py     # YOLO11s (TensorRT FP16, 4Hz) 탐지 + /trash_debug/image 발행
│  │  │  ├─ trash_tracker.py      # 3D 깊이 투영·IoU/거리 추적·파지 각도(grasp_surface) 추정
│  │  │  ├─ robot_inputs.py       # TF(map/odom/base_footprint), 배터리, LiDAR 헬스, 카메라 구독
│  │  │  ├─ patrol_policy.py      # 배터리 복귀 예산(9.8V 기준), 우회 거리, 쿨다운 정책
│  │  │  └─ lidar_watchdog.py     # /scan_raw 감시 및 라이다 드라이버 자동 복구
│  │  └─ test/                    # 단위 테스트 59개 (로봇 없이 PC에서 실행 가능)
│  └─ hurwan_robot_interfaces/    # 커스텀 ROS 2 메시지/서비스 정의
├─ scripts/                       # Jetson 실행·엔진 변환 스크립트 (start_client.sh, navigation.sh 등)
└─ simulator/                     # 실물 로봇 없이 서버 연동을 검증하는 가상 로봇 시뮬레이터
```

## 핵심 동작 요약

1. **자율 순찰 & 경로 연동**
   - Nav2 + TEB 로컬 플래너로 서버가 전달한 순찰 웨이포인트를 주행하고, 글로벌/로컬 경로(`live-path`)와 위치·배터리 상태를 실시간 보고합니다.
   - 배터리 예산(`MIN_DRIVE_VOLTAGE = 9.8 V`) 및 LiDAR 헬스(`lidar_watchdog`)를 상시 감시해 저전압 시 자동 복귀, LiDAR 단절 시 일시정지·복구합니다.
2. **4단계 쓰레기 수거 (`odom` 기준)**
   - **탐지(Stage 1)**: `YOLO11s` TensorRT FP16 (4 Hz)로 4클래스(`general`, `plastic`, `can`, `glass`) 안정 추적(`conf >= 0.50`).
   - **접근(Stage 2)**: 대상 앞 `22 cm` 지점으로 이동(`xy 5 cm`, `yaw 20°` 허용).
   - **정지 재확인(Stage 3)**: 오도메트리 0.5초 정지 후 카메라 12° 하향(`59°`), `odom` 15 cm 내 재확인(`conf >= 0.40`).
   - **집기·적재(Stage 4)**: 표면 높이(`p.z`) 기반 동적 파지 높이(`2.5~6.5 cm`) + 주축 각도 정렬 → 실패 시 14 cm 대각선 1회 재시도 → 성공 시 좌(`plastic`/`can`)·우(`general`/`glass`) 옆 바구니 적재 및 장부 기록.
3. **실시간 모니터링 (`debug_frame`)**
   - `server_debug:=true` 실행 시 카메라 JPEG, YOLO bbox, 현재 세부 단계(`phase`/`phase_detail`), 장치 상태(배터리·LiDAR·서보)를 서버 WebSocket으로 전송해 앱 **모니터링** 탭에 표시합니다.
4. **홈 복귀 후 ArUco 2구역 분리배출 (`bin_sorter.py`)**
   - 정상 순찰 완료(`completed`) 또는 사용자 복귀(`stopped`)로 홈에 도착하면(저전압 복귀 제외), 바닥에 놓인 `50×50 mm` `DICT_4X4_50` 마커(`ID 0` 플라스틱·캔 / `ID 3` 일반·유리)를 `cv2.solvePnP(SOLVEPNP_IPPE_SQUARE)`로 인식해 각 구역 중앙으로 자동 배출합니다.

## PC 단위 테스트 실행 (59개)

```powershell
$env:PYTHONPATH = "$PWD\robot\src\jubjub_robot"
cd robot\src\jubjub_robot\test
python -m unittest test_bin_sorter test_v2_collection_pipeline test_server_protocol test_grasp_surface test_patrol_recovery test_reconnect test_patrol_goal test_motion_stop
```

## Jetson 빌드 및 실행

```bash
# 1. ROS 2 워크스페이스 빌드
source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash
cd ~/jubjub_client_v2
colcon build --packages-select hurwan_robot_interfaces jubjub_robot

# 2. 서비스 기동 (Nav2 기동 후 15초 뒤 클라이언트 시작 권장)
sudo systemctl restart jubjub_navigation.service
sleep 15
sudo systemctl restart jubjub_client.service

# 3. ArUco 마커 단독 스캔/배출 테스트
source ~/jubjub_client_v2/install/setup.bash
python3 -m jubjub_robot.bin_sorter --scan-only
python3 -m jubjub_robot.bin_sorter --side left
```

### 주요 환경변수 (`~/.config/jubjub/robot.env`)
- `ROBOT_SERVER_URL`, `ROBOT_ID`, `ROBOT_TOKEN`: 서버 WebSocket 접속 정보
- `JUBJUB_WS`: Jetson ROS 2 워크스페이스 경로 (예: `$HOME/jubjub_client_v2`)
- `JUBJUB_MODEL_PATH`: TensorRT `.engine` 모델 경로
- `JUBJUB_DETECTOR_HZ`: 탐지 주기 (기본 `4.0`)
- `JUBJUB_ENABLE_BIN_SORTER`: 홈 ArUco 분리배출 활성화 (기본 `1`, `0`이면 비활성)

## 시뮬레이션 참고 자료 (JetRover)
- [시뮬레이션 이미지 폴더](https://drive.google.com/drive/folders/1tD5CuBKmY62W7dzyX23-HC1CpBzeYZwH)
- [시뮬레이션 테스트 패키지](https://drive.google.com/drive/folders/1SsiugYT111TLhzDmZMGeMNDNiohCqvq-)
- [jetrover_description.zip (URDF 모델)](https://drive.google.com/file/d/14EeY2gpbnWMhvyH23gg_6Mt7WwMQ7z8W/view)
- [robot_gazebo.zip (Gazebo 실행 패키지)](https://drive.google.com/file/d/1bjLgUojN2e67r5vVVvaZZsZFOKaSANN6/view)
- [hiwonder_moveit_config.zip (MoveIt 설정)](https://drive.google.com/file/d/1RGCtEEE9xZ9NZWYiWJ4UIOY3Jldd7UFM/view)
