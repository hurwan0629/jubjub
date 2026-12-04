"""운영 개선 제안 에이전트의 기본 자료(collect_basics)와 조회 도구를 검증해요.

기록 준비 함수는 일일 보고 테스트의 것을 그대로 써요.
TODAY가 12월 1일(화)이라 기간은 11월 24일(화)~30일(월)이고, 28·29일이 주말이에요.
"""

from datetime import UTC, date, datetime, timedelta

from app.agent.advisor import collect_basics, get_detection_stats, get_point_detail
from app.models import Robot, RobotState
from tests import patrol_fixtures
from tests.daily_report_test import (
    BENCH,
    DAY,
    GRASS,
    add_detection,
    add_error,
    add_point_record,
    add_task,
    kst,
    near,
    setup_park,
)

setup_client = patrol_fixtures.setup_client

TODAY = date(2026, 12, 1)
SATURDAY = date(2026, 11, 28)


def test_basics_without_records(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, ctx["robot_id"])

    basics = collect_basics(db, robot, today=TODAY)

    assert basics["today"] == "2026-12-01"
    assert basics["period_days"] == 7
    # 한 번도 연결된 적 없는 로봇이에요 (상태는 offline, 배터리 모름)
    assert basics["robot"] == {"id": 1, "name": "로봇 1", "battery_voltage": None, "status": "offline"}
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    assert basics["route"]["points"] == [
        {"seq": 0, "point_id": grass, "name": "잔디광장"},
        {"seq": 1, "point_id": bench, "name": "벤치"},
    ]
    assert basics["route"]["station"]["name"]
    assert basics["schedules"] == [
        {"id": basics["schedules"][0]["id"], "run_at": "10:00", "repeat": "weekdays", "enabled": True}
    ]
    assert basics["point_stats"] == [
        {"point_id": grass, "detections": 0, "arrived": 0, "skipped": 0},
        {"point_id": bench, "detections": 0, "arrived": 0, "skipped": 0},
    ]
    assert len(basics["hourly"]) == 12
    assert basics["hourly"][0] == {"range": "00–02", "weekday": 0, "weekend": 0}
    assert basics["patrol_results"] == {
        "completed": 0,
        "stopped": 0,
        "aborted": 0,
        "missed": 0,
        "running": 0,
        "median_minutes": None,
    }
    assert basics["errors"] == []


