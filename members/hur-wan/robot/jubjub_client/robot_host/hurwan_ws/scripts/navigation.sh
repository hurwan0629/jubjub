# !usr/bin/bash

export JUBJUB_TEB_PARAMS_FILE="$HOME/jubjub_client/src/jubjub_robot/config/nav2_controller_teb_trial.yaml"

ros2 launch \
  $HOME/ros2_ws/src/navigation/launch/include/bringup.launch.py \
  map:=$HOME/jubjub-maps/room_04/map.yaml \
  params_file:=$HOME/jubjub_client/src/jubjub_robot/config/nav2_params_trial.yaml \
  namespace:=/ \
  use_namespace:=false \
  autostart:=true \
  use_teb:=true \
  use_sim_time:=false
