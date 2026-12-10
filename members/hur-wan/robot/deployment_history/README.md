# 로봇 배포 이력

브랜치: `local/robot-history-20261210`. 원래 저장소와 Git 이력을 공유하는 작업 폴더에서 정리했어요.

| 단계 | 기록 폴더 | 의미 | Git 태그 |
|---|---|---|---|
| 1 | `01-before` | 오늘 첫 수정 전 로봇 기준본 | `robot/20261210-01-before` |
| 2 | `02-improvements` | 카메라·접근·확인·수납 개선 및 이동 정지 확인 | `robot/20261210-02-improvements` |
| 3 | `03-selective-rollback` | 선택 롤백: 카메라·정지 확인 유지, keepout 총 50cm 조정 | `robot/20261210-03-selective-rollback` |
| 4 | `04-detector-4hz` | 선택 롤백 버전에 탐지 추론 상한 4Hz 적용 | `robot/20261210-04-detector-4hz` |

현재 기록 단계: **4 / 4**. 기록 폴더는 `2026-12-10/` 아래에 있어요.

원래 로봇 작업 코드: `members/hur-wan/robot/jubjub_client/src/jubjub_robot/`. 서버·앱 중지/재개 작업은 별도 복제본 parkkeeper-jupjup-team-test의 local/pause-resume-20261210 브랜치이며 이 4단계에 포함하지 않았어요.

원본 백업: `C:/Users/hurwa/OneDrive/Documents/ChatGPT/줍줍/checkpoints/`. 전체 녹화·영상은 같은 작업 폴더의 bags에 유지하며 Git에는 넣지 않아요.

## 확인 방법

```powershell
git log --oneline local/robot-history-20261210 -4
git diff robot/20261210-01-before robot/20261210-04-detector-4hz -- members/hur-wan/robot
```

각 태그는 복원 가능한 코드 시점을 가리켜요. 현재 작업 폴더를 과거 버전으로 즉시 바꾸지 말고 별도 worktree에서 비교하세요. 당일 마지막 배포는 선택 롤백 + 탐지 4Hz이며, 가장 가까운 물체 우선 변경은 보류 상태예요. 마지막 순찰은 저전압으로 중단되어 정상 순찰·수거 성공이 검증된 버전이라고 볼 수 없어요.
