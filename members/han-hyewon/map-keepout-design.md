# SLAM 지도 금지구역 자동 만들기 (지도 후처리 에이전트) 설계

2026-12-11 · 한혜원 · 상태: 1단계(코드 자동화 + API) 구현, 2단계(에이전트) 설계

## 1. 왜 만드나요

로봇 라이다는 낮게 달려 있어서 책상·의자는 **다리만** 찍혀요. SLAM 지도에서는 책상 줄이 점선처럼 보이고, Nav2는 점 사이로 지나갈 수 있다고 착각해요. 그래서 지금은 사람이 지도를 보고 책상 줄을 사각형으로 재서 금지구역 지도(`keepout.pgm`)를 만들어 로봇에 넣어요.

- 장소가 바뀌거나 지도를 새로 만들면 다시 재야 해요.
- 금지구역이 로봇 안에만 있어서 앱·웹에서 보이지 않아요.
- 발표 때 "지도 후처리를 로봇에서 사람이 한다"는 게 자연스럽지 않아요.

목표: **지도를 올리면 서버가 금지구역 후보를 만들고, 에이전트가 검토·설명하고, 관리자가 승인하면 로봇이 받아 쓰기.**

## 2. 지금 로봇은 어떻게 하나요 (2026-12-11 로봇 확인)

| 항목 | 내용 |
|---|---|
| 실행 중인 코드 | `~/jubjub_client_v2` (`ros2 launch jubjub_robot nav2_keepout.launch.py`) |
| 지도 | `~/jubjub-maps/room_04/map.yaml`·`map.pgm` (195×219칸, 0.05m, origin −1.19, −1.89) |
| 금지구역 | 같은 폴더 `keepout.yaml`·`keepout.pgm` (검정 0 = 금지, 흰색 255 = 통과, `mode: scale`) |
| 금지구역 적용 | `nav2_map_server`가 `/keepout_filter_mask`로 발행 → **전역 costmap**의 `KeepoutFilter`만 사용 |
| 순찰 목표 보정 | `patrol_goal.py`: 목표가 금지구역 안이면 이어진 가까운 바닥으로 옮김 (반경 0.16m 여유) |

- 예전 코드(`~/func_jubjub/navigator.py`)는 `BANDS` 사각형 8개로 `make_keepout()`을 불러 `keepout.pgm`을 만들었어요. **지금 v2는 만들지 않고 있는 파일을 읽기만 해요.**
- 12-10 배포 때 `keepout.pgm`이 손으로 고쳐졌어요. 오른쪽 맨 아래 줄 시작이 y 0.21 → 0.71로 0.5m 줄었고, 나머지 7줄은 `BANDS`와 같아요. 즉 **정답은 `BANDS`가 아니라 로봇의 지금 `keepout.pgm`** 이에요.
- `map.pgm`은 원본(`map.before-cf9f0333.pgm`)과 2칸만 달라요 (검정 점 2개 지움).

![로봇 keepout과 BANDS](map-keepout/keepout-vs-bands.png)

초록 = 둘 다 금지, 빨강 = `BANDS`에만 있음 (12-10에 뺀 부분)

### 로봇 크기 (실행 중 설정값)

| 값 | 크기 | 파일 |
|---|---|---|
| 기종 | Hiwonder JetRover 메카넘 | `params-odom_publisher.yaml` |
| 전역 costmap 반경 (금지구역이 걸리는 곳) | 0.10m, 여유(inflation) 0.25m | `nav2_params_lidar_only.yaml` |
| 지역 costmap 반경 | 0.16m, 여유 0.26m | 같은 파일 |
| TEB 발자국 반경 | 0.16m (+ 최소 장애물 거리 0.10m) | `nav2_controller_teb_v2.yaml` |

→ 금지구역 사이 통로는 **로봇 지름 0.32m보다 넓으면 막지 않는 것**을 기준으로 해요.

## 3. 시험: 코드만으로 어디까지 되나요

`map-keepout/auto_keepout_trial.py` (numpy·Pillow만 사용)

1. 장애물 칸 중 **작은 점**(이어진 덩어리 20칸 이하)만 골라요. 벽은 큰 덩어리라 빠져요.
2. 점을 부풀려 **가까운 점끼리 한 무리**로 묶어요 (묶는 거리 0.40m).
3. 점이 30개 이상인 무리마다 **감싸는 사각형**을 금지구역으로 해요.

