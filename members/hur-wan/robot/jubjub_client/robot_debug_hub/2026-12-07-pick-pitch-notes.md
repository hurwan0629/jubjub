# 집기 경로와 pitch 실험 기록 — 2026-12-07 KST

## 먼저 읽을 결론

- 차체 접근 목표는 성공 처리됐다. 14:31:51에 Nav2가 `succeeded`를 반환했다. 약 30.6 cm 앞의 track #1에 대해 목표 좌표는 현재 차체에서 약 10.6 cm 앞이었다. 실제 주행 거리는 따로 재지 않았다.
- 팔은 움직이지 않았다. `pick()`이 모든 팔 경유점의 IK를 먼저 계산하는데, 첫 경유점에서 고정 pitch 60°의 결과가 `success=True, pulse=[]`였기 때문이다. 이 결과를 코드가 `target_unreachable`로 처리했다.
- `pitch`는 집게 손가락의 열림이 아니라 집게 전체의 방향이다. 집게 개폐는 서보 ID 10, 팔 경로는 ID 1~5가 맡는다. 60°는 ID 5 하나의 각도가 아니다.
- 2026-12-07에 고정 pitch 제한을 없앴다. 현재 `pick()`은 75°를 우선 요청하고, 해가 없으면 -180°~180°에서 찾도록 한다. 14:50 재시험에서 첫 팔 경유점까지 움직였지만 위치 검증에서 멈췄다.

## 실패 당시 수치

| 항목 | 값 |
| --- | --- |
| 선택 대상 | track #1, 신뢰도 0.93, 차체에서 약 0.306 m |
| Nav2 접근 목표 | `(0.106, 0.007)` m, `succeeded` |
| 접근 후 물체 위치 (`base_footprint`) | `(0.2425, -0.0053, 0.0377)` m |
| 당시 팔 끝 TF 위치 | `(0.1044, 0, 0.2651)` m |
| 첫 팔 경유점 | `(0.1389, -0.0013, 0.2201)` m |
| FK 보정 뒤 첫 IK 요청 위치 | `(0.1385, -0.0018, 0.1874)` m |
| 이전 팔 펄스 ID 1~5 | `[499, 765, 8, 151, 500]` |
| 실패 응답 | `pitch=60°`, `success=True`, `pulse=[]` |

`success=True`만으로 IK 해가 있다는 뜻은 아니다. `/kinematics/set_pose_target`은 해를 못 찾으면 빈 `pulse`를 반환할 수 있다. `pick()`은 펄스 5개가 없으면 중단한다.

당시 로그의 핵심 순서는 `target_selected distance=0.306` → `navigation_finished result=succeeded` → `ik_failed step=1/6 ... pitch=60.0 ... pulses=[]` → `pick_finished ... reason=target_unreachable`였다.

## 계산 서비스만 조회한 결과

이 조회는 `/kinematics/set_pose_target`으로 **계산만** 요청했다. `/servo_controller`에 이동 명령을 보내지 않았다. 실패 당시 좌표와 FK 보정값을 재사용했다.

| 경유점 | pitch 60° 고정 | pitch 75° 고정 | 75° 우선, 범위 -180°~180° |
| --- | --- | --- | --- |
| 1 | 해 없음 | 해 있음 | 해 있음, 선택 75° |
| 2 | 해 없음 | 해 있음 | 해 있음, 선택 75° |
| 3 | 해 없음 | 해 있음 | 해 있음, 선택 75° |
| 4 | 해 있음 | 해 있음 | 해 있음, 선택 75° |
| 5 | 해 있음 | 해 있음 | 해 있음, 선택 75° |
| 6 | 해 있음 | 해 있음 | 해 있음, 선택 75° |

60°를 우선값으로 두고 범위만 넓히면 첫 경유점의 해가 나오지만 ID 3의 펄스가 `1`이다. 현재 코드의 안전 범위 `2~998`에 걸려 중단된다. 75° 우선값을 쓴 여섯 경유점은 모두 펄스 범위와 경유점 간 최대 변화량 390을 통과했다. 이는 **계산상 경로**일 뿐 실제 충돌·접촉·집기 성공을 증명하지 않는다.

## 이번 코드 변경과 위치

원본: `C:\LANG_CHAIN_2026\final-project\parkkeeper-jupjup\members\hur-wan\robot\jubjub_client\src\jubjub_robot\jubjub_robot\pick_executor.py`

