"""周期回顾用的计算：达标天数、体重与围度的变化。所有数字由代码算出；AI 总结也用这里的结果。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.services import measurement as measurement_service
from app.services import weight as weight_service
from app.services.summary import DaySummary
from app.settings_store import Goals

KCAL_TOLERANCE = 0.10        # 热量达标：与目标相差不超过 ±10%
PROTEIN_MIN_SHARE = 0.90     # 蛋白质达标：不低于目标的 90%


@dataclass
class Adherence:
    """某一项目标在这个周期里达标了几天。total = 能判断的天数（见各项的 note）。"""

    key: str
    label: str
    met: int
    total: int
    rule: str                 # 达标的标准，写给人看
    note: str                 # 分母是哪些天

    @property
    def percent(self) -> float:
        return self.met / self.total * 100 if self.total else 0.0


def adherence(days: list[DaySummary], goals: Goals, water: dict[date, float],
              sodium: dict[date, float]) -> list[Adherence]:
    """达标天数。没设目标的项目不出现；进行中的当天（今天）不计入。

    - 热量、蛋白质：只在已结束的完整记录日里判断（记得不全的日子不算达标也不算不达标）。
    - 饮水：周期内已结束的每一天都算（含白水和饮品折算），没记的日子按 0。
    - 钠：和热量、蛋白质一样，只在已结束的完整记录日里判断，而且当天要有钠数据（食物没填钠含量时算不出来）。
      记得不全的日子钠当然低，不能算「达标」。
    """
    counted = [d for d in days if d.counted and d.intake is not None]
    finished = [d for d in days if not d.in_progress]
    rows: list[Adherence] = []
    if goals.kcal:
        low, high = goals.kcal * (1 - KCAL_TOLERANCE), goals.kcal * (1 + KCAL_TOLERANCE)
        rows.append(Adherence("kcal", "热量", sum(1 for d in counted if low <= d.intake.kcal <= high), len(counted),
                              f"{low:.0f}–{high:.0f} kcal（目标 ±10%）", "完整记录日"))
    if goals.protein_g:
        floor = goals.protein_g * PROTEIN_MIN_SHARE
        rows.append(Adherence("protein", "蛋白质", sum(1 for d in counted if d.intake.protein >= floor), len(counted),
                              f"不低于 {floor:.0f} g（目标的 90%）", "完整记录日"))
    if goals.water_ml:
        rows.append(Adherence("water", "饮水", sum(1 for d in finished if water.get(d.day, 0.0) >= goals.water_ml), len(finished),
                              f"不低于 {goals.water_ml:.0f} ml", "周期内每一天"))
    if goals.sodium_mg:
        known = [d.day for d in counted if d.day in sodium]
        rows.append(Adherence("sodium", "钠", sum(1 for day in known if sodium[day] <= goals.sodium_mg), len(known),
                              f"不超过 {goals.sodium_mg:.0f} mg", "完整记录日"))
    return rows


@dataclass
class BodyChange:
    """一项身体数据在周期里的变化：周期内最后一次测量 − 周期开始前最近一次测量。"""

    key: str
    label: str
    unit: str
    end_value: float
    end_date: date
    start_value: float | None = None     # 周期开始前没有记录时为 None
    start_date: date | None = None

    @property
    def change(self) -> float | None:
        return None if self.start_value is None else self.end_value - self.start_value


def _change(key: str, label: str, unit: str, points: list[tuple[date, float]], start: date, end: date) -> BodyChange | None:
    """points 按日期升序。周期内没有测量时返回 None（这一项不显示、也不发给 AI）。"""
    inside = [(d, v) for d, v in points if start <= d <= end]
    if not inside:
        return None
    before = [(d, v) for d, v in points if d < start]
    result = BodyChange(key, label, unit, inside[-1][1], inside[-1][0])
    if before:
        result.start_date, result.start_value = before[-1]
    return result


def weight_change(db: Session, start: date, end: date) -> BodyChange | None:
    return _change("weight", "体重", "kg", sorted(weight_service.all_weights(db).items()), start, end)


def girth_changes(db: Session, start: date, end: date) -> list[BodyChange]:
    """各部位围度的变化，按固定的部位顺序；周期内没量过的部位不出现。"""
    by_kind: dict[str, list[tuple[date, float]]] = {}
    for row in measurement_service.records(db):          # 已按日期升序
        by_kind.setdefault(row.kind, []).append((row.local_date, row.value_cm))
    changes = [_change(key, label, "cm", by_kind.get(key, []), start, end) for key, label in measurement_service.KINDS]
    return [c for c in changes if c is not None]
