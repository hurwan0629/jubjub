# [금지구역 지도 만들기] 책상 줄을 검정으로 칠한 keepout.pgm / keepout.yaml 생성 (원래 지도는 유지)
# 실행 (로봇, 지도마다 1번): python3 -m func_jubjub.make_keepout

import os

import cv2
import numpy as np
import yaml

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
# 금지 구역 띠 (x0, x1, y0, y1) m. ±99 = 벽 끝까지. 가운데 통로는 x 2.81~3.36
BANDS = [(-99, 2.81, 0.75, 2.06), (-99, 2.81, 2.36, 3.26), (-99, 2.81, 3.91, 4.86), (-99, 2.81, 5.31, 5.86),
         (3.36, 99, 0.21, 1.76), (3.36, 99, 2.16, 3.66), (3.36, 99, 4.11, 4.81), (3.36, 99, 5.36, 6.41)]
# ================

folder = os.path.dirname(MAP)        # os.path.dirname: 파일 경로에서 폴더 경로만 추출
m = yaml.safe_load(open(MAP))        # yaml.safe_load: 지도 설정(YAML) 읽기
# cv2.imread(..., IMREAD_GRAYSCALE): 기존 지도 이미지를 흑백으로 읽어 세로(h)·가로(w) 크기 확인
h, w = cv2.imread(os.path.join(folder, m['image']), cv2.IMREAD_GRAYSCALE).shape
res, (ox, oy, _) = m['resolution'], m['origin']

# np.arange: 0부터 끝까지 숫자 배열 / np.meshgrid: 지도 모든 칸의 (x, y) 실제 좌표표 생성
X, Y = np.meshgrid(ox + (np.arange(w) + 0.5) * res, oy + (h - 1 - np.arange(h) + 0.5) * res)
img = np.full((h, w), 255, np.uint8)   # np.full: 모든 칸이 흰색(255=통과 가능)인 새 이미지 생성
for x0, x1, y0, y1 in BANDS:
    img[(X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)] = 0   # 금지 구역 안쪽 칸만 검정(0)으로 칠함

cv2.imwrite(os.path.join(folder, 'keepout.pgm'), img)   # cv2.imwrite: 만든 흑백 이미지를 파일로 저장
with open(os.path.join(folder, 'keepout.yaml'), 'w') as f:
    # yaml.safe_dump: 해상도·원점을 원래 지도와 맞춘 keepout.yaml 저장
    yaml.safe_dump({'image': 'keepout.pgm', 'mode': 'scale', 'resolution': res, 'origin': m['origin'],
                    'negate': 0, 'occupied_thresh': 0.65, 'free_thresh': 0.25}, f)
print('만듦:', os.path.join(folder, 'keepout.yaml'), '/ 금지 칸', int((img == 0).sum()))
