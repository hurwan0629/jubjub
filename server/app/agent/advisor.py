"""운영 개선 제안 에이전트예요.

- collect_basics: 코드가 실행마다 처음 한 번 넘기는 기본 자료 (넓고 얕게)
- 조회 도구 (get_point_detail, get_detection_stats): LLM이 필요할 때 불러서 더 자세히 봐요 (좁고 깊게)

숫자는 모두 코드가 세고, LLM은 이 자료를 보고 판단만 해요.
도구는 잘못된 입력에 예외 대신 {"error": "..."}를 돌려줘요. LLM이 읽고 고쳐서 다시 불러요.
"""

from collections import Counter
from datetime import date, datetime, timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.stats import HOURS, KST, MATERIALS, NEAR_POINT_METERS, PATROL_RESULTS, day_range_kst, utc
from app.models import (
    Detection,
    PatrolPoint,
    RecyclingStation,
    Robot,
    RobotError,
    RobotTask,
    RobotTaskPoint,
    Route,
    RoutePoint,
    Schedule,
)
from app.services.parks import distance_meters

MAX_DAYS = 30  # 도구가 볼 수 있는 가장 긴 기간 (설계 4.3)
GROUP_BY = ("point", "hour", "weekday", "material")
WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")
OUTSIDE = "지점 밖"  # 어느 경로 지점에서도 30m 넘게 떨어진 탐지


def collect_basics(db: Session, robot: Robot, days: int = 7, today: date | None = None) -> dict:
    """로봇 하나의 최근 days일 기록을 숫자로 모아요.

    기간은 오늘 0시(한국 시간)부터 days일 전까지예요. 오늘은 빼서, 같은 날 몇 번 돌려도 같은 자료가 나와요.
    today는 테스트에서 날짜를 정할 때만 넘겨요.
    """
    today, start, end = _period(days, today)

    route, route_points = _active_route(db, robot)
    point_ids = [rp.point_id for rp in route_points]

    patrols = _patrols(db, robot, start, end)
    detections = _detections(db, robot, start, end)
    errors = db.scalars(
        select(RobotError).where(
            RobotError.robot_id == robot.id,
            RobotError.occurred_at >= start,
            RobotError.occurred_at < end,
        )
    ).all()

    return {
        "today": today.isoformat(),
        "period_days": days,
        "robot": _robot_info(robot),
        "route": _route_info(db, route, route_points),
        "schedules": _schedules(db, robot),
        "point_stats": _point_stats(db, point_ids, patrols, detections),
        "hourly": _hourly(detections),
        "patrol_results": _patrol_results(patrols),
        "errors": [{"code": code, "count": count} for code, count in Counter(e.code for e in errors).most_common()],
    }


def _robot_info(robot: Robot) -> dict:
    state = robot.state  # 한 번도 연결된 적 없는 로봇은 상태가 없어요
    return {
        "id": robot.id,
        "name": robot.name,
        "battery_voltage": state.battery_voltage if state is not None else None,
        "status": state.status if state is not None else "offline",
    }


def _active_route(db: Session, robot: Robot) -> tuple[Route | None, list[RoutePoint]]:
    """로봇의 지금 쓰는 경로와 그 지점들(방문 순서대로)이에요. 경로가 없으면 (None, [])."""
    route = db.scalar(select(Route).where(Route.robot_id == robot.id, Route.is_active.is_(True)))
    if route is None:
        return None, []
    route_points = db.scalars(select(RoutePoint).where(RoutePoint.route_id == route.id).order_by(RoutePoint.seq)).all()
    return route, list(route_points)


def _route_info(db: Session, route: Route | None, route_points: list[RoutePoint]) -> dict | None:
    if route is None:
        return None
    names = {p.id: p.name for p in _points(db, [rp.point_id for rp in route_points])}
    station = db.get(RecyclingStation, route.default_station_id)
    return {
        "station": {"name": station.name if station is not None else None},
        "points": [{"seq": rp.seq, "point_id": rp.point_id, "name": names.get(rp.point_id)} for rp in route_points],
    }


def _schedules(db: Session, robot: Robot) -> list[dict]:
    rows = db.scalars(select(Schedule).where(Schedule.robot_id == robot.id).order_by(Schedule.run_at)).all()
    return [{"id": s.id, "run_at": s.run_at.strftime("%H:%M"), "repeat": s.repeat, "enabled": s.enabled} for s in rows]


