"""把早先导入 openGym 用的训练历史 CSV 转成按组记录的训练（scripts/convert_workout_history.py 调用）。

CSV 的列：日期, 训练类型, 动作, 重量_kg, 每组次数, 组数, 备注。

规则：
- 动作名按动作库的名称或别名匹配（不区分空格、全半角）；有匹配不上的动作时不写入任何数据。
- 某天已有历史导入的 openGym 训练：把它转换成按组记录的训练，**整次热量、净消耗、时长保持当时的值**，
  各动作按新算法的估算比例分摊热量。原来的内容存进计算明细的 original 里，可以撤销。
- 某天没有历史训练：新建一次训练，热量按新算法计算。
- 重复运行不会重复转换（已转换的日子跳过）。
"""

from __future__ import annotations

import csv
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.matching import norm_name
from app.core.workout import EntryIn, SetIn, compute_session
from app.models import Exercise, Movement, MovementAlias, WorkoutEntry, WorkoutSet
from app.services import workouts as ws

ORIGIN = "converted"
COLUMNS = ("日期", "训练类型", "动作", "重量_kg", "每组次数", "组数")


class ConvertError(ValueError):
    pass


@dataclass
class Row:
    day: date
    kind: str
    movement: str
    weight: float
    reps: int
    sets: int
    note: str


@dataclass
class DayPlan:
    day: date
    kind: str
    rows: list[Row]
    target_id: int | None          # 要转换的历史训练；None = 新建
    kcal_before: float | None = None
    kcal_after: float | None = None
    skipped: str = ""


@dataclass
class Report:
    days: list[DayPlan] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    applied: bool = False


def _date(text: str) -> date:
    text = text.strip().replace("/", "-")
    y, m, d = (int(x) for x in text.split("-"))
    return date(y, m, d)


def parse_csv(path: Path) -> list[Row]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ConvertError("CSV 缺少列：" + "、".join(missing))
        rows = []
        for n, r in enumerate(reader, start=2):
            try:
                weight_text = (r["重量_kg"] or "").strip()
                weight = 0.0 if weight_text in ("", "自重") else float(weight_text)   # "自重" = 没有额外负重
                rows.append(Row(day=_date(r["日期"]), kind=r["训练类型"].strip(), movement=r["动作"].strip(),
                                weight=weight, reps=int(float(r["每组次数"])),
                                sets=int(float(r["组数"] or 1)), note=(r.get("备注") or "").strip()))
            except (ValueError, KeyError) as exc:
                raise ConvertError(f"第 {n} 行格式不对：{exc}") from None
    return rows


def find_movement(db: Session, name: str) -> Movement | None:
    key = norm_name(name)
    alias = select(MovementAlias.movement_id).where(MovementAlias.alias_norm == key)
    return db.scalars(select(Movement).where(or_(Movement.name_norm == key, Movement.id.in_(alias)))
                      .order_by(Movement.active.desc(), Movement.id)).first()


def _converted_days(db: Session) -> set[date]:
    return set(db.scalars(select(Exercise.local_date).where(Exercise.source == ws.SOURCE, Exercise.origin == ORIGIN)))


