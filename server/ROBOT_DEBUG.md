# Robot developer monitor

Opt-in development-only feature. No migration, no new robot dependencies,
no patrol controls, no image persistence. Existing robot authentication and
business message handlers remain in use.

## Run

Stop the current client cleanly before restarting the local backend.
Confirm the team is not using the same robot and automatic patrols are disabled.
From server/ in the existing Python environment (PowerShell):

```powershell
$env:ROBOT_DEBUG_ENABLED = "true"
$env:ROBOT_SCHEDULE_ENABLED = "false"
uvicorn app.main:app --host 0.0.0.0
```

Open http://localhost:8000/debug/robots and log in with the existing
administrator account. Select the robot ID and start monitoring. The page
uses GET /robots/{robot_id}/state for database state and
GET /debug/robots/{robot_id}/telemetry for in-memory data.
Only authorized managers of that robot (or super admins) can read data.
The login UI is public when enabled; JWT is kept in browser memory only.
Use localhost for the developer UI. The current lab ws/http transport is
not encrypted; use TLS for deployment outside this trusted network.

Robot: source the built workspace and keep the verified map/battery
environment. Stop any existing detector/tracker/client before launching
all three. Retain the existing robot environment variables in the launch
shell. Do not send movement commands during the monitor test.

```zsh
ros2 launch jubjub_robot jubjub_robot.launch.py \
    model_path:=/home/ubuntu/hurwan_ws/models/compose_v1_best.engine \
    start_client:=true debug:=true log_level:=DEBUG
```

Or, if a perception-only launch is already active, run only the client:
```zsh
ros2 run jubjub_robot client --debug --log-level DEBUG
```

## Data flow

Authenticated /ws/robots → debug_frame schema/JPEG validation → latest
frame in the current Connection.debug (up to 1 MB JPEG, 256 tracks).
No DB or R2 write, no ACK. Invalid debug frames are counted and dropped;
disabled/pre-hello frames are ignored. Debug traffic does not extend the
business heartbeat: status must continue. Authentication is rechecked
as with other messages. On disconnect/replacement the frame and last 100
protocol events are discarded. Frames use exact image/track synchronization
on the robot; only observed tracks are drawn on the image. Frame coordinates
are reported as provided (currently odom, not map).

Browser polls about twice per second; unchanged image payloads are omitted
using the after message UUID query. Database state is polled about every
two seconds through the existing endpoint. Protocol event history includes
successful hello/status/business events, command sends and ACKs, selected
errors. This is not a forwarder of arbitrary server logs or Jetson log files.
Actual Jetson logs remain in ~/jubjub_client/logs/jubjub.log and ROS logs.

Single server process only, as with existing RobotConnections.
Do not enable this feature in production by default.

## Tests

```powershell
python -m pytest -q tests/robot_debug_test.py tests/robot_api_test.py
```

Existing tests use an isolated in-memory SQLite fixture, not Supabase.
