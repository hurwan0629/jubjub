#!/usr/bin/env bash
set -e
source "$HOME/.config/jubjub/robot.env"
export ROBOT_ID
source "$HOME/jubjub_client/install/setup.bash"
exec python3 "$(dirname "$0")/pick_depth_web.py"