기준값은 여러 조합을 돌려 로봇 `keepout.pgm`과 가장 많이 겹치는 걸 골랐어요.

**결과: 로봇 금지구역과 65% 겹쳐요 (IoU 0.655, 아는 칸만 비교).**

![자동 결과와 로봇 keepout](map-keepout/auto-vs-keepout.png)

초록 = 둘 다, 파랑 = 자동만, 빨강 = 로봇만

| 다르게 나온 곳 | 원인 | 고치는 쪽 |
|---|---|---|
| 왼쪽 3·4번째 줄이 하나로 묶임 (사이 통로 0.45m) | 묶는 거리가 통로보다 김 | **에이전트**: 로봇이 지나갈 통로면 나누기 |
| 줄 끝이 벽까지 안 닿음 | 벽 쪽 점이 벽 덩어리에 붙어서 빠짐 | 코드 규칙: 벽과의 틈이 로봇 지름보다 좁으면 벽까지 늘리기 |
| 방 밖 잡음이 금지구역이 됨 (오른쪽 위) | 벽 바깥 점도 후보가 됨 | 코드 규칙: 방 바깥(벽 너머·모름 칸에 둘러싸인 곳)은 버리기 |
| 오른쪽 맨 아래 줄이 더 길게 나옴 | 12-10에 사람이 줄인 곳 (이유는 기록 없음) | 관리자 확인 화면에서 고치기 |

→ 기본 모양은 코드로 나오고, 남는 판단(통로를 막을지, 잡음인지)은 에이전트와 사람이 해요.

## 4. 전체 흐름

```
로봇: SLAM 끝 → map.pgm + map.yaml 업로드
        │
서버: ① 코드가 후보 계산 (services/map_keepout.py)
        작은 점 → 묶기 → 사각형 → 벽까지 늘리기 / 방 밖 버리기
      ② 에이전트가 후보 검토 (판단 로그 agent_runs·agent_steps + Langfuse)
        통로 나누기·잡음 빼기·경고, 이유를 해요체로 → 제안으로 저장
        │
관리자(웹): 지도 위에 금지구역을 겹쳐 보고 적용 / 고치기 / 거절
        │
서버: 적용하면 금지구역 버전 저장 (사각형 목록 + keepout.pgm·yaml)
        │
로봇: Nav2 켤 때 서버에서 받은 keepout.yaml·pgm을 mask로 사용
      (못 받으면 마지막으로 받은 파일 사용)
```

운영 에이전트와 같은 원칙이에요: **숫자·좌표는 코드가 계산하고, LLM은 판단과 설명만, 적용은 사람이.**

## 5. 코드가 하는 일 (LLM 없음)

| 단계 | 내용 | 기준값 (room_04 시험값) |
|---|---|---|
| a. 점 고르기 | 검정 칸 중 이어진 덩어리가 작은 것 | 20칸 이하 |
| b. 묶기 | 가까운 점끼리 한 무리 | 0.40m |
| c. 사각형 | 무리마다 감싸는 사각형 | 점 30개 이상 |
| d. 벽까지 늘리기 | 사각형과 벽 사이 틈이 좁으면 벽까지 | 로봇 지름 0.32m |
| e. 방 밖 버리기 | 벽 너머 후보 제외 | - |
| f. 검사 | 남는 통로 폭, 순찰 지점·분리수거장이 안에 들어가는지, 순찰 경로가 끊기는지 | 로봇 반경 0.16m |

결과는 SLAM 좌표 사각형 목록 + `keepout.pgm`이에요. 사각형으로 저장하면 웹에서 고치기 쉽고, 그림은 로봇이 바로 써요.

## 6. 에이전트가 하는 일

코드가 만든 후보를 **숫자로** 받아 판단해요 (크기, 점 수, 밀도, 이웃 후보와의 통로 폭, 가까운 순찰 지점까지 거리). 지도 그림을 LLM에 보여 주고 좌표를 받는 방식은 숫자가 틀리기 쉬워서 쓰지 않아요.

| 판단 | 예 |
|---|---|
| 나누기 | 두 줄 사이 통로가 0.32m보다 넓은데 한 무리로 묶였으면 나눠요 |
| 빼기 | 점 몇 개뿐이고 다른 줄과 멀면 지도 잡음으로 봐요 |
| 경고 | 순찰 지점·분리수거장이 금지구역 안이면 알려요 |
| 설명 | 왜 막는지 해요체로 써서 웹에 보여 줘요 |

