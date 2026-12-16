"""Synthetic RGB-D source using actual ROS2 messages. ROS Humble required."""
from __future__ import annotations

import argparse
import math
import os
from pathlib import Path

import cv2
import numpy as np
from numpy.typing import NDArray
import rclpy
from cv_bridge import CvBridge
from geometry_msgs.msg import TransformStamped
from rclpy.duration import Duration
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CameraInfo, CompressedImage, Image
from std_msgs.msg import UInt16
from tf2_ros import StaticTransformBroadcaster, TransformBroadcaster
from hurwan_robot_interfaces.msg import TrashDetection, TrashDetectionArray, TrashTrack, TrashTrackArray

FRAME = "depth_cam_color_optical_frame"


class MockCamera(Node):
    def __init__(self, path: Path, depth_mm: int, mode: str) -> None:
        super().__init__("mock_camera")
        image = cv2.imread(str(path))
        if image is None:
            raise ValueError(f"Cannot open image: {path}")
        self.rgb: NDArray[np.uint8] = cv2.resize(image, (640, 360))
        self.depth: NDArray[np.uint16] = np.full((360, 640), depth_mm, dtype=np.uint16)
        self.depth_m: float = depth_mm / 1000.0
        self.mode = mode
        self.bridge = CvBridge()
        self.rgb_pub = self.create_publisher(Image, "/depth_cam/rgb/image_raw", qos_profile_sensor_data)
        self.depth_pub = self.create_publisher(Image, "/depth_cam/depth/image_raw", qos_profile_sensor_data)
        self.info_pub = self.create_publisher(CameraInfo, "/depth_cam/rgb/camera_info", qos_profile_sensor_data)
        self.jpeg_pub = self.create_publisher(CompressedImage, "/depth_cam/rgb/image_raw/compressed", 10)
        self.battery_pub = self.create_publisher(UInt16, "/ros_robot_controller/battery", 10)
        self.detections_pub = self.create_publisher(TrashDetectionArray, "/trash_detections", 10) if mode == "detections" else None
        self.tracks_pub = self.create_publisher(TrashTrackArray, "/trash_tracks", 10) if mode == "tracks" else None
        self.debug_pub = self.create_publisher(CompressedImage, "/trash_debug/image", 10) if mode != "camera" else None
        self.static_tf = StaticTransformBroadcaster(self)
        self.dynamic_tf = TransformBroadcaster(self)
        # Synthetic extrinsics only: optical +z -> base +x; +x -> base -y; +y -> base -z.
        self.static_tf.sendTransform([
            self.transform("map", "odom", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)),
            self.transform("base_footprint", FRAME, (0.0, 0.0, 0.3), (-0.5, 0.5, -0.5, 0.5)),
        ])
        self.create_timer(1 / 30, self.publish_tf)
        self.create_timer(0.2, self.publish_frame)

    def transform(self, parent: str, child: str, xyz: tuple[float, float, float],
                  quat: tuple[float, float, float, float]) -> TransformStamped:
        msg = TransformStamped()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id, msg.child_frame_id = parent, child
        msg.transform.translation.x, msg.transform.translation.y, msg.transform.translation.z = xyz
        msg.transform.rotation.x, msg.transform.rotation.y, msg.transform.rotation.z, msg.transform.rotation.w = quat
        return msg

    def publish_tf(self) -> None:
        self.dynamic_tf.sendTransform(self.transform("odom", "base_footprint",
            (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))

    def publish_frame(self) -> None:
        # Slightly delayed capture timestamp gives TF buffer time to receive samples.
        stamp = (self.get_clock().now() - Duration(seconds=0.1)).to_msg()
        rgb = self.bridge.cv2_to_imgmsg(self.rgb, encoding="bgr8")
        depth = self.bridge.cv2_to_imgmsg(self.depth, encoding="16UC1")
        info = CameraInfo(width=640, height=360, distortion_model="plumb_bob")
        info.k = [500.0, 0.0, 320.0, 0.0, 500.0, 180.0, 0.0, 0.0, 1.0]
        info.d = [0.0] * 5
        jpeg = self.bridge.cv2_to_compressed_imgmsg(self.rgb, dst_format="jpg")
        for msg in (rgb, depth, info, jpeg):
            msg.header.stamp = stamp
            msg.header.frame_id = FRAME
        self.rgb_pub.publish(rgb)
        self.depth_pub.publish(depth)
        self.info_pub.publish(info)
        self.jpeg_pub.publish(jpeg)
        self.battery_pub.publish(UInt16(data=11480))
        if self.debug_pub is not None:
            self.debug_pub.publish(jpeg)

        if self.detections_pub is not None:
            detection = TrashDetection(
                class_id=0, class_name="plastic", confidence=0.9,
                bbox=[270, 130, 370, 230], depth_sample_ratio=1.0,
                has_depth=True, depth_m=self.depth_m, has_point_camera=True,
            )
            detection.point_camera.z = self.depth_m
            msg = TrashDetectionArray(header=rgb.header, detections=[detection])
            self.detections_pub.publish(msg)

        if self.tracks_pub is not None:
            track = TrashTrack(
                track_id=1, class_id=0, class_name="plastic", confidence=0.9,
                bbox=[270, 130, 370, 230], depth_sample_ratio=1.0,
                depth_m=self.depth_m, observed=True, last_seen=stamp,
            )
            track.position.x = self.depth_m
            track.position.z = 0.3
            msg = TrashTrackArray(tracks=[track])
            msg.header.stamp, msg.header.frame_id = stamp, "odom"
            self.tracks_pub.publish(msg)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path)
    parser.add_argument("--depth-mm", type=int, default=800)
    parser.add_argument("--mode", choices=["camera", "detections", "tracks"], default="camera")
    args = parser.parse_args()
    if not 0 < args.depth_mm <= 65535:
        parser.error("depth-mm must be between 1 and 65535")
    if os.environ.get("ROS_LOCALHOST_ONLY") != "1" or os.environ.get("ROS_DOMAIN_ID") != "42":
        parser.error("Set ROS_LOCALHOST_ONLY=1 and ROS_DOMAIN_ID=42 for every test process")
    rclpy.init(args=[])
    node = MockCamera(args.image, args.depth_mm, args.mode)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
