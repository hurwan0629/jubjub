"""Show observed trash tracks in RViz and print clicked surface points in metres."""
import rclpy
from geometry_msgs.msg import PointStamped
from hurwan_robot_interfaces.msg import TrashTrackArray
from rclpy.duration import Duration
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time
from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener
from visualization_msgs.msg import Marker, MarkerArray


class PickView(Node):
    def __init__(self):
        super().__init__("jubjub_pick_view")
        self.tf = Buffer()
        self.listener = TransformListener(self.tf, self)
        self.markers = self.create_publisher(MarkerArray, "/jubjub_debug/pick_tracks", 1)
        self.create_subscription(TrashTrackArray, "/trash_tracks", self.show_tracks, qos_profile_sensor_data)
        self.create_subscription(PointStamped, "/clicked_point", self.show_click, 10)

    def show_tracks(self, msg):
        markers = []
        observed = [track for track in msg.tracks if track.observed]
        if observed:
            try:
                transform = self.tf.lookup_transform(
                    "base_footprint", msg.header.frame_id, Time.from_msg(msg.header.stamp)
                )
            except TransformException as error:
                self.get_logger().warning(str(error), throttle_duration_sec=5.0)
                return
            for track in observed:
                point = do_transform_point(PointStamped(header=msg.header, point=track.position), transform)
                for kind in (Marker.SPHERE, Marker.TEXT_VIEW_FACING):
                    marker = Marker(header=point.header, ns=str(track.track_id), id=kind, type=kind)
                    marker.pose.position.x = point.point.x
                    marker.pose.position.y = point.point.y
                    marker.pose.position.z = point.point.z
                    marker.pose.orientation.w = 1.0
                    marker.color.r, marker.color.g, marker.color.b, marker.color.a = 1.0, 0.36, 0.12, 1.0
                    marker.lifetime = Duration(seconds=1.0).to_msg()
                    if kind == Marker.SPHERE:
                        marker.scale.x = marker.scale.y = marker.scale.z = 0.012
                    else:
                        marker.pose.position.z += 0.025
                        marker.scale.z = 0.015
                        marker.text = f"#{track.track_id} ({point.point.x:.3f}, {point.point.y:.3f}, {point.point.z:.3f})"
                    markers.append(marker)
        self.markers.publish(MarkerArray(markers=markers))

    def show_click(self, msg):
        p = msg.point
        self.get_logger().info(f"clicked [{msg.header.frame_id}] x={p.x:.3f} y={p.y:.3f} z={p.z:.3f} m")


if __name__ == "__main__":
    rclpy.init()
    node = PickView()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
