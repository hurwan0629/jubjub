import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import PointCloud2

class SensorProbe(Node):
    def __init__(self):
        super().__init__('sensor_probe')
        self.subscription = self.create_subscription(
            PointCloud2,
            '/depth_cam/depth/points',
            self.on_cloud,
            qos_profile_sensor_data,
        )

    def on_cloud(self, msg):
        fields = [field.name for field in msg.fields]
        stamp = msg.header.stamp
        self.get_logger().info(
            f'width={msg.width}, height={msg.height}, '
            f'point_slots={msg.width * msg.height}, dense={msg.is_dense}, '
            f'sensor_stamp={stamp.sec}.{stamp.nanosec:09d}',
            throttle_duration_sec=1.0,
	)


def main():
    rclpy.init()
    node = SensorProbe()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

if __name__=="__main__":
    main()
