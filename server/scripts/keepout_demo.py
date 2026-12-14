"""SLAM 지도 금지구역 에이전트 시연 스크립트예요. 로봇과 공용 DB 없이 내 컴퓨터에서 돌려요.

로봇 대신 이 스크립트가 로봇 토큰으로 지도를 올려요. 그러면 서버가 금지구역 후보를 만들고
검토 에이전트(실제 LLM)가 뒤에서 검토해요. 웹(W-05)에서 그 과정을 그대로 보여 줄 수 있어요.
시연 자료는 server/.keepout-demo/ 에만 만들어요 (git에 올라가지 않아요).

순서 (server 폴더에서, 명령 프롬프트(cmd) 기준):
    1. 시연 DB 만들기       .venv\\Scripts\\python scripts\\keepout_demo.py setup --password 비밀번호
    2. 서버 켜기 (새 창)    set DATABASE_URL=sqlite:///./.keepout-demo/demo.db
                            .venv\\Scripts\\python -m uvicorn app.main:app --port 8000
       (PowerShell이면 첫 줄 대신 $env:DATABASE_URL="sqlite:///./.keepout-demo/demo.db")
    3. 웹 켜기 (새 창)      cd ..\\web 다음 npm run dev → http://localhost:5173 에서 jubjub33으로 로그인
    4. 로봇 목록 > 줍봇 > 지도   ("아직 올린 지도가 없어요"가 보여요)
    5. 로봇 대신 지도 올리기  .venv\\Scripts\\python.exe scripts\\keepout_demo.py upload
       → 열어 둔 지도 화면에 바로 자동 후보 8개 + "검토 중" 안내 → 15초쯤 뒤 에이전트 제안과 설명이 생겨요
         (웹을 새로 고치면 로그아웃돼요. 새로 고치지 말고 기다려요)
    6. 에이전트 카드에서 적용 (또는 다시 검토)

LLM 키(LLM_API_KEY·LLM_MODEL)는 server/.env 값을 그대로 써요. 없으면 자동 후보까지만 보여요.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
DEMO = SERVER / ".keepout-demo"
DB_URL = "sqlite:///./.keepout-demo/demo.db"  # server 폴더 기준 (경로에 한글이 없게 상대 경로로 써요)
ROBOT_FILE = DEMO / "robot.json"
LOGIN_FILE = DEMO / "login.txt"
ROOM = SERVER / "tests" / "data" / "room_04"
ADMIN_LOGIN = "jubjub33"  # 실제 시연 계정과 같은 아이디


def setup(password: str | None) -> None:
    """시연 DB를 새로 만들어요: 총관리자 박줍줍, 승인된 공원·관리자, 로봇 줍봇(토큰 있음)."""
    os.chdir(SERVER)
    os.environ["DATABASE_URL"] = DB_URL
    sys.path.insert(0, str(SERVER))
    from app.agent import llm
    from app.core.db import Base, SessionLocal, engine
    from app.core.security import hash_password
    from app.models import Park, ParkCatalogEntry, Robot, User

    DEMO.mkdir(exist_ok=True)
    db_file = DEMO / "demo.db"
    if db_file.exists():
        try:
            db_file.unlink()
        except PermissionError:
            raise SystemExit(
                "시연 DB를 서버가 쓰고 있어요. 서버 창에서 Ctrl+C로 서버를 끈 뒤 다시 setup 해 주세요."
            ) from None
    Base.metadata.create_all(engine)

    password = password or f"Demo{secrets.token_hex(5)}7"
    token = secrets.token_urlsafe(32)
    corner = [(37.4, 126.9), (37.4, 127.1), (37.6, 127.1), (37.6, 126.9), (37.4, 126.9)]
    with SessionLocal() as db:
        db.add(
            ParkCatalogEntry(
                id=1,
                source_key="demo:1",
                dataset="demo",
                name="강의실 공원",
                address="서울",
                center_lat=37.5,
                center_lng=127.0,
                bounds={
                    "southWest": {"latitude": 37.4, "longitude": 126.9},
                    "northEast": {"latitude": 37.6, "longitude": 127.1},
                },
                area={"outer": [{"latitude": a, "longitude": b} for a, b in corner], "holes": []},
                source_url="https://www.openstreetmap.org/",
                source_license="ODbL-1.0",
                is_active=True,
            )
        )
        admin = User(
            login_id=ADMIN_LOGIN,
            password_hash=hash_password(password),
            name="박줍줍",
            phone="",
            email=f"{ADMIN_LOGIN}@admin.invalid",
            role="super_admin",
        )
        manager = User(
            login_id="manager1",
            password_hash=hash_password(password),
            name="한관리",
            phone="01000000000",
            email="manager1@example.invalid",
        )
        db.add_all([admin, manager])
        db.flush()
        now = datetime.now(UTC)
        park = Park(user_id=manager.id, catalog_id=1, status="approved", reviewed_by=admin.id, reviewed_at=now)
        db.add(park)
        db.flush()
        robot = Robot(
            name="줍봇",
            serial_no="JR-0001",
            park_id=park.id,
            assigned_at=now,
            auth_token_hash=hashlib.sha256(token.encode()).hexdigest(),
            token_issued_at=now,
        )
        db.add(robot)
        db.commit()
        robot_id = robot.id

    ROBOT_FILE.write_text(json.dumps({"robotId": robot_id, "token": token}), encoding="utf-8")
    LOGIN_FILE.write_text(f"{ADMIN_LOGIN}\n{password}\n", encoding="utf-8")
    print("시연 DB를 만들었어요: server/.keepout-demo/demo.db")
    print(f"웹 로그인: 아이디 {ADMIN_LOGIN} / 비밀번호 {password}  (server/.keepout-demo/login.txt에도 있어요)")
    if not llm.available():
        print("주의: server/.env에 LLM 키가 없어서 에이전트 검토 없이 자동 후보만 보여요.")
    print("다음: 서버를 켜요 (새 PowerShell 창, server 폴더)")
    print(f'  $env:DATABASE_URL="{DB_URL}"; .venv\\Scripts\\python.exe -m uvicorn app.main:app --port 8000')


def read_map_yaml(path: Path) -> dict:
    """map.yaml에서 필요한 값만 읽어요 (pyyaml 없이)."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition(":")
        values[key.strip()] = value.strip()
    return {
        "resolution": float(values["resolution"]),
        "origin": [float(v) for v in values["origin"].strip("[]").split(",")],
        "negate": int(values.get("negate", "0")),
        "occupiedThresh": float(values.get("occupied_thresh", "0.65")),
        "freeThresh": float(values.get("free_thresh", "0.25")),
    }


