"""Loopback-only RGB/depth inspection for the local robot debug page."""
import base64
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import threading
import time
from urllib.parse import parse_qs, urlsplit

import cv2
from cv_bridge import CvBridge
from geometry_msgs.msg import PointStamped
from hurwan_robot_interfaces.msg import TrashDetectionArray, TrashTrackArray
from hurwan_robot_interfaces.srv import RefineDepth
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CameraInfo, CompressedImage, Image
from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener


def stamp(msg):
    return Time.from_msg(msg.header.stamp).nanoseconds


def xyz(point):
    return [round(v, 4) for v in (point.x, point.y, point.z)]


class DepthView(Node):
    def __init__(self):
        super().__init__("jubjub_web_depth_view")
        self.tf = Buffer()
        self.listener = TransformListener(self.tf, self)
        self.bridge = CvBridge()
        self.rgb = deque(maxlen=6)
        self.depth = deque(maxlen=20)
        self.tracks = deque(maxlen=10)
        self.info = None
        self.captures = {}
        self.detections = deque(maxlen=10)
        self.refine_client = self.create_client(RefineDepth, "/jubjub/refine_depth")
        self.correction = None
        self.create_subscription(TrashDetectionArray, "/trash_detections", self.detections.append, qos_profile_sensor_data)
        self.create_subscription(CompressedImage, "/trash_debug/image", self.rgb.append, qos_profile_sensor_data)
        self.create_subscription(Image, "/depth_cam/depth/image_raw",
                                 lambda msg: self.depth.append((time.monotonic(), msg)), qos_profile_sensor_data)
        self.create_subscription(CameraInfo, "/depth_cam/rgb/camera_info",
                                 lambda msg: setattr(self, "info", msg), qos_profile_sensor_data)
        self.create_subscription(TrashTrackArray, "/trash_tracks", self.tracks.append, qos_profile_sensor_data)

    def transform(self, msg):
        try:
            return self.tf.lookup_transform("base_footprint", msg.header.frame_id, Time.from_msg(msg.header.stamp))
        except TransformException:
            return None

    def snapshot(self):
        info, depths, tracks = self.info, list(self.depth), {stamp(t): t for t in list(self.tracks)}
        for rgb in reversed(list(self.rgb)):
            key = stamp(rgb)
            if not depths or info is None:
                break
            received, depth = min(depths, key=lambda item: abs(stamp(item[1]) - key))
            delta_ms = (stamp(depth) - key) / 1e6
            if abs(delta_ms) > 50 or time.monotonic() - received > 2:
                continue
            if not (depth.header.frame_id == rgb.header.frame_id == info.header.frame_id and
                    (depth.width, depth.height) == (info.width, info.height)):
                raise ValueError("RGB와 깊이 영상의 정렬 설정을 확인하세요.")
            if depth.encoding not in ("16UC1", "32FC1"):
                raise ValueError("지원하지 않는 깊이 영상 형식입니다.")
            metres = self.bridge.imgmsg_to_cv2(depth).astype(np.float32)
            if depth.encoding == "16UC1":
                metres *= 0.001
            valid = np.isfinite(metres) & (metres > 0)
            scale = (np.clip((np.where(valid, metres, 1) - 0.15) / 0.85, 0, 1) * 255).astype(np.uint8)
            color = cv2.applyColorMap(255 - scale, cv2.COLORMAP_TURBO)
            color[~valid] = 0
            ok, jpeg = cv2.imencode(".jpg", color)
            if not ok:
                raise ValueError("깊이 영상 인코딩 실패")
            key_str = str(key)
            detections = next((msg for msg in reversed(list(self.detections)) if stamp(msg) == key), None)
            self.captures[key_str] = (metres, info, self.transform(depth), bytes(rgb.data), detections, tracks.get(key))
            if len(self.captures) > 16:
                del self.captures[next(iter(self.captures))]
            arr = tracks.get(key)
            transform = self.transform(arr) if arr is not None and arr.tracks else None
            rows = []
            for t in arr.tracks if arr is not None else []:
                if t.observed:
                    p = PointStamped(header=arr.header, point=t.position)
                    rows.append(dict(id=t.track_id, box=list(map(int, t.bbox)), depth=t.depth_m,
                                     xyz=xyz(do_transform_point(p, transform).point) if transform else None))
            return dict(key=key_str, delta=round(delta_ms, 1), tracks=rows, matched=arr is not None,
                        rgb=base64.b64encode(rgb.data).decode(), depth=base64.b64encode(jpeg).decode())
        raise ValueError("동기화된 영상 대기 중 · 로봇의 카메라 debug 설정을 확인하세요.")

    def correct(self, key):
        if key not in self.captures:
            raise ValueError("프레임이 만료되었습니다. 다시 캡처하세요.")
        if self.correction and self.correction[0] == key:
            return self.correction[2]
        measured, _, _, _, detections, tracks = self.captures[key]
        if detections is None or not detections.detections:
            raise ValueError("이 프레임에는 보정할 탐지 후보가 없습니다.")
        if not self.refine_client.service_is_ready():
            raise ValueError("로봇의 깊이 보정 서비스가 준비되지 않았습니다.")
        request = RefineDepth.Request()
        request.image_header = detections.header
        request.bbox = [int(v) for v in detections.detections[0].bbox]
        request.include_map = True
        done = threading.Event()
        future = self.refine_client.call_async(request)
        future.add_done_callback(lambda _: done.set())
        if not done.wait(5):
            raise ValueError("깊이 보정 응답 시간이 초과되었습니다.")
        response = future.result()
        if response is None or not response.success:
            raise ValueError(f"깊이 보정 실패: {response.reason if response else '응답 없음'}")
        aligned = self.bridge.imgmsg_to_cv2(response.aligned_depth).astype(np.float32)
        if aligned.shape != measured.shape:
            raise ValueError("보정 영상 크기가 센서 영상과 다릅니다.")
        stats = dict(anchors=response.fit_anchors, scale=response.fit_scale,
                     offset=response.fit_offset, median_error=response.fit_error_m)
        prediction = aligned
        def heatmap(values, lo, hi):
            valid = np.isfinite(values) & (values > 0)
            scaled = (np.clip((np.where(valid, values, lo) - lo) / max(hi - lo, 1e-6), 0, 1) * 255).astype(np.uint8)
            color = cv2.applyColorMap(255 - scaled, cv2.COLORMAP_TURBO)
            color[~valid] = 0
            ok, encoded = cv2.imencode(".jpg", color)
            if not ok:
                raise ValueError("모델 깊이 영상 인코딩 실패")
            return base64.b64encode(encoded).decode()

        model_valid = prediction[np.isfinite(prediction) & (prediction > 0)]
        if model_valid.size == 0:
            raise ValueError("모델 깊이 결과가 비어 있습니다.")
        model_low, model_high = np.percentile(model_valid, [5, 95])
        fused = np.where(np.isfinite(measured) & (measured > 0), measured, aligned)
        ids = {(t.class_id, tuple(t.bbox)): t.track_id for t in tracks.tracks if t.observed} if tracks else {}
        rows = []
        for d in detections.detections if detections else []:
            h,w = measured.shape
            x1,y1,x2,y2 = np.clip(d.bbox, [0,0,0,0], [w,h,w,h])
            if x2 <= x1 or y2 <= y1:
                continue
            mx,my = (x2-x1)//4, (y2-y1)//4
            patch = aligned[y1+my:y2-my,x1+mx:x2-mx]
            values = patch[np.isfinite(patch)]
            raw = measured[y1+my:y2-my,x1+mx:x2-mx]
            merged = np.where(np.isfinite(raw) & (raw>0), raw, patch)
            rows.append(dict(id=ids.get((d.class_id,tuple(d.bbox))), label=d.class_name, box=list(map(int,d.bbox)),
                             sensor=float(d.depth_m) if d.has_depth else None, ratio=float(d.depth_sample_ratio),
                             model=float(np.median(values)) if values.size else None,
                             candidate=float(d.depth_m) if d.has_depth else
                             (float(np.median(merged)) if np.isfinite(merged).all() else None)))
        result = dict(key=key, stats=stats, rows=rows, matched=detections is not None,
                      model_image=heatmap(prediction, model_low, model_high),
                      fused_image=heatmap(fused, .15, 1.0))
        self.correction = key, aligned, result
        return result

    def point(self, key, x, y):
        if key not in self.captures:
            raise ValueError("프레임이 만료되었습니다. 다시 캡처하세요.")
        metres, info, transform, _, _, _ = self.captures[key]
        if not (0 <= y < metres.shape[0] and 0 <= x < metres.shape[1]):
            raise ValueError("픽셀이 영상 밖에 있습니다.")
        z = float(metres[y, x])
        sensor = z if np.isfinite(z) and z > 0 else None
        model = None
        if self.correction and self.correction[0] == key:
            val = float(self.correction[1][y,x])
            model = val if np.isfinite(val) else None
        z = sensor if sensor is not None else model
        if z is None:
            raise ValueError("이 픽셀에는 유효한 깊이가 없습니다.")
        k = np.array(info.k).reshape(3, 3)
        if not np.any(info.d):
            u, v = (x-k[0, 2])/k[0, 0], (y-k[1, 2])/k[1, 1]
        elif info.distortion_model in ("plumb_bob", "rational_polynomial"):
            u, v = cv2.undistortPoints(np.array([[[x, y]]], dtype=float), k, np.array(info.d))[0, 0]
        else:
            raise ValueError("지원하지 않는 카메라 왜곡 모델입니다.")
        p = PointStamped()
        p.point.x, p.point.y, p.point.z = float(u*z), float(v*z), z
        return dict(depth=z, sensor=sensor, model=model, xyz=xyz(do_transform_point(p, transform).point) if transform else None)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        origin = self.headers.get("Origin")
        if (self.headers.get("Host") not in ("localhost:18766", "127.0.0.1:18766") or
                origin not in ("http://localhost:8000", "http://127.0.0.1:8000")):
            self.send_error(403)
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        try:
            if query.get("robot") != [os.environ["ROBOT_ID"]]:
                raise ValueError("선택한 로봇과 깊이 터널에 연결한 로봇의 ID가 다릅니다.")
            if url.path == "/frame":
                result = self.server.node.snapshot()
            elif url.path == "/correct":
                result = self.server.node.correct(query["key"][0])
            elif url.path == "/point":
                result = self.server.node.point(query["key"][0], int(query["x"][0]), int(query["y"][0]))
            else:
                self.send_error(404)
                return
            status = 200
        except (KeyError, ValueError) as error:
            status, result = 422, dict(error=str(error))
        except Exception as error:
            self.server.node.get_logger().error(str(error))
            status, result = 503, dict(error="깊이 비교 처리 실패 · 깊이 뷰어 로그를 확인하세요.")
        body = json.dumps(result, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    rclpy.init()
    node = DepthView()
    server = HTTPServer(("127.0.0.1", 18766), Handler)
    server.node = node
    threading.Thread(target=rclpy.spin, args=(node,), daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        rclpy.try_shutdown()