| 도구 | 하는 일 |
|---|---|
| `get_keepout_candidates` | 후보 목록과 숫자 |
| `split_candidate` / `drop_candidate` / `merge_candidates` | 후보 고치기 (좌표는 코드가 다시 계산) |
| `preview_keepout` | 이대로 막았을 때 금지 칸 수, 남는 통로, 막히는 지점 |
| `check_route_reachable` | 순찰 경로가 끊기지 않는지 (지도 위 길찾기) |
| `save_keepout_proposal` / `finish` | 제안 저장, 마무리 |

## 7. 서버에 넣을 것

### DB
| 테이블 | 칸 |
|---|---|
| `slam_maps` | park_id, version, resolution, origin_x, origin_y, width, height, image_key(R2), uploaded_at, is_active (설계 3차 테이블을 앞당겨 씀) |
| `keepout_zones` | slam_map_id, version, rects(JSON, SLAM 좌표), mask_key(R2), status(proposed/applied/dismissed), agent_run_id, decided_by, decided_at |

### API
| 누가 | API | 내용 |
|---|---|---|
| 로봇 | `PUT /robots/me/slam-map` | 지도 올리기 → 후처리 시작 |
| 로봇 | `GET /robots/me/keepout` | 적용된 금지구역 (`keepout.yaml` 내용 + `keepout.pgm`) |
| 관리자(웹) | `GET /parks/{id}/slam-map`, `GET /parks/{id}/keepout-proposals` | 지도·금지구역 겹쳐 보기 |
| 관리자(웹) | `POST /keepout-proposals/{id}/apply`, `/dismiss` | 적용·거절 (사각형 수정 포함) |

### 로봇 쪽 변경 (로봇 담당)
- SLAM이 끝나면 지도를 한 번 올려요.
- Nav2를 켜기 전에 서버에서 `keepout.yaml`·`keepout.pgm`을 받아 `~/jubjub-maps/room_04/`에 저장해요. launch 파일(`mask:=`)은 그대로예요.
- 서버에 연결되지 않으면 마지막으로 받은 파일을 써요.

## 8. 단계

1. **코드 자동화 + 주고받기 API.** LLM 없이도 동작해요. 발표의 "자동 처리"는 이것만으로 충족돼요.
2. **에이전트 검토 + 웹 확인 화면.** 나누기·빼기 판단, 설명, 적용 흐름을 붙여요.
3. **평가.** 로봇 `keepout.pgm`을 정답으로 두고 코드만 vs 코드+에이전트의 겹침(IoU)과 통로 보존을 비교해요. 운영 에이전트 실험처럼 숫자로 보여 줘요.

## 9. 1단계 구현 결과 (2026-12-11)

LLM 없이 코드만으로 지도 → 금지구역 후보 → 관리자 적용 → 로봇 받기까지 돌아가요.

| 파일 | 내용 |
|---|---|
| `server/app/services/map_keepout.py` | 계산 (numpy만, DB 없음) |
| `server/app/services/slam_maps.py` | 저장·권한·상태 (proposed → applied / dismissed, 새 후보·새 적용이 오면 이전 것은 replaced) |
| `server/app/routers/slam_maps.py` | 로봇 API 2개 + 관리자 API 4개 (`server/README.md` 표) |
| `server/app/models/slam_map.py`, `alembic/versions/20261211_0021_slam_maps.py` | `slam_maps`, `keepout_zones` 테이블 |
| `server/tests/slam_maps_test.py`, `slam_maps_migration_test.py`, `tests/data/room_04/` | 계산·API·마이그레이션 테스트, room_04 지도와 로봇 keepout |

### 계산 규칙 (5장에서 바뀐 것)

1. **방 안 바닥**: 로봇이 지도를 만들기 시작한 자리(SLAM 0, 0)에서 이어진 빈 칸이에요. 방 밖 점은 이 바닥에서 2칸 안에 없으면 빼요.
2. **모르는 칸**: map_saver는 모르는 칸을 205로 써요. 빈 칸 기준값(0.25)으로는 빈 칸에 들어가서 따로 뺐어요. 이걸 안 빼면 방 밖까지 바닥이 돼서 IoU가 0.59로 떨어졌어요.
3. **작은 점** 20칸 이하, **묶는 거리** 0.5m, **무리 최소 점** 15개.
4. **통로로 나누기 (에이전트 대신 코드로)**: 사각형 안에 점이 1개 이하인 줄이 로봇 지름(0.32m) 이상 이어지면 나눠요. 통로는 사각형의 **긴 변과 나란한 것만** 봐요 (책상 줄 사이 통로). 짧은 변 방향으로도 나누면 책상 줄이 토막 났어요.
5. **벽까지 늘리기**: 네 변마다 벽(또는 모르는 칸)까지 틈의 중앙값이 0.32m보다 좁으면 그만큼 늘려요.

