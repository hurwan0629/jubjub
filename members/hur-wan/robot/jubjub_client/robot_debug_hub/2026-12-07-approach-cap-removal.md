# 접근 시험 12cm 제한 제거

- 원인: `approach_trial.py`의 `guard_travel()`이 시작점에서 0.12m 이동하면 Nav2 목표를 취소했다. 16:11 시험은 물체 0.571m, 차체 이동 0.122m에서 중단됐다.
- 변경: 시험 스크립트의 이동 거리 제한과 계산을 삭제했다. 이동 중 `motion_block_reason()`이 있으면 취소하는 검사는 유지했다.
- 범위: PC 프로젝트 사본, OneDrive 사본, 로봇 `/home/ubuntu/jubjub_debug_hub/approach_trial.py`. 기존 로봇 파일 백업: `/home/ubuntu/jubjub_client/deployments/approach_guard_removed_20261207/approach_trial.before.py`.
- 확인: PC Python 구문 검사, PC/로봇 SHA-256 일치, 로봇에서 `--help` 실행 성공. 실물 이동 시험은 수행하지 않았다.
- 남는 기준: manager의 최대 대상 거리 1.0m, 집기 시작 거리 0.30m, 우회 예산 2.0m, 시험 스크립트의 높이/센서/Nav2 상태 검사.