| 위치 | 이전 | 현재 |
| --- | --- | --- |
| `check_pick_pose()` 사전 검사 | 우선 pitch 0°, 전체 범위 | 우선 pitch 75°, 전체 범위 |
| `pick()`의 6개 경유점 | pitch 60° 고정, 범위 `[60, 60]` | 우선 pitch 75°, 범위 `[-180, 180]` |
| `pick()` 로그 | 실패 경유점·IK 응답 | 위 내용에 더해 각 경유점의 선택된 `rpy`·펄스 |

로봇 원본 `/home/ubuntu/jubjub_client/src/jubjub_robot/jubjub_robot/pick_executor.py`와 설치본 `/home/ubuntu/jubjub_client/install/jubjub_robot/lib/python3.10/site-packages/jubjub_robot/pick_executor.py`에 같은 파일을 배포했다. SHA-256: `ef18cc1289ef1dea817d941328ba23ed345e458e6459c9e54554ca930446d92e`. `approach_trial.py`는 앞서 시험 전용 28 cm 선택 한도를 삭제해 manager 기본값을 사용한다. 시험용 차체 이동 감시 한도는 여전히 12 cm이다.

## 코드 흐름

1. `approach_trial.py`가 최신 track을 고르고 manager의 `_approach_and_pick()`을 호출한다.
2. manager가 Nav2로 물체 앞 약 20 cm까지 접근하고, 대상을 재확인한 뒤 `PickExecutor.pick()`을 호출한다.
3. `pick()`은 물체를 `base_footprint`로 변환하고, 현재 `end_effector_link` TF와 FK 차이를 계산한다.
4. 상부 4점·중간 1점·집기 1점의 IK와 펄스 한도를 **전부** 확인한다. 실패하면 아직 서보 이동 명령은 없다.
5. 경로가 유효할 때 ID 10을 130으로 열고, 팔 ID 1~5를 이동한 뒤 ID 10을 665로 닫고 들어 올린다.

URDF의 `end_effector_link`는 `link5` 로컬 z축으로 8 cm 떨어진 가상점이다. 실제로 두 집게 손가락이 물체를 무는 위치와 일치하는지는 실측하지 않았다. IK 모델은 집게 길이 `tool_link=0.117 m`를 별도로 사용한다. 두 모델 간의 위치 차이가 실제 접촉 오차에 기여하는지는 다음 시험에서 확인해야 한다.

