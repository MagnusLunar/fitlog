"""从「食卡卡」导出的表格导入历史记录（饮食、运动、体重）。

输入是导出工具生成的 xlsx，用到其中三个 Sheet：
  饮食明细：日期、餐次、食物、份量、单位、热量(kcal)、蛋白质/碳水/脂肪(每 100g)、记录时间、记录ID
  运动记录：日期、时间、项目、时长/份量、单位、消耗(kcal)、记录ID
  身体数据：指标、日期、数值、单位

规则（数字只做换算，不做任何估计）：
- 每条饮食记录保存食卡卡当时的数值：每 100g 热量 = 该条热量 ÷ 份量 × 100，三大营养素直接用表里的
  每 100g 值。这样每天的合计与食卡卡里一致。
- 单位「克」「克可食部分」「毫升」都按 1:1 当作克数（食卡卡自己的日合计就是这样算的）。
- 餐次：早餐、上午加餐、午餐、下午加餐、晚餐、夜宵一一对应。
- 食物库：表里出现而食物库里没有的食物会新建（取这个名字最常用的一组数值，备注里注明来自食卡卡）；
  已有同名食物的不改动。
- 运动：只取食卡卡的项目和时长，消耗不用它的数值，而是按本应用的 MET 法重新计算
  （MET × 当时的体重 × 时长，与手动添加运动相同）。某天已有（历史导入的）openGym 训练时，默认跳过食卡卡当天的
  「力量训练」，避免同一次训练算两遍。
- 体重、围度（胸围、腰围、臀围、上臂围、大腿围、小腿围）：只补上没有记录的，不覆盖已有记录。
- 每条记录带来源标识（shikaka:<记录ID>），重复运行不会重复导入，也可以据此整体撤销。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.matching import norm_name
from app.core.nutrition import Nutrition
from app.core import met
from app.models import Exercise, Food, MealEntry, Measurement, Weight, WorkoutEntry
from app.services import exercise as exercise_service
from app.services import measurement as measurement_service
from app.services import weight as weight_service
from app.services.diary import MAX_GRAMS
from app.services.foods import FoodData, create_food, find_same
from app.timeutil import get_tz, parse_date, utcnow

REF_PREFIX = "shikaka:"
FOOD_NOTE = "从食卡卡导入"

MEAL_MAP = {"早餐": "breakfast", "上午加餐": "snack_am", "午餐": "lunch",
            "下午加餐": "snack", "加餐": "snack", "晚餐": "dinner", "夜宵": "night"}
GRAM_LIKE_UNITS = {"克", "克可食部分", "毫升", "g", "ml"}
# 食卡卡的运动项目 → 本应用 MET 表里的类型（消耗按这里的 MET 重新计算）
ACTIVITY_MAP = {"徒步、快走": "walk_brisk", "走路": "walk", "骑行": "cycle_leisure",
                "力量训练（撸铁健身）": "strength", "核心训练（腹部、腰背）": "core"}
MEASURE_MAP = {"胸围": "chest", "腰围": "waist", "臀围": "hip", "上臂围": "arm", "手臂围": "arm", "臂围": "arm",
               "大腿围": "thigh", "小腿围": "calf"}
STRENGTH_KEYWORD = "力量训练"
CORE_KEY = "core"
WORKOUT_SOURCE = "workout"


class ShikakaImportError(ValueError):
    """可以直接显示给用户的错误。"""


@dataclass
class FoodRow:
    ref: str
    day: date
    meal: str
    name: str
    grams: float
    unit: str
    per100: Nutrition
    logged_at: time | None


@dataclass
class SportRow:
    ref: str
    day: date
    name: str
    minutes: float
    activity_key: str
    their_kcal: float | None      # 食卡卡给的消耗：只用来在预览里对比，不入库
    logged_at: time | None


@dataclass
class ParsedExport:
    foods: list[FoodRow] = field(default_factory=list)
    sports: list[SportRow] = field(default_factory=list)
    weights: dict[date, float] = field(default_factory=dict)
    measurements: dict[tuple[date, str], float] = field(default_factory=dict)
    other_body_rows: int = 0
    problems: list[str] = field(default_factory=list)


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _time(value) -> time | None:
    if isinstance(value, time):
        return value
    if isinstance(value, datetime):
        return value.time()
    try:
        hour, minute = str(value or "").strip().split(":")[:2]
        return time(int(hour), int(minute))
    except ValueError:
        return None


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_date(str(value or "")[:10])


def _sheet(workbook, title: str, required: list[str]) -> list[dict]:
    if title not in workbook.sheetnames:
        raise ShikakaImportError(f"表格里没有名为「{title}」的 Sheet")
    rows = list(workbook[title].iter_rows(values_only=True))
    if not rows:
        return []
    header = [str(h or "").strip() for h in rows[0]]
    missing = [name for name in required if name not in header]
    if missing:
        raise ShikakaImportError(f"「{title}」缺少列：{'、'.join(missing)}")
    return [dict(zip(header, row)) for row in rows[1:] if any(cell is not None for cell in row)]


def parse_xlsx(path: str | Path) -> ParsedExport:
    """读取导出的 xlsx。格式不对抛 ShikakaImportError；个别行有问题则跳过并记在 problems 里。"""
    try:
        import openpyxl
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except ShikakaImportError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ShikakaImportError(f"无法打开表格：{type(exc).__name__}: {exc}") from exc

    out = ParsedExport()
    for line, row in enumerate(_sheet(workbook, "饮食明细", [
            "日期", "餐次", "食物", "份量", "单位", "热量(kcal)",
            "蛋白质(g/100g)", "碳水(g/100g)", "脂肪(g/100g)", "记录ID"]), start=2):
        where = f"饮食明细第 {line} 行"
        day, name = _day(row["日期"]), str(row["食物"] or "").strip()
        grams, kcal = _num(row["份量"]), _num(row["热量(kcal)"])
        meal, unit = MEAL_MAP.get(str(row["餐次"] or "").strip()), str(row["单位"] or "").strip()
        if day is None or not name or row["记录ID"] is None:
            out.problems.append(f"{where}：缺少日期、食物名或记录ID，已跳过")
        elif meal is None:
            out.problems.append(f"{where}：不认识的餐次「{row['餐次']}」，已跳过")
        elif unit not in GRAM_LIKE_UNITS:
            out.problems.append(f"{where}：单位「{unit}」无法换算成克（{name}），已跳过")
        elif grams is None or not (0 < grams <= MAX_GRAMS) or kcal is None or kcal < 0:
            out.problems.append(f"{where}：份量或热量无效（{name}），已跳过")
        else:
            out.foods.append(FoodRow(
                ref=f"{REF_PREFIX}{row['记录ID']}", day=day, meal=meal, name=name[:100], grams=grams, unit=unit,
                per100=Nutrition(kcal=kcal / grams * 100.0,
                                 protein=_num(row["蛋白质(g/100g)"]) or 0.0,
                                 fat=_num(row["脂肪(g/100g)"]) or 0.0,
                                 carbs=_num(row["碳水(g/100g)"]) or 0.0),
                logged_at=_time(row.get("记录时间")),
            ))

    for line, row in enumerate(_sheet(workbook, "运动记录", ["日期", "项目", "时长/份量", "单位", "记录ID"]), start=2):
        where = f"运动记录第 {line} 行"
        day, name = _day(row["日期"]), str(row["项目"] or "").strip()
        minutes = _num(row["时长/份量"]) if str(row["单位"] or "").strip() == "分钟" else None
        if day is None or not name or row["记录ID"] is None:
            out.problems.append(f"{where}：缺少日期、项目或记录ID，已跳过")
        elif name not in ACTIVITY_MAP:
            out.problems.append(f"{where}：不认识的运动项目「{name}」，无法确定 MET，已跳过（{day}）")
        elif minutes is None or not (0 < minutes <= exercise_service.MAX_MANUAL_MINUTES):
            out.problems.append(f"{where}：没有以分钟计的时长，无法计算消耗，已跳过（{day} {name}）")
        else:
            out.sports.append(SportRow(
                ref=f"{REF_PREFIX}{row['记录ID']}", day=day, name=name[:120], minutes=minutes,
                activity_key=ACTIVITY_MAP[name], their_kcal=_num(row.get("消耗(kcal)")),
                logged_at=_time(row.get("时间"))))

    for row in _sheet(workbook, "身体数据", ["指标", "日期", "数值"]):
        day, value = _day(row["日期"]), _num(row["数值"])
        metric = str(row["指标"] or "").strip()
        if metric in MEASURE_MAP:
            unit = str(row.get("单位") or "cm").strip().lower()
            if day is None or value is None or unit not in ("cm", "厘米") or not (
                    measurement_service.MIN_CM <= value <= measurement_service.MAX_CM):
                out.problems.append(f"身体数据：有一条{metric}的日期、数值或单位无效，已跳过")
            else:
                out.measurements[(day, MEASURE_MAP[metric])] = value
        elif metric != "体重":
            out.other_body_rows += 1
        elif day is None or value is None:
            out.problems.append("身体数据：有一条体重的日期或数值无效，已跳过")
        else:
            unit = str(row.get("单位") or "kg").strip().lower()
            if unit not in ("kg", "公斤", "斤"):
                out.problems.append(f"身体数据：{day} 的体重单位「{unit}」不认识，已跳过")
                continue
            kg = value / 2.0 if unit == "斤" else value
            if weight_service.MIN_KG <= kg <= weight_service.MAX_KG:
                out.weights[day] = kg   # 同一天多条：以表里靠后的为准
            else:
                out.problems.append(f"身体数据：{day} 的体重 {value} 超出合理范围，已跳过")
    return out


@dataclass
class ImportReport:
    applied: bool = False
    entries_new: int = 0
    entries_existing: int = 0
    days: int = 0
    first_day: date | None = None
    last_day: date | None = None
    kcal_total: float = 0.0
    foods_new: list[str] = field(default_factory=list)
    foods_reused: list[str] = field(default_factory=list)
    foods_varying: list[str] = field(default_factory=list)
    days_with_other_entries: dict[date, int] = field(default_factory=dict)
    sports_new: int = 0
    sports_existing: int = 0
    sports_skipped_overlap: list[str] = field(default_factory=list)
    sports_skipped_core: list[str] = field(default_factory=list)   # 当天按组记录的训练里已有核心动作
    sports_kcal: float = 0.0
    sports_their_kcal: float = 0.0
    sports_by_activity: dict[str, list[float]] = field(default_factory=dict)   # 项目 → [次数, 分钟, kcal]
    weights_new: list[str] = field(default_factory=list)
    weights_kept: list[str] = field(default_factory=list)
    measurements_new: list[str] = field(default_factory=list)
    measurements_kept: list[str] = field(default_factory=list)
    other_body_rows: int = 0
    problems: list[str] = field(default_factory=list)


def _to_utc(day: date, at: time | None) -> datetime:
    """记录的本地日期 + 时间 → 数据库用的 UTC（不带时区）。只用于排序和显示。"""
    local = datetime.combine(day, at or time(12, 0), tzinfo=get_tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _is_strength(name: str) -> bool:
    return STRENGTH_KEYWORD in name


def run_import(db: Session, data: ParsedExport, *, apply: bool = False,
               keep_overlapping_strength: bool = False) -> ImportReport:
    """把解析好的数据导入。apply=False 时只统计将要发生什么，不写入任何内容。"""
    report = ImportReport(applied=apply, other_body_rows=data.other_body_rows, problems=list(data.problems))
    try:
        _import_foods(db, data, report)
        _import_weights(db, data, report)          # 先补体重：运动消耗要用当时的体重来算
        _import_measurements(db, data, report)
        _import_sports(db, data, report, keep_overlapping_strength)
        if not apply:
            db.rollback()
            return report
        db.commit()
    except Exception:
        db.rollback()
        raise
    return report


def _import_foods(db: Session, data: ParsedExport, report: ImportReport) -> None:
    refs = [row.ref for row in data.foods]
    existing_refs = set(db.scalars(select(MealEntry.external_ref).where(MealEntry.external_ref.in_(refs)))) \
        if refs else set()
    todo = [row for row in data.foods if row.ref not in existing_refs]
    report.entries_existing = len(data.foods) - len(todo)
    if not todo:
        return

    # 每个食物名可能有几组不同的数值（食卡卡里同名的不同条目）：食物库取最常用的一组
    variants: dict[str, Counter] = defaultdict(Counter)
    for row in data.foods:
        key = (round(row.per100.kcal, 1), row.per100.protein, row.per100.fat, row.per100.carbs)
        variants[row.name][key] += 1
    library: dict[str, Food] = {}
    for name, counter in variants.items():
        if name not in {row.name for row in todo}:
            continue
        if len(counter) > 1:
            report.foods_varying.append(name)
        food = find_same(db, name, "na") or db.scalars(
            select(Food).where(Food.name_norm == norm_name(name)).order_by(Food.id)).first()
        if food is not None:
            report.foods_reused.append(name)
        else:
            kcal, protein, fat, carbs = counter.most_common(1)[0][0]
            units = {row.unit for row in data.foods if row.name == name}
            note = FOOD_NOTE + ("（按毫升记录，1 毫升按 1 克计）" if "毫升" in units else "")
            food = create_food(db, FoodData(
                name=name, state="na", source="shikaka", note=note,
                per100=Nutrition(kcal=kcal, protein=protein, fat=fat, carbs=carbs)), commit=False)
            report.foods_new.append(name)
        library[name] = food

    days = sorted({row.day for row in todo})
    report.days, report.first_day, report.last_day = len(days), days[0], days[-1]
    for row in db.execute(select(MealEntry.local_date).where(
            MealEntry.local_date.in_(days), MealEntry.external_ref.is_(None))):
        report.days_with_other_entries[row[0]] = report.days_with_other_entries.get(row[0], 0) + 1

    now = utcnow()
    for row in todo:
        food = library[row.name]
        entry = MealEntry(local_date=row.day, meal=row.meal, food_id=food.id, food_name=row.name,
                          grams=row.grams, external_ref=row.ref, created_at=_to_utc(row.day, row.logged_at))
        entry.set_per100(row.per100)   # 保存食卡卡当时的数值，不用食物库现在的值
        db.add(entry)
        food.use_count += 1
        food.last_used_at = now
        report.entries_new += 1
        report.kcal_total += row.per100.kcal * row.grams / 100.0
    db.flush()


def _weight_near(db: Session, day: date) -> float | None:
    """计算某天运动消耗用的体重：当天或之前最近的一次；之前没有记录就用之后最早的一次。"""
    row = weight_service.latest(db, on_or_before=day) or db.scalars(
        select(Weight).where(Weight.local_date > day).order_by(Weight.local_date)).first()
    return row.weight_kg if row else None


def _import_sports(db: Session, data: ParsedExport, report: ImportReport, keep_overlapping_strength: bool) -> None:
    refs = [row.ref for row in data.sports]
    existing_refs = set(db.scalars(select(Exercise.external_ref).where(Exercise.external_ref.in_(refs)))) \
        if refs else set()
    opengym_days = set(db.scalars(select(Exercise.local_date).where(Exercise.source == "opengym")))
    core_days = workout_core_days(db)
    for row in data.sports:
        if row.ref in existing_refs:
            report.sports_existing += 1
            continue
        if _is_strength(row.name) and row.day in opengym_days and not keep_overlapping_strength:
            report.sports_skipped_overlap.append(f"{row.day.isoformat()} {row.name} {row.minutes:g} 分钟")
            continue
        if row.activity_key == CORE_KEY and row.day in core_days and not keep_overlapping_strength:
            report.sports_skipped_core.append(f"{row.day.isoformat()} {row.name} {row.minutes:g} 分钟")
            continue
        # 消耗不用食卡卡的数值：按本应用的 MET 法重新计算（与手动添加运动相同）
        weight_kg = _weight_near(db, row.day)
        total, net, met_value, weight_used = met.compute_manual(row.activity_key, row.minutes, weight_kg)
        notes = ["从食卡卡导入：只取项目和时长，消耗按本应用的 MET 法重新计算。"]
        if weight_kg is None:
            notes.append(f"没有体重记录，按 {met.DEFAULT_WEIGHT_KG:g} kg 估算。")
        started = _to_utc(row.day, row.logged_at) if row.logged_at and row.logged_at != time(0, 0) else None
        db.add(Exercise(
            local_date=row.day, source="manual", origin="", external_ref=row.ref,
            activity_key=row.activity_key, name=row.name, started_at=started, duration_min=row.minutes,
            kcal=total, kcal_net=net, method="met", is_estimate=True, weight_kg_used=weight_used,
            breakdown_json=json.dumps(
                {"manual": {"met": met_value, "minutes": row.minutes, "weight_kg": weight_used}, "notes": notes},
                ensure_ascii=False),
        ))
        report.sports_new += 1
        report.sports_kcal += total
        report.sports_their_kcal += row.their_kcal or 0.0
        stats = report.sports_by_activity.setdefault(f"{row.name}（MET {met_value:g}）", [0, 0.0, 0.0])
        stats[0] += 1
        stats[1] += row.minutes
        stats[2] += total
    db.flush()


def _import_weights(db: Session, data: ParsedExport, report: ImportReport) -> None:
    for day in sorted(data.weights):
        kg = data.weights[day]
        existing = db.get(Weight, day)
        if existing is None:
            weight_service.set_weight(db, day, kg, "manual", commit=False)
            report.weights_new.append(f"{day.isoformat()} {kg:g} kg")
        elif abs(existing.weight_kg - kg) > 1e-6:
            report.weights_kept.append(f"{day.isoformat()}：保留已有的 {existing.weight_kg:g} kg（食卡卡是 {kg:g} kg）")
    db.flush()


def _import_measurements(db: Session, data: ParsedExport, report: ImportReport) -> None:
    for (day, kind) in sorted(data.measurements):
        value = data.measurements[(day, kind)]
        label = measurement_service.KIND_LABELS[kind]
        existing = db.get(Measurement, (day, kind))
        if existing is None:
            measurement_service.set_value(db, day, kind, value, commit=False)
            report.measurements_new.append(f"{day.isoformat()} {label} {value:g} cm")
        elif abs(existing.value_cm - value) > 1e-6:
            report.measurements_kept.append(
                f"{day.isoformat()} {label}：保留已有的 {existing.value_cm:g} cm（食卡卡是 {value:g} cm）")
    db.flush()


def workout_core_days(db: Session) -> set[date]:
    """按组记录的训练里有核心类动作的日子。食卡卡当天的「核心训练」和它是同一次练的，不能再算一遍。"""
    return set(db.scalars(
        select(Exercise.local_date).join(WorkoutEntry, WorkoutEntry.exercise_id == Exercise.id)
        .where(Exercise.source == WORKOUT_SOURCE, WorkoutEntry.intensity == CORE_KEY).distinct()))


def duplicate_core(db: Session) -> list[Exercise]:
    """已导入的食卡卡「核心训练」里，当天按组记录的训练已含核心动作的那些（重复计算）。"""
    days = workout_core_days(db)
    if not days:
        return []
    return list(db.scalars(
        select(Exercise).where(Exercise.external_ref.like(REF_PREFIX + "%"), Exercise.activity_key == CORE_KEY,
                               Exercise.local_date.in_(days))
        .order_by(Exercise.local_date, Exercise.id)))


def delete_duplicate_core(db: Session, *, apply: bool = False) -> list[Exercise]:
    """删除 duplicate_core() 找到的记录。apply=False 时只列出，不删除。返回涉及的记录（删除前的快照）。"""
    rows = duplicate_core(db)
    if apply and rows:
        for row in rows:
            db.delete(row)
        db.commit()
    return rows


@dataclass
class RollbackReport:
    entries: int = 0
    exercises: int = 0
    foods: int = 0


def rollback(db: Session, *, apply: bool = False) -> RollbackReport:
    """撤销导入：删除带食卡卡来源标识的饮食和运动记录，以及因此不再被使用的、导入时新建的食物。
    体重和围度不带来源标识，不会被撤销。apply=False 时只统计。"""
    report = RollbackReport()
    entries = list(db.scalars(select(MealEntry).where(MealEntry.external_ref.like(REF_PREFIX + "%"))))
    exercises = list(db.scalars(select(Exercise).where(Exercise.external_ref.like(REF_PREFIX + "%"))))
    report.entries, report.exercises = len(entries), len(exercises)
    for row in entries + exercises:
        db.delete(row)
    db.flush()
    for food in db.scalars(select(Food).where(Food.note.like(FOOD_NOTE + "%"))):
        still_used = db.scalars(select(MealEntry.id).where(MealEntry.food_id == food.id).limit(1)).first()
        if still_used is None and food.recipe is None:
            db.delete(food)
            report.foods += 1
    if apply:
        db.commit()
    else:
        db.rollback()
    return report
