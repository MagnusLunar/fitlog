"""运动记录：手动添加的运动、每日消耗汇总。

source == "opengym" 的记录是早先从 openGym 导入的历史训练：消耗按当时的计算保留，不再重算。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app import settings_store
from app.core import met
from app.models import Exercise, Movement, WorkoutEntry, WorkoutSet
from app.services import weight as weight_service
from app.settings_store import ExerciseSettings
from app.timeutil import today_local

log = logging.getLogger(__name__)

MAX_MANUAL_MINUTES = 1440.0
MAX_MANUAL_KCAL = 10000.0

# 运动快速添加芯片不够 5 个时的常用补齐顺序：快走、跑步、骑行、游泳、羽毛球
DEFAULT_QUICK_ACTIVITIES: tuple[str, ...] = (
    "walk_brisk",
    "run_8",
    "cycle_leisure",
    "swim_leisure",
    "badminton",
)


def activity_short_label(key: str) -> str:
    """运动类型的简短显示名（去掉括号里的补充说明）。"""
    label = met.ACTIVITY_LABELS.get(key, "")
    if not label:
        return ""
    return label.split("（", 1)[0].strip() or label


def quick_activity_chips(db: Session, limit: int = 5) -> tuple[list[dict], str]:
    """运动快速添加的推荐运动芯片列表与默认选中键。

    1. 优先取最近用过的运动（按 local_date、id 倒序去重），最多 limit 个；
    2. 不足 limit 个时用 DEFAULT_QUICK_ACTIVITIES 补齐；
    3. 有历史记录时默认选中最近一次的运动，新用户无记录时默认为空（不选）。
    """
    rows = db.scalars(
        select(Exercise.activity_key)
        .where(Exercise.activity_key != "")
        .order_by(Exercise.local_date.desc(), Exercise.id.desc())
        .limit(80)
    )
    recent: list[str] = []
    seen: set[str] = set()
    for key in rows:
        if key in met.ACTIVITY_MET and key not in seen:
            seen.add(key)
            recent.append(key)
            if len(recent) >= limit:
                break

    default_key = recent[0] if recent else ""
    keys = list(recent)
    for key in DEFAULT_QUICK_ACTIVITIES:
        if len(keys) >= limit:
            break
        if key in met.ACTIVITY_MET and key not in seen:
            seen.add(key)
            keys.append(key)

    # 若同一短名出现多次（例如跑步 8/10 km/h），附加简短括号区分
    base_counts: dict[str, int] = {}
    for k in keys:
        base = activity_short_label(k)
        base_counts[base] = base_counts.get(base, 0) + 1

    chips: list[dict] = []
    for k in keys:
        full = met.ACTIVITY_LABELS[k]
        short = activity_short_label(k)
        if base_counts.get(short, 0) > 1 and "（" in full:
            detail = full.split("（", 1)[1].rstrip("）").replace("约 ", "").strip()
            short = f"{short}·{detail}"
        chips.append({"key": k, "label": full, "short": short, "met": met.ACTIVITY_MET[k]})
    return chips, default_key


def estimate_weight_kg(db: Session, day: date) -> float:
    """估算手动运动消耗所用的体重（kg）：与 _apply_manual 保持完全一致。"""
    row = weight_service.latest(db, on_or_before=day) or weight_service.latest(db)
    return float(row.weight_kg) if row and row.weight_kg > 0 else met.DEFAULT_WEIGHT_KG


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class ExerciseError(ValueError):
    """可以直接显示给用户的错误。"""


def load_params(db: Session) -> tuple[met.ExerciseParams, ExerciseSettings]:
    settings = settings_store.load(db, ExerciseSettings)
    params = met.ExerciseParams(
        strength_met=settings.strength_met,
        default_cardio_met=settings.default_cardio_met,
        adjust_strength=settings.adjust_strength,
    )
    return params, settings


def _apply_manual(db: Session, exercise: Exercise, day: date, activity_key: str,
                  minutes: float | None, kcal: float | None) -> None:
    """校验并计算手动运动的日期、时长与消耗，写到 exercise 上（不提交）。"""
    if day > today_local():
        raise ExerciseError("不能记录未来的日期")
    if activity_key and activity_key not in met.ACTIVITY_MET:
        raise ExerciseError("运动类型无效")
    if minutes is not None and not (0 < minutes <= MAX_MANUAL_MINUTES):
        raise ExerciseError("时长必须在 0 到 1440 分钟之间")
    exercise.local_date = day
    exercise.duration_min = minutes
    if kcal is not None:
        if not (0 < kcal <= MAX_MANUAL_KCAL):
            raise ExerciseError("消耗必须在 0 到 10000 kcal 之间")
        exercise.kcal, exercise.kcal_net = kcal, None
        exercise.method, exercise.is_estimate, exercise.weight_kg_used = "watch", False, None
        exercise.breakdown_json = json.dumps({"notes": ["直接填写的消耗值（如手表实测），不是估算。"]}, ensure_ascii=False)
    else:
        if not activity_key:
            raise ExerciseError("请选择运动类型，或直接填写消耗的 kcal")
        if minutes is None:
            raise ExerciseError("请填写时长，或直接填写消耗的 kcal")
        row = weight_service.latest(db, on_or_before=day) or weight_service.latest(db)
        total, net, met_value, weight = met.compute_manual(activity_key, minutes, row.weight_kg if row else None)
        exercise.kcal, exercise.kcal_net = total, net
        exercise.method, exercise.is_estimate, exercise.weight_kg_used = "met", True, weight
        notes = [] if row else [f"没有体重记录，按 {met.DEFAULT_WEIGHT_KG:g} kg 估算。"]
        exercise.breakdown_json = json.dumps(
            {"manual": {"met": met_value, "minutes": minutes, "weight_kg": weight}, "notes": notes},
            ensure_ascii=False)


def add_manual(db: Session, day: date, activity_key: str, minutes: float | None,
               kcal: float | None, name: str = "") -> Exercise:
    """手动添加运动。填了 kcal（手表实测）就以它为准；否则按 MET 表和时长估算。"""
    label = met.ACTIVITY_LABELS.get(activity_key, "")
    exercise = Exercise(local_date=day, source="manual", origin="", activity_key=activity_key,
                        name=(name.strip() or label or "运动")[:120], duration_min=minutes)
    _apply_manual(db, exercise, day, activity_key, minutes, kcal)
    db.add(exercise)
    db.commit()
    return exercise


def update_manual(db: Session, exercise: Exercise, day: date, minutes: float | None,
                  kcal: float | None) -> Exercise:
    """修改手动添加的运动。MET 估算按新日期体重与新时长重算；手表实测直接用新 kcal。运动类型和名称不改。"""
    if exercise.source != "manual":
        raise ExerciseError("只能修改手动添加的运动")
    if exercise.method == "watch":
        if kcal is None:
            raise ExerciseError("请填写消耗的 kcal")
        _apply_manual(db, exercise, day, exercise.activity_key, minutes, kcal)
    else:
        _apply_manual(db, exercise, day, exercise.activity_key, minutes, None)
    db.commit()
    return exercise


def delete(db: Session, exercise: Exercise) -> None:
    db.delete(exercise)
    db.commit()


def _column_values(obj) -> dict:
    return {attr.key: getattr(obj, attr.key) for attr in sa_inspect(type(obj)).column_attrs}


def snapshot(exercise: Exercise) -> dict:
    """删除前的完整快照（撤销用）：运动记录本身的所有字段，加按组训练的全部动作和各组。
    训练日没有单独的外键，「是按哪个训练日记的」存在 breakdown / 名称里，随字段一起保留。"""
    data = _column_values(exercise)
    data["entries"] = [
        {**_column_values(entry), "sets": [_column_values(s) for s in entry.sets]}
        for entry in exercise.entries
    ]
    return data


def restore(db: Session, data: dict) -> Exercise:
    """按快照把删掉的运动（含全部动作和组）原样加回去；原来的编号还空着就沿用，别的唯一标识被占用就置空。"""
    values = {k: v for k, v in data.items() if k != "entries"}
    if values.get("id") is not None and db.get(Exercise, values["id"]) is not None:
        values.pop("id", None)
    for key in ("external_ref", "opengym_workout_id"):
        if values.get(key) and db.scalars(select(Exercise.id).where(getattr(Exercise, key) == values[key])).first():
            values[key] = None
    exercise = Exercise(**values)
    for entry_data in data.get("entries") or []:
        entry_values = {k: v for k, v in entry_data.items() if k not in ("sets", "id", "exercise_id")}
        if entry_values.get("movement_id") is not None and db.get(Movement, entry_values["movement_id"]) is None:
            entry_values["movement_id"] = None
        entry = WorkoutEntry(**entry_values)
        entry.sets = [WorkoutSet(**{k: v for k, v in s.items() if k not in ("id", "entry_id")})
                      for s in entry_data.get("sets") or []]
        exercise.entries.append(entry)
    db.add(exercise)
    db.commit()
    return exercise


def list_between(db: Session, start: date | None = None, end: date | None = None) -> list[Exercise]:
    """按日期倒序。"""
    stmt = select(Exercise)
    if start:
        stmt = stmt.where(Exercise.local_date >= start)
    if end:
        stmt = stmt.where(Exercise.local_date <= end)
    return list(db.scalars(stmt.order_by(Exercise.local_date.desc(), Exercise.id.desc())))


def balance_kcal(exercise: Exercise, net: bool) -> float:
    """这条运动计入能量平衡的消耗。net=True 时用扣除静息部分的值（手表实测值没有净值，原样使用）。"""
    if net and exercise.kcal_net is not None:
        return exercise.kcal_net
    return exercise.kcal


def daily_kcal(db: Session, start: date, end: date, *, net: bool = False) -> dict[date, float]:
    """[start, end] 内每天的运动消耗合计；没有运动的日期不在结果里。"""
    totals: dict[date, float] = {}
    for exercise in list_between(db, start, end):
        totals[exercise.local_date] = totals.get(exercise.local_date, 0.0) + balance_kcal(exercise, net)
    return totals


# ---------- 运动页的汇总：按天分组、周期合计、每周消耗 ----------

# 消耗按类别拆分。键 → 显示名；"其他"只在有这类记录时才显示
CATEGORIES: list[tuple[str, str]] = [("strength", "力量"), ("cardio", "有氧"), ("core", "核心"), ("other", "其他")]


def kcal_by_category(exercise: Exercise) -> dict[str, float]:
    """这条运动的消耗归到哪一类。

    - 历史导入的 openGym 训练：按计算明细里的力量部分和各有氧组拆开（训练里分不出核心动作，都算力量）。
    - 手动 / 导入的记录：按运动类型——力量训练、核心训练各归各的，其余类型归有氧；
      只填了消耗、没选类型的归"其他"。
    """
    if exercise.source == "workout":
        parts = exercise.breakdown.get("parts") or []
        result: dict[str, float] = {}
        for part in parts:
            if isinstance(part, dict) and part.get("category") in ("strength", "cardio", "core"):
                result[part["category"]] = result.get(part["category"], 0.0) + (_number(part.get("kcal")) or 0.0)
        return result or {"strength": exercise.kcal}
    if exercise.source == "opengym":
        breakdown = exercise.breakdown
        strength = _number((breakdown.get("strength") or {}).get("kcal")) or 0.0
        cardio = sum(_number(c.get("kcal")) or 0.0 for c in breakdown.get("cardio") or [] if isinstance(c, dict))
        if strength + cardio > 0:
            # 按明细里的比例分这条记录的总消耗，保证各类之和等于总数
            scale = exercise.kcal / (strength + cardio)
            return {"strength": strength * scale, "cardio": cardio * scale}
        return {"strength": exercise.kcal}
    if exercise.activity_key in ("strength", "core"):
        return {exercise.activity_key: exercise.kcal}
    return {"cardio" if exercise.activity_key else "other": exercise.kcal}


@dataclass
class CategoryShare:
    key: str
    label: str
    kcal: float
    percent: float


@dataclass
class ExerciseTotals:
    """一段时间的运动合计（运动页顶部的汇总卡）。"""

    start: date
    end: date
    active_days: int
    count: int
    minutes: float
    kcal: float
    shares: list[CategoryShare]       # 力量 / 有氧 / 核心各占消耗的多少


def totals(exercises: list[Exercise], start: date, end: date) -> ExerciseTotals:
    rows = [e for e in exercises if start <= e.local_date <= end]
    by_category: dict[str, float] = {}
    for e in rows:
        for key, kcal in kcal_by_category(e).items():
            by_category[key] = by_category.get(key, 0.0) + kcal
    total = sum(e.kcal for e in rows)
    shares = [CategoryShare(key, label, by_category.get(key, 0.0),
                            by_category.get(key, 0.0) / total * 100 if total else 0.0)
              for key, label in CATEGORIES if key != "other" or by_category.get(key)]
    return ExerciseTotals(start, end, len({e.local_date for e in rows}), len(rows),
                          sum(e.duration_min or 0.0 for e in rows), total, shares)


@dataclass
class ExerciseDay:
    day: date
    exercises: list[Exercise]

    @property
    def kcal(self) -> float:
        return sum(e.kcal for e in self.exercises)

    @property
    def minutes(self) -> float:
        return sum(e.duration_min or 0.0 for e in self.exercises)


def group_by_day(exercises: list[Exercise]) -> list[ExerciseDay]:
    """按天分组，保持传入的顺序（list_between 给的是日期倒序）。"""
    groups: list[ExerciseDay] = []
    for e in exercises:
        if groups and groups[-1].day == e.local_date:
            groups[-1].exercises.append(e)
        else:
            groups.append(ExerciseDay(e.local_date, [e]))
    return groups


def recent_daily_kcal(exercises: list[Exercise], end: date, days: int) -> list[tuple[date, float]]:
    """截至 end 的最近 days 天每天的消耗合计 → [(日期, kcal)]，从早到晚；没有运动的日子是 0。"""
    dates = [end - timedelta(days=i) for i in range(days - 1, -1, -1)]
    sums = {d: 0.0 for d in dates}
    for e in exercises:
        if e.local_date in sums:
            sums[e.local_date] += e.kcal
    return [(d, sums[d]) for d in dates]


def daily_chart(days: list[tuple[date, float]]) -> dict | None:
    """每日运动消耗（柱）。运动页显示最近两周。颜色用"运动消耗"的固定槽位，与首页一致。"""
    from app.services.dashboard import SLOT_EXERCISE

    if not any(kcal for _, kcal in days):
        return None
    # 每天都标日期（只写几号，半宽卡片也放得下），休息日没有柱子也能看出是哪天；最后一天（今天）高亮
    return {"labels": [d.isoformat() for d, _ in days], "unit": "kcal", "dayTicks": True, "series": [
        {"label": "运动消耗", "type": "bar", "slot": SLOT_EXERCISE,
         "data": [round(kcal) or None for _, kcal in days], "tones": [""] * (len(days) - 1) + ["hi"]}]}


def earliest_day(db: Session) -> date | None:
    return db.scalar(select(func.min(Exercise.local_date)))
