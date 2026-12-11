from dataclasses import dataclass
from math import dist

from geometry_msgs.msg import Point, PointStamped
from hurwan_robot_interfaces.msg import (
    TrashDetection,
    TrashDetectionArray,
    TrashTrack,
    TrashTrackArray,
)

import rclpy
from geometry_msgs.msg import PointStamped
from rclpy.node import Node
from rclpy.time import Time
from tf2_geometry_msgs import do_transform_point
from tf2_ros import TransformException
from tf2_ros.buffer import Buffer
from tf2_ros.transform_listener import TransformListener

from hurwan_robot_interfaces.msg import TrashDetectionArray



@dataclass
class TrackState:
    """기존 id 별 마지막ㅇ로 본 시각과 위치를 기억하기 위해 사용하는 데이터"""
    class_id: int
    position: Point
    last_seen_ns: int

class TrashTracker(Node):
    def __init__(self):
        super().__init__('trash_tracker')

        self.tracks: dict[int, TrackState] = {}
        self.next_track_id = 1
        self.match_distance_m = 0.20 # 20cm
        self.track_timeout_ns = 2_000_000_000 # 2sec

        self.publisher = self.create_publisher(
            TrashTrackArray, '/trash_tracks', 10
        )

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.subscription = self.create_subscription(
            TrashDetectionArray,
            '/trash_detections',
            self.on_detections,
            10,
        )

    def on_detections(self, msg: TrashDetectionArray):
        """/trash_detections 에서 이미지 (TrashDetectionArray) 를 주었을 때마다 odom 좌표로 변환해서 trac"""
        detections = [
            detection for detection in msg.detections
            if detection.has_point_camera
        ]
        image_time = Time.from_msg(msg.header.stamp)
        observations = []

        if detections:
            camera_frame = msg.header.frame_id
            try:
                camera_to_odom = self.tf_buffer.lookup_transform(
                    'odom', camera_frame, image_time
                )
            except TransformException as exc:
                self.get_logger().warning(
                    f'{camera_frame} → odom 변환을 찾지 못했습니다: {exc}',
                    throttle_duration_sec=2.0,
                )
                return

            for detection in detections:
                camera_point = PointStamped(
                    header=msg.header,
                    point=detection.point_camera,
                )
                position = do_transform_point(camera_point, camera_to_odom).point
                # 발견 [header/point]와 3차원 odom point 저장 
                observations.append((detection, position))
	# std_msgs/Header header
	# TrashTrack[] tracks 
	# 	- uint64 track_id
	# 	- int32 class_id
	# 	- string class_name
	# 	- geometry_msgs/Point position
        output = TrashTrackArray()
        output.header.stamp = msg.header.stamp
        output.header.frame_id = 'odom'
        output.tracks = self.update_tracks(observations, image_time.nanoseconds)
        self.publisher.publish(output)

    def update_tracks(
        self,
        observations: list[tuple[TrashDetection, Point]],
        stamp_ns: int,
    ) -> list[TrashTrack]:
        # 현재 추적중인 목록들 정보 뽑기std_msgs
        self.tracks = {
            track_id: track
            for track_id, track in self.tracks.items()
            if stamp_ns - track.last_seen_ns <= self.track_timeout_ns
        }
	
	# 현재 들어온 프레임에서 뽑은 것들 중에서 같은 target_id 로 삼을 후보들 추리기
        candidates = []  # list[tuple[거리, 인덱스, 기존_track_id]]
        for index, (detection, position) in enumerate(observations):
            for track_id, track in self.tracks.items():
		# 쓰레기 분류 id 확인
                if detection.class_id != track.class_id:
                    continue
		
		# 기존 위치와 현재 찍은 객체의 위치를 뽑아서 거리를 쟀을 떄 self.match_distance_m 보다 작으면 뽑아주기
                distance = dist(
                    (position.x, position.y, position.z),
                    (track.position.x, track.position.y, track.position.z),
                )
                if distance <= self.match_distance_m:
                    candidates.append((distance, index, track_id))

        # 가까운 쌍부터 연결하고 각각 한 번만 사용
        matched_ids = {} # 이번 프레임에서 뽑은 이전 추적중이던 target_id들
        used_track_ids = set()
        for _, index, track_id in sorted(candidates): # 거리 순 정렬
            if index in matched_ids or track_id in used_track_ids:
                continue
            matched_ids[index] = track_id
            used_track_ids.add(track_id)
	
	# 이번 프레임에서 추적중인 Track 대상 계속 뽑아서 position하고 class 등 정보 보내주기.
        tracks = []
        for index, (detection, position) in enumerate(observations):
	    # 기존 target이 없어진 경우 (클래스가 없거나 거리가 멀거나 시간 초과되거나.)
            track_id = matched_ids.get(index)

	    # 기존 track_id가 없으면 새로운 객체 취급
            if track_id is None:
                track_id = self.next_track_id
                self.next_track_id += 1

            self.tracks[track_id] = TrackState(
                class_id=detection.class_id,
                position=position,
                last_seen_ns=stamp_ns,
            ) # track_id: TrackState 갱신 또는 생성
            tracks.append(TrashTrack(
                track_id=track_id,
                class_id=detection.class_id,
                class_name=detection.class_name,
                confidence=detection.confidence,
                position=position,
            ))

        return tracks

""" /trash_tracks 구독 확인용 테스트 코드
    def on_detections(self, msg: TrashDetectionArray):
        detections = [
            detection for detection in msg.detections
            if detection.has_point_camera
        ]
        if not detections:
            return

        camera_frame = msg.header.frame_id
        image_time = Time.from_msg(msg.header.stamp)

        try:
            camera_to_odom = self.tf_buffer.lookup_transform(
                'odom', camera_frame, image_time
            )
        except TransformException as exc:
            self.get_logger().warning(
                f'{camera_frame} → odom 변환을 찾지 못했습니다: {exc}',
                throttle_duration_sec=2.0,
            )
            return

        for detection in detections:
            camera_point = PointStamped(
                header=msg.header,
                point=detection.point_camera,
            )
            point = do_transform_point(camera_point, camera_to_odom).point

            self.get_logger().info(
                f'{detection.class_name} | odom [m] '
                f'x={point.x:.2f}, y={point.y:.2f}, z={point.z:.2f}'
            )

"""

def main(args=None):
    rclpy.init(args=args)
    node = TrashTracker()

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
