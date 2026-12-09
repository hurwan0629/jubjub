#!/usr/bin/env bash
set -e

source "$HOME/jubjub_client/install/setup.bash"
exec ros2 launch jubjub_robot nav2_keepout.launch.py "$@"