def test_basics_counts_only_this_robot_in_period(setup_client):
    """기간 안·이 로봇 기록만 세고, 오늘·8일 전·다른 로봇 기록은 빼요."""
    client, db = setup_client
    ctx = setup_park(client, db)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    state = db.get(RobotState, 1)  # 로봇을 만들면 offline 상태가 같이 생겨요
    state.status, state.battery_voltage = "idle", 11.4
    db.commit()

    # 순찰: 월 10:00 완료(30분), 토 14:00 완료(50분), 월 15:00 진행 중, 월 16:00 중지(30분)
    monday = add_task(db, ctx, kst(10))
    saturday = add_task(db, ctx, kst(14, day=SATURDAY))
    saturday.ended_at = saturday.started_at + timedelta(minutes=50)
    add_task(db, ctx, kst(15), result=None)
    add_task(db, ctx, kst(16), result="stopped")  # 중앙값에는 안 들어가요
    db.commit()
    # 기간 밖: 오늘, 8일 전
    today_task = add_task(db, ctx, kst(10, day=TODAY))
    add_task(db, ctx, kst(10, day=date(2026, 11, 23)))

    # 지점 기록: 월요일에 잔디광장 도착, 벤치 건너뜀
    add_point_record(db, monday, grass, kst(10, 5))
    add_point_record(db, monday, bench, kst(10, 10), seq=1, reason="사람이 많아요")

    # 탐지: 잔디광장(평일 10시), 벤치 10m(토요일 14시), 잔디광장 100m(어느 지점도 아님, 평일 10시)
    add_detection(db, ctx, monday, kst(10, 1), GRASS)
    add_detection(db, ctx, saturday, kst(14, 30, day=SATURDAY), near(BENCH, 10))
    add_detection(db, ctx, monday, kst(11), near(GRASS, 100), result="failed", reason="놓쳤어요")
    add_detection(db, ctx, today_task, kst(10, 1, day=TODAY), GRASS)  # 기간 밖

    # 오류: 길 막힘 2번, 배터리 1번, 오늘 1번(기간 밖)
    add_error(db, ctx, monday, kst(10, 20))
    add_error(db, ctx, saturday, kst(14, 40, day=SATURDAY))
    add_error(db, ctx, None, kst(9), code="low_battery", action="stopped")
    add_error(db, ctx, None, kst(9, day=TODAY))

    # 다른 로봇의 기록은 섞이면 안 돼요
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()
    other = {**ctx, "robot_id": 2}
    other_task = add_task(db, other, kst(12))
    add_detection(db, other, other_task, kst(12, 1), GRASS)
    add_error(db, other, other_task, kst(12, 2))

    basics = collect_basics(db, db.get(Robot, 1), today=TODAY)

    assert basics["robot"]["status"] == "idle"
    assert basics["robot"]["battery_voltage"] == 11.4
    assert basics["point_stats"] == [
        {"point_id": grass, "detections": 1, "arrived": 1, "skipped": 0},
        {"point_id": bench, "detections": 1, "arrived": 0, "skipped": 1},
    ]
    hourly = {h["range"]: h for h in basics["hourly"]}
    assert hourly["10–12"] == {"range": "10–12", "weekday": 2, "weekend": 0}
    assert hourly["14–16"] == {"range": "14–16", "weekday": 0, "weekend": 1}
    assert sum(h["weekday"] + h["weekend"] for h in basics["hourly"]) == 3
    assert basics["patrol_results"] == {
        "completed": 2,
        "stopped": 1,
        "aborted": 0,
        "missed": 0,
        "running": 1,
        "median_minutes": 40,  # 완료한 30분과 50분의 중앙값
    }
    assert basics["errors"] == [{"code": "path_blocked", "count": 2}, {"code": "low_battery", "count": 1}]
    assert DAY < TODAY  # DAY(11월 30일)가 기간 안이라는 전제예요


