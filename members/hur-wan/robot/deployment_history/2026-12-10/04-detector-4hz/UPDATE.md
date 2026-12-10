# 2026-12-10 YOLO 추론 4Hz 로봇 적용

사용자 요청: 로봇을 켤 예정이므로 준비. 대기 중이던 기본 추론 4Hz 변경을 적용하고 로그 녹화 및 준비 상태를 확인했다.

- 적용 파일: trash_detector.py 소스와 설치본 2개. max_hz 기본값 2.0 → 4.0. 순찰/재확인 공통 상한이며 실제 처리 속도 보장은 아님.
- 원본 해시를 이전 배포와 비교하고 before.tar.gz 및 before_manifest.json으로 백업. 원자적 교체 후 두 파일 해시 확인. 백업은 PC에도 회수.
- 클라이언트 서비스만 중지/재시작. 내비게이션과 카메라 호스트는 재시작하지 않음. 가까운 물체 우선 선택 변경은 보류 상태 유지.
- 부팅 ID: 93ceb59f-cf23-4fae-a928-cb5912d096be. 시간 동기화 완료 후 서비스 5개 자동 활성 확인.
- workflow.py prepare를 처음부터 끝까지 실행: AMCL·controller·planner·BT navigator·Keepout lifecycle active, 유효 위치, 정지, 카메라 자세, 서버 연결, 실제 PC 녹화 조각 저장 모두 통과. 수동 Nav2 없음.
- 준비 검사 시 배터리 10.248V. 준비 이후 전압 변동에 따라 출발/주행 조건이 달라질 수 있음.
- runtime_parameters.log에서 실제 max_hz=4.0 확인. 전역 반경 .10m/지역 .16m/TEB .15m, 수거 도착 허용 거리 .08m 유지.
- 현재 녹화: bags/patrol_live_20261210_175518. 첫 완료 조각에서 영상·검출·추적 각각 63건, 라이다·TF·배터리·양쪽 costmap 및 로봇/서버 로그 저장 확인.
- 순찰 시작은 사용자가 직접 수행. 녹화는 계속 실행 중.

자료: manifest.json은 이번 2개 파일, effective_manifest.json은 이전 배포 유지 항목을 합친 23개 파일의 예상 해시. apply.log, runtime_parameters.log, checkpoints/workflow_*.log와 해당 녹화 폴더의 녹화확인.txt 참조.
