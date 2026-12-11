# JubJub Client v2 (단순화 4단계 수거 · odom 기준 · YOLO11s 4Hz)

기존 [jubjub_client](../jubjub_client) (`robot/20261210-04-detector-4hz`)을 건드리지 않고,
12/07~12/10 실물 bag 로그(순찰 84, 132, 145, 147, 148, 152, 154 및 12/07·12/08 집기 시험)의 시행착오를 반영해 정리한 독립 워크스페이스입니다.

## v1 대비 핵심 변경

| 항목 | 기존 v1 (`jubjub_client`) | 새 v2 (`jubjub_client_v2`) |
|---|---|---|
| **YOLO 모델 · 속도** | `yolo11n` · 4Hz | `yolo11s` (TensorRT FP16) · 4Hz |
| **순찰 TEB** | `1.2 / 0.5 / max_vel_y=0` | `func_jubjub` 원본 (`0.8 / 0.3`, `max_vel_y` 제한 제거) |
| **접근 목표 · 허용오차** | `25cm` / `xy 8cm` / `yaw 8.6°` | **`22cm`** / **`xy 5cm`** / **`yaw 20°(0.35 rad)`** |
| **확인·집기 좌표계** | `map` 고정 (AMCL 점프·회전 취약) | **`odom` 기준** (`odom` 위치 비교 + `odom→base_footprint` IK) |
| **30~33cm 구간** | `8cm` 이하 생략 → 사각지대 포기 | 생략 제한 제거, **1회 `22cm` 앞 재접근** |
| **확인 대기 창** | 6초 + 6초 (최대 12초) | **단일 3.5초 창** (같은 ID 우선, 바뀌어도 `odom 15cm` 내 허용) |
| **2D 깊이 추측 / ONNX 보정** | 활성 (5초 YOLO 멈춤 유발) | **기본 OFF** (`JUBJUB_ENABLE_2D_CANDIDATE=1` / `JUBJUB_ENABLE_DEPTH_REFINEMENT=1`로 켜기 가능) |
| **실패 재시도** | 접근 전 `handled_tracks` 영구 차단 | 접근·확인 실패는 **15초 쿨다운**, 집기 완료/2회 실패만 영구 제외 |
| **유지된 검증 기능** | — | 카메라 12° 숙이기, 오도메트리 0.5초 정지 확인, 집기 실패 시 옆 14cm 대각선 재시도, 라이다 30초 복구, 배터리 예산 복귀, 수납 후 20초 복귀 대기 |

## 로컬 테스트 실행 (PC)

```powershell
.\.venv\Scripts\python.exe -m pytest members/hur-wan/robot/jubjub_client_v2/src/jubjub_robot/test/test_v2_collection_pipeline.py -v
```

## Jetson A/B 갈아끼우기 (Systemd 5개 서비스 유지)

기존 `~/jubjub_client`와 5개 `.service` 파일은 그대로 두고, `~/jubjub_client_v2`를 옆에 올려 환경변수 2줄로 스위칭합니다.

1. **Jetson으로 복사 및 빌드**
   ```bash
   # PC에서
   scp -r members/hur-wan/robot/jubjub_client_v2/src ubuntu@192.168.0.234:~/jubjub_client_v2/
   scp experiments/yolo_11s__compose-v1__compose-baseline_s0/runs/train/weights/best.pt \
       ubuntu@192.168.0.234:~/hurwan_ws/models/compose_v1_yolo11s_best.pt

   # Jetson에서
   source /opt/ros/humble/setup.bash
   source ~/ros2_ws/install/setup.bash
   cd ~/jubjub_client_v2 && colcon build --symlink-install
   bash ~/jubjub_client_v2/scripts/export_yolo11s_engine.sh
   ```
2. **스위치 전환 (`~/.config/jubjub/robot.env`)**
   ```bash
   # v2 활성화 (Slot B)
   export JUBJUB_WS="$HOME/jubjub_client_v2"
   export JUBJUB_MODEL_PATH="$HOME/hurwan_ws/models/compose_v1_yolo11s_best.engine"
   export JUBJUB_DETECTOR_HZ="4.0"
   ```
   `scripts/start_client.sh`, `scripts/navigation.sh`, `scripts/start_lidar_watchdog.sh`를 `~/hurwan_ws/scripts/`에 적용(기존 원본 백업 후)하고 서비스 재시작:
   ```bash
   sudo systemctl restart jubjub_navigation.service jubjub_lidar_watchdog.service jubjub_client.service
   ```
3. **10초 원복 (Slot A)**
   `~/.config/jubjub/robot.env`에서 아래 2줄만 바꾸고 재시작하면 어제 마지막 배포본(`04-detector-4hz`)으로 즉시 복귀합니다:
   ```bash
   export JUBJUB_WS="$HOME/jubjub_client"
   export JUBJUB_MODEL_PATH="$HOME/hurwan_ws/models/compose_v1_best.engine"
   ```
