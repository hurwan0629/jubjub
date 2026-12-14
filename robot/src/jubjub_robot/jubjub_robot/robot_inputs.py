import asyncio
import math
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from builtin_interfaces.msg import Time as TimeMsg
from .patrol_policy import MIN_DRIVE_VOLTAGE
from .motion_stop import StopMonitor
from .robot_types import DebugFrame, ImageCandidate, MapTrack, Pose, Stamp, TrackMetadata

if TYPE_CHECKING:
    from .robot_ports import TrackReceiver

from geometry_msgs.msg import PointStamped, PoseWithCovarianceStamped
from hurwan_robot_interfaces.msg import TrashDetectionArray, TrashTrack, TrashTrackArray
from hurwan_robot_interfaces.srv import RefineDepth
from message_filters import Subscriber, TimeSynchronizer
from nav_msgs.msg import OccupancyGrid, Path, Odometry

from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time

from sensor_msgs.msg import CameraInfo, CompressedImage
from std_msgs.msg import Bool, UInt16

from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener


KST = timezone(timedelta(hours=9))


def tf_error_kst(error: Exception) -> str:
    def replace(match: re.Match[str]) -> str:
        when = datetime.fromtimestamp(int(match[1]), KST)
        return f"{when:%Y-%m-%d %H:%M:%S}.{match[2].ljust(9, '0')} KST"

    return re.sub(r"\b(\d{10})\.(\d{1,9})\b", replace, str(error))


