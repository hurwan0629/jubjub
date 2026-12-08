#!/usr/bin/env bash
set -e
source "$HOME/ros2_ws/install/setup.bash"
source "$HOME/jubjub_client/install/setup.bash"
exec python3 "$HOME/jubjub_debug_hub/pick_trial.py" "$@"
