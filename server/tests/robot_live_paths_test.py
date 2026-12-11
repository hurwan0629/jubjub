"""순찰 중 지나갈 경로(patrol_route)·지나간 경로(patrol_trail) 수신과 live-path 조회를 검증해요."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import get_settings
from app.models import Park
from app.services import robot_live_paths
from tests import patrol_fixtures
from tests.patrol_path_test import task_for
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client
HEADERS_TOKEN = "Bearer robot-test-token"


@pytest.fixture(autouse=True)
def clear_paths():
    robot_live_paths._latest.clear()
    yield
    robot_live_paths._latest.clear()


def connect(client, robot):
    return client.websocket_connect("/ws/robots", headers={"X-Robot-Id": str(robot.id), "Authorization": HEADERS_TOKEN})


def hello(ws):
    ws.send_json(
        message(
            "hello",
            {"state": "idle", "position": {"x": 0, "y": 0, "yaw": 0}, "battery_voltage": 11.4, "pending_count": 0},
        )
    )
    assert ws.receive_json()["data"]["result"] == "ok"


def path(kind, patrol_id, points, occurred_at=None):
    body = message(kind, {"patrol_id": patrol_id, "points": [{"x": x, "y": y} for x, y in points]})
    if occurred_at is not None:
        body["occurred_at"] = occurred_at.isoformat()
    return body


def sync(ws, task):
    """경로 메시지에는 답이 없어서, 답이 오는 메시지로 앞선 메시지 처리가 끝났는지 맞춰요."""
    ws.send_json(message("point_arrived", {"patrol_id": task.id, "seq": 0, "result": "arrived"}))
    assert ws.receive_json()["data"]["result"] == "ok"


def test_route_and_trail_are_served_with_coordinates(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        ws.send_json(path("patrol_route", task.id, [(0, 0), (0, 111.195), (0, 0)]))
        ws.send_json(path("patrol_trail", task.id, [(0, 0), (0, 0.2)]))
        sync(ws, task)
        response = client.get(f"/robots/{robot.id}/live-path")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["taskId"] == str(task.id)
        assert [p["y"] for p in body["route"]] == [0, 111.195, 0]
        assert body["route"][1]["latitude"] == pytest.approx(37.501)
        assert body["route"][1]["longitude"] == pytest.approx(127.0)
        assert len(body["trail"]) == 2

        # 늦게 도착한 옛 경로는 최신 경로를 덮지 않고, 새 경로는 통째로 바꿔요.
        old = datetime.now(UTC) - timedelta(minutes=1)
        ws.send_json(path("patrol_trail", task.id, [(9, 9)], occurred_at=old))
        ws.send_json(path("patrol_trail", task.id, [(0, 0), (0, 0.2), (0, 0.4)]))
        sync(ws, task)
        assert [p["y"] for p in client.get(f"/robots/{robot.id}/live-path").json()["trail"]] == [0, 0.2, 0.4]


def test_finished_or_foreign_patrol_paths_are_ignored(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    finished = task_for(db, robot, result="completed")
    with connect(client, robot) as ws:
        hello(ws)
        ws.send_json(path("patrol_route", finished.id, [(0, 0), (1, 1)]))
        ws.send_json(path("patrol_route", 999999, [(0, 0), (1, 1)]))
        task = task_for(db, robot)
        sync(ws, task)
        assert robot_live_paths._latest == {}
        body = client.get(f"/robots/{robot.id}/live-path").json()
        assert body == {"taskId": str(task.id), "route": [], "trail": []}


def test_no_active_patrol_returns_empty(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    response = client.get(f"/robots/{robot.id}/live-path")
    assert response.status_code == 200, response.text
    assert response.json() == {"taskId": None, "route": [], "trail": []}


def test_invalid_path_messages_answer_robot_message_invalid(setup_client, monkeypatch):
    client, db = setup_client
    robot = prepare(client, db)
    monkeypatch.setattr(get_settings(), "robot_live_path_max_points", 3)
    with connect(client, robot) as ws:
        hello(ws)
        task = task_for(db, robot)
        bad = message("patrol_trail", {"patrol_id": task.id, "points": [{"x": "far", "y": 0}]})
        ws.send_json(bad)
        assert ws.receive_json()["code"] == "robot_message_invalid"
        ws.send_json(path("patrol_trail", task.id, [(0, 0)] * 4))
        assert ws.receive_json()["code"] == "robot_message_invalid"
        # 연결은 그대로 유지돼요.
        sync(ws, task)


def test_missing_anchors_keep_map_coordinates(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    task = task_for(db, robot)
    db.get(Park, robot.park_id).anchor_points = []
    db.commit()
    robot_live_paths._latest[robot.id] = {"patrol_id": task.id, "route": [(1.0, 2.0)]}
    body = client.get(f"/robots/{robot.id}/live-path").json()
    assert body["route"] == [{"x": 1.0, "y": 2.0, "latitude": None, "longitude": None}]
    assert body["trail"] == []