def test_basics_robot_without_route(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    db.add(Robot(id=2, name="로봇 2", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()

    basics = collect_basics(db, db.get(Robot, 2), today=TODAY)

    assert basics["route"] is None
    assert basics["schedules"] == []
    assert basics["point_stats"] == []


# ---------- 조회 도구 ----------


def add_week(db, ctx: dict) -> None:
    """조회 도구 테스트용 일주일 기록이에요.

    - 월(11/30) 10:00 순찰: 잔디광장 도착, 벤치 건너뜀(사람이 많아요)
    - 토(11/28) 14:00 순찰: 벤치 건너뜀(길이 막혀요)
    - 탐지 4개: 잔디광장 월 10:01 캔 주움 / 벤치 10m 토 14:30 페트 주움 /
      잔디광장 100m(지점 밖) 월 11:00 캔 실패 / 잔디광장 월 08:00 유리 시도 안 함 (UTC로는 일요일 23시)
    """
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]
    monday = add_task(db, ctx, kst(10))
    saturday = add_task(db, ctx, kst(14, day=SATURDAY))
    add_point_record(db, monday, grass, kst(10, 5))
    add_point_record(db, monday, bench, kst(10, 10), seq=1, reason="사람이 많아요")
    add_point_record(db, saturday, bench, kst(14, 10, day=SATURDAY), seq=1, reason="길이 막혀요")
    add_detection(db, ctx, monday, kst(10, 1), GRASS, material="can")
    add_detection(db, ctx, saturday, kst(14, 30, day=SATURDAY), near(BENCH, 10), material="plastic")
    add_detection(db, ctx, monday, kst(11), near(GRASS, 100), material="can", result="failed", reason="놓쳤어요")
    add_detection(db, ctx, monday, kst(8), GRASS, material="glass", result=None)


def test_point_detail_by_day(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    bench = ctx["points"]["벤치"]

    detail = get_point_detail(db, db.get(Robot, 1), bench, today=TODAY)

    assert (detail["point_id"], detail["name"], detail["days"]) == (bench, "벤치", 7)
    by_day = {row["date"]: row for row in detail["by_day"]}
    assert list(by_day) == [f"2026-11-{d}" for d in range(24, 31)]  # 기록 없는 날도 오래된 순으로 7줄
    assert by_day["2026-11-28"] == {
        "date": "2026-11-28",
        "arrived": 0,
        "skipped": 1,
        "skip_reasons": ["길이 막혀요"],
        "detections": 1,
    }
    assert by_day["2026-11-30"] == {
        "date": "2026-11-30",
        "arrived": 0,
        "skipped": 1,
        "skip_reasons": ["사람이 많아요"],
        "detections": 0,  # 그날 탐지는 잔디광장 근처예요
    }
    assert by_day["2026-11-24"] == {
        "date": "2026-11-24",
        "arrived": 0,
        "skipped": 0,
        "skip_reasons": [],
        "detections": 0,
    }

    # 2일이면 29·30일만 봐요 (토요일 기록은 빠져요)
    short = get_point_detail(db, db.get(Robot, 1), bench, days=2, today=TODAY)
    assert [row["date"] for row in short["by_day"]] == ["2026-11-29", "2026-11-30"]
    assert sum(row["skipped"] for row in short["by_day"]) == 1


def test_point_detail_rejects_bad_input(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    robot = db.get(Robot, 1)
    grass = ctx["points"]["잔디광장"]

    assert get_point_detail(db, robot, 9999, today=TODAY) == {"error": "이 로봇 경로에 없는 지점이에요"}
    for days in (0, 31, True, "7"):
        assert get_point_detail(db, robot, grass, days=days, today=TODAY) == {"error": "days는 1~30 사이 정수예요"}


def test_detection_stats_groups(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    add_week(db, ctx)
    robot = db.get(Robot, 1)
    grass, bench = ctx["points"]["잔디광장"], ctx["points"]["벤치"]

    by_point = get_detection_stats(db, robot, group_by="point", today=TODAY)
    assert by_point == {
        "group_by": "point",
        "days": 7,
        "groups": [
            {"key": "잔디광장", "point_id": grass, "detections": 2, "collected": 1, "failed": 0},
            {"key": "벤치", "point_id": bench, "detections": 1, "collected": 1, "failed": 0},
            {"key": "지점 밖", "point_id": None, "detections": 1, "collected": 0, "failed": 1},
        ],
    }

    hours = {g["key"]: g for g in get_detection_stats(db, robot, group_by="hour", today=TODAY)["groups"]}
    assert len(hours) == 12
    assert hours["10–12"] == {"key": "10–12", "detections": 2, "collected": 1, "failed": 1}
    assert hours["08–10"]["detections"] == 1
    assert hours["14–16"]["detections"] == 1
    assert hours["00–02"]["detections"] == 0

    weekdays = get_detection_stats(db, robot, group_by="weekday", today=TODAY)["groups"]
    assert [g["key"] for g in weekdays] == ["월", "화", "수", "목", "금", "토", "일"]
    assert [g["detections"] for g in weekdays] == [3, 0, 0, 0, 0, 1, 0]

    materials = get_detection_stats(db, robot, group_by="material", today=TODAY)["groups"]
    assert [(g["key"], g["detections"]) for g in materials] == [
        ("plastic", 1),
        ("can", 2),
        ("glass", 1),
        ("general", 0),
    ]


def test_detection_stats_rejects_bad_input(setup_client):
    client, db = setup_client
    setup_park(client, db)
    robot = db.get(Robot, 1)

    assert get_detection_stats(db, robot, group_by="day", today=TODAY) == {
        "error": "group_by는 point, hour, weekday, material 중 하나예요"
    }
    assert "error" in get_detection_stats(db, robot, days=31, today=TODAY)