def run(db: Session, rows: list[Row], *, apply: bool = False) -> Report:
    report = Report()
    movements: dict[str, Movement] = {}
    for r in rows:
        if r.movement not in movements:
            m = find_movement(db, r.movement)
            if m is None:
                report.unknown.append(r.movement)
            else:
                movements[r.movement] = m
    by_day: OrderedDict[date, list[Row]] = OrderedDict()
    for r in sorted(rows, key=lambda r: r.day):
        by_day.setdefault(r.day, []).append(r)
    done = _converted_days(db)
    for day, day_rows in by_day.items():
        plan = DayPlan(day=day, kind=day_rows[0].kind, rows=day_rows, target_id=None)
        if day in done:
            plan.skipped = "已经转换过"
        else:
            old = db.scalars(select(Exercise).where(Exercise.source == "opengym", Exercise.local_date == day)
                             .order_by(Exercise.kcal.desc())).first()
            if old is not None:
                plan.target_id, plan.kcal_before = old.id, old.kcal
        report.days.append(plan)
    if report.unknown or not apply:
        if report.unknown:
            report.unknown = sorted(set(report.unknown))
        return report

    for plan in report.days:
        if plan.skipped:
            continue
        exercise = db.get(Exercise, plan.target_id) if plan.target_id else None
        frozen = None
        if exercise is None:
            exercise = Exercise(source=ws.SOURCE, origin=ORIGIN, activity_key="", local_date=plan.day)
            db.add(exercise)
            original = None
        else:
            original = {"source": exercise.source, "origin": exercise.origin, "name": exercise.name,
                        "method": exercise.method, "breakdown_json": exercise.breakdown_json,
                        "sets": exercise.sets, "reps": exercise.reps, "volume": exercise.volume}
            frozen = (exercise.kcal, exercise.kcal_net)
            exercise.source, exercise.origin = ws.SOURCE, ORIGIN
        exercise.name = f"{plan.kind}训练" if plan.kind else "训练"
        breakdown = {"duration_given": exercise.duration_min is not None, "name_given": True}
        if original:
            breakdown["original"] = original
        exercise.breakdown_json = json.dumps(breakdown, ensure_ascii=False)
        exercise.entries[:] = []
        db.flush()
        inputs = []
        for i, r in enumerate(plan.rows):
            m = movements[r.movement]
            entry = WorkoutEntry(movement_id=m.id, sort=i, movement_name=m.name, log_type=m.log_type,
                                 intensity=m.intensity, per_side=m.per_side, note=r.note[:500])
            entry.movement = m
            sets = []
            for n in range(max(1, r.sets)):
                sets.append(WorkoutSet(sort=n, weight_kg=r.weight, reps=r.reps))
            entry.sets = sets
            exercise.entries.append(entry)
            inputs.append(EntryIn(name=m.name, log_type=m.log_type, intensity=m.intensity, per_side=m.per_side,
                                  met=m.met, name_en=m.name_en,
                                  sets=[SetIn(weight_kg=s.weight_kg, reps=s.reps) for s in sets]))
            m.use_count += 1
            used_at = datetime.combine(plan.day, time(12))
            if m.last_used_at is None or m.last_used_at < used_at:
                m.last_used_at = used_at
        duration = exercise.duration_min if breakdown["duration_given"] else None
        result = compute_session(inputs, ws.body_weight(db, plan.day), ws.params(db), duration)
        ws.apply_result(exercise, result, frozen_kcal=frozen)
        plan.kcal_after = exercise.kcal
    db.commit()
    report.applied = True
    return report


def rollback(db: Session, *, apply: bool = False) -> tuple[int, int]:
    """撤销转换：恢复原来的历史训练，删除新建的。返回 (恢复, 删除) 的条数。"""
    restored = deleted = 0
    for exercise in db.scalars(select(Exercise).where(Exercise.source == ws.SOURCE, Exercise.origin == ORIGIN)):
        original = exercise.breakdown.get("original")
        names = {e.movement_id for e in exercise.entries if e.movement_id}
        if apply:
            for m in db.scalars(select(Movement).where(Movement.id.in_(names))):
                m.use_count = max(0, m.use_count - 1)
        if original is None:
            deleted += 1
            if apply:
                db.delete(exercise)
            continue
        restored += 1
        if apply:
            exercise.entries[:] = []
            exercise.source, exercise.origin = original["source"], original["origin"]
            exercise.name, exercise.method = original["name"], original["method"]
            exercise.breakdown_json = original["breakdown_json"]
            exercise.sets, exercise.reps, exercise.volume = original["sets"], original["reps"], original["volume"]
            if "kcal" in original:          # webhook 转换会重算热量，撤销时恢复原来的值
                exercise.kcal, exercise.kcal_net = original["kcal"], original.get("kcal_net")
    if apply:
        db.commit()
    else:
        db.rollback()
    return restored, deleted


