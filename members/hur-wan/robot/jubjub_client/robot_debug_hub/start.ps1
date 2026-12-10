$ErrorActionPreference = 'Stop'
$hub = Split-Path -Parent $MyInvocation.MyCommand.Path
$remote = if ($env:JUBJUB_ROBOT_HOST) { $env:JUBJUB_ROBOT_HOST } else { 'jubjub-robot' }

# The robot files live outside the installed ROS workspace and run only with this page.
& ssh -o BatchMode=yes -o ConnectTimeout=5 $remote 'mkdir -p /home/ubuntu/jubjub_debug_hub'
if ($LASTEXITCODE -ne 0) { throw '로봇 SSH 연결 또는 디버그 폴더 생성 실패' }

& scp -o BatchMode=yes -o ConnectTimeout=5 `
  (Join-Path $hub 'robot/depth_view.py') `
  (Join-Path $hub 'robot/probe.py') `
  (Join-Path $hub 'robot/pick_trial.py') `
  (Join-Path $hub 'robot/approach_trial.py') `
  (Join-Path $hub 'robot/start_depth.sh') `
  (Join-Path $hub 'robot/start_probe.sh') `
  (Join-Path $hub 'robot/start_pick.sh') `
  "$($remote):/home/ubuntu/jubjub_debug_hub/"
if ($LASTEXITCODE -ne 0) { throw '로봇에 별도 디버그 스크립트 복사 실패' }

Write-Host '디버깅 화면: http://127.0.0.1:18767'
Write-Host '종료: 이 창에서 Ctrl+C'
try {
  & python (Join-Path $hub 'app.py')
} finally {
  # rclpy handles SIGINT; a plain process termination can leave this separate helper running.
  & ssh -o BatchMode=yes -o ConnectTimeout=5 $remote "pkill -KILL -f '^python3 /home/ubuntu/jubjub_debug_hub/depth_view.py$' || true"
}
