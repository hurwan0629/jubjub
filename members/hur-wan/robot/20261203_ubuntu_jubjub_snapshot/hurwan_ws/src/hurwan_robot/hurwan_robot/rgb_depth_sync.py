import time
import numpy as np
import rclpy
import cv2
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image
from message_filters import Subscriber, ApproximateTimeSynchronizer
from cv_bridge import CvBridge


class RgbDepthProbe(Node):
    def __init__(self):
        super().__init__('rgb_depth_probe')
        self.bridge = CvBridge()
        self.done = False

        qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT)
        self.rgb = Subscriber(
            self, Image, '/depth_cam/rgb/image_raw', qos_profile=qos)
        self.depth = Subscriber(
            self, Image, '/depth_cam/depth/image_raw', qos_profile=qos)

        # 촬영 시각 차이가 0.1초 이내인 두 메시지를 한 콜백에 전달
        self.sync = ApproximateTimeSynchronizer(
            [self.rgb, self.depth], queue_size=10, slop=0.1)
        self.sync.registerCallback(self.on_pair)

    def on_pair(self, rgb_msg, depth_msg):
        rgb = self.bridge.imgmsg_to_cv2(rgb_msg, desired_encoding='bgr8')
        depth = self.bridge.imgmsg_to_cv2(
            depth_msg, desired_encoding='passthrough')

        assert rgb.shape[:2] == depth.shape, 'RGB/Depth 크기가 다릅니다'

        rgb_ns = rgb_msg.header.stamp.sec * 1_000_000_000 + rgb_msg.header.stamp.nanosec
        depth_ns = depth_msg.header.stamp.sec * 1_000_000_000 + depth_msg.header.stamp.nanosec
        u, v = rgb_msg.width // 2, rgb_msg.height // 2

        print(f'시각 차이: {abs(rgb_ns - depth_ns) / 1_000_000:.1f} ms')
        print(f'RGB: {rgb.shape}, 깊이: {depth.shape}, 자료형: {depth.dtype}')
        print(f'중앙 픽셀 ({u}, {v})의 깊이 원시값: {int(depth[v, u])}')
        print(f'RGB frame: {rgb_msg.header.frame_id}')
        print(f'깊이 frame: {depth_msg.header.frame_id}')
        print(f'유효 픽셀: {(depth > 0).sum()}/{depth.size}')
        rg = 100
        roi = depth[v-rg:v+rg, u-rg:u+rg]  # 중앙 주변 100×100
        print(type(depth), roi.shape)
        print(f'이 영역의 0: {(roi == 0).sum()}/{roi.size}')

        with np.printoptions(threshold=roi.size + 1, linewidth=1000):
            print(roi)
        overlay = rgb.copy()
        overlay[depth == 0] = (0, 0, 255)  # OpenCV의 BGR에서 빨강
        result = cv2.addWeighted(rgb, 0.5, overlay, 0.5, 0)
        assert cv2.imwrite('/tmp/rgb_depth_missing.png', result)
        print('저장: /tmp/rgb_depth_missing.png')

        self.done = True


rclpy.init()
node = RgbDepthProbe()
try:
    deadline = time.monotonic() + 15
    while rclpy.ok() and not node.done and time.monotonic() < deadline:
        rclpy.spin_once(node, timeout_sec=1.0)
    if not node.done:
        print('15초 동안 짝지어진 RGB/깊이 프레임을 받지 못했습니다.')
finally:
    node.destroy_node()
    if rclpy.ok():
        rclpy.shutdown()
