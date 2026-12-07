# [센서 · 라이다 감시] 센서 값 읽기, 라이다 자동 복구, 경로 발행

import math
import os
import subprocess
import time

from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav_msgs.msg import OccupancyGrid, Path
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage, LaserScan
from std_msgs.msg import UInt16
from tf2_ros import Buffer, TransformException, TransformListener

# ===== 설정 =====
MIN_VOLT = 10.0        # 배터리 하한(V) — 이보다 낮으면 출발 거절·귀가
MAX_AGE = 5.0          # 위치·배터리 값이 5초 넘게 안 오면 모름 처리
LIDAR_TIMEOUT = 2.0    # 라이다가 2초 넘게 안 오면 고장
LIDAR_RESTART = 10.0   # 라이다 재시작 후 10초간 대기 (무한 재시작 방지)
CAMERA_TIMEOUT = 5.0   # 카메라가 5초 넘게 안 오면 고장
TRAIL_STEP = 0.2       # 0.2m 이동마다 지나온 길에 점 기록
# ================

LIDAR_STATES = {(True, True): '정상', (False, False): '드라이버 끊김',
                (True, False): '필터 끊김', (False, True): '이상함'}


class RobotInputs(Node):

    # ===== 1. ROS 센서 연결 =====
    def __init__(self):
        super().__init__('jubjub_robot_inputs')
        self.last_position = self.map = self.lidar_state = None
        self.battery_voltage = 0.0
        self.at = {'battery': -1e9, 'raw': -1e9, 'scan': -1e9, 'camera': -1e9}   # 마지막 수신 시각
        self.lidar_restart_at = time.monotonic()   # 부팅 직후 10초는 재시작 유예
        self.trail = []                            # 지나온 경로 점 목록

        # TF: 지도 위에서 로봇 위치를 계산하는 장치
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        # latched: 나중에 켜진 화면도 마지막 지도·경로를 바로 받게 기억
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)

        # 받음 (ROS): 배터리(mV), 라이다(/scan_raw·/scan), 카메라(JPEG), 지도(OccupancyGrid)
        self.create_subscription(UInt16, '/ros_robot_controller/battery', self._on_battery, 10)
        self.create_subscription(LaserScan, '/scan_raw', lambda _: self.at.update(raw=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(LaserScan, '/scan', lambda _: self.at.update(scan=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', self._on_camera, qos_profile_sensor_data)
        self.create_subscription(OccupancyGrid, '/map', lambda m: setattr(self, 'map', m), latched)

        # 보냄 (ROS): 갈 경로(/patrol_route), 지나온 길(/patrol_trail), 초기 위치(/initialpose)
        self.route_pub = self.create_publisher(Path, '/patrol_route', latched)
        self.trail_pub = self.create_publisher(Path, '/patrol_trail', latched)
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, '/initialpose', 10)
        self.create_timer(0.5, self.check_lidar)   # 0.5초마다 라이다 감시

    def _on_battery(self, msg):   # 배터리 mV → V 변환
        self.battery_voltage, self.at['battery'] = msg.data / 1000, time.monotonic()

    def _on_camera(self, msg):    # 카메라 영상 수신 시각 기록
        if msg.data and ('jpeg' in msg.format.lower() or 'jpg' in msg.format.lower()):
            self.at['camera'] = time.monotonic()

    # ===== 2. 라이다 감시 · 자동 복구 =====
    def check_lidar(self):   # 라이다가 멈추면 드라이버만 꺼서 자동 재시작
        now = time.monotonic()
        raw_ok = now - self.at['raw'] <= LIDAR_TIMEOUT
        scan_ok = now - self.at['scan'] <= LIDAR_TIMEOUT
        state = LIDAR_STATES[raw_ok, scan_ok]
        if state != self.lidar_state:   # 상태가 바뀔 때만 출력
            print(f'라이다: {self.lidar_state} → {state}')
            self.lidar_state = state
        if not raw_ok and os.path.exists('/dev/lidar') and now - self.lidar_restart_at > LIDAR_RESTART:
            self.lidar_restart_at = now
            print('라이다 드라이버 다시 켜기')
            subprocess.run(['pkill', '-x', 'sllidar_node'])   # 끄면 기본 앱이 자동 재실행

    # ===== 3. 위치 · 고장 확인 =====
    def pose(self):   # 지도 위 로봇 현재 위치(x, y, 보는 방향) 읽기. 못 찾으면 None
        try:
            t = self.tf_buffer.lookup_transform('map', 'base_footprint', Time())
        except TransformException:
            return None
        s = t.header.stamp
        age = self.get_clock().now().nanoseconds / 1e9 - (s.sec + s.nanosec / 1e9)
        p, q = t.transform.translation, t.transform.rotation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))   # 보는 각도
        if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):
            self.last_position = {'x': p.x, 'y': p.y, 'yaw': yaw}
            return self.last_position
        return None

    def volt(self):   # 배터리 전압(V). 5초 넘게 안 오면 0
        return self.battery_voltage if time.monotonic() - self.at['battery'] <= MAX_AGE else 0.0

    def broken(self):   # 끊긴 센서 목록 (정상이면 빈 목록)
        now = time.monotonic()
        checks = {'pose': self.pose() is None,
                  'lidar': now - min(self.at['raw'], self.at['scan']) > LIDAR_TIMEOUT,
                  'camera': now - self.at['camera'] > CAMERA_TIMEOUT}
        return [k for k, bad in checks.items() if bad]

    def battery_low(self):   # 배터리 10V 미만 여부
        return self.volt() < MIN_VOLT

    # ===== 4. 경로 · 초기 위치 =====
    def to_pose(self, x, y, yaw=0.0):   # 좌표를 ROS 위치 형식으로 변환 (주행 목표에도 사용)
        p = PoseStamped()
        p.header.frame_id, p.header.stamp = 'map', self.get_clock().now().to_msg()
        p.pose.position.x, p.pose.position.y = float(x), float(y)
        p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        return p

    def _pub_path(self, pub, points):   # 점 목록을 선으로 묶어 뷰어에 전송
        msg = Path()
        msg.header.frame_id = 'map'
        msg.poses = [self.to_pose(x, y) for x, y in points]
        pub.publish(msg)

    def show_route(self, points):   # 갈 경로 표시 + 지나온 길 초기화
        self._pub_path(self.route_pub, points)
        self.trail.clear()
        self._pub_path(self.trail_pub, self.trail)

    def add_trail(self):   # 0.2m 움직일 때마다 지나온 점 기록
        p = self.pose()
        if p and (not self.trail or math.dist(self.trail[-1], (p['x'], p['y'])) >= TRAIL_STEP):
            self.trail.append((p['x'], p['y']))
            self._pub_path(self.trail_pub, self.trail)
            return True
        return False

    def set_initial_pose(self):   # 로봇 시작 위치를 원점(0, 0), 정면으로 알림
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = 'map'
        msg.pose.pose.orientation.w = 1.0
        msg.pose.covariance[0] = msg.pose.covariance[7] = 0.25   # 약간 어긋나도 위치를 잡게 허용 오차 설정
        msg.pose.covariance[35] = 0.07
        self.initial_pose_pub.publish(msg)