`pitch`는 ID 5 서보의 각도가 아니라 집게 전체의 상하 기울기다. 아래를 0°, 위를 180°로 읽으면 안 된다. [Hiwonder의 유사한 팔 IK 설명](https://wiki.hiwonder.com/projects/rosorin-pro/en/latest/docs/8_Robotic_Arm_Motion_Control.html)은 0°를 지면과 평행, -90°를 위로 기운 상태로 설명한다. JetRover 실물의 부호와 영점은 아직 별도로 검증하지 않았다.

## 재확인 명령

로봇 SSH에서 아래 준비 명령을 실행한다.

```bash
source /home/ubuntu/ros2_ws/install/setup.bash
source /home/ubuntu/hurwan_ws/install/setup.bash
source /home/ubuntu/jubjub_client/install/setup.bash
```

대상 선택만 확인하며 로봇을 움직이지 않는 명령:

```bash
python3 /home/ubuntu/jubjub_debug_hub/approach_trial.py
```

실제 차체·팔 이동이 포함된 시험 명령은 `python3 /home/ubuntu/jubjub_debug_hub/approach_trial.py --execute`이다. 현재 코드에서 차체 이동 감시 한도는 12 cm이다. 로봇 로그의 한국시 표시는 `journalctl -u jubjub_client.service -o short-iso`로 볼 수 있다.

## 확인한 것과 다음에 볼 것

- 로봇에 배포한 설치본을 불러와 `test_pick_executor.py` 6개 테스트 통과. 소스 문법 검사 통과.
- 사용자가 14:50에 `approach_trial.py --execute`를 실행했다. 첫 팔 경유점 이동 후 `tip_position_unconfirmed`로 중단되어 집게 닫기와 들어 올리기는 실행되지 않았다. 별도 프로세스로 실행하는 `approach_trial.py`는 새 설치본을 읽는다. 이미 실행 중인 `jubjub_client.service`는 재시작 전까지 메모리에 적재된 이전 코드를 쓸 수 있다.
- 다음 실물 시험에서는 `ik_planned step=1/6...6/6`의 실제 선택 `rpy`, 첫 팔 이동, 집게 접촉점, 들어 올림 결과를 순서대로 기록한다. 넓어진 pitch 범위 때문에 다른 상황에서는 75°가 아닌 각도가 선택될 수 있다.

## 14:50 실물 시험: `tip_position_unconfirmed`

사용자가 `--execute`를 실행했다. 대상은 track #1, 거리 0.240 m였다. 차체 접근 조건 `distance > 0.25`에 걸리지 않아 차체 이동은 없었다. 6개 경유점의 IK는 모두 선택 pitch 75°로 성공했고, 첫 팔 이동과 집게 열기(ID 10=130)가 실행됐다. 이후 첫 경유점의 TF 실측 위치와 목표 위치가 14 mm를 넘어 `tip_position_unconfirmed`로 종료됐다. 다음 경유점과 집게 닫기는 실행되지 않았다.

시험 직후 로봇에서 **이동 명령 없이** 읽은 값:

| 항목 | 값 |
| --- | --- |
| 첫 경유점 목표 `end_effector_link` | `(0.1382635, -0.0012795, 0.2200972)` m |
| 실제 `end_effector_link` TF | `(0.1526935, -0.0016031, 0.2237634)` m |
| 목표와 실제 거리 | **14.892 mm**, 허용치 14 mm보다 0.892 mm 큼 |
| 첫 경유점 서보 목표 ID 1~5 | `[497, 567, 62, 182, 504]` |
| 실측 서보 ID 1~5, ID 10 | `[498, 567, 56, 180, 504, 130]` |
| 시작 자세의 TF−FK 보정 | 약 `(0.0000, 0.0004, 0.0313)` m |
| 첫 이동 뒤의 TF−FK 보정 | `(0.0208, -0.0005, 0.0404)` m |

서보 피드백은 목표에서 각 ID당 최대 6펄스 차이여서 기존의 20펄스 검사를 통과했다. 하지만 코드가 **시작 자세에서 계산한 TF−FK 오프셋을 모든 경유점에 고정 적용**한다. 첫 이동 뒤 이 오프셋의 x 성분이 약 2.1 cm 변했다. 집게 방향이 변할 때 고정된 세계좌표 오프셋으로 보정하는 방식이 위치 오차의 유력 원인이다. 서보의 잔여 오차도 섞여 있으므로 14 mm 허용치를 단순히 키우기 전에 두 좌표계의 도구 기준점을 맞추거나 자세별 변환을 적용해야 한다.

### 다음 시험용 변경

사용자 요청으로 `pick_executor.py`의 `tip_position_unconfirmed` 중단 조건(목표 TF와 실제 TF 차이 14 mm 초과)을 제거했다. 각 팔 이동 뒤 `base_xyz`, `tip_actual`, `tip_error_m`, `arm_actual`을 로그에 남긴다. 서보 목표와 실측 차이 20펄스 검사, 차체 이동 감시, TF 조회 실패 처리는 그대로다. 이 변경은 **TF 목표 위치가 크게 어긋나도 다음 경유점으로 계속 진행할 수 있다**는 뜻이다. 특히 마지막 하강은 바닥에 가까우므로 다음 실물 시험에서 각 경유점의 접촉 상황을 직접 확인해야 한다. FK↔TF 도구 기준점 차이의 근본 수정은 아직 하지 않았다.

## 14:53·14:54 실물 시험: Nav2 도착 판정 뒤 대상 재확인 실패

두 번 모두 track #1을 거리 **0.257 m**에서 선택했다. manager는 0.20 m 앞까지 가려고 지도 좌표 `(0.101, 0.010)`을 Nav2에 보냈다. Nav2 로그의 출발 위치는 `(0.05, 0.00)`이어서 목표까지 직선거리는 약 **0.051 m**였다. 로봇에서 조회한 `/controller_server`의 `goal_checker.xy_goal_tolerance`는 **0.08 m**다. 따라서 Nav2는 차체를 움직이지 않고 수십 ms 만에 `Reached the goal!`과 `succeeded`를 반환했다.

manager의 `_confirm_track()`은 차체에서 **0.25 m 이내**이며 새로 관측된 동일 track 두 번을 3초 안에 요구한다. 차체가 그대로 있고 물체가 약 0.257 m라면 거리 조건을 계속 넘어서 `target_confirmation_failed`가 된다. 따라서 이 실패는 앞서 제거한 팔 끝 14 mm 검사와 별개이며, 팔 집기 단계에는 들어가지 않았다. 시작 직후의 `map` TF 경고도 이후 `target_selected`가 나온 점을 보면 이번 중단의 직접 원인은 아니다.

수정 방향: Nav2의 `succeeded`만 믿지 말고 **실제 차체−물체 거리**를 접근 후 다시 확인한다. 25 cm 바깥이면 접근 목표를 재계산하거나, 이 접근에 필요한 더 작은 도착 허용 범위를 사용해야 한다. 아직 코드는 변경하지 않았다.

## 14:58 시험 조정: manager 집기 거리 25 cm → 35 cm

사용자 요청으로 `jubjub_manager.py`의 25 cm 조건 네 곳을 35 cm로 변경했다. 변경 지점은 차체 접근 시작 기준(`_approach_and_pick`), 주변 대상 선택(`_pick_nearby`), 정지 후 동일 track 두 번 확인(`_confirm_track`), 서버 ACK 후 최종 집기 직전 검사(`handle_detection`)다. Nav2의 8 cm 도착 허용치 때문에 25.7 cm 물체를 향해 실제로 움직이지 않아도, 이제 35 cm 안에서는 재확인 후 `PickExecutor.pick()`의 전체 IK 계획과 기존 서보 검사가 도달 가능 여부를 결정한다. IK가 가능해도 실제 집게 접촉이나 물체 파지 성공이 보장되는 것은 아니다.

로봇 원본과 설치본에 같은 파일을 배포했다. SHA-256: `feac9fc9a20ba307be35fe90b9991c48b257519fed26ebdb29dfd7116d087530`. 문법 검사를 통과했다. 이동 없이 `python3 /home/ubuntu/jubjub_debug_hub/approach_trial.py`를 실행해 track #1, 거리 0.257 m가 선택되는 것을 확인했다. `--execute` 실물 이동·팔 동작은 이 변경 후 아직 실행하지 않았다. 현재 실행 중인 `jubjub_client.service`는 재시작 전까지 이전에 적재한 manager 코드를 계속 쓸 수 있다. 별도 프로세스로 실행하는 `approach_trial.py`는 새 설치본을 읽는다.
설치본을 사용하는 로봇 환경에서 	est_depth_refinement_flow.py 3개 테스트를 실행해 모두 통과했다. 35 cm 경계의 실물 집기 결과는 아직 확인하지 않았다.

## 14:59 실물 시험과 15:02 서비스 재시작

35 cm manager 기준 적용 후 사용자가 `approach_trial.py --execute`를 실행했다. track #1을 0.257 m에서 선택했고, 팔의 여섯 IK 경유점을 모두 계획하고 실행했다. 마지막 경유점 목표 높이는 `base_footprint` 기준 0.010 m, 로그의 실제 `end_effector_link` 높이는 약 0.0066 m였다. 물체가 평평해서 파지에는 실패했다고 사용자가 관찰했다.

6단계는 시작점에서 목표 x,y·높이 8.5 cm로 향하는 25/50/75/100%의 네 점, 높이 4.75 cm의 중간점, 높이 1 cm의 집기점이다. 각 경유점 이동 전후 `check_base()`가 시작 지도 위치에 비해 평면 이동 1.5 cm 초과 또는 yaw 변화 3° 초과인지 확인한다. 이는 위치추정값 검사이며 IMU 흔들림 측정은 아니다. 이번 로그의 `base_moved`는 어느 값이 얼마나 변했는지 남기지 않아 실제 차체 밀림과 위치추정 튐을 구별할 수 없다.

집게를 다시 연 동작은 `move_gripper(665)` 후 실측 펄스가 620 이상일 때 실행하는 실패 처리 경로와 일치한다. 이는 집게가 거의 끝까지 닫혀 물체를 물었다는 증거가 없다는 판단이다. 그 분기에서 집게를 130으로 다시 열고 팔을 뒤로 빼려는데 `check_base()`가 `base_moved`를 발생시키면 최종 오류가 `grasp_unconfirmed` 대신 `base_moved`가 된다. 이번 로그에는 닫힌 집게의 실측 펄스와 차체 위치차가 없어서 해당 분기의 실행은 확정할 수 없지만, 마지막 경유점 뒤 약 6초의 간격과 사용자가 본 재개방 동작에 부합한다.

15:02 KST `start_app_node.service`와 `jubjub_client.service`를 재시작했다. `start_app_node`, `jubjub_client`, `jubjub_navigation`이 active이며 새 `trash_detector`, `trash_tracker`, `jubjub_client` 프로세스가 시작된 것을 확인했다.
## 15:11~15:13 빠른 집기 및 시각 확인 변경

사용자 요청으로 생산 코드의 함수·시그니처는 늘리지 않았다. `pick_executor.pick()`의 하강 계획을 시작→물체 위 8.5 cm→집기 높이 1 cm, 두 경유점으로 줄였다. 팔 이동 명령 duration은 각각 1.5초와 1.0초다. 닫기 후에는 집게를 다시 여는 분기를 제거하고, 물체 위로 들어 올린 뒤 시작 자세로 복귀한다. 기존 서보 피드백, IK, 관절 펄스 한도, 차체 위치 검사 등은 유지한다. 집게가 실제로 155펄스 이하이면 `gripper_not_closed`로 실패하며, 그렇지 않으면 관리자에게 시각 재확인을 맡긴다.

`jubjub_manager.handle_detection()`은 팔이 복귀한 뒤 새 `/trash_detections` 관측 프레임 두 번에서 원래 bbox와 겹치는 같은 class 후보가 없을 때에만 `collected`를 보고한다. 후보가 계속 보이거나 3초 안에 두 장의 새 프레임을 받지 못하면 `visual_confirmation_failed`다. 센서나 검출기가 물체를 놓치거나 팔이 원래 위치를 가리면 오판할 수 있으므로, 이 방법은 파지 자체의 물리적 증거가 아니다. `candidate_revision`은 같은 프레임을 두 번 세지 않기 위해 증가한다.

로봇 원본과 설치본 파일 SHA-256: `pick_executor.py`=`6f96832c9939db2019d6a915500cc83127ee9c1fe7af876f3a0b3ea19d24771b`, `jubjub_manager.py`=`6f51491315a39a97599da6288c4e217e56c158b386c76374de5224cdd5487a1a`. 로봇 환경에서 집기 테스트 6개와 깊이/시각 흐름 테스트 4개가 통과했다. 15:11 KST에 `jubjub_client.service`를 재시작했다. 첫 무동작 시험에서는 JPEG는 들어왔지만 `map_tracks=0 image_candidates=0`이라 대상 선택에서 끝났다. 팔 끝 TF가 `(0.295,-0.017,0.090)` m로 시작 높이 10 cm보다 낮아 추가 시험이 막히는 상태였다. 사용자의 요청으로 15:13 KST `start_app_node.service`를 재시작했고 팔 끝 TF가 `(0.104,0.000,0.265)` m로 올라왔다. 세 서비스는 active다. 사용자가 물체를 다시 놓은 뒤 실물 시험을 한 번 실행할 예정이다.
## 15:17~15:20 두 단계 집기 실물 시험

사용자가 390펄스 변화량 검사를 제거해달라고 요청했다. 이는 제조사 규격이 아니라 `pick_executor.py`에 있던 연속 경유점 간 보수적 소프트웨어 검사였다. 그 검사만 제거하고 서보 절대 펄스 범위 2~998, 계획 IK, 서보 피드백, 차체 이동 감시는 유지했다. 큰 점프 통과와 절대 범위 거절을 포함한 집기 테스트 6개가 로봇 환경에서 통과했다. 설치본 SHA-256은 두 번째 시간 조정 후 `6a00af3d40e5069624a6996156bd8236613978bafd62ed8a08dfc034816f9b6f`다.

첫 시험(15:17)은 대상 #1 거리 0.282 m에서 두 하강 경유점을 실행했고, 집게 실측 닫힘 650펄스, 팔 복귀 후 원래 bbox가 2프레임에서 안 보여 코드상 `collected`였다. 사용자는 물체가 들어 올려졌다가 **마지막 시작 자세 복귀 중 떨어졌음**을 확인했다. 직후 이동 없는 시험에서 같은 종류의 새 track #2가 거리 0.212 m로 관측됐다. 따라서 원래 bbox만 2프레임 비었다는 성공 판단은 낙하를 놓쳤다. 로그: `2026-12-07-fast-pick-trial.log`.

사용자 제안으로 내려가는 시간 1.5/1.0초는 유지하고 들어 올리기 2.5초, 시작 자세 복귀 3.0초로 늦췄다. 두 번째 시험(15:20)에서는 대상 #2 거리 0.211 m, 집게 닫힘 실측 648펄스였다. 마지막 집기 위치 목표 `(0.2073,-0.0380,0.0100)` m에 비해 실측 팔끝 `(0.2202,-0.0364,0.0152)` m로 약 14 mm 차이가 났다. 복귀 뒤 원래 bbox와 같은 class가 계속 보였고 `visual_confirmation_failed`를 반환했다. 사용자는 이번에는 물체를 물지 못했다고 관찰했다. 로그: `2026-12-07-slower-lift-trial.log`.

현재 코드에는 집기 직전 track 재확인과 팔이 완전히 복귀한 뒤 원래 이미지 bbox를 다시 확인하는 단계가 있다. **하강 중 물체 위치를 다시 관측하거나 팔끝 오차를 보정해 재조준하는 단계는 없다.**