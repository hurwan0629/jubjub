"""Real loopback WebSocket integration tests. No ROS or hardware required."""
from __future__ import annotations

import asyncio
import base64
import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from websockets.asyncio.server import ServerConnection, serve

from jubjub_manager import JubjubManager, RobotState
from robot_types import DebugFrame, JsonObject
from server_adapter import ServerAdapter
from mock_robot import MockInputs, MockNavigator


HELLO: JsonObject = {
    "state": "idle", "patrol_id": None, "pending_count": 0,
    "position": {"x": 0.0, "y": 0.0, "yaw": 0.0}, "battery_voltage": 11.48,
}


async def wait_ready(adapter: ServerAdapter, task: asyncio.Task[None]) -> None:
    for _ in range(200):
        if adapter.ready:
            return
        if task.done():
            task.result()
            raise RuntimeError("Disconnected before ready")
        await asyncio.sleep(0.01)
    raise TimeoutError("Adapter did not become ready")


async def ack(socket: ServerConnection, request_id: str) -> None:
    await socket.send(json.dumps({
        "type": "ack", "request_id": request_id, "data": {"result": "ok"},
    }))


def test_hello_status_debug_and_retry() -> None:
    async def run() -> None:
        seen: list[JsonObject] = []
        finished = asyncio.Event()

        async def handler(socket: ServerConnection) -> None:
            hello = json.loads(await socket.recv())
            assert hello["type"] == "hello"
            await ack(socket, hello["message_id"])
            for _ in range(4):
                seen.append(json.loads(await socket.recv()))
            # Intentionally ignore first event transmission.
            await ack(socket, seen[-1]["message_id"])
            await finished.wait()

        async with serve(handler, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            adapter = ServerAdapter(f"ws://127.0.0.1:{port}", 1, "test-only")
            task = asyncio.create_task(adapter.run(HELLO))
            try:
                await wait_ready(adapter, task)
                await adapter.send_status({k: v for k, v in HELLO.items() if k != "pending_count"})
                frame: DebugFrame = {
                    "stamp": {"sec": 1, "nanosec": 2},
                    "frame_id": "odom", "image_frame_id": "mock_camera",
                    "jpeg": b"test payload", "tracks": [],
                }
                await adapter.send_debug_frame(frame, 7)
                with patch("server_adapter.EVENT_ACK_TIMEOUT_SECONDS", 0.1):
                    await adapter.send_event("patrol_end", {"patrol_id": 1, "result": "completed"})
                assert [m["type"] for m in seen] == ["status", "debug_frame", "patrol_end", "patrol_end"]
                assert base64.b64decode(seen[1]["data"]["jpeg"]) == frame["jpeg"]
                assert seen[1]["data"]["active_track_id"] == 7
                assert seen[2]["message_id"] == seen[3]["message_id"]
                assert not adapter.pending_events
            finally:
                finished.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert not adapter.ready

    asyncio.run(asyncio.wait_for(run(), timeout=5.0))


@pytest.mark.parametrize("mode", ["wrong", "missing"])
def test_hello_rejects_invalid_or_missing_ack(mode: str) -> None:
    async def run() -> None:
        async def handler(socket: ServerConnection) -> None:
            await socket.recv()
            if mode == "wrong":
                await ack(socket, str(uuid4()))
            await socket.wait_closed()

        async with serve(handler, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            adapter = ServerAdapter(f"ws://127.0.0.1:{port}", 1, "test-only")
            with patch("server_adapter.HELLO_ACK_TIMEOUT_SECONDS", 0.2):
                with pytest.raises(ValueError if mode == "wrong" else asyncio.TimeoutError):
                    await adapter.run(HELLO)
            assert not adapter.ready
    asyncio.run(asyncio.wait_for(run(), timeout=5.0))


def test_patrol_through_real_socket_with_fake_navigation() -> None:
    async def run() -> None:
        received: list[JsonObject] = []
        finished = asyncio.Event()

        async def handler(socket: ServerConnection) -> None:
            hello = json.loads(await socket.recv())
            await ack(socket, hello["message_id"])
            await socket.send(json.dumps({
                "type": "patrol_start", "message_id": str(uuid4()),
                "data": {"patrol_id": 1, "home": {"x": 0.0, "y": 0.0},
                         "points": [{"seq": 0, "x": 1.0, "y": 0.0}]},
            }))
            for _ in range(3):
                msg = json.loads(await socket.recv())
                received.append(msg)
                if msg["type"] != "ack":
                    await ack(socket, msg["message_id"])
            finished.set()
            await socket.wait_closed()

        async with serve(handler, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            adapter = ServerAdapter(f"ws://127.0.0.1:{port}", 1, "test-only")
            inputs = MockInputs()
            manager = JubjubManager(adapter, MockNavigator(inputs), inputs=inputs)
            tasks = [asyncio.create_task(adapter.run(HELLO)), asyncio.create_task(manager.command_loop())]
            try:
                await asyncio.wait_for(finished.wait(), timeout=4.0)
                assert manager.patrol_task is not None
                await manager.patrol_task
                assert manager.state == RobotState.IDLE
                assert [msg["type"] for msg in received] == ["ack", "point_arrived", "patrol_end"]
                assert received[0]["data"]["result"] == "accepted"
            finally:
                if manager.patrol_task is not None:
                    tasks.append(manager.patrol_task)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(asyncio.wait_for(run(), timeout=6.0))