class RobotInputs(Node):

    MAX_AGE_SEC = 5.0
    FUTURE_TOLERANCE_SEC = 0.5
    MIN_MOTION_VOLTAGE = MIN_DRIVE_VOLTAGE

    def __init__(self, manager: "TrackReceiver", debug: bool = False) -> None:
        super().__init__("jubjub_robot_inputs")

        self.manager = manager
        self.observation_after_ns = 0
        self.stop_monitor = StopMonitor()

        # Latest observations
        self.position: Pose | None = None
        self.odom_position: Pose | None = None
        self.map_grid: OccupancyGrid | None = None
        self.keepout_mask: OccupancyGrid | None = None
        self.global_costmap: OccupancyGrid | None = None
        self.battery_voltage: float | None = None
        self.jpeg: bytes | None = None
        self.latest_plan: tuple[int, list[tuple[float, float]]] | None = None
        self.trail_patrol_id: int | None = None
        self.trail: list[tuple[float, float]] = []
        self.battery_received_at: float = 0.0
        self.lidar_healthy = False
        self.lidar_received_at = 0.0

        self.jpeg_received_at = 0.0
        self.tracks_received_at = 0.0
        self.latest_candidates: list[ImageCandidate] = []
        self.candidate_frames: deque[list[ImageCandidate]] = deque(maxlen=12)
        self.refine_client = self.create_client(RefineDepth, "/jubjub/refine_depth")
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, "/initialpose", 10)

        # Debug state
        self.debug_frame: tuple[CompressedImage, TrashTrackArray] | None = None
        self.debug_received_at = 0.0
        self.debug_updated = asyncio.Event()

        # TF
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(
            self.tf_buffer, self
        )

        # Subscribers
        self.create_subscription(
            UInt16,
            "/ros_robot_controller/battery",
            self.on_battery,
            10,
        )

        self.create_subscription(Bool, "/jubjub/lidar_healthy", self.on_lidar_health, 10)
        self.create_subscription(Odometry, "/odom", self.on_odom, qos_profile_sensor_data)
        self.create_subscription(OccupancyGrid, "/map", self.on_map,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(Path, "/plan", self.on_plan, 1)
        self.create_subscription(OccupancyGrid, "/keepout_filter_mask", self.on_keepout,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(OccupancyGrid, "/global_costmap/costmap", self.on_global_costmap, 1)
        self.create_subscription(CameraInfo, "/depth_cam/rgb/camera_info", self.on_camera_info, qos_profile_sensor_data)

        self.create_subscription(
            CompressedImage,
            "/depth_cam/rgb/image_raw/compressed",
            self.on_image,
            10,
        )

        self.tracks_sub = Subscriber(
            self,
            TrashTrackArray,
            "/trash_tracks",
            qos_profile=10,
        )

        self.tracks_sub.registerCallback(self.on_tracks)
        self.create_subscription(TrashDetectionArray, "/trash_detections", self.on_detections, 10)

        # Debug synchronization
        if debug:
            self.debug_image_sub = Subscriber(
                self,
                CompressedImage,
                "/trash_debug/image",
                qos_profile=10,
            )

            self.debug_sync = TimeSynchronizer(
                [self.debug_image_sub, self.tracks_sub],
                queue_size=10,
            )

            self.debug_sync.registerCallback(
                self.on_debug_frame
            )

    # ----------------------------------------
    # Battery / camera
    # ----------------------------------------

    def on_battery(self, message: UInt16) -> None:
        self.battery_voltage = message.data / 1000.0
        self.battery_received_at = time.monotonic()

    def on_lidar_health(self, message: Bool) -> None:
        self.lidar_healthy = message.data
        self.lidar_received_at = time.monotonic()

    def on_map(self, grid: OccupancyGrid) -> None:
        self.map_grid = grid

    def on_keepout(self, grid: OccupancyGrid) -> None:
        self.keepout_mask = grid

    def on_global_costmap(self, grid: OccupancyGrid) -> None:
        self.global_costmap = grid

    def on_plan(self, message: Path) -> None:
        patrol_id = self.manager.patrol_id
        if patrol_id is None or message.header.frame_id != "map" or not self.is_fresh(message.header.stamp):
            return
        points = [(p.pose.position.x, p.pose.position.y) for p in message.poses]
        if all(math.isfinite(x) and math.isfinite(y) for x, y in points):
            self.latest_plan = (patrol_id, points)

    def on_camera_info(self, message: CameraInfo) -> None:
        if message.width > 0 and message.height > 0:
            self.manager.image_size = (message.width, message.height)
            fx, fy = float(message.k[0]), float(message.k[4])
            self.manager.camera_focal_px = (
                (fx, fy) if all(math.isfinite(v) and v > 0 for v in (fx, fy)) else None
            )

    def on_image(self, message: CompressedImage) -> None:
        if self.is_jpeg(message):
            self.jpeg = bytes(message.data)
            self.jpeg_received_at = time.monotonic()

    # ----------------------------------------
    # Trash tracks
    # ----------------------------------------

    def on_detections(self, message: TrashDetectionArray) -> None:
        if (message.header.stamp.sec*10**9 + message.header.stamp.nanosec < self.observation_after_ns
                or not self.is_fresh(message.header.stamp)):
            return
        stamp = self.stamp_data(message.header.stamp)
        candidates: list[ImageCandidate] = [
            {"stamp": stamp, "frame_id": message.header.frame_id,
             "bbox": [int(v) for v in d.bbox], "class_id": d.class_id,
             "class_name": d.class_name, "confidence": float(d.confidence),
             "depth_sample_ratio": float(d.depth_sample_ratio), "has_depth": bool(d.has_depth),
             "depth_m": float(d.depth_m)}
            for d in message.detections
        ]
        self.latest_candidates = candidates
        self.candidate_frames.append(candidates)
        self.manager.update_candidates(candidates)

    def candidate_for_track(self, track: MapTrack) -> ImageCandidate | None:
        return next((c for frame in reversed(self.candidate_frames) for c in frame
                     if c["stamp"] == track["last_seen"] and c["bbox"] == track["bbox"]
                     and c["class_id"] == track["class_id"]), None)

    async def refine_candidate(self, candidate: ImageCandidate) -> MapTrack | None:
        if not self.is_track_fresh(candidate["stamp"]) or not self.refine_client.service_is_ready():
            return None
        from .navigator import await_ros_future
        request = RefineDepth.Request()
        request.image_header.frame_id = candidate["frame_id"]
        request.image_header.stamp = TimeMsg(**candidate["stamp"])
        request.bbox = candidate["bbox"]
        try:
            response = await asyncio.wait_for(await_ros_future(self.refine_client.call_async(request)), 5.0)
            if response is None or not response.success:
                self.get_logger().warning(f"Depth refinement failed: {response.reason if response else 'no_response'}")
                return None
            transform = self.tf_buffer.lookup_transform(
                "map", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
            point = do_transform_point(PointStamped(header=request.image_header,
                                                    point=response.point_camera), transform).point
        except Exception as error:
            self.get_logger().warning(f"Depth refinement unavailable: {tf_error_kst(error)}")
            return None
        if not all(math.isfinite(v) for v in (point.x, point.y, point.z, response.depth_m)):
            return None
        return {"track_id": -(candidate["stamp"]["sec"] * 10**9 + candidate["stamp"]["nanosec"]),
                "class_id": candidate["class_id"], "class_name": candidate["class_name"],
                "material": candidate["class_name"], "confidence": candidate["confidence"],
                "bbox": candidate["bbox"], "depth_m": float(response.depth_m),
                "depth_sample_ratio": candidate["depth_sample_ratio"], "observed": True,
                "last_seen": candidate["stamp"], "x": point.x, "y": point.y, "z": point.z}

    async def grasp_point(self, track: MapTrack) -> tuple[dict[str, float], float, float] | None:
        """Request one cached depth frame and return a measured grasp point and axis angle."""
        candidate = self.candidate_for_track(track)
        if candidate is None:
            self.get_logger().info(f"Grasp surface unavailable: grasp_frame_missing track={track.get('track_id')}")
            return None
        if not self.refine_client.service_is_ready():
            self.get_logger().info("Grasp surface unavailable: grasp_service_unavailable")
            return None
        from .navigator import await_ros_future
        request = RefineDepth.Request()
        request.image_header.frame_id = candidate["frame_id"]
        request.image_header.stamp = TimeMsg(**candidate["stamp"])
        request.bbox = candidate["bbox"]
        request.plan_grasp = True
        try:
            response = await asyncio.wait_for(await_ros_future(self.refine_client.call_async(request)), 5.0)
            if response is None or not response.success or not response.grasp_valid:
                reason = response.reason if response and response.reason else "grasp_response_missing_reason"
                self.get_logger().info(f"Grasp surface unavailable: {reason}")
                return None
            transform = self.tf_buffer.lookup_transform(
                "map", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
            origin = PointStamped(header=request.image_header, point=response.grasp_point_camera)
            endpoint = PointStamped(header=request.image_header)
            endpoint.point.x = origin.point.x + response.grasp_axis_camera.x * .05
            endpoint.point.y = origin.point.y + response.grasp_axis_camera.y * .05
            endpoint.point.z = origin.point.z + response.grasp_axis_camera.z * .05
            position = do_transform_point(origin, transform).point
            end = do_transform_point(endpoint, transform).point
            angle = math.atan2(end.y - position.y, end.x - position.x)
            values = (position.x, position.y, position.z, angle, response.grasp_width_m)
            if not all(math.isfinite(value) for value in values):
                self.get_logger().info("Grasp surface unavailable: grasp_geometry_nonfinite")
                return None
            if math.hypot(end.x - position.x, end.y - position.y) < .025:
                self.get_logger().info("Grasp surface unavailable: grasp_axis_horizontal_short")
                return None
            shift = math.dist((position.x, position.y), (track["x"], track["y"]))
            if shift > .06:
                self.get_logger().info(f"Grasp surface unavailable: grasp_point_shift_m={shift:.3f} limit=0.060")
                return None
            if not 0 <= position.z <= .14:
                self.get_logger().info(f"Grasp surface unavailable: grasp_height_m={position.z:.3f} limit=0-0.140")
                return None
            grasp_data: dict[str, float] = {"x": position.x, "y": position.y, "z": position.z}
            try:
                odom_tf = self.tf_buffer.lookup_transform(
                    "odom", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
                odom_pos = do_transform_point(origin, odom_tf).point
                odom_end = do_transform_point(endpoint, odom_tf).point
                odom_angle = math.atan2(odom_end.y - odom_pos.y, odom_end.x - odom_pos.x)
                if all(math.isfinite(v) for v in (odom_pos.x, odom_pos.y, odom_pos.z, odom_angle)):
                    grasp_data["odom_x"] = odom_pos.x
                    grasp_data["odom_y"] = odom_pos.y
                    grasp_data["odom_z"] = odom_pos.z
                    grasp_data["odom_axis"] = odom_angle
            except TransformException:
                pass
            return grasp_data, angle, response.grasp_width_m
        except Exception as error:
            self.get_logger().warning(f"Grasp point unavailable: {tf_error_kst(error)}")
            return None

    def on_tracks(self, message: TrashTrackArray) -> None:
        if message.header.stamp.sec*10**9 + message.header.stamp.nanosec < self.observation_after_ns:
            return

        if (
            message.header.frame_id != "odom"
            or not self.is_fresh(message.header.stamp)
        ):
            self.clear_tracks()
            return

        if not message.tracks:
            self.tracks_received_at = time.monotonic()
            self.manager.update_tracks([])
            return

        try:
            transform = self.tf_buffer.lookup_transform(
                "map",
                "odom",
                Time.from_msg(message.header.stamp),
            )

        except TransformException as error:
            now = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            self.get_logger().warning(
                f"{now} KST Track TF odom->map unavailable: {tf_error_kst(error)}",
                throttle_duration_sec=5.0,
            )
            self.clear_tracks()
            return

        tracks: list[MapTrack] = []

        for track in message.tracks:
            if track.last_seen.sec*10**9 + track.last_seen.nanosec < self.observation_after_ns:
                continue

            point = do_transform_point(
                PointStamped(
                    header=message.header,
                    point=track.position,
                ),
                transform,
            ).point

            if not all(
                math.isfinite(v)
                for v in (point.x, point.y, point.z)
            ):
                continue

            data: MapTrack = {
                **self.track_data(track),
                "material": track.class_name,
                "x": point.x,
                "y": point.y,
                "z": point.z,
                "odom_x": float(track.position.x),
                "odom_y": float(track.position.y),
                "odom_z": float(track.position.z),
            }
            tracks.append(data)

        self.tracks_received_at = time.monotonic()
        self.manager.update_tracks(tracks)

    def clear_tracks(self) -> None:
        self.tracks_received_at = 0.0
        self.manager.update_tracks([])

    # ----------------------------------------
    # Debug frame
    # ----------------------------------------

    def on_debug_frame(self, image: CompressedImage, tracks: TrashTrackArray) -> None:

        if not self.is_jpeg(image):
            return

        if image.header.stamp != tracks.header.stamp:
            return

        if tracks.header.frame_id != "odom":
            return

        if not self.is_fresh(image.header.stamp):
            return

        self.debug_frame = (image, tracks)
        self.debug_received_at = time.monotonic()
        self.debug_updated.set()

    def get_debug_frame(self) -> DebugFrame | None:

        if self.debug_frame is None:
            return None

        if (
            time.monotonic() - self.debug_received_at
            > self.MAX_AGE_SEC
        ):
            return None

        image, tracks = self.debug_frame

        if not self.is_fresh(image.header.stamp):
            return None

        return {
            "stamp": self.stamp_data(image.header.stamp),
            "frame_id": tracks.header.frame_id,
            "image_frame_id": image.header.frame_id,
            "jpeg": bytes(image.data),

            "tracks": [
                {
                    **self.track_data(track),
                    "position": {
                        "x": track.position.x,
                        "y": track.position.y,
                        "z": track.position.z,
                    },
                }
                for track in tracks.tracks
            ],
        }

    # ----------------------------------------
    # Robot pose
    # ----------------------------------------

    def refresh_pose(self) -> None:

        try:
            transform = self.tf_buffer.lookup_transform(
                "map",
                "base_footprint",
                Time(),
            )

        except TransformException:
            self.position = None
            return

        if not self.is_fresh(transform.header.stamp):
            self.position = None
            return

        translation = transform.transform.translation
        rotation = transform.transform.rotation

        yaw = math.atan2(
            2 * (
                rotation.w * rotation.z
                + rotation.x * rotation.y
            ),
            1 - 2 * (
                rotation.y * rotation.y
                + rotation.z * rotation.z
            ),
        )

        if not all(
            math.isfinite(v)
            for v in (translation.x, translation.y, yaw)
        ):
            self.position = None
            return

        self.position = {
            "x": translation.x,
            "y": translation.y,
            "yaw": yaw,
        }
        try:
            odom_tf = self.tf_buffer.lookup_transform("odom", "base_footprint", Time())
            if self.is_fresh(odom_tf.header.stamp):
                ot = odom_tf.transform.translation
                oq = odom_tf.transform.rotation
                oyaw = math.atan2(2 * (oq.w * oq.z + oq.x * oq.y),
                                  1 - 2 * (oq.y * oq.y + oq.z * oq.z))
                if all(math.isfinite(v) for v in (ot.x, ot.y, oyaw)):
                    self.odom_position = {"x": ot.x, "y": ot.y, "yaw": oyaw}
        except TransformException:
            pass

    def ready(self) -> bool:

        self.refresh_pose()

        return (
            self.position is not None
            and self.battery_voltage is not None
            and time.monotonic() - self.battery_received_at <= self.MAX_AGE_SEC
            and 0 < self.battery_voltage <= 100
        )

    def motion_ready(self) -> bool:
        return self.motion_block_reason() is None

    def motion_block_reason(self) -> str | None:
        if not self.ready():
            return "pose_or_battery_unavailable"
        if self.battery_voltage < self.MIN_MOTION_VOLTAGE:
            return "low_battery"
        if time.monotonic() - self.lidar_received_at > 3.0:
            return "lidar_heartbeat_missing"
        if not self.lidar_healthy:
            return "lidar_unhealthy"
        return None

    # ----------------------------------------
    # Utility methods
    # ----------------------------------------

    def is_fresh(self, stamp: TimeMsg) -> bool:

        now = self.get_clock().now()

        source_time = Time.from_msg(
            stamp,
            clock_type=now.clock_type,
        )

        age = (now - source_time).nanoseconds / 1e9

        return (
            -self.FUTURE_TOLERANCE_SEC
            <= age
            <= self.MAX_AGE_SEC
        )

    def is_track_fresh(self, stamp: Stamp) -> bool:
        return self.is_fresh(TimeMsg(sec=stamp["sec"], nanosec=stamp["nanosec"]))

    @staticmethod
    def is_jpeg(message: CompressedImage) -> bool:

        image_format = message.format.lower()

        return bool(message.data) and (
            "jpeg" in image_format
            or "jpg" in image_format
        )

    @staticmethod
    def stamp_data(stamp: TimeMsg) -> Stamp:

        return {
            "sec": stamp.sec,
            "nanosec": stamp.nanosec,
        }

    def track_data(self, track: TrashTrack) -> TrackMetadata:

        return {
            "track_id": track.track_id,
            "class_id": track.class_id,
            "class_name": track.class_name,
            "confidence": float(track.confidence),
            "bbox": [int(v) for v in track.bbox],
            "depth_m": float(track.depth_m),
            "depth_sample_ratio": float(
                track.depth_sample_ratio
            ),
            "observed": track.observed,
            "last_seen": self.stamp_data(track.last_seen),
        }

    def on_odom(self, message: Odometry) -> None:
        stamp = message.header.stamp.sec*10**9 + message.header.stamp.nanosec
        age = (self.get_clock().now().nanoseconds-stamp)/1e9
        if not -.1 <= age <= .3:
            return
        p, q, v = message.pose.pose.position, message.pose.pose.orientation, message.twist.twist
        yaw = math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))
        if all(math.isfinite(val) for val in (p.x, p.y, yaw)):
            self.odom_position = {"x": float(p.x), "y": float(p.y), "yaw": float(yaw)}
        self.stop_monitor.update(stamp, time.monotonic(), p.x, p.y, yaw,
                                 v.linear.x, v.linear.y, v.angular.z)


    async def wait_stopped(self, timeout: float = 3.0) -> bool:
        started = time.monotonic()
        while time.monotonic()-started < timeout:
            if self.stop_monitor.stopped(started, time.monotonic()):
                self.get_logger().info('base_stop_confirmed stationary_window_s=0.5')
                return True
            await asyncio.sleep(.05)
        self.get_logger().warning('base_stop_unconfirmed: odometry stale or base still moving')
        return False

    def set_initial_pose(self, x: float, y: float, yaw: float = 0.0) -> None:
        """Publish AMCL initial pose to /initialpose (for server pose_reset command)."""
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = "map"
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.pose.pose.position.x = float(x)
        msg.pose.pose.position.y = float(y)
        msg.pose.pose.orientation.z = math.sin(float(yaw) / 2.0)
        msg.pose.pose.orientation.w = math.cos(float(yaw) / 2.0)
        msg.pose.covariance[0] = 0.25
        msg.pose.covariance[7] = 0.25
        msg.pose.covariance[35] = 0.07
        self.initial_pose_pub.publish(msg)
        self.get_logger().info(f"Published /initialpose ({x:.3f}, {y:.3f}, yaw={yaw:.3f})")

    def reset_trail(self, patrol_id: int | None = None) -> None:
        self.trail_patrol_id = patrol_id
        self.trail = []

    def record_trail(self, patrol_id: int, step_m: float = 0.2) -> list[tuple[float, float]] | None:
        if self.position is None:
            return None
        if self.trail_patrol_id != patrol_id:
            self.trail_patrol_id = patrol_id
            self.trail = []
        pt = (round(float(self.position["x"]), 3), round(float(self.position["y"]), 3))
        if not self.trail or math.dist(self.trail[-1], pt) >= step_m:
            self.trail.append(pt)
            return list(self.trail)
        return None

