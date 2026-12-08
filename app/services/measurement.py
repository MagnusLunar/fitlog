"""身体围度记录（厘米）。每天每个部位一条。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Measurement
from app.timeutil import utcnow

# 部位：键 → 显示名（顺序即页面上的列顺序）
KINDS: list[tuple[str, str]] = [
    ("chest", "胸围"),
    ("waist", "腰围"),
    ("hip", "臀围"),
    ("arm", "上臂围"),
    ("thigh", "大腿围"),
    ("calf", "小腿围"),
]
KIND_LABELS: dict[str, str] = dict(KINDS)
MIN_CM, MAX_CM = 10.0, 300.0


class MeasurementError(ValueError):
    """可以直接显示给用户的错误。"""


def set_value(db: Session, day: date, kind: str, value_cm: float, *, commit: bool = True) -> Measurement:
    """记录某天某个部位的围度。同一天同一部位已有记录则覆盖。"""
    if kind not in KIND_LABELS:
        raise MeasurementError("部位无效")
    if not (MIN_CM <= value_cm <= MAX_CM):
        raise MeasurementError(f"{KIND_LABELS[kind]}必须在 {MIN_CM:g} 到 {MAX_CM:g} cm 之间")
    row = db.get(Measurement, (day, kind))
    if row is None:
        row = Measurement(local_date=day, kind=kind, value_cm=value_cm)
        db.add(row)
    else:
        row.value_cm, row.updated_at = value_cm, utcnow()
    if commit:
        db.commit()
    return row


def delete_day(db: Session, day: date) -> int:
    """删除某天的全部围度记录，返回删除的条数。"""
    rows = list(db.scalars(select(Measurement).where(Measurement.local_date == day)))
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)


def records(db: Session) -> list[Measurement]:
    return list(db.scalars(select(Measurement).order_by(Measurement.local_date, Measurement.kind)))


@dataclass
class KindSummary:
    key: str
    label: str
    latest: float | None = None
    latest_date: date | None = None
    first: float | None = None
    first_date: date | None = None

    @property
    def change(self) -> float | None:
        """最近一次 − 第一次；只有一次记录时为 None。"""
        if self.latest is None or self.first_date == self.latest_date:
            return None
        return self.latest - self.first


def overview(db: Session) -> tuple[list[KindSummary], list[tuple[date, dict[str, float]]]]:
    """(每个部位的最近值与变化, 按日期倒序的记录表：[(日期, {部位: 厘米})])。"""
    summaries = {key: KindSummary(key, label) for key, label in KINDS}
    by_day: dict[date, dict[str, float]] = {}
    for row in records(db):
        by_day.setdefault(row.local_date, {})[row.kind] = row.value_cm
        summary = summaries.get(row.kind)
        if summary is None:
            continue
        if summary.first is None:
            summary.first, summary.first_date = row.value_cm, row.local_date
        summary.latest, summary.latest_date = row.value_cm, row.local_date
    return list(summaries.values()), sorted(by_day.items(), reverse=True)
