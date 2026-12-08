#!/usr/bin/env bash
set -eo pipefail

source /opt/ros/humble/setup.bash
source "$HOME/ros2_ws/install/setup.bash"
source "$HOME/jubjub_client/install/setup.bash"
exec ros2 run jubjub_robot lidar_watchdog
