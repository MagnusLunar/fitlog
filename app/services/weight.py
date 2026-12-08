"""体重记录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.trend import moving_average
from app.models import Weight
from app.timeutil import date_span, utcnow

MIN_KG, MAX_KG = 20.0, 400.0
LB_TO_KG = 0.45359237

SOURCE_LABELS: dict[str, str] = {
    "manual": "手动",
    # 早先从 openGym 导入的体重（称重事件 / 训练里带的体重 / 历史同步），数值保留
    "opengym_webhook": "历史导入",
    "opengym_workout": "历史导入",
    "opengym_sync": "历史导入",
}


class WeightError(ValueError):
    """可以直接显示给用户的错误。"""


def to_kg(value: float, unit: str | None) -> float:
    """重量单位可能是 lb，统一换算成 kg。"""
    return value * LB_TO_KG if (unit or "kg").lower() in ("lb", "lbs") else value


def set_weight(db: Session, day: date, weight_kg: float, source: str = "manual", *, commit: bool = True) -> Weight:
    """记录某天的体重。同一天已有记录则覆盖——以最后一次写入为准。"""
    if not (MIN_KG <= weight_kg <= MAX_KG):
        raise WeightError(f"体重必须在 {MIN_KG:g} 到 {MAX_KG:g} kg 之间")
    row = db.get(Weight, day)
    if row is None:
        row = Weight(local_date=day, weight_kg=weight_kg, source=source)
        db.add(row)
    else:
        row.weight_kg, row.source, row.updated_at = weight_kg, source, utcnow()
    if commit:
        db.commit()
    return row


def delete_weight(db: Session, day: date) -> bool:
    row = db.get(Weight, day)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def all_weights(db: Session) -> dict[date, float]:
    return {w.local_date: w.weight_kg for w in db.scalars(select(Weight))}


def records(db: Session, start: date | None = None, end: date | None = None) -> list[Weight]:
    """按日期倒序。"""
    stmt = select(Weight)
    if start:
        stmt = stmt.where(Weight.local_date >= start)
    if end:
        stmt = stmt.where(Weight.local_date <= end)
    return list(db.scalars(stmt.order_by(Weight.local_date.desc())))


def latest(db: Session, on_or_before: date | None = None) -> Weight | None:
    stmt = select(Weight)
    if on_or_before:
        stmt = stmt.where(Weight.local_date <= on_or_before)
    return db.scalars(stmt.order_by(Weight.local_date.desc()).limit(1)).first()


@dataclass
class WeightStats:
    latest: Weight | None
    to_goal: float | None         # 最近一次体重 − 目标体重（正数 = 还高于目标）


def stats(db: Session, goal_kg: float | None) -> WeightStats:
    last = latest(db)
    if last is None:
        return WeightStats(None, None)
    return WeightStats(latest=last, to_goal=(last.weight_kg - goal_kg) if goal_kg else None)


def series(db: Session, start: date, end: date) -> tuple[list[date], list[float | None], list[float | None]]:
    """图表用：[start, end] 每一天的原始体重和 7 日均值（没有数据的日子为 None）。
    均值会用到 start 之前的记录，所以区间开头不会失真。"""
    values = all_weights(db)
    days = date_span(start, end)
    average = moving_average(values, days)
    return days, [values.get(d) for d in days], [average[d] for d in days]
