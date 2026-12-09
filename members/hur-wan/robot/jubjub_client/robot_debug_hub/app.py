"""PC-only debug dashboard. Run with start.ps1 after the robot has booted."""
import json
import os
import re
import secrets
import shlex
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
HOST = os.environ.get("JUBJUB_ROBOT_HOST", "jubjub-robot")
UPSTREAM = os.environ.get("JUBJUB_SERVER_URL", "http://127.0.0.1:8000").rstrip("/")
PORT = int(os.environ.get("JUBJUB_DEBUG_PORT", "18767"))
MAP_YAML = os.environ.get("JUBJUB_MAP_YAML", "/home/ubuntu/jubjub-maps/room_04/map.yaml")
MAP_PGM = str(PurePosixPath(MAP_YAML).with_name("map.pgm"))
LOCAL_KEY = secrets.token_urlsafe(24)
PICK_LOCK = threading.Lock()
PICK = {"running": False, "lines": [], "line_no": 0, "exit_code": None, "track_id": None, "mode": None}
SSH = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", HOST]
API_ROUTES = (
    ("POST", re.compile(r"^/auth/login$")),
    ("GET", re.compile(r"^/robots/[1-9][0-9]*/(?:state|live-path)$")),
    ("POST", re.compile(r"^/robots/[1-9][0-9]*/patrol/stop$")),
    ("GET", re.compile(r"^/debug/robots/[1-9][0-9]*/telemetry$")),
    ("GET", re.compile(r"^/debug/robots/[1-9][0-9]*/patrol/plan$")),
    ("POST", re.compile(r"^/debug/robots/[1-9][0-9]*/patrol/start$")),
)


def remote(args, timeout=10):
    result = subprocess.run(SSH + ["bash /home/ubuntu/jubjub_debug_hub/start_probe.sh " +
                                 " ".join(shlex.quote(part) for part in args)],
                            capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-500:] or
                           result.stdout.decode("utf-8", "replace")[-500:] or "로봇 조회 실패")
    return result.stdout


