# 로봇 연결 시뮬레이터

[줍줍 홈](../../README.md) · [문서 목록](../../docs/README.md)

[robot_sim.py](robot_sim.py)는 실물 없이 서버 인증과 상태 갱신, 재접속을 시험합니다. `patrol_start`와 `patrol_stop`에 `rejected / not_supported`를 반환하는 것이 정상입니다. 카메라 영상이나 팔 동작은 생성하지 않습니다.

## 실행

1. [서버](../../server/README.md)를 실행하고 테스트 전용 로봇 ID와 토큰을 준비합니다. 운영 로봇의 토큰을 재발급하면 기존 연결이 끊길 수 있습니다.
2. 저장소 루트에서 다음 명령으로 등록된 기기를 확인합니다. 신규 발급이 필요하면 [토큰 발급 절차](../../server/ROBOT_PROTOCOL_API.md)를 따릅니다.

```powershell
server/.venv/Scripts/python.exe server/scripts/robot_token.py --list
```

3. 같은 터미널에서 테스트 기기의 값을 입력합니다. 기본 연결 주소는 `ws://127.0.0.1:8000/ws/robots`입니다.

```powershell
$env:ROBOT_ID = Read-Host "테스트 로봇 ID"
$env:ROBOT_TOKEN = [System.Net.NetworkCredential]::new("", (Read-Host "테스트 토큰" -AsSecureString)).Password
try {
    server/.venv/Scripts/python.exe robot/simulator/robot_sim.py
} finally {
    Remove-Item Env:ROBOT_TOKEN
}
```

서버에서 WebSocket 연결 후 인증 응답을 확인합니다. 앱에서는 로봇 이름과 배터리 상태를 확인한 뒤 `Ctrl+C`로 종료합니다.

## 연결 상태별 기대 결과


| 상황 | 시뮬레이터 | 서버 |
|---|---|---|
| 정상 접속 | `← ack {'result': 'ok'}` 후 3초마다 `→ status` | `robot_states`의 status·위치·배터리·last_seen_at 갱신 |
| 토큰이 틀림 | `멈춤: 인증 실패 (HTTP 403)`, 재시도 안 함 | 접속 거절 로그 |
| 같은 id로 하나 더 켬 | 먼저 켠 쪽이 `멈춤: … 교체됐어요` (종료 코드 4001) | 새 연결만 유지 |
| 토큰 재발급 | `멈춤: 토큰이 바뀌었거나…` (4003·4401) | 예전 토큰 연결을 끊음 |
| 시뮬레이터를 끔 (Ctrl+C) | | `robot_states.status`가 `offline` |
| 서버를 끔 | 1 → 2 → 4 … 최대 30초 간격으로 재접속 | 다시 켜면 자동으로 붙음 |
| 10초 넘게 소식 없음 | 서버가 끊음 (4000) → 재접속 | `offline`으로 바꾸고 연결 정리 |

## 서버 쪽 코드

- `server/app/routers/robot_protocol.py`: `/ws/robots` 접속·인증·메시지 처리, 순찰 시작·중지·토큰 재발급 API
- `server/app/services/robot_protocol.py`: 메시지별 저장 (hello·status·지점 도착·탐지·오류 등)
- `server/app/services/robot_connections.py`: 접속 중인 로봇 연결 보관 (메모리)
- `server/app/services/robot_tokens.py`, `server/scripts/robot_token.py`: 토큰 발급
- 자세한 규칙: `server/ROBOT_PROTOCOL_API.md`
