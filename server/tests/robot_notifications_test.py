import asyncio
from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy import select

from app.models import Notification, RobotTask, Route
from app.schemas.robot_protocol import RobotMessage
from app.services import robot_protocol
from tests import patrol_fixtures
from tests.robot_api_test import message, prepare

setup_client = patrol_fixtures.setup_client


def test_return_end_and_disconnect_notify_once(setup_client):
    client, db = setup_client
    robot = prepare(client, db)
    route = db.scalar(select(Route).where(Route.robot_id == robot.id))
    task = RobotTask(
        park_id=robot.park_id,
        robot_id=robot.id,
        task_type="patrol",
        route_id=route.id,
        trigger="request",
        started_at=datetime.now(UTC),
    )
    db.add(task)
    robot.status = "working"
    db.commit()
    status = {
        "state": "returning",
        "patrol_id": task.id,
        "position": {"x": 0, "y": 0, "yaw": 0},
        "battery_voltage": 11.4,
    }
    for _ in range(2):
        robot_protocol.process_message(db, robot.id, RobotMessage.model_validate(message("status", status)))
    end = RobotMessage.model_validate(message("patrol_end", {"patrol_id": task.id, "result": "stopped"}))
    robot_protocol.process_message(db, robot.id, end)
    robot_protocol.process_message(db, robot.id, end)
    robot_protocol.mark_offline(db, robot.id)
    robot_protocol.mark_offline(db, robot.id)
    types = list(db.scalars(select(Notification.notification_type)))
    assert types.count("patrol_returning") == 1
    assert types.count("patrol_stopped") == 1
    assert types.count("robot_offline") == 1


def test_push_worker_retries_after_failure_and_can_stop(monkeypatch):
    from app.services import notification_worker

    calls = []

    def dispatch(**kwargs):
        calls.append(kwargs["limit"])
        if len(calls) == 1:
            raise RuntimeError("temporary failure")

    async def sleep(seconds):
        assert seconds == 5
        if len(calls) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(notification_worker, "dispatch_pending_pushes", dispatch)
    monkeypatch.setattr(notification_worker.asyncio, "sleep", sleep)

    async def run():
        with suppress(asyncio.CancelledError):
            await notification_worker.push_loop()

    asyncio.run(run())
    assert calls == [50, 50]
