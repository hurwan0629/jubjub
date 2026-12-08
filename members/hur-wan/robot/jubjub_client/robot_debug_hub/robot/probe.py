"""Small read-only robot snapshot for the PC debug page."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SERVICES = (
    "start_app_node.service", "jubjub_navigation.service", "jubjub_kinematics.service",
    "jubjub_client.service", "jubjub_lidar_watchdog.service",
)
LOGS = {
    "watchdog": ("jubjub_lidar_watchdog.service", None),
    "client": ("jubjub_client.service", None),
    "detector": ("jubjub_client.service", "[trash_detector-"),
    "tracker": ("jubjub_client.service", "[trash_tracker-"),
    "navigation": ("jubjub_navigation.service", None),
    "app": ("start_app_node.service", None),
    "kinematics": ("jubjub_kinematics.service", None),
}
TOPICS = ("/scan_raw", "/scan", "/trash_detections", "/trash_tracks", "/jubjub/lidar_healthy")


def command(args, timeout=5):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    return result.stdout or result.stderr


def snapshot():
    mem = {}
    for line in open("/proc/meminfo", encoding="ascii"):
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[key] = int(value.strip().split()[0]) * 1024
    disk = shutil.disk_usage("/")
    rows = []
    for line in command(["ps", "-eo", "pid=,comm=,rss=,pcpu=,args=", "--sort=-rss"]).splitlines()[:18]:
        fields = line.split(maxsplit=4)
        if len(fields) == 5:
            name = fields[1]
            args = fields[4].split()
            if name == "python3" and len(args) > 1 and args[1].endswith(".py"):
                name = Path(args[1]).name
            rows.append({"pid": int(fields[0]), "name": name,
                         "rss_bytes": int(fields[2]) * 1024, "cpu_percent": float(fields[3])})
    services = []
    for name in SERVICES:
        fields = dict(line.split("=", 1) for line in command([
            "systemctl", "show", name, "-p", "ActiveState", "-p", "MainPID",
            "-p", "MemoryCurrent", "--no-pager"
        ]).splitlines() if "=" in line)
        memory = fields.get("MemoryCurrent", "0")
        services.append({"name": name, "active": fields.get("ActiveState") == "active",
                         "pid": int(fields.get("MainPID", "0")),
                         "memory_bytes": int(memory) if memory.isdigit() else None})
    try:
        tegra = command(["timeout", "2", "tegrastats", "--interval", "1000"], timeout=4)
    except (OSError, subprocess.TimeoutExpired):
        tegra = ""
    gpu = re.search(r"GR3D_FREQ\s+(\d+)%", tegra)
    cpu = re.search(r"CPU\s+\[([^]]+)\]", tegra)
    return {"memory": mem, "disk": {"total": disk.total, "free": disk.free},
            "load": os.getloadavg(), "gpu_percent": int(gpu.group(1)) if gpu else None,
            "cpu_cores_percent": [int(x) for x in re.findall(r"(\d+)%", cpu.group(1))] if cpu else [],
            "processes": rows, "services": services}


def logs(name):
    if name not in LOGS:
        raise ValueError("지원하지 않는 로그 종류")
    unit, prefix = LOGS[name]
    lines = command(["journalctl", "-u", unit, "-n", "400" if prefix else "100",
                     "--no-pager", "-o", "short-iso"], timeout=6).splitlines()
    if prefix:
        lines = [line for line in lines if prefix in line][-100:]
    return {"unit": unit, "lines": lines[-100:]}


def topic(name):
    if name not in TOPICS:
        raise ValueError("지원하지 않는 토픽")
    text = command(["timeout", "5", "ros2", "topic", "hz", name], timeout=7)
    rates = re.findall(r"average rate:\s*([\d.]+)", text)
    gaps = re.findall(r"max:\s*([\d.]+)s", text)
    return {"topic": name, "hz": float(rates[-1]) if rates else None,
            "max_gap_seconds": float(gaps[-1]) if gaps else None, "output": text[-1000:]}


def main():
    try:
        if sys.argv[1:] == ["status"]:
            result = snapshot()
        elif len(sys.argv) == 3 and sys.argv[1] == "logs":
            result = logs(sys.argv[2])
        elif len(sys.argv) == 3 and sys.argv[1] == "topic":
            result = topic(sys.argv[2])
        else:
            raise ValueError("status | logs NAME | topic NAME")
        print(json.dumps(result, allow_nan=False))
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"error": str(error)}))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
