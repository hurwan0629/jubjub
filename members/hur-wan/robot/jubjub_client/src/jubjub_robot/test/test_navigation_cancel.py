import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from jubjub_robot.navigator import Navigator
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult


class CancelTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_ack_waits_for_terminal_then_odometry_without_duplicate_cancel(self):
        ack = asyncio.get_running_loop().create_future()
        nav = Navigator.__new__(Navigator)
        nav._busy, nav._cancel_sent = True, False
        nav._cancel_lock = asyncio.Lock()
        nav.CANCEL_ACK_SECONDS = .02
        nav.goal_handle = SimpleNamespace(cancel_goal_async=Mock(return_value=ack))
        inputs = SimpleNamespace(wait_stopped=AsyncMock(return_value=True))
        manager = JubjubManager(object(), navigator=nav, inputs=inputs)
        async def terminal():
            await asyncio.sleep(.08)
            return NavigationResult.CANCELED
        move = asyncio.create_task(terminal())
        self.assertEqual(await manager._cancel_move(move, 'collection'), NavigationResult.CANCELED)
        inputs.wait_stopped.assert_awaited_once()
        await nav.cancel()
        nav.goal_handle.cancel_goal_async.assert_called_once()
        ack.set_result(SimpleNamespace(goals_canceling=[1]))
        await asyncio.sleep(0)

    async def test_terminal_cancel_without_physical_stop_is_rejected(self):
        manager = JubjubManager(object(), navigator=SimpleNamespace(cancel=AsyncMock()),
                                inputs=SimpleNamespace(wait_stopped=AsyncMock(return_value=False)))
        async def terminal():
            return NavigationResult.CANCELED
        move = asyncio.create_task(terminal())
        with self.assertRaisesRegex(RuntimeError, 'navigation_stop_unconfirmed'):
            await manager._cancel_move(move, 'collection')
