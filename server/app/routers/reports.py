from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.schemas.reports import DailyReportResponse
from app.services import reports
from app.services.auth import get_current_user

router = APIRouter(tags=["reports"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_user)]


@router.get("/reports/{day}", response_model=DailyReportResponse, summary="일일 보고 조회")
def get_daily_report(day: date, db: DB, user: Admin):
    return reports.get_daily_report(db, user, day)
