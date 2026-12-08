"""训练日模板：一组按顺序排列的动作（如"胸部日"）。

- 存动作、顺序和每个动作的计划组。选训练日时各组优先带入这个动作上次的记录，从没练过的才用计划
  （见 workouts.drafts_for_training_day）。
- 名称不允许重复：新建时重名自动加序号，编辑时改成已有的名称报错（与食物库、动作库一致）。
- 停用的动作在导入时跳过并提示；删除动作（只有没用过的自建动作能删）会同时从训练日里去掉。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.matching import norm_name
from app.models import Exercise, Movement, TrainingDay, TrainingDayItem, WorkoutEntry
from app.services import workouts as ws
from app.timeutil import md_text

MAX_NAME = 40
MAX_ITEMS = 30


class TrainingDayError(ValueError):
    """可以直接显示给用户的错误。"""


def all_days(db: Session) -> list[TrainingDay]:
    return list(db.scalars(select(TrainingDay).order_by(TrainingDay.sort, TrainingDay.id)))


def find_same(db: Session, name: str, exclude_id: int | None = None) -> TrainingDay | None:
    stmt = select(TrainingDay).where(TrainingDay.name_norm == norm_name(name))
    if exclude_id is not None:
        stmt = stmt.where(TrainingDay.id != exclude_id)
    return db.scalars(stmt).first()


def unique_name(db: Session, name: str) -> str:
    if find_same(db, name) is None:
        return name
    n = 2
    while find_same(db, f"{name} {n}") is not None:
        n += 1
    return f"{name} {n}"


@dataclass
class DayData:
    name: str
    note: str = ""
    movement_ids: list[int] = field(default_factory=list)
    sets: dict[int, list[dict]] = field(default_factory=dict)     # 动作 id → 计划的各组（表单格式）

    def validate(self) -> None:
        self.name = self.name.strip()
        if not self.name:
            raise TrainingDayError("请填写训练日名称")
        if len(self.name) > MAX_NAME:
            raise TrainingDayError(f"名称不能超过 {MAX_NAME} 个字")
        self.movement_ids = list(dict.fromkeys(self.movement_ids))[:MAX_ITEMS]
        if not self.movement_ids:
            raise TrainingDayError("请至少添加一个动作")


def clean_sets(movement: Movement, rows: list[dict]) -> list[dict]:
    """校验计划的各组（规则与记录训练相同），去掉空行；可以一组都不填。"""
    rows = [{k: str(r.get(k) or "").strip() for k in ws.SET_FIELDS} for r in rows[:ws.MAX_SETS]]
    rows = [r | {"kind": "warmup" if r["kind"] == "warmup" else "work"} for r in rows if not ws._blank(r)]
    if rows:
        draft = ws.DraftEntry(key="", movement_id=movement.id, name=movement.name, name_en=movement.name_en,
                              body_part=movement.body_part, log_type=movement.log_type, intensity=movement.intensity,
                              per_side=movement.per_side, met=movement.met, sets=rows)
        try:
            ws.validate_entry(draft)
        except ws.WorkoutError as exc:
            raise TrainingDayError(str(exc)) from None
    return rows


def _set_items(db: Session, day: TrainingDay, movement_ids: list[int], sets: dict[int, list[dict]]) -> None:
    found = {m.id: m for m in db.scalars(select(Movement).where(Movement.id.in_(movement_ids)))}
    items = []
    for i, m in enumerate(x for x in movement_ids if x in found):
        rows = clean_sets(found[m], sets.get(m, []))
        items.append(TrainingDayItem(movement_id=m, sort=i, sets_json=json.dumps(rows, ensure_ascii=False)))
    day.items[:] = items
    if not day.items:
        raise TrainingDayError("请至少添加一个动作")


def create_day(db: Session, data: DayData) -> TrainingDay:
    data.validate()
    sort = (db.scalar(select(func.max(TrainingDay.sort))) or 0) + 1
    name = unique_name(db, data.name)
    day = TrainingDay(name=name, name_norm=norm_name(name), note=data.note.strip()[:500], sort=sort)
    db.add(day)
    _set_items(db, day, data.movement_ids, data.sets)
    db.commit()
    return day


def update_day(db: Session, day: TrainingDay, data: DayData) -> None:
    data.validate()
    other = find_same(db, data.name, exclude_id=day.id)
    if other is not None:
        raise TrainingDayError(f"已有训练日「{other.name}」，换一个名称。")
    day.name, day.name_norm, day.note = data.name, norm_name(data.name), data.note.strip()[:500]
    _set_items(db, day, data.movement_ids, data.sets)
    db.commit()


def delete_day(db: Session, day: TrainingDay) -> None:
    db.delete(day)
    db.commit()


def move_day(db: Session, day: TrainingDay, offset: int) -> None:
    """在列表里上移（-1）或下移（+1）。"""
    days = all_days(db)
    i = days.index(day)
    j = i + offset
    if 0 <= j < len(days):
        days[i], days[j] = days[j], days[i]
    for n, d in enumerate(days, start=1):
        d.sort = n
    db.commit()


def reorder_days(db: Session, ids: list[int]) -> list[TrainingDay]:
    """按提交的顺序重写全部训练日的 sort；ids 必须正好包含全部训练日，无遗漏、无多余、无重复。"""
    days = all_days(db)
    by_id = {d.id: d for d in days}
    if len(ids) != len(days) or len(set(ids)) != len(ids) or set(ids) != set(by_id):
        raise TrainingDayError("训练日列表已变化，请刷新页面后重试")
    ordered = [by_id[i] for i in ids]
    for n, d in enumerate(ordered, start=1):
        d.sort = n
    db.commit()
    return ordered


def copy_day(db: Session, day: TrainingDay) -> TrainingDay:
    """复制训练日：名称加「（副本）」（重名加序号），复制备注、动作顺序和计划组，排在原训练日后面。"""
    days = all_days(db)
    idx = next((i for i, d in enumerate(days) if d.id == day.id), len(days) - 1)
    base = f"{day.name[:MAX_NAME - 4]}（副本）"
    name = unique_name(db, base)
    cloned = TrainingDay(name=name, name_norm=norm_name(name), note=day.note, sort=0)
    cloned.items = [
        TrainingDayItem(movement_id=item.movement_id, sort=i, sets_json=item.sets_json)
        for i, item in enumerate(day.items)
    ]
    db.add(cloned)
    days.insert(idx + 1, cloned)
    for n, d in enumerate(days, start=1):
        d.sort = n
    db.commit()
    return cloned


def day_name_for(workout_name: str) -> str:
    """"胸部训练" → "胸部日"；其他名称原样加"日"之外不改。"""
    name = workout_name.strip()
    if name.endswith("训练") and len(name) > 2:
        return name[:-2] + "日"
    return name[:MAX_NAME]


def create_from_workout(db: Session, exercise: Exercise) -> TrainingDay:
    """"存为训练日"：取这次训练的动作、顺序和各组（作为计划）。"""
    ids, sets = [], {}
    for e in exercise.entries:
        if e.movement_id and e.movement_id not in sets:
            ids.append(e.movement_id)
            sets[e.movement_id] = [ws._set_dict(s) for s in e.sets]
    if not ids:
        raise TrainingDayError("这次训练没有可用的动作")
    return create_day(db, DayData(name=day_name_for(exercise.name), movement_ids=ids, sets=sets,
                                  note=f"由 {md_text(exercise.local_date)} 的训练建立"))


def seed_from_history(db: Session) -> list[TrainingDay]:
    """还没有任何训练日时，按训练历史预建：名称形如"胸部训练"、出现至少 2 次的，取最近一次的动作和顺序。
    与迁移 0014 的规则相同（历史训练在迁移之后才转换时，由转换脚本调用）。"""
    if db.scalar(select(func.count(TrainingDay.id))):
        return []
    rows = db.execute(select(Exercise.id, Exercise.name).where(Exercise.source == "workout")
                      .order_by(Exercise.local_date.desc(), Exercise.id.desc())).all()
    latest: dict[str, int] = {}
    counts: dict[str, int] = {}
    for ex_id, name in rows:
        name = (name or "").strip()
        if not name.endswith("训练") or len(name) <= 2:
            continue
        counts[name] = counts.get(name, 0) + 1
        latest.setdefault(name, ex_id)
    order = {"胸部日": 0, "背部日": 1, "腿部日": 2}
    plans = []
    for name, ex_id in latest.items():
        if counts[name] < 2:
            continue
        entries = list(db.scalars(select(WorkoutEntry).join(Movement, Movement.id == WorkoutEntry.movement_id)
                                  .where(WorkoutEntry.exercise_id == ex_id, Movement.active.is_(True))
                                  .order_by(WorkoutEntry.sort, WorkoutEntry.id)))
        ids: dict[int, list[dict]] = {}
        for e in entries:
            ids.setdefault(e.movement_id, [ws._set_dict(s) for s in e.sets])
        if ids:
            plans.append((day_name_for(name), ids))
    plans.sort(key=lambda p: (order.get(p[0], 9), p[0]))
    created = []
    for i, (name, ids) in enumerate(plans, start=1):
        day = TrainingDay(name=name, name_norm=norm_name(name), note="按训练历史自动建立", sort=i)
        day.items = [TrainingDayItem(movement_id=m, sort=n, sets_json=json.dumps(rows, ensure_ascii=False))
                     for n, (m, rows) in enumerate(ids.items())]
        db.add(day)
        created.append(day)
    db.commit()
    return created


def set_count(item: TrainingDayItem) -> int:
    """训练日列表里每个动作的计划组数（去掉空行）。"""
    return sum(1 for r in item.planned if not ws._blank(r))


def plan_summary(item: TrainingDayItem) -> str:
    """训练日列表里每个动作的计划，如"3 组 · 40kg×10、40kg×10、40kg×8"。"""
    rows = [r for r in item.planned if not ws._blank(r)]
    if not rows or item.movement is None:
        return ""
    return f"{len(rows)} 组 · " + ws.rows_summary(item.movement.log_type, rows)


def last_used(db: Session, day: TrainingDay) -> str:
    """训练日列表里显示：名称相同的训练最近一次是哪天（按"胸部日" ↔ "胸部训练"对应）。"""
    base = day.name[:-1] if day.name.endswith("日") else day.name
    found = db.scalar(select(func.max(Exercise.local_date)).where(
        Exercise.source == "workout", Exercise.name.in_([base + "训练", day.name])))
    return md_text(found) if found else ""
