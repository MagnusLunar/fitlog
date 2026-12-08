"""饮水记录：手动白水（每天一个累计值，毫升）+ 饮品折算（实时按含水量计算）。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Food, MealEntry, WaterLog
from app.timeutil import utcnow

MAX_ML_PER_DAY = 15000.0
QUICK_ADD_ML = (200, 300, 500)


class WaterError(ValueError):
    """可以直接显示给用户的错误。"""


def get(db: Session, day: date) -> float:
    """手动记录的白水量（毫升）。"""
    row = db.get(WaterLog, day)
    return row.ml if row else 0.0


def set_total(db: Session, day: date, ml: float) -> float:
    """把某天的手动白水量设为 ml；0 表示清除这一天的白水记录。"""
    if not (0 <= ml <= MAX_ML_PER_DAY):
        raise WaterError(f"一天的饮水量必须在 0 到 {MAX_ML_PER_DAY:g} ml 之间")
    row = db.get(WaterLog, day)
    if ml == 0:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(WaterLog(local_date=day, ml=ml))
    else:
        row.ml, row.updated_at = ml, utcnow()
    db.commit()
    return ml


def add(db: Session, day: date, delta_ml: float) -> float:
    """在当天手动白水累计值上加（或减）一些，结果不会低于 0。"""
    return set_total(db, day, max(0.0, get(db, day) + delta_ml))


def between(db: Session, start: date, end: date) -> dict[date, float]:
    """区间内每天的手动白水量（只含记录了白水的日子）。"""
    rows = db.scalars(select(WaterLog).where(WaterLog.local_date >= start, WaterLog.local_date <= end))
    return {r.local_date: r.ml for r in rows}


def drink_ml(db: Session, day: date) -> float:
    """当天饮食记录里标记为饮品的条目折算的饮水量（grams × drink_water_pct / 100）。
    食物被删除的记录 food_id 为空，通过内连接自动排除。"""
    val = db.scalar(
        select(func.sum(MealEntry.grams * Food.drink_water_pct / 100.0))
        .join(Food, MealEntry.food_id == Food.id)
        .where(MealEntry.local_date == day, Food.drink_water_pct.is_not(None))
    )
    return float(val) if val else 0.0


def drink_between(db: Session, start: date | None = None, end: date | None = None) -> dict[date, float]:
    """区间内每天的饮品折算饮水量（只含有饮品且折算量 > 0 的日子）。start/end 为 None 时查全部。"""
    stmt = (
        select(MealEntry.local_date, func.sum(MealEntry.grams * Food.drink_water_pct / 100.0))
        .join(Food, MealEntry.food_id == Food.id)
        .where(Food.drink_water_pct.is_not(None))
        .group_by(MealEntry.local_date)
    )
    if start is not None:
        stmt = stmt.where(MealEntry.local_date >= start)
    if end is not None:
        stmt = stmt.where(MealEntry.local_date <= end)
    return {d: float(v) for d, v in db.execute(stmt).all() if v and float(v) > 0}


def total(db: Session, day: date) -> float:
    """当天总饮水量 = 手动白水 + 饮品折算。"""
    return get(db, day) + drink_ml(db, day)


def totals_between(db: Session, start: date, end: date) -> dict[date, float]:
    """区间内每天的总饮水量（手动白水 + 饮品折算）；只放有任一来源的日子。"""
    out = between(db, start, end)
    for day, ml in drink_between(db, start, end).items():
        out[day] = out.get(day, 0.0) + ml
    return out


def all_rows(db: Session) -> list[WaterLog]:
    return list(db.scalars(select(WaterLog).order_by(WaterLog.local_date)))
