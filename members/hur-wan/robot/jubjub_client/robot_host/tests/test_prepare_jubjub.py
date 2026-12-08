import os
import subprocess
from pathlib import Path


def test_waits_for_demo_processes_then_kills_them(tmp_path):
    script = Path(__file__).resolve().parents[1] / "hurwan_ws/scripts/prepare_jubjub.sh"
    bin_dir = tmp_path / "bin"
    scripts = tmp_path / "hurwan_ws/scripts"
    bin_dir.mkdir()
    scripts.mkdir(parents=True)
    pgrep = bin_dir / "pgrep"
    pgrep.write_text('#!/bin/bash\ntest ! -e "$HOME/killed"\n')
    pgrep.chmod(0o755)
    killer = scripts / "kill_demos.sh"
    killer.write_text('#!/bin/bash\ntouch "$HOME/killed"\n')
    killer.chmod(0o755)

    result = subprocess.run(
        ["bash", str(script)],
        env={**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "killed").exists()


def test_missing_demo_does_not_restart_hardware(tmp_path):
    script = Path(__file__).resolve().parents[1] / "hurwan_ws/scripts/prepare_jubjub.sh"
    bin_dir = tmp_path / "bin"
    scripts = tmp_path / "hurwan_ws/scripts"
    bin_dir.mkdir()
    scripts.mkdir(parents=True)
    for name, content in (("pgrep", "exit 1"), ("sleep", "exit 0")):
        command = bin_dir / name
        command.write_text(f"#!/bin/bash\n{content}\n")
        command.chmod(0o755)
    killer = scripts / "kill_demos.sh"
    killer.write_text('#!/bin/bash\ntouch "$HOME/killed"\n')
    killer.chmod(0o755)

    result = subprocess.run(
        ["bash", str(script)],
        env={**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "killed").exists()
