# 로봇 실행 설정 (2026-12-02)

`robot_host/`는 `ubuntu@192.168.0.234`의 서비스, 스크립트, vendor launch와
kinematics 소스를 기록한다. `src/`는 로봇의 `~/jubjub_client/src`와 맞춘다.
모델 가중치와 인증 환경 파일은 복사하지 않았다.

## 부팅부터 실행까지

1. `start_app_node.service`가 controller, camera, A1 lidar 등 vendor bringup을 실행한다.
2. `ExecStartPost=prepare_jubjub.sh`가 데모 앱이 뜰 시간을 준 뒤
   `kill_demos.sh --kill`을 실행하고 데모 앱이 남지 않았는지 확인한다.
3. `jubjub_navigation.service`가 `before_app.sh` → `navigation.sh`로 Nav2를 실행한다.
   `need_compile=False`는 vendor launch 파일을 소스 디렉터리에서 읽는 설정이다.
4. Nav2 서비스는 `jubjub_lidar_watchdog.service`, 계산 전용
   `jubjub_kinematics.service`, `jubjub_client.service`를 함께 요청한다.
   client 서비스는 `start_client.sh` → `jubjub_robot.launch.py`로
   detector, tracker, Python client를 실행한다.
5. detector/tracker가 종료되면 launch가 해당 노드를 다시 띄운다.
   client가 예상 밖에 종료되면 서비스가 launch 전체를 재시작한다.

2026-12-02 기동 점검에서는 다섯 서비스가 모두 active가 되고 client의 서버
hello ACK, `/scan_raw` 약 8Hz, watchdog HEALTHY, kinematics 시작을 확인했다.
배터리가 정지 상태에서 10.066V까지 내려가 하드웨어 서비스를 수동 정지했다.
현재 다섯 서비스는 inactive다. 다음 부팅에서 2~4가 자동 시작되므로
충전된 배터리와 작업 공간을 먼저 확인해야 한다.

## 순찰 중 복구

- WebSocket 단절은 3초 간격으로 재접속한다. 이벤트는 같은 ID로 ACK까지
  재전송한다. 지점 기록은 순서대로 보내면서 이동을 계속하고, Home에
  도착한 뒤 밀린 기록과 종료 기록의 ACK를 기다린다.
- 연속 두 지점 실패, 예상 밖 취소, 복구 가능한 순찰 예외는 Home 귀환을
  시도한다. 목표 결과를 확인할 수 없으면 `Navigator`가 추가 이동을 막는다.
- 라이다 watchdog은 `/scan_raw`가 끊긴 상태에서 `/dev/lidar`가 다시
  나타나면 `sllidar_node`만 종료한다. A1 launch의 `respawn`이 다시 띄운다.
  이동은 라이다 상태가 신선하고 배터리가 10.0V 이상일 때만 허용한다.

## 남은 물리 검증과 한계

- `PickExecutor.ready()`는 계속 False다. IK 서비스는 서보 목표를 계산만
  하며 실제 팔/그리퍼/수거함 이동은 하지 않는다. 그리퍼 값, 팔 충돌 범위,
  수거함 위치가 측정되기 전에는 활성화하지 않는다.
- 이벤트 대기와 순찰 상태는 메모리에 있다. client 프로세스가 순찰 중
  강제 종료되면 미확인 이벤트와 진행 상태를 자동 복원하지 못한다.
- 실제 서버 단절, USB 재연결, 주행 귀환, 팔 동작은 낮은 배터리와
  정지 요청 때문에 시험하지 않았다. 로봇의 기존 소스는
  `~/jubjub_backup_20261202/`에 백업했다.
