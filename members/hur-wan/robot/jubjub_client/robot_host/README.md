# 로봇 실행 상태 복사본 (2026-12-02)

`ubuntu@192.168.0.234`에서 가져온 실행 관련 파일이다. `src/`는 로봇의
`~/jubjub_client/src`와 맞췄고, 이 폴더는 로봇에 있는 별도 작업 공간의 설정과
운동학 소스다. `build/`, `install/`, `log/`, 모델 가중치, 인증 환경 파일은 제외했다.

## 현재 실행 순서

1. 부팅 후 `start_app_node.service`가 `ros2 launch bringup bringup.launch.py`를 실행한다.
2. bringup이 컨트롤러, 카메라, 라이다, 데모 앱을 실행한다. A1 라이다 드라이버는
   `peripherals/launch/include/sllidar_a1.launch.py`에서 `/dev/lidar`를 연다.
3. 별도 셸의 `before_app.sh`가 `kill_demos.sh --kill` 후 `navigation.sh`를 실행한다.
   이 셸은 `start_app_node.service`에 종속되지 않아 순서가 보장되지 않는다.
4. 또 다른 셸의 `start_client.sh`가 `jubjub_robot.launch.py`를 실행한다.
   이 launch는 detector, tracker, client 중 하나가 끝나면 셋 모두 종료한다.
5. client의 `main.py`는 ROS 입력, 서버 연결, 명령, 상태 전송, 순찰 감시를 실행한다.
   그중 한 작업이 끝나면 나머지를 종료한다. 서버 연결 종료와 순찰 예외가 여기에 해당한다.

현재 `start_app_node.service`는 `Restart=no`다. `before_app.sh`와
`start_client.sh`는 별도 systemd 서비스가 아니다.

## 동작 경계

- `kinematics`는 `/kinematics/set_pose_target`에서 서보 목표 펄스를 **계산**한다.
  계산 결과를 실제 서보에 보내는 수거 동작은 이 클라이언트에 없다.
- `PickExecutor.ready()`는 `False`이고 수거를 시작하지 않는다. 물체 접근 경로,
  팔 도달 범위, 그리퍼 개폐값, 수거함 위치를 확인하기 전에는 이 상태를 유지한다.
- `lidar_watchdog.py`는 로봇 소스에 있지만 현재 launch에서 실행하지 않는다.
  라이다가 살아 있으면서 오래된 시리얼 fd를 쥔 경우에는 `respawn`만으로 복구되지 않는다.
- 서버 연결이 끊기면 현재 WebSocket 작업이 종료되고 client 전체가 내려간다.
  순찰 중 전송 실패도 순찰 감시를 통해 client 종료로 이어질 수 있다.

## 현재 적용된 임시 설정

`start_app_node.service.d/10-jubjub.conf`는 bringup의 데모 앱을 기다렸다가
`kill_demos.sh --kill`을 실행한다. 이후 `jubjub_navigation.service`를 시작한다.
navigation 서비스에는 `need_compile=False`가 필요하다. 지금은 다른 사용자가
수동으로 Nav2를 실행 중이라 systemd navigation 서비스는 중지해 중복을 피한다.
`jubjub_client.service`는 설치되어 있지만 navigation에서 자동 시작하지 않는다.
로봇의 원래 navigation 서비스 파일은
`/etc/systemd/system/jubjub_navigation.service.before_nav_only_20261202`에 백업했다.

서버 재연결, 순찰 실패 귀환, 라이다 복구, 실제 수거 동작은 아직 별도로 검증해야 한다.
