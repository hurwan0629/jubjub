"""관리자 공원의 일일 보고를 만들어요."""

from datetime import date

from sqlalchemy.orm import Session

from app.agent import daily_report
from app.agent.stats import collect_day
from app.models import User
from app.services.patrol import _park


def get_daily_report(db: Session, user: User, day: date) -> dict:
    # 사용자가 속한 공원
    user_park = _park(db, user)
    # 해당 공원의 일일 통계 수집
    collect_stat = collect_day(db, user_park.id, day)
    # 일일 보고서 빌드
    return daily_report.build_daily_report(collect_stat, day)
