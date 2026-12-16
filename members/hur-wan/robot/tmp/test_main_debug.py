import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from main import send_latest_debug_frame


def test_debug_latest_only():
    adapter = SimpleNamespace(
        ready=True, send_debug_frame=AsyncMock()
    )
    manager = SimpleNamespace(active_track_id=7)
    frame = {
        "stamp": {"sec": 10, "nanosec": 0},
        "frame_id": "odom",
        "jpeg": b"test",
        "tracks": [],
    }
    inputs = SimpleNamespace(
        get_debug_frame=Mock(return_value=frame)
    )

    async def run():
        stamp = await send_latest_debug_frame(
            adapter, manager, inputs, None
        )
        assert stamp == (10, 0)
        adapter.send_debug_frame.assert_awaited_once_with(
            frame, active_track_id=7
        )

        await send_latest_debug_frame(
            adapter, manager, inputs, stamp
        )
        assert adapter.send_debug_frame.await_count == 1

        newer = {**frame, "stamp": {"sec": 11, "nanosec": 0}}
        inputs.get_debug_frame.return_value = newer
        stamp = await send_latest_debug_frame(
            adapter, manager, inputs, stamp
        )
        assert stamp == (11, 0)
        assert adapter.send_debug_frame.await_count == 2

        adapter.ready = False
        assert await send_latest_debug_frame(
            adapter, manager, inputs, stamp
        ) == stamp
        assert adapter.send_debug_frame.await_count == 2

        adapter.ready = True
        inputs.get_debug_frame.return_value = None
        assert await send_latest_debug_frame(
            adapter, manager, inputs, stamp
        ) == stamp
        assert adapter.send_debug_frame.await_count == 2

    asyncio.run(run())


def test_debug_send_failure_drops_frame():
    adapter = SimpleNamespace(
        ready=True,
        send_debug_frame=AsyncMock(
            side_effect=ConnectionError("closed")
        ),
    )
    manager = SimpleNamespace()
    inputs = SimpleNamespace(
        get_debug_frame=Mock(return_value={
            "stamp": {"sec": 1, "nanosec": 2}
        })
    )

    async def run():
        stamp = await send_latest_debug_frame(
            adapter, manager, inputs, None
        )
        assert stamp == (1, 2)
        await send_latest_debug_frame(
            adapter, manager, inputs, stamp
        )
        assert adapter.send_debug_frame.await_count == 1

    asyncio.run(run())