def _point_stats(
    db: Session, point_ids: list[int], patrols: list[RobotTask], detections: list[Detection]
) -> list[dict]:
    """경로 지점마다 탐지 수와 도착·건너뜀 수예요. 경로 순서대로 돌려줘요."""
    if not point_ids:
        return []

    points = _points(db, point_ids)
    near_counts = Counter(nearest.id for d in detections if (nearest := _nearest_point(points, d)) is not None)
    # 도착·건너뜀: 기간 안 순찰의 지점 기록을 (지점, 결과)별로 세요
    visits = Counter((r.point_id, r.result) for r in _task_points(db, patrols))

    return [
        {
            "point_id": pid,
            "detections": near_counts[pid],
            "arrived": visits[(pid, "arrived")],
            "skipped": visits[(pid, "skipped")],
        }
        for pid in point_ids
    ]


def _hourly(detections: list[Detection]) -> list[dict]:
    """2시간 칸마다 평일·주말 탐지 수예요 (한국 시간)."""
    counts: Counter[tuple[int, bool]] = Counter()
    for d in detections:
        at = _kst(d.detected_at)
        counts[(at.hour // 2 * 2, at.weekday() >= 5)] += 1
    return [{"range": _hour_range(h), "weekday": counts[(h, False)], "weekend": counts[(h, True)]} for h in HOURS]


def _patrol_results(patrols: list[RobotTask]) -> dict:
    """순찰 결과별 수와, 끝까지 돈 순찰이 걸린 시간(분)의 중앙값이에요."""
    counts = Counter(t.result if t.result is not None else "running" for t in patrols)
    minutes = [
        (utc(t.ended_at) - utc(t.started_at)).total_seconds() / 60
        for t in patrols
        if t.result == "completed" and t.ended_at is not None
    ]
    return {
        **{r: counts[r] for r in PATROL_RESULTS},
        "median_minutes": round(median(minutes)) if minutes else None,
    }


# ---------- 조회 도구 ----------


def get_point_detail(db: Session, robot: Robot, point_id: int, days: int = 7, today: date | None = None) -> dict:
    """경로 지점 하나의 날짜별 도착·건너뜀(사유)·탐지 수예요. 기록 없는 날도 0으로 넣어요."""
    if error := _days_error(days):
        return {"error": error}
    _, route_points = _active_route(db, robot)
    point_ids = [rp.point_id for rp in route_points]
    if point_id not in point_ids:
        return {"error": "이 로봇 경로에 없는 지점이에요"}

    today, start, end = _period(days, today)
    points = _points(db, point_ids)
    by_day = {
        today - timedelta(days=n): {"arrived": 0, "skipped": 0, "skip_reasons": [], "detections": 0}
        for n in range(days, 0, -1)  # 오래된 날부터
    }

    for record in _task_points(db, _patrols(db, robot, start, end)):
        row = by_day.get(_kst_date(record.occurred_at))  # 자정을 넘긴 순찰의 기록은 오늘일 수 있어요
        if record.point_id != point_id or row is None:
            continue
        row[record.result] += 1
        if record.reason:
            row["skip_reasons"].append(record.reason)

    for detection in _detections(db, robot, start, end):
        nearest = _nearest_point(points, detection)
        if nearest is not None and nearest.id == point_id:
            by_day[_kst_date(detection.detected_at)]["detections"] += 1

    return {
        "point_id": point_id,
        "name": next(p.name for p in points if p.id == point_id),
        "days": days,
        "by_day": [{"date": day.isoformat(), **row} for day, row in by_day.items()],
    }


def get_detection_stats(
    db: Session, robot: Robot, days: int = 7, group_by: str = "point", today: date | None = None
) -> dict:
    """탐지를 지점·시간대·요일·재질로 묶어서 탐지·줍기 성공·실패 수를 세요. 0인 묶음도 넣어요."""
    if group_by not in GROUP_BY:
        return {"error": "group_by는 point, hour, weekday, material 중 하나예요"}
    if error := _days_error(days):
        return {"error": error}

    today, start, end = _period(days, today)
    detections = _detections(db, robot, start, end)

    point_of: dict[str, int | None] = {}  # point일 때만 묶음 이름 → 지점 id
    if group_by == "point":
        _, route_points = _active_route(db, robot)
        points = _points(db, [rp.point_id for rp in route_points])
        point_of = {p.name: p.id for p in points} | {OUTSIDE: None}
        keys = list(point_of)

        def key_of(d: Detection) -> str:
            nearest = _nearest_point(points, d)
            return nearest.name if nearest is not None else OUTSIDE

    elif group_by == "hour":
        keys = [_hour_range(h) for h in HOURS]

        def key_of(d: Detection) -> str:
            return _hour_range(_kst(d.detected_at).hour // 2 * 2)

    elif group_by == "weekday":
        keys = list(WEEKDAYS)

        def key_of(d: Detection) -> str:
            return WEEKDAYS[_kst(d.detected_at).weekday()]

    else:
        keys = list(MATERIALS)

        def key_of(d: Detection) -> str:
            return d.material

    totals = Counter(key_of(d) for d in detections)
    results = Counter((key_of(d), d.pickup_result) for d in detections)
    groups = []
    for key in keys:
        group = {"key": key}
        if group_by == "point":
            group["point_id"] = point_of[key]
        group |= {
            "detections": totals[key],
            "collected": results[(key, "collected")],
            "failed": results[(key, "failed")],
        }
        groups.append(group)
    return {"group_by": group_by, "days": days, "groups": groups}


# ---------- 공통 ----------


def _period(days: int, today: date | None) -> tuple[date, datetime, datetime]:
    """(오늘, 시작, 끝)이에요. 오늘 0시(한국 시간)부터 days일 전까지라 오늘은 빠져요."""
    today = today or datetime.now(KST).date()
    start, _ = day_range_kst(today - timedelta(days=days))
    end, _ = day_range_kst(today)  # 오늘 0시
    return today, start, end


def _days_error(days) -> str | None:
    """LLM이 넘긴 days가 1~30 정수가 아니면 고칠 문장을 돌려줘요."""
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        return f"days는 1~{MAX_DAYS} 사이 정수예요"
    return None


def _patrols(db: Session, robot: Robot, start: datetime, end: datetime) -> list[RobotTask]:
    """기간 안에 시작한 이 로봇의 순찰이에요."""
    return list(
        db.scalars(
            select(RobotTask).where(
                RobotTask.robot_id == robot.id,
                RobotTask.task_type == "patrol",
                RobotTask.started_at >= start,
                RobotTask.started_at < end,
            )
        ).all()
    )


def _detections(db: Session, robot: Robot, start: datetime, end: datetime) -> list[Detection]:
    """기간 안 이 로봇의 탐지예요."""
    return list(
        db.scalars(
            select(Detection).where(
                Detection.robot_id == robot.id,
                Detection.detected_at >= start,
                Detection.detected_at < end,
            )
        ).all()
    )


def _task_points(db: Session, patrols: list[RobotTask]) -> list[RobotTaskPoint]:
    """순찰들의 지점 기록(도착·건너뜀)이에요. 시각 순서예요."""
    patrol_ids = [t.id for t in patrols]
    if not patrol_ids:
        return []
    return list(
        db.scalars(
            select(RobotTaskPoint)
            .where(RobotTaskPoint.task_id.in_(patrol_ids))
            .order_by(RobotTaskPoint.occurred_at, RobotTaskPoint.id)
        ).all()
    )


def _points(db: Session, point_ids: list[int]) -> list[PatrolPoint]:
    """지점들을 point_ids 순서(경로 순서)대로 돌려줘요."""
    if not point_ids:
        return []
    by_id = {p.id: p for p in db.scalars(select(PatrolPoint).where(PatrolPoint.id.in_(point_ids)))}
    return [by_id[pid] for pid in point_ids if pid in by_id]


def _nearest_point(points: list[PatrolPoint], detection: Detection) -> PatrolPoint | None:
    """탐지에서 가장 가까운 지점이에요. 30m보다 멀거나 지점이 없으면 None."""
    if not points:
        return None
    nearest = min(points, key=lambda p: distance_meters(detection.lat, detection.lng, p.lat, p.lng))
    if distance_meters(detection.lat, detection.lng, nearest.lat, nearest.lng) > NEAR_POINT_METERS:
        return None
    return nearest


def _kst(value: datetime) -> datetime:
    return utc(value).astimezone(KST)


def _kst_date(value: datetime) -> date:
    return _kst(value).date()


def _hour_range(hour: int) -> str:
    return f"{hour:02d}–{hour + 2:02d}"
