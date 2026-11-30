import time
from unittest.mock import Mock

import pytest

rclpy = pytest.importorskip("rclpy")
pytest.importorskip("hurwan_robot_interfaces.msg")
from rclpy.duration import Duration
from geometry_msgs.msg import TransformStamped, Point
from sensor_msgs.msg import CompressedImage
from std_msgs.msg import UInt16
from tf2_ros import TransformException
from hurwan_robot_interfaces.msg import TrashTrack, TrashTrackArray

from robot_inputs import RobotInputs


@pytest.fixture
def node():
    rclpy.init()
    n = RobotInputs(Mock(), debug=True)
    n.tf_buffer = Mock()
    try:
        yield n
    finally:
        n.destroy_node()
        rclpy.shutdown()


def make_tracks(node, observed=True, empty=False):
    msg = TrashTrackArray()
    msg.header.frame_id = "odom"
    msg.header.stamp = node.get_clock().now().to_msg()
    if not empty:
        track = TrashTrack()
        track.track_id = 7
        track.class_name = "plastic"
        track.position = Point(x=1.0, y=2.0, z=0.0)
        track.observed = observed
        track.last_seen = msg.header.stamp
        if not observed:
            track.last_seen = (
                node.get_clock().now() - Duration(seconds=2)
            ).to_msg()
        msg.tracks = [track]
    return msg


def make_image(stamp):
    msg = CompressedImage(format="jpeg", data=[1, 2, 3])
    msg.header.stamp = stamp
    msg.header.frame_id = "camera_optical_frame"
    return msg


def test_battery(node):
    node.on_battery(UInt16(data=11480))
    assert node.battery_voltage == pytest.approx(11.48)


@pytest.mark.parametrize("observed", [True, False])
def test_map_transform_and_observation(node, observed):
    transform = TransformStamped()
    transform.header.frame_id = "map"
    transform.child_frame_id = "odom"
    transform.transform.translation.x = 2.0
    transform.transform.rotation.w = 1.0
    node.tf_buffer.lookup_transform.return_value = transform
    msg = make_tracks(node, observed=observed)
    node.on_tracks(msg)
    data = node.manager.update_tracks.call_args.args[0]
    assert len(data) == 1
    assert data[0]["track_id"] == 7
    assert data[0]["x"] == pytest.approx(3.0)
    assert data[0]["y"] == pytest.approx(2.0)
    assert data[0]["observed"] is observed
    assert data[0]["last_seen"]["sec"] == msg.tracks[0].last_seen.sec


def test_tf_failure(node):
    node.tracks_received_at = time.monotonic()
    node.tf_buffer.lookup_transform.side_effect = TransformException("missing")
    node.on_tracks(make_tracks(node))
    node.manager.update_tracks.assert_called_with([])
    assert node.tracks_received_at == 0.0


def test_stale_input(node):
    msg = make_tracks(node)
    msg.header.stamp = (
        node.get_clock().now() - Duration(seconds=6)
    ).to_msg()
    node.on_tracks(msg)
    node.manager.update_tracks.assert_called_with([])
    assert node.tracks_received_at == 0.0


def test_empty_frame(node):
    node.on_tracks(make_tracks(node, empty=True))
    node.manager.update_tracks.assert_called_with([])
    assert node.tracks_received_at > 0.0


def test_exact_sync_and_independent_tracks(node):
    msg = make_tracks(node, empty=True)
    node.tracks_sub.signalMessage(msg)
    node.manager.update_tracks.assert_called_with([])
    assert node.get_debug_frame() is None

    different_stamp = (
        node.get_clock().now() - Duration(seconds=1)
    ).to_msg()
    node.debug_image_sub.signalMessage(make_image(different_stamp))
    assert node.get_debug_frame() is None

    node.debug_image_sub.signalMessage(make_image(msg.header.stamp))
    frame = node.get_debug_frame()
    assert frame is not None
    assert frame["jpeg"] == bytes([1, 2, 3])
    assert frame["frame_id"] == "odom"
    assert frame["tracks"] == []

    node.debug_received_at -= 6.0
    assert node.get_debug_frame() is None


def test_debug_retains_odom_coordinates(node):
    msg = make_tracks(node, observed=False)
    node.on_debug_frame(make_image(msg.header.stamp), msg)
    frame = node.get_debug_frame()
    assert frame["tracks"][0]["position"]["x"] == 1.0
    assert frame["tracks"][0]["observed"] is False
    assert frame["frame_id"] == "odom"
