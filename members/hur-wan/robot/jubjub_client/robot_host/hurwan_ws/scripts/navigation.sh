# !usr/bin/bash

ros2 launch \
  $HOME/ros2_ws/src/navigation/launch/include/bringup.launch.py \
  map:=$HOME/jubjub-maps/room_04/map.yaml \
  params_file:=$HOME/ros2_ws/src/navigation/config/nav2_params.yaml \
  namespace:=/ \
  use_namespace:=false \
  autostart:=true \
  use_teb:=true \
  use_sim_time:=false