### room_04 결과

![서버 결과와 로봇 keepout](map-keepout/server-vs-keepout.png)

초록 = 둘 다, 파랑 = 서버만, 빨강 = 로봇만 (방 안 빈 바닥만 칠함)

| 방법 | 겹침 (방 안 빈 바닥 IoU) | 금지구역 수 |
|---|---|---|
| 3장 시험 (묶기 + 사각형만) | 0.66 | 9 (방 밖 잡음 포함) |
| 1단계 서버 코드 | **0.78** | 8 (책상 줄 8개) |

- 빈 바닥 26,748칸 중 둘 다 막음 10,022 / 서버만 1,607 / 로봇만 1,270칸.
- 계산 0.2초.
- **남은 차이 (2단계 에이전트·관리자 몫)**
  - 오른쪽 2·3번째 줄 사이 통로: 로봇 keepout은 0.55m, 서버는 0.30m예요. 의자 다리가 통로 쪽에 찍혀서 줄이 위로 늘었어요. 로봇 지름(0.32m)보다 좁아져서 지나갈 수 없어요. → "남는 통로 폭 검사"로 잡고, 에이전트가 줄을 줄일지 판단해요.
  - 왼쪽 2번째 줄 왼쪽 끝: 벽 쪽 점이 벽 덩어리에 붙어서 줄이 벽까지 안 닿았어요.
  - 왼쪽 맨 위 줄 위쪽: 서버가 0.35m 더 넓게 막았어요 (통로가 아니라 이동에는 영향 적음).

### 설계에서 바꾼 것

- 지도 그림은 R2 대신 **DB(bytea)** 에 저장해요. 수십 KB라 작고, R2 없이도 테스트·실행돼요.
- 금지구역 그림(keepout.pgm)은 저장하지 않고 사각형에서 그때그때 만들어요.
- 경로: 로봇 `PUT /robot/slam-map`, `GET /robot/keepout` (설계의 `/robots/me/...` 대신).
- 통로 나누기는 규칙이 분명해서 코드로 옮겼어요. 에이전트는 통로 폭 경고, 잡음 판단, 설명을 맡아요.

### 로봇 쪽에 필요한 변경 (로봇 담당)

- SLAM 저장 후: `map.yaml`을 읽어 `PUT /robot/slam-map`에 `{name, resolution, origin, negate, occupiedThresh, freeThresh, image: base64(map.pgm)}`로 보내요.
- Nav2 켜기 전: `GET /robot/keepout`의 `yaml`을 `keepout.yaml`로, `pgm`을 base64 풀어서 `keepout.pgm`으로 `~/jubjub-maps/room_04/`에 써요. 실패하면 있던 파일을 그대로 써요. launch 파일은 바꾸지 않아요.

## 10. 자료 위치

| 자료 | 위치 |
|---|---|
| room_04 지도 원본 | `C:\harwoon\최프\jubjub-maps\room_04\map.pgm`·`map.yaml` (저장소 밖) |
| 로봇에서 가져온 파일 (2026-12-11) | `C:\harwoon\최프\jubjub-maps\room_04\from_robot_20261211\` (지금 지도·keepout, v2 Nav2 설정, `navigator.py`, `patrol_goal.py`, 예전 `make_keepout.py`) |
| 시험 스크립트·그림 | `members/han-hyewon/map-keepout/` |

구현할 때 테스트용으로 `map.pgm`·`keepout.pgm`을 `server/tests/data/room_04/`에 넣어요 (각 43KB).

## 11. 정할 것

- 12-10에 오른쪽 맨 아래 줄을 줄인 이유 (로봇 담당에게 확인): 순찰 지점이나 분리수거장 때문이면 5-f 검사 규칙으로 넣어요.
- 금지구역을 공원(park)마다 둘지, 지도 버전마다 둘지: 지도 버전마다 두는 걸 기본으로 생각해요.
- 순찰할 때 팔을 접는지: 팔이 나와 있으면 로봇 지름 기준이 달라져요.
