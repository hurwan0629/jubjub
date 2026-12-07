# [서버 통신] 별도 스레드에서 서버 연결 · 2초 상태 보고 · 명령 수신 · 재전송
# 공통 형식: {type, message_id, (request_id), occurred_at, data}
# 받음: patrol_start {patrol_id, home:{x,y}, points:[{seq,x,y}]} | patrol_stop {patrol_id} | ack {result:'ok'}
# 보냄: hello/status {state, patrol_id, position:{x,y,yaw}, battery_voltage} | ack {result, (reason)}
#      point_arrived / patrol_end / error | patrol_route / patrol_trail {patrol_id, points:[{x,y}]}

import json
import queue
import threading
import time
import uuid
from datetime import datetime, timezone

from websockets.sync.client import connect

# ===== 설정 =====
STATUS_EVERY = 2.0    # 상태 보고 간격 (초)
RESEND_EVERY = 10.0   # 미확인 이벤트 재전송 간격 (초)
COMMANDS = ('patrol_start', 'patrol_stop')
# ================


def message(kind, data, **extra):   # 서버와 약속한 공통 메시지 형식 생성
    return {'type': kind, 'message_id': str(uuid.uuid4()), **extra,
            'occurred_at': datetime.now(timezone.utc).isoformat(), 'data': data}


class Server:

    def __init__(self, url, robot_id, token):
        self.url = url
        self.headers = {'X-Robot-Id': str(robot_id), 'Authorization': f'Bearer {token}'}
        self.commands = queue.Queue()   # 서버 명령 우체통
        self.pending = {}               # 확인(ACK) 대기 중인 중요 이벤트
        self.paths = {}                 # 보낼 경로 대기함 (밀리면 최신 1개만 유지)
        self.ws = self.status = None

    # ===== 1. 연결 · 수신 루프 =====
    def start(self, status):   # 서버 통신용 백그라운드 스레드 시작
        self.status = status
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):   # 끊기면 3초 뒤 자동 재연결
        while True:
            try:
                with connect(self.url, additional_headers=self.headers) as ws:
                    self.hello(ws)
                    print('서버 연결됨')
                    self.listen(ws)
            except Exception as e:
                print('서버 연결 끊김:', e)
            self.ws = None
            time.sleep(3)

    def hello(self, ws):   # 연결 직후 상태 전송 → 서버 확인(ACK) 대기
        data = self.status()
        if data is None:
            raise RuntimeError('내 위치를 몰라서 hello를 못 보냄')
        msg = message('hello', {**data, 'pending_count': len(self.pending)})
        ws.send(json.dumps(msg))
        early = []   # 인사 끝나기 전에 먼저 온 명령 임시 보관
        while True:
            m = json.loads(ws.recv(timeout=10))
            if m.get('type') == 'ack' and m.get('request_id') == msg['message_id']:
                if m.get('data') != {'result': 'ok'}:
                    raise RuntimeError(f'hello 거절: {m.get("data")}')
                self.ws = ws
                for c in early:
                    self.put(c)
                return
            if m.get('type') in COMMANDS and len(early) < 100:
                early.append(m)
            else:
                raise RuntimeError(f'hello 답이 이상함: {m.get("code", m.get("type"))}')

    def listen(self, ws):   # 상태·재전송·경로 송신과 명령·ACK 수신 처리
        status_at = resend_at = 0.0
        told = False
        while True:
            now = time.monotonic()
            if now - status_at >= STATUS_EVERY:   # 2초마다 상태 보고
                status_at = now
                if (data := self.status()) is not None:
                    ws.send(json.dumps(message('status', data)))
            if now - resend_at >= RESEND_EVERY:   # 10초마다 미확인 이벤트 재전송
                resend_at = now
                for text in list(self.pending.values()):
                    ws.send(text)
            for kind in list(self.paths):         # 맡겨 둔 경로 즉시 전송
                if (text := self.paths.pop(kind, None)):
                    ws.send(text)
            try:
                m = json.loads(ws.recv(timeout=0.2))
            except TimeoutError:
                continue
            if m.get('type') in COMMANDS:
                self.put(m)
            elif m.get('type') == 'ack':          # 확인 완료된 이벤트 제거
                self.pending.pop(m.get('request_id'), None)
                if m.get('data') != {'result': 'ok'}:
                    print('서버가 이벤트 거절:', m.get('data'))
            elif m.get('code') == 'robot_message_invalid':   # 서버가 경로 메시지 몰라도 이벤트는 유지
                if not told:
                    print('서버가 모르는 메시지라고 함 (경로 메시지면 서버가 아직 경로를 못 받는 것)')
                    told = True
            elif 'status' in m and 'code' in m:
                print('서버 에러:', m['code'])
                self.pending.clear()
            else:
                print('모르는 서버 메시지:', m.get('type'))

    def put(self, m):   # 정상 명령이면 우체통에 넣기
        if isinstance(m.get('message_id'), str) and isinstance(m.get('data'), dict):
            self.commands.put(m)
        else:
            print('이상한 명령 무시:', m)

    # ===== 2. 로봇 → 서버 전송 =====
    def send(self, text):   # 연결돼 있으면 즉시 전송
        try:
            self.ws.send(text)
            return True
        except Exception:
            return False

    def ack(self, command, ok, reason=None):   # 명령 수락/거절 답장
        data = {'result': 'accepted' if ok else 'rejected', **({'reason': reason} if reason else {})}
        return self.send(json.dumps(message('ack', data, request_id=command['message_id'])))

    def event(self, kind, data):   # 도착·종료·에러 보고 (서버 확인 올 때까지 재전송)
        msg = message(kind, data)
        text = json.dumps(msg)
        self.pending[msg['message_id']] = text
        self.send(text)

    def path(self, kind, patrol_id, points):   # 갈 경로·지나온 경로를 대기함에 맡기기
        data = {'patrol_id': patrol_id, 'points': [{'x': x, 'y': y} for x, y in points]}
        self.paths[kind] = json.dumps(message(kind, data))
