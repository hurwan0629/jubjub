#!/usr/bin/env bash

set -e

# 서버 연결 정보
source "$HOME/.config/jubjub/robot.env"

# 필수 환경변수 검증
: "${ROBOT_SERVER_URL:?ROBOT_SERVER_URL is missing}"
: "${ROBOT_ID:?ROBOT_ID is missing}"
: "${ROBOT_TOKEN:?ROBOT_TOKEN is missing}"

# ROS2 Workspace
source "$HOME/ros2_ws/install/setup.bash"
source "$HOME/jubjub_client/install/setup.bash"

# Launch
exec ros2 launch jubjub_robot jubjub_robot.launch.py \
  model_path:="$HOME/hurwan_ws/models/compose_v1_best.engine" \
  start_client:=true \
  debug:=true \
  log_level:=DEBUG
