"""以腰围记录日为准配对围度、称重，生成体成分时间序列。"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date
from operator import attrgetter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import body
from app.models import BodyFat
from app.services import measurement, weight
from app.settings_store import Profile


@dataclass(frozen=True)
class Point:
    day: date
    waist_cm: float
    neck_day: date
    neck_cm: float
    hip_day: date | None
    hip_cm: float | None
    weight_day: date
    weight_kg: float
    body_fat_pct: float
    fat_kg: float
    lean_kg: float
    ffmi: float
    normalized_ffmi: float

    @property
    def neck_filled(self):
        return self.neck_day > self.day

    @property
    def hip_filled(self):
        return self.hip_day is not None and self.hip_day > self.day


def _nearest(days, day, limit):
    i = bisect_left(days, day)
    candidates = days[max(0, i - 1):i + 1]
    # 候选按时间升序，同距时 min 保留前一天。
    if candidates:
        closest = min(candidates, key=lambda d: abs((d - day).days))
        if abs((closest - day).days) <= limit:
            return closest
    return None


def _girths(db):
    values = {"waist": {}, "neck": {}, "hip": {}}
    for row in measurement.records(db):  # 按日期升序
        if row.kind in values:
            values[row.kind][row.local_date] = row.value_cm
    return values


def _points(profile, values, weights):
    sex, height = profile.sex, profile.height_cm
    necks, hips = list(values["neck"]), list(values["hip"])
    if not sex or not height or not necks or (sex == "female" and not hips):
        return []
    days = sorted(weights)
    result = []
    for day, waist in values["waist"].items():
        wd = _nearest(days, day, 3)
        if wd is None:
            continue
        # 找不到当天或之前的记录时，才用最早一次补齐。
        nd = necks[max(0, bisect_right(necks, day) - 1)]
        hd = hips[max(0, bisect_right(hips, day) - 1)] if sex == "female" else None
        neck, hip = values["neck"][nd], values["hip"].get(hd)
        pct = body.navy_body_fat_pct(sex, height, waist, neck, hip)
        if pct is None:
            continue
        kg = weights[wd]
        lean = body.lean_mass(kg, pct)
        result.append(Point(day, waist, nd, neck, hd, hip, wd, kg, pct, body.fat_mass(kg, pct),
                            lean, body.ffmi(lean, height), body.normalized_ffmi(lean, height)))
    return result


def points(db: Session, profile: Profile) -> list[Point]:
    if not profile.sex or not profile.height_cm:
        return []
    values = _girths(db)
    if not values["neck"] or not values["waist"]:
        return []
    return _points(profile, values, weight.all_weights(db))


def recent_point(history: list[Point], day: date) -> Point | None:
    i = bisect_right(history, day, key=attrgetter("day"))
    if i and (day - history[i - 1].day).days <= 90:
        return history[i - 1]
    return None


def body_fat_on(history: list[Point], day: date) -> float | None:
    point = recent_point(history, day)
    return point.body_fat_pct if point else None


def manual_points(db: Session, start: date | None = None, end: date | None = None) -> list[BodyFat]:
    query = select(BodyFat).order_by(BodyFat.local_date)
    if start:
        query = query.where(BodyFat.local_date >= start)
    if end:
        query = query.where(BodyFat.local_date <= end)
    return list(db.scalars(query))


def manual_overview(rows: list[BodyFat], weights: dict[date, float]) -> dict:
    if not rows:
        return {}
    last = rows[-1]
    result = {"latest": last}
    wd = _nearest(sorted(weights), last.local_date, 3)
    if wd:
        result.update(weight_day=wd, lean=body.lean_mass(weights[wd], last.pct),
                      fat=body.fat_mass(weights[wd], last.pct))
    if len(rows) > 1:
        result["change"] = last.pct - rows[0].pct
        result["chart"] = {
            "labels": [r.local_date.isoformat() for r in rows], "unit": "%", "compact": True,
            "series": [{"label": "手动体脂率", "type": "line", "slot": 7, "points": True,
                        "data": [r.pct for r in rows]}],
        }
    return result


def overview(db: Session, profile: Profile) -> dict:
    values, weights = _girths(db), weight.all_weights(db)
    history = _points(profile, values, weights)
    sex, height = profile.sex, profile.height_cm
    waist_day = next(reversed(values["waist"]), None)
    waist = values["waist"].get(waist_day)
    hip_day = _nearest(list(values["hip"]), waist_day, 30) if waist_day else None
    hip = values["hip"].get(hip_day)
    bmi = body.bmi(weights[max(weights)], height) if weights and height else None
    whtr = body.waist_height_ratio(waist, height) if waist and height else None
    whr = body.waist_hip_ratio(waist, hip) if waist and hip else None
    hip_reason = "没量臀围" if not values["hip"] else "腰围前后 30 天内没量臀围"
    hints = []
    if sex == "female" and not values["neck"] and not values["hip"]:
        hints.append("请量一次颈围（喉结下方）和臀围（臀部最宽处）")
    elif not values["neck"]:
        hints.append("量一次颈围（喉结下方）就能算体脂率")
    elif sex == "female" and not values["hip"]:
        hints.append("量一次臀围（臀部最宽处）就能算体脂率")
    if not waist:
        hints.append("请记录腰围")
    elif not history and not hints:
        days = sorted(weights)
        if not any(_nearest(days, d, 3) for d in values["waist"]):
            hints.append("请记录腰围当天或前后 3 天内的体重")
        else:
            hints.append("无法估算体脂率，请核对围度和身高")
    latest = history[-1] if history else None
    first = history[0] if history else None
    changes = {}
    charts = {}
    if len(history) > 1:
        for key, label, unit in (("body_fat_pct", "体脂率", "%"), ("lean_kg", "瘦体重", "kg"),
                                 ("fat_kg", "脂肪量", "kg"), ("normalized_ffmi", "FFMI", "")):
            changes[key] = getattr(latest, key) - getattr(first, key)
            charts[key] = {
                "labels": [p.day.isoformat() for p in history], "unit": unit, "compact": True,
                "series": [{"label": label, "type": "line", "slot": 7, "points": True,
                            "data": [round(getattr(p, key), 1) for p in history]}],
            }
    return {
        "height": height, "needs_profile": not (sex and height), "hints": hints,
        "first": first, "latest": latest, "changes": changes, "charts": charts,
        "grade": body.ffmi_grade(sex, latest.normalized_ffmi) if latest else None,
        "metrics": [
            ("BMI", f"{bmi:.1f} {body.bmi_grade(bmi)}" if bmi else
             "—（没填身高）" if not height else "—（没称重）"),
            ("腰高比", f"{whtr:.2f} {body.waist_height_grade(whtr)}" if whtr else
             "—（没量腰围）" if not waist else "—（没填身高）"),
            ("腰臀比", f"{whr:.2f} " + (body.waist_hip_grade(sex, whr) if sex else "（没填性别）")
             if whr else "—（没量腰围）" if not waist else f"—（{hip_reason}）"),
        ],
    }
