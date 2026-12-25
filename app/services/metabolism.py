"""基础代谢来源。手填值仅从操作当天起生效，体脂的有效期按测量日计算。"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from operator import attrgetter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.energy import bmr_for
from app.forms import FormError, parse_float
from app.models import BmrSetting, BodyFat
from app.services import body_comp
from app.settings_store import Profile


def parse_bmr(raw: str) -> float:
    return parse_float(raw, "基础代谢", min_value=100, max_value=10000, required=True)


def parse_fat(raw: str) -> float:
    pct = parse_float(raw, "体脂率", min_value=0.1, max_value=99.9, required=True)
    if round(pct, 1) != pct:
        raise FormError("体脂率最多保留一位小数")
    return pct


def latest_fat(db: Session, today: date) -> BodyFat | None:
    return db.scalar(select(BodyFat).where(BodyFat.local_date <= today)
                     .order_by(BodyFat.local_date.desc()).limit(1))


def current(db: Session, today: date) -> BmrSetting | None:
    return db.scalar(select(BmrSetting).where(BmrSetting.start <= today)
                     .order_by(BmrSetting.start.desc()).limit(1))


def configure(db: Session, today: date, previous: str, formula: str,
              manual: float | None, link: bool) -> None:
    """与资料或体脂记录一起提交。同日多次修改只保留最后一次，首条之前沿用原公式。"""
    old = current(db, today)
    if old is None and manual is None and not link:
        if previous == formula or latest_fat(db, today) is None:
            return  # 没用过新功能时，完全沿用原有资料设置
    fat = latest_fat(db, today) if link else None
    values = dict(formula=formula, manual_kcal=manual, link_fat=fat is not None,
                  fat_day=fat.local_date if fat else None, fat_pct=fat.pct if fat else None)
    if old and all(getattr(old, k) == v for k, v in values.items()):
        return
    if old and old.start == today:
        for k, v in values.items():
            setattr(old, k, v)
    else:
        db.add(BmrSetting(start=today, previous_formula=previous, **values))


def record_fat(db: Session, today: date, day: date, pct: float | None) -> None:
    if day > today:
        raise FormError("不能记录未来的日期")
    row = db.get(BodyFat, day)
    if pct is None:
        if row is None:
            raise FormError("这天没有手动体脂记录")
        db.delete(row)
    elif row is None:
        db.add(BodyFat(local_date=day, pct=pct))
    else:
        row.pct = pct
    db.flush()
    active = current(db, today)
    if active and active.link_fat:
        configure(db, today, active.formula, active.formula, active.manual_kcal, True)


@dataclass(frozen=True)
class Inputs:
    manual: float | None = None
    pct: float | None = None
    fat_day: date | None = None
    linked: bool = False

    @property
    def label(self) -> str:
        if self.manual is not None:
            return "手动填写"
        if self.linked:
            return "Katch-McArdle · 手动体脂"
        return "Katch-McArdle" if self.pct is not None else "Mifflin-St Jeor"

    def calculate(self, profile: Profile, kg: float | None, day: date) -> float | None:
        if self.manual is not None:
            return self.manual
        if kg:
            age = day.year - profile.birth_year if profile.birth_year else None
            return bmr_for(profile.sex, kg, profile.height_cm, age, self.pct)
        return None


@dataclass
class History:
    initial: str
    settings: list[BmrSetting]
    points: list[body_comp.Point]

    def on(self, day: date) -> Inputs:
        i = bisect_right(self.settings, day, key=attrgetter("start"))
        active = self.settings[i - 1] if i else None
        if active and active.manual_kcal is not None:
            return Inputs(manual=active.manual_kcal)
        if (active.formula if active else self.initial) == "auto":
            if active and active.link_fat and active.fat_day and 0 <= (day - active.fat_day).days <= 90:
                return Inputs(pct=active.fat_pct, fat_day=active.fat_day, linked=True)
            point = body_comp.recent_point(self.points, day)
            if point:
                return Inputs(pct=point.body_fat_pct, fat_day=point.day)
        return Inputs()


def history(db: Session, profile: Profile) -> History:
    rows = list(db.scalars(select(BmrSetting).order_by(BmrSetting.start)))
    initial = rows[0].previous_formula if rows else profile.bmr_formula
    auto = initial == "auto" or any(r.formula == "auto" for r in rows)
    return History(initial, rows, body_comp.points(db, profile) if auto else [])
