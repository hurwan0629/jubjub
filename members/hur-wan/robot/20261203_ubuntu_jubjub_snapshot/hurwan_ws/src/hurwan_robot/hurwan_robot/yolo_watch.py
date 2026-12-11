import os                                               # ★
import time

import cv2
import numpy as np                                      # ★
import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
from sensor_msgs.msg import Image
from cv_bridge import CvBridge
from ultralytics import YOLO


def mem_mib():                                          # ★ 메모리 재기
    """(시스템 available, 이 프로세스 RSS)를 MiB로. 둘 다 /proc 파일에서 읽음"""
    avail = rss = 0
    with open('/proc/meminfo') as f:                    # free -h가 읽는 바로 그 파일
        for line in f:
            if line.startswith('MemAvailable:'):
                avail = int(line.split()[1]) // 1024    # kB → MiB
    with open('/proc/self/status') as f:                # self = 지금 이 프로세스
        for line in f:
            if line.startswith('VmRSS:'):
                rss = int(line.split()[1]) // 1024
    return avail, rss


class YoloWatch(Node):
    def __init__(self):
        super().__init__('yolo_watch')

        # ── 1. 설정 ──
        self.declare_parameter('model', '/home/ubuntu/hurwan_ws/models/best.pt')
        self.declare_parameter('conf', 0.4)                     # 이 확신도 미만은 버림
        self.declare_parameter('agnostic', True)
        self.declare_parameter('save_dir', '/home/ubuntu/hurwan_ws/yolo_watch')   # ★
        self.declare_parameter('file_name', 'latest.jpg')               # ★
        self.declare_parameter('save_every', 5.0)                       # ★ 초, 0이면 저장 안 함
        self.declare_parameter('warmup', 3)                             # ★ 예열 횟수
        model_path = self.get_parameter('model').value
        self.conf = self.get_parameter('conf').value
        self.agnostic = self.get_parameter('agnostic').value
        save_dir = self.get_parameter('save_dir').value
        file_name = self.get_parameter('file_name').value
        self.save_every = self.get_parameter('save_every').value
        warmup = self.get_parameter('warmup').value
        os.makedirs(save_dir, exist_ok=True)                    # ★ 폴더 없으면 만듦
        self.save_path = os.path.join(save_dir, file_name)      # ★ 폴더 + 이름 합치기

        # ── 2. 준비: 적재 → 예열, 단계마다 메모리 기록 ──
        self.log_mem('적재 전')                                  # ★
        self.get_logger().info(f'모델 불러오는 중: {model_path}')
        self.model = YOLO(model_path)
        self.log_mem('적재 후')                                  # ★
        dummy = np.zeros((360, 640, 3), dtype=np.uint8)         # ★ 카메라와 같은 크기의 검은 이미지
        for i in range(warmup):                                 # ★
            t0 = time.perf_counter()
            self.model(dummy, verbose=False)
            self.get_logger().info(f'예열 {i + 1}/{warmup}: {(time.perf_counter() - t0) * 1000:.0f}ms')
        self.log_mem('예열 후')                                  # ★

        self.bridge = CvBridge()
        self.last_save = 0.0
        self.reset_stats()                                      # ★

        # ── 3. 연결 ──
        # depth=1: 처리가 밀리면 옛날 프레임은 버리고 항상 최신 1장만
        qos = QoSProfile(depth=1,
                         reliability=ReliabilityPolicy.BEST_EFFORT,
                         history=HistoryPolicy.KEEP_LAST)
        self.create_subscription(Image, '/depth_cam/rgb/image_raw', self.on_image, qos)
        self.create_timer(1.0, self.report)
        self.get_logger().info('준비 완료')

    # ── 4. 처리 ──
    def on_image(self, msg):
        t0 = time.perf_counter()                                # ★ 변환 시간도 잼
        img = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        conv = (time.perf_counter() - t0) * 1000

        result = self.model(img, conf=self.conf, agnostic_nms=self.agnostic, verbose=False)[0]
        s = result.speed                                        # ★ {'preprocess','inference','postprocess'} ms
        self.count += 1
        self.sum['conv'] += conv
        self.sum['pre'] += s['preprocess']
        self.sum['inf'] += s['inference']
        self.sum['post'] += s['postprocess']

        dets = []
        for box in result.boxes:                                # 찾은 물체마다
            x1, y1, x2, y2 = box.xyxy[0].tolist()               # 박스 왼쪽위, 오른쪽아래
            name = result.names[int(box.cls[0])]                # 클래스 번호 → 이름
            score = float(box.conf[0])                          # 확신도 0~1
            u = int((x1 + x2) / 2)                              # 박스 중심
            v = int((y1 + y2) / 2)
            dets.append(f'{name}({score:.2f}) @({u},{v})')

        if dets:
            self.get_logger().info(f'{len(dets)}개: ' + ', '.join(dets),
                                   throttle_duration_sec=0.5)

        now = time.monotonic()                                  # ★ 시계를 바꿔도 안 흔들리는 시간
        if self.save_every > 0 and now - self.last_save > self.save_every:
            cv2.imwrite(self.save_path, result.plot())          # 박스 그려진 이미지 (덮어쓰기)
            self.last_save = now

    def report(self):                                           # ★ 1초마다: 장수 + 단계별 평균 + 메모리
        n = self.count
        avail, rss = mem_mib()
        if n:
            a = {k: v / n for k, v in self.sum.items()}
            self.get_logger().info(
                f'1초 {n}장 | 변환 {a["conv"]:.1f} / 전처리 {a["pre"]:.1f} / '
                f'추론 {a["inf"]:.1f} / 후처리 {a["post"]:.1f} ms | '
                f'available {avail}MiB, RSS {rss}MiB')
        else:
            self.get_logger().info(f'1초 0장 (이미지 안 들어옴) | available {avail}MiB')
        self.reset_stats()

    def reset_stats(self):                                      # ★
        self.count = 0
        self.sum = {'conv': 0.0, 'pre': 0.0, 'inf': 0.0, 'post': 0.0}

    def log_mem(self, tag):                                     # ★
        avail, rss = mem_mib()
        self.get_logger().info(f'[메모리] {tag}: available {avail}MiB, RSS {rss}MiB')


def main():
    rclpy.init()
    node = YoloWatch()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():                                          # ★ 이미 종료됐으면 다시 안 부름
            rclpy.shutdown()