# ---------- openGym 推送来的训练（webhook）：workout_json 里存着逐组明细，但当时没有转成按组记录 ----------

# openGym 的英文动作名 → 动作库里的动作（按 2026-11-16 那次胸部日核对过）；没列出的按英文名匹配
WEBHOOK_NAMES = {
    "lever stack seated chest press": "坐姿器械推胸",
    "dumbbell bench press": "哑铃平板卧推",
    "lever pec deck fly": "坐姿器械夹胸",
    "cable pushdown (with rope attachment)": "绳索三头下压",
}


@dataclass
class WebhookItem:
    raw_name: str
    movement: Movement | None
    sets: list[dict]


@dataclass
class WebhookPlan:
    exercise_id: int
    day: date
    name: str
    duration_min: float | None
    kcal_before: float
    items: list[WebhookItem]
    kcal_after: float | None = None


def webhook_movement(db: Session, name: str) -> Movement | None:
    key = (name or "").strip().lower()
    zh = WEBHOOK_NAMES.get(key)
    if zh:
        m = find_movement(db, zh)
        if m is not None:
            return m
    if not key:
        return None
    return db.scalars(select(Movement).where(func.lower(Movement.name_en) == key)
                      .order_by(Movement.active.desc(), Movement.id)).first()


def convert_webhooks(db: Session, *, apply: bool = False) -> list[WebhookPlan]:
    """把还没有按组记录的 openGym 训练（workout_json 里有动作和各组）转成按组记录的训练。
    热量按现在的算法和当时的总时长重新计算；原来的内容存进计算明细的 original（rollback 可以撤销）。
    有动作匹配不上时不写入任何数据。apply=False 时只预览。"""
    plans: list[WebhookPlan] = []
    for ex in db.scalars(select(Exercise).where(Exercise.source == "opengym").order_by(Exercise.local_date, Exercise.id)):
        if ex.entries:
            continue
        try:
            data = json.loads(ex.workout_json or "{}")
        except ValueError:
            continue
        items = [WebhookItem(str(it.get("name") or ""), webhook_movement(db, str(it.get("name") or "")),
                             [s for s in (it.get("sets") or []) if s.get("reps")])
                 for it in (data.get("exercises") or [])]
        items = [it for it in items if it.sets]
        if items:
            plans.append(WebhookPlan(ex.id, ex.local_date, ex.name, ex.duration_min, ex.kcal, items))
    if not apply or any(it.movement is None for p in plans for it in p.items):
        return plans

    for plan in plans:
        ex = db.get(Exercise, plan.exercise_id)
        original = {"source": ex.source, "origin": ex.origin, "name": ex.name, "method": ex.method,
                    "breakdown_json": ex.breakdown_json, "sets": ex.sets, "reps": ex.reps, "volume": ex.volume,
                    "kcal": ex.kcal, "kcal_net": ex.kcal_net}
        ex.source, ex.origin = ws.SOURCE, ORIGIN
        ex.breakdown_json = json.dumps({"duration_given": ex.duration_min is not None, "name_given": True,
                                        "original": original}, ensure_ascii=False)
        ex.entries[:] = []
        db.flush()
        for i, it in enumerate(plan.items):
            m = it.movement
            entry = WorkoutEntry(movement_id=m.id, sort=i, movement_name=m.name, log_type=m.log_type,
                                 intensity=m.intensity, per_side=m.per_side, note="")
            entry.movement = m
            entry.sets = [WorkoutSet(sort=n, weight_kg=float(s.get("weight") or 0), reps=int(s["reps"]))
                          for n, s in enumerate(it.sets)]
            ex.entries.append(entry)
            m.use_count += 1
            used_at = datetime.combine(plan.day, time(12))
            if m.last_used_at is None or m.last_used_at < used_at:
                m.last_used_at = used_at
        db.flush()
        ws.recalc(db, ex)
        plan.kcal_after = ex.kcal
    db.commit()
    return plans
