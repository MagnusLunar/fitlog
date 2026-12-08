"""日期月历用的标记：某个月里哪些天有记录。只读，返回 JSON，供 static/js/datepicker.js 使用。"""

from __future__ import annotations

from datetime import date

from app.web import APIRouter, Depends, JSONResponse
from sqlalchemy.orm import Session

from app import settings_store
from app.db import get_db
from app.services import diary as diary_service
from app.services import exercise as exercise_service
from app.settings_store import Goals
from app.timeutil import month_range, parse_month, today_local

router = APIRouter()


def month_marks(db: Session, month: date) -> dict[str, dict]:
    """{"2026-11-03": {"food": "complete" | "partial", "exercise": true}}；没有任何记录的日子不出现。

    food：complete = 当天摄入达到"完整记录日"的阈值；partial = 有饮食记录但没到阈值（记得不全）。
    """
    start, end = month_range(month)
    threshold = settings_store.load(db, Goals).complete_day_min_kcal
    marks: dict[str, dict] = {}
    for day, total in diary_service.day_totals(db, start, end).items():
        marks.setdefault(day.isoformat(), {})["food"] = "complete" if total.kcal >= threshold else "partial"
    for day in exercise_service.daily_kcal(db, start, end):
        marks.setdefault(day.isoformat(), {})["exercise"] = True
    return marks


@router.get("/today")
def current_today():
    """页面上的「今天」是打开页面时定下的；过夜后前端用它和 body[data-today] 比较（逻辑日期，已考虑「一天从几点开始」）。"""
    return JSONResponse({"today": today_local().isoformat()}, headers={"Cache-Control": "no-store"})


@router.get("/api/calendar")
def calendar_marks(month: str = "", db: Session = Depends(get_db)):
    today = today_local()
    first = parse_month(month) or today.replace(day=1)
    return JSONResponse({"month": first.strftime("%Y-%m"), "today": today.isoformat(), "days": month_marks(db, first)})
