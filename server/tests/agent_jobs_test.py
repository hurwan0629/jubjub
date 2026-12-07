"""총관리자 공원별 일일 보고, 일일 보고 수동 실행, 에이전트 주기 실행을 검증해요.

준비는 일일 보고 테스트의 setup_park(공원 승인, 로봇 1대, 경로 저장)를 써요.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.agent.stats import KST
from app.core.config import get_settings
from app.core.security import create_access_token
from app.models import AgentRun, DailyReport, Robot, Route
from app.services import agent_scheduler, reports
from tests import patrol_fixtures
from tests.daily_report_test import add_task, kst, setup_park

setup_client = patrol_fixtures.setup_client
WEEKDAYS = agent_scheduler.WEEKDAYS


def super_admin() -> dict:
    """총관리자 토큰 헤더예요 (JWT 비밀값이 정해진 뒤에 만들어야 해요)."""
    return {"Authorization": f"Bearer {create_access_token(10)[0]}"}


def today() -> datetime:
    return datetime.now(KST)


def runs(db, kind: str) -> list[AgentRun]:
    return list(db.scalars(select(AgentRun).where(AgentRun.kind == kind).order_by(AgentRun.id)))


# ---------- 총관리자 공원별 보고 ----------


def test_super_admin_sees_park_report(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    day = today().date() - timedelta(days=1)
    add_task(db, ctx, kst(10, day=day))

    response = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day}", headers=super_admin())

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["date"], body["patrols"]) == (day.isoformat(), 1)
    # 하위관리자가 보는 보고와 같아요 (저장된 문장을 같이 써요)
    assert client.get(f"/reports/{day}").json() == body
    assert len(runs(db, "daily_report")) == 1


def test_park_report_checks_role_and_park(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    day = today().date()

    manager = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day}")
    assert (manager.status_code, manager.json()["code"]) == (403, "super_admin_required")
    missing = client.get(f"/admin/parks/999/reports?date={day}", headers=super_admin())
    assert (missing.status_code, missing.json()["code"]) == (404, "park_not_found")
    assert client.get(f"/admin/parks/{ctx['park_id']}/reports", headers=super_admin()).status_code == 422
    future = client.get(f"/admin/parks/{ctx['park_id']}/reports?date={day + timedelta(days=1)}", headers=super_admin())
    assert (future.status_code, future.json()["code"]) == (400, "report_date_in_future")


# ---------- 수동 실행 ----------


def test_manual_run_makes_today_report_and_remakes(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)

    first = client.post(f"/admin/agent/daily-report?parkId={ctx['park_id']}", headers=super_admin())

    assert first.status_code == 200, first.text
    assert first.json()["date"] == today().date().isoformat()
    saved = db.scalar(select(DailyReport).where(DailyReport.park_id == ctx["park_id"]))
    assert saved.report_date == today().date()

    # 저장돼 있어도 다시 만들어요 (같은 행을 고쳐요)
    again = client.post(f"/admin/agent/daily-report?parkId={ctx['park_id']}", headers=super_admin())
    assert again.status_code == 200
    assert [(r.trigger, r.status) for r in runs(db, "daily_report")] == [("manual", "done"), ("manual", "done")]
    assert len(list(db.scalars(select(DailyReport)))) == 1


def test_manual_run_checks_input(setup_client):
    client, db = setup_client
    ctx = setup_park(client, db)
    url = f"/admin/agent/daily-report?parkId={ctx['park_id']}"

    assert client.post(url).status_code == 403  # 하위관리자
    future = client.post(f"{url}&date={today().date() + timedelta(days=1)}", headers=super_admin())
    assert future.json()["code"] == "report_date_in_future"
    assert client.post("/admin/agent/daily-report?parkId=999", headers=super_admin()).status_code == 404
    assert client.post("/admin/agent/daily-report", headers=super_admin()).status_code == 422


def test_today_view_uses_saved_report_until_numbers_change(setup_client, monkeypatch):
    client, db = setup_client
    ctx = setup_park(client, db)
    reports.make_report(db, ctx["park_id"], today().date(), trigger="schedule")
    saved = db.scalar(select(DailyReport))
    saved.summary = "저장된 오늘 요약이에요"
    db.commit()

    assert client.get(f"/reports/{today().date()}").json()["summary"] == "저장된 오늘 요약이에요"

    # 기록이 더 들어오면 오늘은 조회만으로 다시 만들지 않고 템플릿 문장이에요
    add_task(db, ctx, datetime.now(UTC) - timedelta(minutes=1))
    body = client.get(f"/reports/{today().date()}").json()
    assert body["summary"] != "저장된 오늘 요약이에요"
    assert body["patrols"] == 1
    assert len(runs(db, "daily_report")) == 1


# ---------- 주기 실행 ----------


@pytest.fixture
def scheduler(setup_client, monkeypatch):
    """주기 실행이 테스트 DB를 쓰게 하고, 정한 시각에 run_due_jobs를 부르는 함수를 돌려줘요."""
    _, db = setup_client

    @contextmanager
    def same_session():
        yield db

    def at(hour: int, minute: int = 0, weekday: str | None = None):
        if weekday is not None:
            monkeypatch.setenv("AGENT_ADVISOR_WEEKDAY", weekday)
            get_settings.cache_clear()
        now = today().replace(hour=hour, minute=minute, second=0, microsecond=0)
        agent_scheduler.run_due_jobs(now=now.astimezone(UTC), session_factory=same_session)

    return at


def test_daily_report_runs_once_after_time(setup_client, scheduler):
    client, db = setup_client
    ctx = setup_park(client, db)
    other_day = WEEKDAYS[(today().weekday() + 1) % 7]  # 운영 개선 제안은 오늘이 아니에요
    reports.make_report(db, ctx["park_id"], today().date(), trigger="manual")  # 수동 실행은 세지 않아요

    scheduler(21, 59, other_day)
    assert len(runs(db, "daily_report")) == 1

    scheduler(22, 0)
    scheduler(23, 30)  # 이미 했으면 다시 안 해요

    assert [(r.trigger, r.status) for r in runs(db, "daily_report")] == [("manual", "done"), ("schedule", "done")]
    assert db.scalar(select(DailyReport.report_date)) == today().date()
    assert runs(db, "advisor") == []


def test_advisor_runs_on_weekday_for_robots_with_route(setup_client, scheduler):
    client, db = setup_client
    ctx = setup_park(client, db)
    db.add(Robot(id=2, name="경로 없음", serial_no="robot-2", park_id=ctx["park_id"], assigned_at=datetime.now(UTC)))
    db.commit()
    station_id = db.get(Route, ctx["route_id"]).default_station_id
    db.add(Route(park_id=ctx["park_id"], robot_id=2, default_station_id=station_id, is_active=False))  # 꺼진 경로
    db.commit()
    this_day = WEEKDAYS[today().weekday()]

    scheduler(8, 59, this_day)
    assert runs(db, "advisor") == []

    scheduler(9, 0)
    scheduler(9, 1)

    # 키가 없어서 실패로 남지만 실행은 한 번이에요. 경로 없는 로봇 2는 건너뛰어요
    assert [(r.robot_id, r.trigger, r.status) for r in runs(db, "advisor")] == [(1, "schedule", "failed")]

    scheduler(9, 0, WEEKDAYS[(today().weekday() + 1) % 7])
    assert len(runs(db, "advisor")) == 1


def test_one_failure_does_not_stop_other_jobs(setup_client, scheduler, monkeypatch):
    client, db = setup_client
    setup_park(client, db)

    def broken(*args, **kwargs):
        raise RuntimeError("보고 실패")

    monkeypatch.setattr(reports, "make_report", broken)
    scheduler(22, 0, WEEKDAYS[today().weekday()])

    assert len(runs(db, "advisor")) == 1  # 보고가 실패해도 제안은 돌아요
