#!/usr/bin/env bash
set -e
source "$HOME/.config/jubjub/robot.env"
export ROBOT_ID
source "$HOME/jubjub_client/install/setup.bash"
exec python3 "$HOME/jubjub_debug_hub/depth_view.py"
