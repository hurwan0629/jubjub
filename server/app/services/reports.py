"""관리자 공원의 일일 보고를 만들어요."""

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent import daily_report, logbook
from app.agent.stats import KST, collect_day
from app.core.errors import AppError
from app.models import DailyReport, User
from app.services.patrol import _park


def get_daily_report(db: Session, user: User, day: date) -> dict:
    # 사용자가 속한 공원
    user_park = _park(db, user)
    # 미래의 일일보고 조회 불가능
    today = datetime.now(KST).date()
    if day > today:
        raise AppError(400, "아직 오지 않은 날의 보고는 볼 수 없어요", code="report_date_in_future")
    # 해당 공원의 일일 통계 수집
    collect_stat = collect_day(db, user_park.id, day)
    # 일일 보고서 빌드
    if day == today:
        return daily_report.build_daily_report(collect_stat, day, summary=None, check_points=[])

    # 과거 일일보고 조회
    saved = db.scalar(select(DailyReport).where(DailyReport.park_id == user_park.id, DailyReport.report_date == day))

    # 과거 일일보고 존재 시
    if saved and saved.metrics == collect_stat:
        return daily_report.build_daily_report(collect_stat, day, saved.summary, saved.check_points)

    # 저장된 게 없거나 숫자가 바뀌었으면(늦게 들어온 기록) 새 문장을 만들어 저장
    run = logbook.start_run(db, kind="daily_report", trigger="manual", park_id=user_park.id)

    try:
        # agent step : 기록 수집
        logbook.add_step(
            db,
            run,
            step_type="collect",
            title=f"{day} 기록을 모았어요",
            output={
                "pickups": collect_stat["pickups"],
                "failed": collect_stat["failed"],
                "patrols": collect_stat["patrols"],
                "errors": len(collect_stat["errors"]),
            },
        )

        # 요약 문장
        text = daily_report.llm_report_text(collect_stat)
        if text is not None:
            summary, check_points, source = text.summary, text.check_points, "llm"
        else:
            summary, check_points, source = daily_report.template_summary(collect_stat), [], "template"

        # agent step : 요약 문장
        logbook.add_step(
            db,
            run,
            step_type="report",
            title="GPT로 요약 문장을 만들었어요" if source == "llm" else "템플릿으로 요약 문장을 만들었어요",
            output={"source": source, "check_points": len(check_points)},
        )

        if saved is None:
            db.add(
                DailyReport(
                    park_id=user_park.id,
                    report_date=day,
                    metrics=collect_stat,
                    summary=summary,
                    source=source,
                    check_points=check_points,
                    run_id=run.id,
                )
            )
        else:
            saved.metrics = collect_stat
            saved.summary = summary
            saved.source = source
            saved.check_points = check_points
            saved.run_id = run.id

        logbook.finish_run(db, run, f"{day} 일일 보고를 만들었어요")

    except SQLAlchemyError as exc:
        logbook.fail_run(db, run, "보고서를 저장하지 못했어요")
        raise AppError(
            503, "보고서를 저장하지 못했어요. 잠시 후 다시 시도해 주세요", code="report_unavailable"
        ) from exc
    except Exception:
        logbook.fail_run(db, run, "일일 보고를 만들다 실패했어요")
        raise
    return daily_report.build_daily_report(collect_stat, day, summary, check_points)
