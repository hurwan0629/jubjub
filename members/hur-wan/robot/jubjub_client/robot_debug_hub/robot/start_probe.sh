#!/usr/bin/env bash
set -e
if [[ "${1:-}" == "topic" ]]; then
    source "$HOME/ros2_ws/install/setup.bash"
    source "$HOME/jubjub_client/install/setup.bash"
fi
exec python3 "$HOME/jubjub_debug_hub/probe.py" "$@"
