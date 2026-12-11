# Jubjub 별도 디버깅 화면

로봇의 일반 부팅 서비스와 서버 코드를 수정하지 않고 PC에서 띄우는 개발용 화면입니다. 화면은 PC의 `127.0.0.1:18767`에만 열립니다. `start.ps1`이 로봇의 `/home/ubuntu/jubjub_debug_hub`에 읽기 도구와 집기 시험 스크립트를 복사하고, 실행 중에만 깊이 조회 도구와 SSH 터널을 띄웁니다.

## 시작

1. 로봇 부팅 후 PC에서 `ssh jubjub-robot uptime`이 되는지 확인합니다.
2. 같은 PC에서 프로젝트 서버가 켜져 있는지 확인합니다. 기본 서버 주소는 `http://127.0.0.1:8000`입니다. 다른 PC에서 서버를 실행한다면 PowerShell에서 `$env:JUBJUB_SERVER_URL='http://주소:8000'`으로 지정합니다.
3. 이 폴더에서 `powershell -ExecutionPolicy Bypass -File .\start.ps1`을 실행합니다.
4. 브라우저에서 `http://127.0.0.1:18767`을 엽니다. 종료는 시작한 PowerShell 창에서 Ctrl+C입니다.

화면이 열린 상태에서 `python self_check.py`를 실행하면 지도·자원·4종 영상과 실물 동작 요청의 거부 조건을 확인합니다. 이 검사는 팔이나 차체를 움직이지 않습니다.

로봇 SSH 별칭을 바꾸려면 `$env:JUBJUB_ROBOT_HOST='별칭'`을 지정합니다. 지도 파일이 바뀌면 `$env:JUBJUB_MAP_YAML='/home/ubuntu/.../map.yaml'`을 지정합니다. 현재 기본값은 Nav2가 쓰는 `/home/ubuntu/jubjub-maps/room_04/map.yaml`입니다.

## 화면 데이터

| 영역 | 데이터 출처 |
| --- | --- |
| RGB + 상자, 센서 깊이 | 로봇의 별도 `depth_view.py`가 같은 시각의 ROS 프레임을 읽음 |
| Depth Anything, 보정 깊이 | 버튼을 누르면 별도 조회 도구가 `/jubjub/refine_depth`를 요청하고, 기존 `trash_detector` 프로세스가 `indoor_small.onnx`를 CPU에서 실행. 센서값을 우선하고 빈 영역만 보완 |
| SLAM 위치·순찰 지점 | 기존 서버의 `/robots/{id}/state`와 순찰 디버그 API. 지도는 로봇의 Nav2 PGM/YAML |
| 자원·서비스·로그 | 로봇에 SSH로 `probe.py` 실행. 로그는 허용한 서비스별 최근 100줄 |
| 집기 시험 | `approach_trial.py`는 로봇의 `jubjub_client/src` 코드를 사용하고, `pick_trial.py`는 설치된 `PickExecutor`를 호출. 계산 확인과 실제 실행을 구분 |

현재 관측 대상 자동 선택부터 manager의 접근·집기 흐름까지 확인하려면 로봇에서 다음 명령을 실행합니다. 기본 실행은 선택 결과만 출력합니다.

```bash
source ~/ros2_ws/install/setup.bash
source ~/jubjub_client/install/setup.bash
python3 ~/jubjub_debug_hub/approach_trial.py
# 주변을 비우고 차체 이동을 지켜볼 때만:
python3 ~/jubjub_debug_hub/approach_trial.py --execute
```

이 시험은 현재 위치에서 28 cm 이내의 관측 track 하나를 고릅니다. 접근 목표 이동은 최대 8 cm이며, 실제 위치가 시작점에서 12 cm를 벗어나거나 이동 준비 조건이 사라지면 취소를 요청합니다. 바닥 집기 높이 밖의 대상은 거부합니다. 로컬에서 한 번만 실행하며 서버에는 탐지·집기 결과를 보내지 않습니다. 집어 들어 올리는 단계까지만 시험하고 수납은 하지 않습니다.

RGB와 센서 깊이는 화면이 열려 있을 때 2초마다 갱신할 수 있습니다. 모델 보정을 누르면 그 프레임을 고정합니다. 모델 영상의 색은 상대 깊이이며, 보정 영상은 미터 단위입니다.

기존 깊이 도구의 18765 포트와 겹치지 않도록 이 화면의 로봇 깊이 도구는 18766 포트를 씁니다. 모델은 첫 보정 요청 때 `trash_detector`에 로딩되므로, 요청 뒤에는 로봇 RAM을 수백 MiB 더 사용할 수 있습니다. 이후 보정 요청은 같은 모델을 재사용합니다.

## 실물 동작 주의

- 지도 클릭은 좌표 입력만 합니다. 기존 순찰 디버그 화면의 미리보기 후 **실제 순찰 시작**을 눌러야 주행합니다.
- 집기 **계산 확인**은 팔을 움직이지 않습니다. **실제 집기**는 서버의 idle 상태, 최근 위치, WebSocket 연결, 현재 관측 track을 확인한 뒤 실행합니다. 로봇에서는 라이다·배터리·TF·서보·주행 상태를 다시 확인합니다.
- 집기 시험 결과가 불확실하면 자동 재시도하지 않습니다. 화면 종료나 요청 취소는 물리 정지가 아닙니다.
- 로봇 운영 서비스나 `jubjub_client` 설치 파일은 이 화면이 수정하지 않습니다.

## 확인용 명령

```powershell
ssh jubjub-robot 'systemctl status jubjub_client.service jubjub_lidar_watchdog.service --no-pager'
ssh jubjub-robot 'journalctl -u jubjub_lidar_watchdog.service -n 30 --no-pager'
```

PC가 닫혀 있으면 이 디버깅 화면은 동작하지 않습니다. 서버 연결이 끊겨도 자원·로그 조회는 가능하지만 순찰 발송과 실제 집기 시험은 거부됩니다.
