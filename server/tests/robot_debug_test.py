"""Debug telemetry is opt-in, authenticated and does not enter the persisted protocol."""

import base64
from io import BytesIO

from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import create_access_token
from app.models import RobotMessageReceipt
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client


def test_debug_disabled(setup_client, monkeypatch):
    client, db = setup_client
    robot = prepare(client, db)
    monkeypatch.setattr(get_settings(), "robot_debug_enabled", False)
    assert client.get("/debug/robots").status_code == 404
    assert client.get(f"/debug/robots/{robot.id}/telemetry").status_code == 404


def test_debug_frame_and_ownership(setup_client, monkeypatch):
    client, db = setup_client
    robot = prepare(client, db)
    monkeypatch.setattr(get_settings(), "robot_debug_enabled", True)
    path = f"/debug/robots/{robot.id}/telemetry"
    assert client.get("/debug/robots").status_code == 200
    assert client.get(path).json()["connected"] is False
    other, _ = create_access_token(2)
    assert client.get(path, headers={"Authorization": f"Bearer {other}"}).status_code in (403, 404)
    image = BytesIO()
    Image.new("RGB", (16, 16)).save(image, "JPEG")
    jpeg = base64.b64encode(image.getvalue()).decode("ascii")
    data = {
        "stamp": {"sec": 1, "nanosec": 0}, "frame_id": "odom",
        "image_frame_id": "camera", "jpeg": jpeg, "tracks": [
            {
                "track_id": 1, "class_id": 0, "class_name": "plastic",
                "confidence": 0.9, "bbox": [1, 1, 10, 10],
                "depth_m": 0.5, "depth_sample_ratio": 1.0, "observed": True,
                "last_seen": {"sec": 1, "nanosec": 0},
                "position": {"x": 0.5, "y": 0.0, "z": 0.1},
            }
        ], "active_track_id": 1,
    }
    frame = message("debug_frame", data)
    hello = {
        "state": "idle", "patrol_id": None, "position": {"x": 1, "y": 2, "yaw": 0},
        "battery_voltage": 12, "pending_count": 0,
    }
    with client.websocket_connect(
        "/ws/robots", headers={"X-Robot-Id": str(robot.id), "Authorization": "Bearer robot-test-token"}
    ) as ws:
        ws.send_json(message("hello", hello))
        assert ws.receive_json()["data"]["result"] == "ok"
        ws.send_json(message("debug_frame", {**data, "jpeg": "not-a-jpeg"}))
        ws.send_json(frame)
        # A subsequent hello ACK is a processing barrier. Debug frames must not send ACKs/errors.
        barrier = message("hello", hello)
        ws.send_json(barrier)
        assert ws.receive_json()["request_id"] == barrier["message_id"]
        response = client.get(path)
        assert response.status_code == 200, response.text
        snapshot = response.json()
        assert snapshot["connected"] is True
        assert snapshot["frame_count"] == 1
        assert snapshot["dropped_frames"] == 1
        assert snapshot["frame"]["data"] == data
        assert client.get(path, params={"after": frame["message_id"]}).json()["frame"] is None
        assert any(e["type"] == "hello" for e in snapshot["events"])
        assert db.scalar(select(RobotMessageReceipt).where(
            RobotMessageReceipt.message_id == frame["message_id"]
        )) is None
    assert client.get(path).json()["frame"] is None