def upload(server: str, folder: Path) -> None:
    """로봇이 하듯 PUT /robot/slam-map으로 지도를 올려요."""
    if not ROBOT_FILE.exists():
        raise SystemExit("먼저 setup을 실행해 주세요.")
    robot = json.loads(ROBOT_FILE.read_text(encoding="utf-8"))
    body = {
        "name": folder.name,
        **read_map_yaml(folder / "map.yaml"),
        "image": base64.b64encode((folder / "map.pgm").read_bytes()).decode(),
    }
    request = urllib.request.Request(
        f"{server.rstrip('/')}/robot/slam-map",
        data=json.dumps(body).encode(),
        method="PUT",
        headers={
            "Content-Type": "application/json",
            "X-Robot-Id": str(robot["robotId"]),
            "Authorization": f"Bearer {robot['token']}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"지도를 올리지 못했어요 ({exc.code}): {exc.read().decode(errors='replace')}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"서버에 연결하지 못했어요. 서버를 켰는지 확인해 주세요: {exc.reason}") from exc
    keepout = result["keepout"]
    print(f"지도를 올렸어요: {folder.name} → 자동 후보 {len(keepout['rects'])}개 (금지구역 {keepout['id']}번)")
    if result["reviewRunId"]:
        print("검토 에이전트가 뒤에서 검토를 시작했어요. 웹 지도 화면에서 15초쯤 뒤 제안이 생겨요.")
    else:
        print("LLM이 설정되지 않아 검토는 시작하지 않았어요. 자동 후보만 보여요.")


def main() -> None:
    parser = argparse.ArgumentParser(description="SLAM 지도 금지구역 에이전트 시연 (로봇·공용 DB 없이)")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("setup", help="시연 DB를 새로 만들어요 (있던 시연 DB는 지워요)")
    make.add_argument("--password", help="웹 로그인 비밀번호 (없으면 새로 만들어요)")
    send = sub.add_parser("upload", help="로봇 대신 지도를 올려요 (서버가 켜져 있어야 해요)")
    send.add_argument("--server", default="http://127.0.0.1:8000")
    send.add_argument("--map", type=Path, default=ROOM, help="map.pgm·map.yaml이 있는 폴더 (기본 room_04)")
    args = parser.parse_args()
    if args.command == "setup":
        setup(args.password)
    else:
        upload(args.server, args.map)


if __name__ == "__main__":
    main()