def upstream_json(path, auth):
    request = Request(UPSTREAM + path, headers={"Authorization": auth}, method="GET")
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def run_pick(track_id, execute):
    command = "bash /home/ubuntu/jubjub_debug_hub/start_pick.sh --track-id " + str(track_id)
    if execute:
        command += " --execute"
    try:
        process = subprocess.Popen(SSH + [command], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        with process.stdout:
            for line in process.stdout:
                with PICK_LOCK:
                    PICK["line_no"] += 1
                    PICK["lines"] = (PICK["lines"] +
                                     [f"{PICK['line_no']:03d} {datetime.now().astimezone().strftime('%H:%M:%S')} {line.rstrip()}"])[-200:]
        code = process.wait(timeout=180)
    except Exception as error:
        code = -1
        with PICK_LOCK:
            PICK["lines"].append(f"실행 연결 실패: {error}")
    with PICK_LOCK:
        PICK["running"] = False
        PICK["exit_code"] = code


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("dashboard", fmt % args, flush=True)

    def send(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.end_headers()
        self.wfile.write(body)

    def proxy(self, target, method="GET", body=None, origin=None):
        headers = {"Authorization": self.headers.get("Authorization", "")}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if origin:
            headers["Origin"] = origin
        request = Request(target, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=35 if "/correct" in target else 10) as response:
                self.send(response.status, response.read(), response.headers.get("Content-Type", "application/json"))
        except HTTPError as error:
            self.send(error.code, error.read(), error.headers.get("Content-Type", "application/json"))
        except (URLError, TimeoutError) as error:
            self.send(502, {"error": str(error)})

    def json_body(self):
        if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
            raise ValueError("JSON 요청만 허용합니다")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 100_000:
            raise ValueError("요청 크기를 확인하세요")
        return json.loads(self.rfile.read(size))

    def check_local_post(self):
        origin = self.headers.get("Origin", "")
        if origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            raise ValueError("이 화면에서 보낸 요청만 허용합니다")

    def do_GET(self):
        parsed = urlsplit(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        try:
            if path == "/":
                html = (ROOT / "index.html").read_text(encoding="utf-8").replace("__LOCAL_KEY__", LOCAL_KEY)
                return self.send(200, html, "text/html; charset=utf-8")
            if path == "/patrol":
                return self.send(200, (ROOT / "patrol.html").read_bytes(), "text/html; charset=utf-8")
            if path in ("/robot-map/map.yaml", "/robot-map/map.pgm"):
                remote_path = MAP_YAML if path.endswith(".yaml") else MAP_PGM
                result = subprocess.run(SSH + ["cat " + shlex.quote(remote_path)],
                                        capture_output=True, timeout=8, check=True)
                kind = "text/plain; charset=utf-8" if path.endswith(".yaml") else "image/x-portable-graymap"
                return self.send(200, result.stdout, kind)
            if path in ("/depth/frame", "/depth/correct", "/depth/point"):
                return self.proxy("http://127.0.0.1:18766" + path.removeprefix("/depth") +
                                  ("?" + parsed.query if parsed.query else ""),
                                  origin="http://localhost:8000")
            if path == "/api/robot/status":
                return self.send(200, remote(["status"], timeout=12))
            if path == "/api/robot/logs":
                return self.send(200, remote(["logs", query.get("name", [""])[0]], timeout=12))
            if path == "/api/robot/topic":
                return self.send(200, remote(["topic", query.get("name", [""])[0]], timeout=12))
            if path == "/api/pick/status":
                with PICK_LOCK:
                    return self.send(200, dict(PICK))
            if any(method == "GET" and pattern.fullmatch(path) for method, pattern in API_ROUTES):
                return self.proxy(UPSTREAM + self.path)
            self.send(404, {"error": "경로 없음"})
        except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as error:
            self.send(502, {"error": str(error)})

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            self.check_local_post()
            data = self.json_body()
            if path == "/api/pick":
                if self.headers.get("X-Debug-Key") != LOCAL_KEY:
                    return self.send(403, {"error": "대시보드 키가 맞지 않습니다"})
                robot_id, track_id = data.get("robot_id"), data.get("track_id")
                execute = data.get("execute") is True
                if not (isinstance(robot_id, str) and re.fullmatch(r"[1-9][0-9]*", robot_id)
                        and type(track_id) is int and 0 <= track_id < 2**64):
                    return self.send(400, {"error": "로봇 ID와 track ID를 확인하세요"})
                if execute:
                    auth = self.headers.get("Authorization", "")
                    if not auth.startswith("Bearer "):
                        return self.send(401, {"error": "서버 로그인이 필요합니다"})
                    state = upstream_json(f"/robots/{robot_id}/state", auth)
                    telemetry = upstream_json(f"/debug/robots/{robot_id}/telemetry", auth)
                    stamp = state.get("lastSeenAt")
                    seen_at = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else None
                    age = abs((datetime.now(timezone.utc) - seen_at).total_seconds()) if seen_at and seen_at.tzinfo else 1e9
                    tracks = (telemetry.get("frame") or {}).get("data", {}).get("tracks", [])
                    if (state.get("status") != "idle" or age > 10 or not telemetry.get("connected")
                            or telemetry.get("frame_age_seconds") is None
                            or telemetry["frame_age_seconds"] > 3
                            or not any(t.get("track_id") == track_id and t.get("observed") for t in tracks)):
                        return self.send(409, {"error": "실행 조건 부족: idle·최근 위치·연결·관측 track을 확인하세요"})
                with PICK_LOCK:
                    if PICK["running"]:
                        return self.send(409, {"error": "집기 시험이 이미 실행 중입니다"})
                    PICK.update(running=True, lines=[], line_no=0, exit_code=None, track_id=track_id,
                                mode="execute" if execute else "check")
                    threading.Thread(target=run_pick, args=(track_id, execute), daemon=True).start()
                return self.send(202, {"started": True, "execute": execute})
            if any(method == "POST" and pattern.fullmatch(path) for method, pattern in API_ROUTES):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                return self.proxy(UPSTREAM + self.path, method="POST", body=body)
            self.send(404, {"error": "경로 없음"})
        except HTTPError as error:
            self.send(error.code, {"error": error.read().decode("utf-8", "replace")[:500]})
        except (ValueError, RuntimeError, OSError) as error:
            self.send(502, {"error": str(error)})


def main():
    helpers = []
    log = (ROOT / "helpers.log").open("a", encoding="utf-8")
    try:
        helpers.append(subprocess.Popen(SSH + ["bash /home/ubuntu/jubjub_debug_hub/start_depth.sh"],
                                        stdout=log, stderr=subprocess.STDOUT))
        helpers.append(subprocess.Popen(["ssh", "-N", "-T", "-o", "BatchMode=yes",
                                         "-o", "ExitOnForwardFailure=yes", "-L",
                                         "127.0.0.1:18766:127.0.0.1:18766", HOST],
                                        stdout=log, stderr=subprocess.STDOUT))
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        print(f"Jubjub dashboard: http://127.0.0.1:{PORT}", flush=True)
        print(f"Server API: {UPSTREAM} · Robot: {HOST}", flush=True)
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        for helper in helpers:
            helper.terminate()
        try:
            subprocess.run(SSH + ["pkill -KILL -f '^python3 /home/ubuntu/jubjub_debug_hub/depth_view.py$'"],
                           capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        log.close()


if __name__ == "__main__":
    main()
