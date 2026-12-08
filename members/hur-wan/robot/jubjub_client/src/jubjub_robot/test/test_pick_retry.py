import asyncio
import math
import unittest
from unittest.mock import AsyncMock

from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult


def track(track_id=1, stamp=1):
    return {
        "track_id": track_id, "class_id": 0, "class_name": "general",
        "material": "general", "confidence": .9, "bbox": [100, 100, 160, 160],
        "depth_m": .25, "depth_sample_ratio": .9, "observed": True,
        "last_seen": {"sec": stamp, "nanosec": 0},
        "x": .25, "y": 0.0, "z": .03,
    }


class Inputs:
    def __init__(self):
        self.position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.jpeg = b"frame"

    def ready(self):
        return True

    def motion_ready(self):
        return True

    def is_track_fresh(self, _stamp):
        return True

    async def grasp_point(self, _track):
        return None


class PickRetryTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(JubjubManager, "_box_near"), "local retry variant")
    def test_shifted_box_is_still_visible_near_original_place(self):
        self.assertTrue(JubjubManager._box_near([165, 100, 225, 160],
                                                [100, 100, 160, 160]))
        self.assertFalse(JubjubManager._box_near([350, 100, 410, 160],
                                                 [100, 100, 160, 160]))

    async def test_new_track_id_at_same_place_is_confirmed(self):
        manager = JubjubManager(object(), inputs=Inputs())
        manager.latest_tracks = [track()]

        async def observations():
            await asyncio.sleep(.06)
            manager.update_tracks([track(2, 2)])
            await asyncio.sleep(.06)
            manager.update_tracks([track(2, 3)])

        task = asyncio.create_task(observations())
        found = await manager._confirm_nearby_track(track())
        await task
        self.assertEqual(found["track_id"], 2)

    async def test_approach_uses_nearby_id_when_selected_id_disappears(self):
        picker = type("Picker", (), {"ready": lambda self: True})()
        manager = JubjubManager(object(), pick_executor=picker, inputs=Inputs())
        original, replacement = track(7), track(6, 2)
        manager.latest_tracks = [original]
        manager.refine_target = AsyncMock(return_value=original)
        manager._confirm_track = AsyncMock(return_value=None)
        manager._confirm_nearby_track = AsyncMock(return_value=replacement)
        manager.handle_detection = AsyncMock()

        await manager._approach_and_pick(original, {"seq": 0, "x": 0.0, "y": 0.0})

        manager._confirm_nearby_track.assert_awaited_once_with(original)
        manager.handle_detection.assert_awaited_once_with(replacement, image_candidate=None)

    async def test_two_yolo_frames_can_refine_without_a_map_track(self):
        inputs = Inputs()
        inputs.refine_candidate = AsyncMock(return_value=track(-3, 3))
        manager = JubjubManager(object(), inputs=inputs)

        async def observations():
            for stamp in (2, 3):
                await asyncio.sleep(.06)
                manager.update_candidates([{
                    "class_id": 0, "class_name": "general", "confidence": .9,
                    "bbox": [100, 100, 160, 160], "stamp": {"sec": stamp, "nanosec": 0},
                }])

        task = asyncio.create_task(observations())
        found = await manager._confirm_nearby_track(track())
        await task
        self.assertEqual(found["track_id"], -3)
        inputs.refine_candidate.assert_awaited_once()

    @unittest.skipUnless(hasattr(JubjubManager, "_side_retry_target"), "local retry variant")
    async def test_side_goal_faces_target_and_requires_actual_movement(self):
        inputs = Inputs()

        class Navigator:
            def __init__(self, move):
                self.move = move
                self.goal = None

            async def go_to(self, x, y, yaw=None):
                self.goal = (x, y, yaw)
                if self.move:
                    inputs.position = {"x": x, "y": y, "yaw": yaw}
                return NavigationResult.SUCCEEDED

        for move in (True, False):
            with self.subTest(move=move):
                inputs.position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
                navigator = Navigator(move)
                picker = type("Picker", (), {"ready": lambda self: True})()
                picker.verify_servos = AsyncMock(return_value=True)
                manager = JubjubManager(object(), navigator=navigator,
                                        pick_executor=picker, inputs=inputs)
                manager._confirm_nearby_track = AsyncMock(return_value=track(2, 2))
                manager.refine_target = AsyncMock(return_value=track(2, 2))
                result = await manager._side_retry_target(track())
                x, y, yaw = navigator.goal
                self.assertAlmostEqual(x, .04)
                self.assertAlmostEqual(y, -.14)
                self.assertAlmostEqual(yaw, math.atan2(.14, .21))
                self.assertEqual(result is not None, move)
                self.assertEqual(manager._confirm_nearby_track.await_count, int(move))

    @unittest.skipUnless(hasattr(JubjubManager, "_side_retry_target"), "local retry variant")
    async def test_visible_target_gets_one_retry_before_deposit(self):
        inputs = Inputs()
        inputs.grasp_point = AsyncMock(return_value=({"x": .24, "y": .02, "z": .03}, math.pi / 4, .09))
        picker = type("Picker", (), {})()
        picker.ready = lambda: True
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(True, None))
        adapter = type("Adapter", (), {})()
        adapter.send_event = AsyncMock()
        manager = JubjubManager(adapter, pick_executor=picker, inputs=inputs)
        manager.latest_tracks = [track()]
        manager.collection_attempts = 1
        manager.refine_target = AsyncMock(return_value=track())
        manager._pick_visual_status = AsyncMock(side_effect=["present", "absent"])
        manager._confirm_nearby_track = AsyncMock(return_value=track(2, 2))
        manager._side_retry_target = AsyncMock(return_value=track(2, 2))

        await manager.handle_detection(track())

        self.assertEqual(picker.pick.await_count, 2)
        for call in picker.pick.await_args_list:
            self.assertEqual(call.kwargs["grasp_axis_map"], math.pi / 4)
            self.assertEqual((call.args[0]["x"], call.args[0]["y"]), (.24, .02))
        picker.deposit.assert_awaited_once_with("general")
        self.assertEqual(manager.collection_attempts, 2)
        self.assertEqual([call.args[0] for call in adapter.send_event.await_args_list],
                         ["detection", "pick_result"])
        self.assertEqual(adapter.send_event.await_args_list[-1].args[1]["result"], "collected")


if __name__ == "__main__":
    unittest.main()
