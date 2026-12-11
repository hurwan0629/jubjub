import json
import time

import numpy as np
import rclpy
from cv_bridge import CvBridge
from message_filters import ApproximateTimeSynchronizer, Subscriber
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import CameraInfo, Image

# from std_msgs.msg import String
from hurwan_robot_interfaces.msg import TrashDetection, TrashDetectionArray

from ultralytics import YOLO


class TrashDetector(Node):
    def __init__(self):
        super().__init__('trash_detector')

        self.declare_parameter(
            'model_path', '/home/ubuntu/hurwan_ws/models/best.pt'
        )
        self.declare_parameter('confidence', 0.4)
        self.declare_parameter('max_hz', 2.0)
        self.declare_parameter('depth_unit_m', 0.001)

        model_path = self.get_parameter('model_path').value
        self.confidence = float(self.get_parameter('confidence').value)
        max_hz = float(self.get_parameter('max_hz').value)
        self.depth_unit_m = float(self.get_parameter('depth_unit_m').value)

        if max_hz <= 0 or self.depth_unit_m <= 0:
            raise ValueError('max_hz와 depth_unit_m은 0보다 커야 합니다')

        self.min_interval = 1.0 / max_hz
        self.last_run = float('-inf')
        self.camera_info = None

        self.bridge = CvBridge()
        self.model = YOLO(model_path)

        image_qos = QoSProfile(
            depth=1,
            reliability=ReliabilityPolicy.BEST_EFFORT,
        )

        self.rgb_sub = Subscriber(
            self, Image, '/depth_cam/rgb/image_raw',
            qos_profile=image_qos,
        )
        self.depth_sub = Subscriber(
            self, Image, '/depth_cam/depth/image_raw',
            qos_profile=image_qos,
        )

        self.sync = ApproximateTimeSynchronizer(
            [self.rgb_sub, self.depth_sub],
            queue_size=10,
            slop=0.1,
        )
        self.sync.registerCallback(self.on_pair)

        self.create_subscription(
            CameraInfo,
            '/depth_cam/rgb/camera_info',
            self.on_camera_info,
            image_qos,
        )
        self.publisher = self.create_publisher(
            TrashDetectionArray, '/trash_detections', 10
        )

        self.declare_parameter('publish_debug_image', False)
        publish_debug_image = self.get_parameter('publish_debug_image').value

        self.debug_publisher = None
        if publish_debug_image:
            self.debug_publisher = self.create_publisher(Image, '/trash_detector/debug_image', image_qos)

    def on_camera_info(self, msg: CameraInfo):
        self.camera_info = msg

    def on_pair(self, rgb_msg: Image, depth_msg: Image):
        now = time.monotonic()
        if now - self.last_run < self.min_interval:
            return
        self.last_run = now

        if depth_msg.encoding != '16UC1':
            self.get_logger().warning(
                f'예상하지 못한 깊이 형식: {depth_msg.encoding}'
            )
            return

        rgb: np.ndarray = self.bridge.imgmsg_to_cv2(
            rgb_msg, desired_encoding='bgr8'
        )
        depth: np.ndarray = self.bridge.imgmsg_to_cv2(
            depth_msg, desired_encoding='passthrough'
        )

        if rgb.shape[:2] != depth.shape:
            self.get_logger().warning('RGB와 Depth 크기가 다릅니다')
            return
        if rgb_msg.header.frame_id != depth_msg.header.frame_id:
            self.get_logger().warning('RGB와 Depth frame_id가 다릅니다')
            return

        result = self.model(
            rgb, conf=self.confidence, verbose=False
        )[0]
        height, width = depth.shape

        message = TrashDetectionArray()
        message.header = rgb_msg.header

        for box in result.boxes:
            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
            x1, x2 = max(0, x1), min(width, x2)
            y1, y2 = max(0, y1), min(height, y2)
            if x1 >= x2 or y1 >= y2:
                continue

            u = (x1 + x2) / 2.0
            v = (y1 + y2) / 2.0

            # bbox 중앙 절반에서 0이 아닌 깊이값을 조사
            half_w = max(1, (x2 - x1) // 4)
            half_h = max(1, (y2 - y1) // 4)
            region = depth[
                max(y1, int(v) - half_h):min(y2, int(v) + half_h),
                max(x1, int(u) - half_w):min(x2, int(u) + half_w),
            ]
            valid = region[region > 0]
            valid_ratio = (
                float(valid.size / region.size) if region.size else 0.0
            )

            depth_m = None
            point_camera = None

            if valid.size:
                depth_m = float(np.median(valid)) * self.depth_unit_m

                info = self.camera_info
                if (
                    info is not None
                    and info.width == width
                    and info.height == height
                    and info.header.frame_id == rgb_msg.header.frame_id
                    and info.k[0] > 0
                    and info.k[4] > 0
                ):
                    fx, fy = info.k[0], info.k[4]
                    cx, cy = info.k[2], info.k[5]
                    point_camera = {
                        'x': (u - cx) * depth_m / fx,
                        'y': (v - cy) * depth_m / fy,
                        'z': depth_m,
                    }

            class_id = int(box.cls[0])
            # output['detections'].append({
            #     'class_id': class_id,
            #     'class_name': result.names[class_id],
            #     'confidence': float(box.conf[0]),
            #     'bbox': [x1, y1, x2, y2],
            #     'depth_m': depth_m,
            #     'depth_sample_ratio': valid_ratio,
            #     'point_camera': point_camera,
            # })
            detection = TrashDetection()
            detection.class_id = class_id
            detection.class_name = result.names[class_id]
            detection.confidence = float(box.conf[0])
            detection.bbox = [x1, y1, x2, y2]
            detection.depth_sample_ratio = valid_ratio
            
            if depth_m is not None:
                detection.has_depth = True
                detection.depth_m = depth_m

            if point_camera is not None:
                detection.has_point_camera = True
                detection.point_camera.x = point_camera['x']
                detection.point_camera.y = point_camera['y']
                detection.point_camera.z = point_camera['z']

            message.detections.append(detection)
            
        # message = String() message.data = json.dumps(output, ascii_encoding="utf-8")
        self.publisher.publish(message)
        
        # 이미지는 publish_debug_image 파라미터가 True이면 
        # /trash_detector/debug_image 에서 publish
        if (
            self.debug_publisher is not None
            and self.debug_publisher.get_subscription_count() > 0
        ):
            annotated = result.plot()
            debug_msg = self.bridge.cv2_to_imgmsg(annotated, encoding='bgr8')
            debug_msg.header = rgb_msg.header
            self.debug_publisher.publish(debug_msg)

        self.get_logger().info(
            f"{len(message.detections)}개 탐지 결과 발행"
        )


def main(args=None):
    rclpy.init(args=args)
    node = TrashDetector()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
