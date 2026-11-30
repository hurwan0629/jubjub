from collections import Counter
from datetime import UTC, date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Detection, PatrolPoint, RobotTaskPoint
from app.services.parks import distance_meters

KST = timezone(timedelta(hours=9))
MATERIALS = ("plastic", "can", "glass", "general")
HOURS = range(0, 24, 2)  # 2시간 간격
NEAR_POINT_METERS = 30  # 순찰지점 반경
STATUS = ("completed","stopped",'aborted','missed','running') # 로봇 현재 상태. running은 진행중으로 DB에선 null


def day_range_kst(day: date) -> tuple[datetime, datetime]:  # day:date(2026, 11, 30)
    """그날 0시~다음날 0시 (한국 시간)를 UTC로 돌려줘요."""
    start = datetime.combine(day, time(0, 0), tzinfo=KST).astimezone(UTC)
    end = start + timedelta(days=1)

    return (start, end)


def collect_day(db: Session, park_id: int, day: date) -> dict:
    """그날 공원의 기록을 숫자로 모아요."""
    start, end = day_range_kst(day)

    rows = db.scalars(
        select(Detection).where(
            Detection.park_id == park_id, Detection.detected_at >= start, Detection.detected_at < end
        )
    ).all()

    # 수거 성공/실패
    collected = [d for d in rows if d.pickup_result == "collected"]
    failed = [d for d in rows if d.pickup_result == "failed"]
    # 수거율
    attempted = len(collected) + len(failed)
    success_rate = 0.0 if attempted == 0 else round(len(collected) / attempted * 100, 1)

    # 재질별
    counts = Counter([d.material for d in collected])  # 수집 성공한 것 중
    by_material = {m: counts[m] for m in MATERIALS}

    # 2시간별 집계
    # detected_at은 Postgres에서 시간대가 붙어 와 SQLite(시간대 없음)에서는 9시간 틀어짐
    hourly_times = [d.detected_at.astimezone(KST).hour // 2 * 2 for d in collected]  # 수집 성공했을 때의 시간
    hour_counts = Counter(hourly_times)
    by_hour = [{"range": f"{h:02d}–{h + 2:02d}", "count": hour_counts[h]} for h in HOURS]

    # 지점별 집계
    points = db.scalars(
        select(PatrolPoint).where(PatrolPoint.park_id == park_id, PatrolPoint.deleted_at.is_(None))
    ).all()

    best_points = []
    for row in rows:
        best = None
        best_val = float("inf")

        for point in points:
            distance = distance_meters(row.lat, row.lng, point.lat, point.lng)
            if distance < best_val:
                best = point
                best_val = distance
        if best_val <= NEAR_POINT_METERS:
            best_points.append(best.id)
    outside = len(rows) - len(best_points)  # 순찰 지점 부근이 아닌 곳에서 탐지된 쓰레기 수
    point_counts = Counter(best_points)
    by_point = sorted(
        [{"point_id": p.id, "name": p.name, "count": point_counts[p.id]} for p in points],
        key=lambda x: x["count"],
        reverse=True,
    )

    # 순찰 횟수
    tasks = db.scalars(
            select(RobotTaskPoint).where(
                RobotTaskPoint.park_id == park_id, RobotTaskPoint.detected_at >= start, RobotTaskPoint.detected_at < end
            )
        ).all()
    patrols = [t.task_type=='patrol' for t in tasks]
    station_moves = [t.task_type=='station_move' for t in tasks]

    results = [t.result for t in tasks]
    result_counter = Counter(results)
    by_result = []


    return {
        "pickups": len(collected),
        "failed": len(failed),
        "pick_success_rate": success_rate,
        "by_material": by_material,
        "hourly": by_hour,
        "by_point": by_point,
        "outside_points": outside,
    }
