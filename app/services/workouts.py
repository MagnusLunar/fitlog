"""按动作和组记录的训练：表单草稿、校验、保存、重算、"上次"的参考。

一次训练存为一条运动记录（Exercise.source = "workout"），动作和组存在 workout_entries / workout_sets。
热量算法见 core/workout.py。从历史数据转换来的训练（method = "frozen"）保留当时的热量，
编辑保存后才按新算法重算。
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import zip_longest

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store
from app.core.workout import EntryIn, SessionResult, SetIn, WorkoutParams, compute_session, time_parts
from app.models import Exercise, Movement, WorkoutEntry, WorkoutSet
from app.services import movements as mv
from app.services import weight as weight_service
from app.settings_store import ExerciseSettings
from app.timeutil import md_text, today_local

SOURCE = "workout"
FROZEN = "frozen"          # 转换来的历史训练：热量沿用当时的计算
MAX_ENTRIES = 30
MAX_SETS = 30


class WorkoutError(ValueError):
    """可以直接显示给用户的错误。"""


def params(db: Session) -> WorkoutParams:
    s = settings_store.load(db, ExerciseSettings)
    return WorkoutParams(rep_seconds=s.rep_seconds, rest_major=s.rest_major, rest_compound=s.rest_compound,
                         rest_other=s.rest_other, adjust_rpe=s.adjust_strength,
                         default_cardio_met=s.default_cardio_met)


def body_weight(db: Session, day: date) -> float | None:
    row = weight_service.latest(db, on_or_before=day) or weight_service.latest(db)
    return row.weight_kg if row else None


# ---------- 表单草稿（新建、编辑、出错后回填都用它渲染） ----------

SET_FIELDS = ("w", "r", "s", "m", "d", "v", "i", "rpe", "kind")
VALUE_FIELDS = ("w", "r", "s", "m", "d", "v", "i")     # 打勾模式下可以有占位值（上次的值）的格子


@dataclass
class DraftEntry:
    key: str
    movement_id: int | None
    name: str
    name_en: str
    body_part: str
    log_type: str
    intensity: str
    per_side: bool
    met: float | None
    note: str = ""
    sets: list[dict] = field(default_factory=list)     # 每组：SET_FIELDS → 字符串
    last: str = ""                                       # "上次"的摘要
    prev: list[str] = field(default_factory=list)        # 上次每一组的文字（组表格的"上次"列）
    kcal: float | None = None
    minutes: float | None = None
    missing: bool = False                                # 导入训练日时既没有上次记录也没有计划：要用户补


def new_key() -> str:
    return "e" + secrets.token_hex(4)


def _fmt(value) -> str:
    if value is None:
        return ""
    return f"{value:g}" if isinstance(value, float) else str(value)


def _set_dict(s: WorkoutSet | None) -> dict:
    if s is None:
        return {k: "" for k in SET_FIELDS} | {"kind": "work"}
    return {"w": _fmt(s.weight_kg), "r": _fmt(s.reps), "s": _fmt(s.seconds), "m": _fmt(s.minutes),
            "d": _fmt(s.distance_km), "v": _fmt(s.speed_kmh), "i": _fmt(s.incline), "rpe": _fmt(s.rpe),
            "kind": "warmup" if s.warmup else "work"}


def _last_entry(db: Session, movement_id: int, exclude_exercise_id: int | None = None,
                on_or_before: date | None = None) -> WorkoutEntry | None:
    stmt = (select(WorkoutEntry).join(Exercise).where(WorkoutEntry.movement_id == movement_id)
            .order_by(Exercise.local_date.desc(), Exercise.id.desc(), WorkoutEntry.sort.desc()))
    if exclude_exercise_id is not None:
        stmt = stmt.where(Exercise.id != exclude_exercise_id)
    if on_or_before is not None:
        stmt = stmt.where(Exercise.local_date <= on_or_before)
    return db.scalars(stmt.limit(1)).first()


def set_summary(entry: WorkoutEntry) -> str:
    """如"7.5kg×10、7.5kg×10、7.5kg×8"；有氧"30 分钟 · 5.5 km/h"。"""
    return rows_summary(entry.log_type, [_set_dict(s) for s in entry.sets])


def _nz(text: str) -> str:
    """表单格式的数字：空或 0 当作没填。"""
    return "" if text in ("", "0") else text


def rows_summary(log_type: str, rows: list[dict]) -> str:
    """表单格式的各组（训练日的计划也是这个格式）→ 摘要；空行跳过。"""
    parts = []
    for row in rows:
        if _blank(row):
            continue
        g = {k: str(row.get(k) or "") for k in SET_FIELDS}
        if log_type == "cardio":
            text = f"{g['m']} 分钟" + (f" · {g['v']} km/h" if _nz(g["v"]) else "") \
                + (f" · 坡度 {g['i']}%" if _nz(g["i"]) else "") + (f" · {g['d']} km" if _nz(g["d"]) else "")
        elif log_type == "time":
            text = f"{g['s']}秒" + (f"（{g['w']}kg）" if _nz(g["w"]) else "")
        elif log_type == "bodyweight_reps":
            text = (f"+{g['w']}kg×" if _nz(g["w"]) else "自重×") + g["r"]
        else:
            text = f"{g['w']}kg×{g['r']}"
        parts.append(("热身 " if g["kind"] == "warmup" else "") + text)
    return "、".join(parts)


def prev_cells(log_type: str, rows: list[dict]) -> list[str]:
    """上次的各组 → 每组一段文字，按组号对应组表格的"上次"列；空行给空字符串。"""
    return [rows_summary(log_type, [row]) for row in rows]


def last_summary(db: Session, movement_id: int, exclude_exercise_id: int | None = None,
                 on_or_before: date | None = None) -> tuple[str, list[dict]]:
    """这个动作上一次的记录：(摘要, 各组的草稿)。没有记录时 ("", [])。编辑旧训练时只看那天及以前的。"""
    entry = _last_entry(db, movement_id, exclude_exercise_id, on_or_before)
    if entry is None:
        return "", []
    day = entry.exercise.local_date
    return f"上次 {md_text(day)}：{set_summary(entry)}", [_set_dict(s) for s in entry.sets]


def draft_for_movement(db: Session, movement: Movement) -> DraftEntry:
    """新加一个动作：带入上次的各组（没有记录时给一组空行）。"""
    last, sets = last_summary(db, movement.id)
    return DraftEntry(key=new_key(), movement_id=movement.id, name=movement.name, name_en=movement.name_en,
                      body_part=movement.body_part, log_type=movement.log_type, intensity=movement.intensity,
                      per_side=movement.per_side, met=movement.met, sets=sets or [_set_dict(None)], last=last,
                      prev=prev_cells(movement.log_type, sets))


def drafts_from_exercise(db: Session, exercise: Exercise) -> list[DraftEntry]:
    drafts = []
    for e in exercise.entries:
        m = e.movement
        last, last_rows = last_summary(db, e.movement_id, exercise.id, exercise.local_date) if e.movement_id else ("", [])
        drafts.append(DraftEntry(
            key=new_key(), movement_id=e.movement_id, name=e.movement_name, name_en=m.name_en if m else "",
            body_part=m.body_part if m else "", log_type=e.log_type, intensity=e.intensity, per_side=e.per_side,
            met=m.met if m else (e.met if e.log_type == "cardio" else None), note=e.note,
            sets=[_set_dict(s) for s in e.sets] or [_set_dict(None)], last=last, kcal=e.kcal, minutes=e.minutes,
            prev=prev_cells(e.log_type, last_rows),
        ))
    return drafts


def drafts_for_training_day(db: Session, day, existing_ids: set[int] | None = None) -> tuple[list[DraftEntry], list[str]]:
    """选训练日：按顺序为每个动作生成草稿。各组优先带入这个动作上次的记录；从没练过的用训练日里的计划；
    两样都没有的给一组空行并标记 missing（要用户补）。停用的、已在表单里的动作跳过；返回 (草稿, 跳过的说明)。"""
    existing_ids = set(existing_ids or ())
    drafts, skipped = [], []
    for item in day.items:
        m = item.movement
        if m is None:
            continue
        if not m.active:
            skipped.append(f"「{m.name}」已停用")
            continue
        if m.id in existing_ids:
            skipped.append(f"「{m.name}」已在本次训练里")
            continue
        existing_ids.add(m.id)
        d = draft_for_movement(db, m)
        if not d.last:
            plan = [r for r in item.planned if not _blank(r)]
            if plan:
                d.sets = [{k: str(r.get(k) or "") for k in SET_FIELDS} | {"kind": r.get("kind") or "work"} for r in plan]
                d.last = "按训练日计划：" + rows_summary(m.log_type, plan)
            else:
                d.missing = True
        drafts.append(d)
    return drafts, skipped


def workout_name_for_day(day_name: str) -> str:
    """训练日"胸部日" → 训练名称"胸部训练"（与历史记录的叫法一致）。"""
    return day_name[:-1] + "训练" if day_name.endswith("日") and len(day_name) > 1 else day_name


@dataclass
class WorkoutForm:
    day: str = ""
    duration: str = ""
    name: str = ""
    entries: list[DraftEntry] = field(default_factory=list)
    # 任务 058：记录训练页的「每组打 ✓」模式——只保存打了勾的组；timer_minutes 是页面自动计时的分钟数
    ticks: bool = False
    timer_minutes: str = ""


def as_placeholders(drafts: list[DraftEntry]) -> list[DraftEntry]:
    """新建训练时，带出来的各组（上次的记录或训练日计划）不直接填进输入框，改成灰色占位值：
    点 ✓ 时空着的格子才用占位值填上。组的类型和 RPE 照旧带入。"""
    for d in drafts:
        for row in d.sets:
            row["ph"] = {k: row[k] for k in VALUE_FIELDS if row.get(k)}
            for k in VALUE_FIELDS:
                row[k] = ""
            row["done"] = ""
    return drafts


def _parse_ph(text: str) -> dict:
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(v)[:20] for k, v in data.items() if k in VALUE_FIELDS and v not in (None, "")}


def form_from_exercise(db: Session, exercise: Exercise) -> WorkoutForm:
    duration = _fmt(exercise.duration_min) if exercise.breakdown.get("duration_given") else ""
    entries = drafts_from_exercise(db, exercise)
    for d in entries:
        for row in d.sets:          # 编辑已保存的训练：已有的组都是完成状态
            row["done"], row["ph"] = "1", {}
    return WorkoutForm(day=exercise.local_date.isoformat(), duration=duration,
                       name=exercise.name if exercise.breakdown.get("name_given") else "",
                       entries=entries, ticks=True)


def form_from_post(db: Session, form) -> WorkoutForm:
    """把提交的表单还原成草稿（出错时原样回填；预览时用来计算）。"""
    wf = WorkoutForm(day=str(form.get("date") or "").strip(),
                     duration=str(form.get("duration") or "").strip(), name=str(form.get("name") or "").strip()[:120],
                     ticks=str(form.get("ticks") or "") == "1",
                     timer_minutes=str(form.get("timer_minutes") or "").strip()[:10])
    for key in form.getlist("entry")[:MAX_ENTRIES]:
        key = str(key)
        raw_id = str(form.get(f"{key}_movement") or "")
        movement = db.get(Movement, int(raw_id)) if raw_id.isdigit() else None
        if movement is None:
            continue
        fields = SET_FIELDS + (("done", "ph") if wf.ticks else ())
        columns = [form.getlist(f"{key}_{f}") for f in fields]
        sets = [dict(zip(fields, (str(v or "").strip() for v in row))) for row in zip_longest(*columns)][:MAX_SETS]
        if wf.ticks:
            for row in sets:
                row["done"] = "1" if row.get("done") == "1" else ""
                row["ph"] = _parse_ph(row.get("ph", ""))
        last, last_rows = last_summary(db, movement.id)
        wf.entries.append(DraftEntry(
            key=key, movement_id=movement.id, name=movement.name, name_en=movement.name_en,
            body_part=movement.body_part, log_type=movement.log_type, intensity=movement.intensity,
            per_side=movement.per_side, met=movement.met, note=str(form.get(f"{key}_note") or "").strip()[:500],
            sets=sets, last=last, prev=prev_cells(movement.log_type, last_rows),
        ))
    return wf


# ---------- 校验 ----------

def _num(text: str, label: str, lo: float, hi: float, *, required: bool = False, integer: bool = False) -> float | None:
    text = (text or "").replace("，", ".").replace(",", ".").strip()
    if not text:
        if required:
            raise WorkoutError(f"请填写{label}")
        return None
    try:
        value = float(text)
    except ValueError:
        raise WorkoutError(f"{label}必须是数字") from None
    if integer and value != int(value):
        raise WorkoutError(f"{label}必须是整数")
    if not (lo <= value <= hi):
        raise WorkoutError(f"{label}必须在 {lo:g} 到 {hi:g} 之间")
    return int(value) if integer else value


def _blank(row: dict) -> bool:
    return not any(row.get(k) for k in SET_FIELDS if k != "kind")


def _ticked(d: DraftEntry) -> bool:
    return any(row.get("done") == "1" for row in d.sets)


def validate_entry(d: DraftEntry, *, lenient: bool = False, ticks: bool = False) -> EntryIn:
    """草稿 → 计算用的输入。lenient=True（预览）时跳过填错的组，不报错。ticks=True 时只算打了 ✓ 的组。"""
    sets: list[SetIn] = []
    for n, row in enumerate(d.sets, start=1):
        if ticks and row.get("done") != "1":
            continue
        if _blank(row):
            continue
        label = f"「{d.name}」第 {n} 组的"
        try:
            s = SetIn(warmup=row.get("kind") == "warmup",
                      rpe=_num(row.get("rpe", ""), label + "RPE", 1, 10))
            if d.log_type == "weight_reps":
                s.weight_kg = _num(row.get("w", ""), label + "重量", 0, 1000, required=True)
                s.reps = _num(row.get("r", ""), label + "次数", 1, 1000, required=True, integer=True)
            elif d.log_type == "bodyweight_reps":
                s.weight_kg = _num(row.get("w", ""), label + "额外负重", -200, 500) or 0.0
                s.reps = _num(row.get("r", ""), label + "次数", 1, 1000, required=True, integer=True)
            elif d.log_type == "time":
                s.seconds = _num(row.get("s", ""), label + "秒数", 1, 36000, required=True)
                s.weight_kg = _num(row.get("w", ""), label + "负重", 0, 1000)
            else:
                s.minutes = _num(row.get("m", ""), label + "时长", 0.5, 1440, required=True)
                s.distance_km = _num(row.get("d", ""), label + "距离", 0, 500)
                s.speed_kmh = _num(row.get("v", ""), label + "速度", 0.5, 80)
                s.incline = _num(row.get("i", ""), label + "坡度", 0, 30)
        except WorkoutError:
            if lenient:
                continue
            raise
        sets.append(s)
    if not sets and not lenient:
        raise WorkoutError(f"「{d.name}」至少要填一组")
    return EntryIn(name=d.name, log_type=d.log_type, intensity=d.intensity, per_side=d.per_side,
                   met=d.met, name_en=d.name_en, sets=sets)


def preview(db: Session, wf: WorkoutForm) -> SessionResult:
    day = _parse_day(wf.day, lenient=True)
    entries = [validate_entry(d, lenient=True, ticks=wf.ticks) for d in wf.entries]
    try:
        duration = _num(wf.duration, "总时长", 1, 600)
    except WorkoutError:
        duration = None
    return compute_session(entries, body_weight(db, day), params(db), duration)


def unticked_filled(wf: WorkoutForm) -> int:
    """打勾模式下「填了值但没打 ✓」的组数（保存前提醒用；服务端只用于测试和报告）。"""
    if not wf.ticks:
        return 0
    return sum(1 for d in wf.entries for row in d.sets if row.get("done") != "1" and not _blank(row))


def timer_duration(wf: WorkoutForm) -> float | None:
    """没手动填时长时，用页面自动计时的分钟数（四舍五入，最少 1 分钟，最多 600）。"""
    text = (wf.timer_minutes or "").strip()
    try:
        value = float(text)
    except ValueError:
        return None
    if not (value > 0):
        return None
    return float(min(600, max(1, round(value))))


def _parse_day(text: str, *, lenient: bool = False) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        if lenient:
            return today_local()
        raise WorkoutError("请选择日期") from None
    if day > today_local() and not lenient:
        raise WorkoutError("不能记录未来的日期")
    return day


# ---------- 保存与计算 ----------

def auto_name(entries: list[WorkoutEntry | DraftEntry]) -> str:
    """没填名称时：力量部分按部位，如"胸、肩训练"；只有有氧时用第一个动作名。"""
    parts: list[str] = []
    for e in entries:
        part = e.movement.body_part if isinstance(e, WorkoutEntry) and e.movement else getattr(e, "body_part", "")
        if part and part != "有氧" and part not in parts:
            parts.append(part)
    if parts:
        return "、".join(parts[:3]) + "训练"
    first = entries[0]
    return first.movement_name if isinstance(first, WorkoutEntry) else first.name


def _entry_input(e: WorkoutEntry) -> EntryIn:
    m = e.movement
    return EntryIn(
        name=e.movement_name, log_type=e.log_type, intensity=e.intensity, per_side=e.per_side,
        met=m.met if m else None,
        name_en=m.name_en if m else "",
        sets=[SetIn(weight_kg=s.weight_kg, reps=s.reps, seconds=s.seconds, minutes=s.minutes,
                    distance_km=s.distance_km, speed_kmh=s.speed_kmh, incline=s.incline, rpe=s.rpe,
                    warmup=s.warmup) for s in e.sets],
    )


def apply_result(exercise: Exercise, result: SessionResult, *, frozen_kcal: tuple[float, float | None] | None = None) -> None:
    """把计算结果写回训练和每个动作。frozen_kcal=(kcal, kcal_net) 时整次热量沿用它，各动作按估算比例分摊。"""
    factor = 1.0
    if frozen_kcal is not None and result.kcal > 0:
        factor = frozen_kcal[0] / result.kcal
    for e, r in zip(exercise.entries, result.entries):
        e.met, e.minutes, e.kcal, e.volume_kg = r.met, r.minutes, r.kcal * factor, r.volume_kg
    breakdown = exercise.breakdown
    breakdown.update({
        "workout": result.to_dict(),
        "parts": [{"category": r.category, "kcal": r.kcal * factor} for r in result.entries],
        "notes": list(result.notes),
    })
    if frozen_kcal is not None:
        exercise.kcal, exercise.kcal_net = frozen_kcal
        exercise.method = FROZEN
        breakdown["notes"].append(f"这次训练是从历史记录转换来的，整次热量沿用当时的计算（{frozen_kcal[0]:.0f} kcal），"
                                  "各动作按估算比例分摊。编辑保存后会按新算法重新计算。")
    else:
        exercise.kcal, exercise.kcal_net = result.kcal, result.kcal_net
        exercise.method = "met"
        if not breakdown.get("duration_given"):
            exercise.duration_min = round(result.minutes, 1) if result.minutes else None
    exercise.is_estimate = True
    exercise.weight_kg_used = result.weight_kg
    exercise.sets, exercise.reps, exercise.volume = result.work_sets, result.reps, round(result.volume_kg, 1)
    exercise.breakdown_json = json.dumps(breakdown, ensure_ascii=False)


def recalc(db: Session, exercise: Exercise) -> None:
    duration = exercise.duration_min if exercise.breakdown.get("duration_given") else None
    result = compute_session([_entry_input(e) for e in exercise.entries], body_weight(db, exercise.local_date),
                             params(db), duration)
    apply_result(exercise, result)


def recalc_all(db: Session) -> int:
    """按当前参数重算所有按组记录的训练（转换来的历史训练保持当时的热量）。"""
    count = 0
    for exercise in db.scalars(select(Exercise).where(Exercise.source == SOURCE, Exercise.method != FROZEN)):
        recalc(db, exercise)
        count += 1
    db.commit()
    return count


@dataclass
class FrozenRecalc:
    exercise_id: int
    day: date
    name: str
    minutes: float | None
    old_kcal: float
    new_kcal: float


def recalc_frozen(db: Session, *, apply: bool = False) -> list[FrozenRecalc]:
    """把从历史记录转换来的训练（method = frozen，热量沿用当时的计算）全部按现在的算法重算。
    用填写的总时长、现在的组间休息和密度修正；重算后和自己记录的训练一样，参数变化时会跟着重算。
    apply=False 时只算出结果，不写入。"""
    rows = []
    for exercise in db.scalars(select(Exercise).where(Exercise.source == SOURCE, Exercise.method == FROZEN)
                               .order_by(Exercise.local_date, Exercise.id)):
        old = exercise.kcal
        recalc(db, exercise)
        rows.append(FrozenRecalc(exercise.id, exercise.local_date, exercise.name, exercise.duration_min, old,
                                 exercise.kcal))
    if apply:
        db.commit()
    else:
        db.rollback()
    return rows


def save_workout(db: Session, wf: WorkoutForm, exercise: Exercise | None = None) -> Exercise:
    day = _parse_day(wf.day)
    duration = _num(wf.duration, "总时长", 1, 600)
    if duration is None and wf.ticks:
        duration = timer_duration(wf)
    if not wf.entries:
        raise WorkoutError("请至少添加一个动作")
    if wf.ticks:
        # 只保存打了 ✓ 的组；一组都没打勾的动作整个不存
        ticked = [d for d in wf.entries if _ticked(d)]
        if not ticked:
            raise WorkoutError("还没有完成的组：每做完一组点一下右边的 ✓")
        wf = replace(wf, entries=ticked)
    inputs = [validate_entry(d, ticks=wf.ticks) for d in wf.entries]
    movements = {m.id: m for m in db.scalars(select(Movement).where(
        Movement.id.in_([d.movement_id for d in wf.entries if d.movement_id])))}

    new = exercise is None
    if new:
        exercise = Exercise(source=SOURCE, origin="", activity_key="", name="训练")
        db.add(exercise)
    # 不再填开始时间：以前填过的保留（编辑时不动），新记录没有
    exercise.local_date = day
    exercise.duration_min = duration
    breakdown = {"duration_given": duration is not None, "name_given": bool(wf.name)}
    if exercise.breakdown.get("original"):
        breakdown["original"] = exercise.breakdown["original"]
    exercise.breakdown_json = json.dumps(breakdown, ensure_ascii=False)
    exercise.entries[:] = []
    db.flush()
    for i, (d, entry_in) in enumerate(zip(wf.entries, inputs)):
        entry = WorkoutEntry(movement_id=d.movement_id, sort=i, movement_name=d.name, log_type=d.log_type,
                             intensity=d.intensity, per_side=d.per_side, note=d.note)
        entry.movement = movements.get(d.movement_id)
        entry.sets = [WorkoutSet(sort=n, weight_kg=s.weight_kg, reps=s.reps, seconds=s.seconds, minutes=s.minutes,
                                 distance_km=s.distance_km, speed_kmh=s.speed_kmh, incline=s.incline, rpe=s.rpe,
                                 warmup=s.warmup) for n, s in enumerate(entry_in.sets)]
        exercise.entries.append(entry)
    exercise.name = (wf.name or auto_name(wf.entries))[:120]
    result = compute_session(inputs, body_weight(db, day), params(db), duration)
    apply_result(exercise, result)
    if new:
        for m in movements.values():
            mv.mark_used(m)
    db.commit()
    return exercise


# ---------- 总时长 ----------

def last_duration(db: Session, name: str, before: date | None = None) -> Exercise | None:
    """同名训练（如"腿部训练"）最近一次填了实际总时长的记录。导入训练日时用来提示「上次用时」。"""
    stmt = (select(Exercise).where(Exercise.source == SOURCE, Exercise.name == name,
                                   Exercise.duration_min.is_not(None))
            .order_by(Exercise.local_date.desc(), Exercise.id.desc()))
    if before is not None:
        stmt = stmt.where(Exercise.local_date <= before)
    for exercise in db.scalars(stmt.limit(20)):
        if exercise.breakdown.get("duration_given"):
            return exercise
    return None


def set_duration(db: Session, exercise: Exercise, text: str) -> None:
    """运动页「改时长」：填实际总时长（留空 = 不填、按估算），按新时长重算热量。
    转换来的历史训练改时长后也按新算法重算（和编辑保存一样）。"""
    duration = _num(text, "总时长", 1, 600)
    breakdown = exercise.breakdown
    breakdown["duration_given"] = duration is not None
    exercise.breakdown_json = json.dumps(breakdown, ensure_ascii=False)
    exercise.duration_min = duration
    recalc(db, exercise)
    db.commit()


# ---------- 按历史校准组间休息 ----------

MIN_CALIBRATION_SESSIONS = 3
REST_KEYS = (("rest_major", "大复合"), ("rest_compound", "一般复合 / 器械"), ("rest_other", "其他"))


@dataclass
class Calibration:
    sessions: int
    estimated_avg: float          # 按现在的参数，这些训练平均估算多少分钟
    actual_avg: float             # 实际平均总时长
    factor: float                 # 组间休息整体乘的系数
    current: dict[str, float]
    proposed: dict[str, float]
    error_before: float           # 平均每次相差多少分钟（绝对值）
    error_after: float
    per_set: float                # 实际平均每组多少分钟（力量部分，含休息）
    labels: tuple = REST_KEYS


def _rest_params(base: WorkoutParams, rests: dict[str, float]) -> WorkoutParams:
    return WorkoutParams(rep_seconds=base.rep_seconds, adjust_rpe=base.adjust_rpe,
                         default_cardio_met=base.default_cardio_met, **rests)


def calibrate(db: Session) -> Calibration | None:
    """用填了实际总时长的训练，求组间休息的整体系数，让估算用时最接近实际（最小二乘）：

        实际总时长 − 有氧 − 动作时间 ≈ 系数 × 按现在参数的休息合计

    三档休息按同一个系数缩放（保持大复合 > 一般复合 > 其他的关系），取整到 5 秒。
    少于 3 次可用的训练时返回 None。只给建议，用户点「采用」才保存。"""
    p = params(db)
    rows: list[tuple[list[EntryIn], float, float]] = []      # (动作, 实际总时长, 力量部分实际分钟)
    for exercise in db.scalars(select(Exercise).where(Exercise.source == SOURCE, Exercise.duration_min.is_not(None))):
        if not exercise.breakdown.get("duration_given") or not exercise.entries:
            continue
        inputs = [_entry_input(e) for e in exercise.entries]
        parts = time_parts(inputs, p)
        strength = exercise.duration_min - parts.cardio
        if parts.rest <= 0 or strength <= parts.work:
            continue
        rows.append((inputs, exercise.duration_min, strength))
    if len(rows) < MIN_CALIBRATION_SESSIONS:
        return None

    parts_now = [time_parts(inputs, p) for inputs, _, _ in rows]
    factor = (sum(t.rest * (strength - t.work) for t, (_, _, strength) in zip(parts_now, rows))
              / sum(t.rest ** 2 for t in parts_now))
    current = {key: getattr(p, key) for key, _ in REST_KEYS}
    proposed = {key: float(min(600, max(0, round(value * factor / 5) * 5))) for key, value in current.items()}
    new_params = _rest_params(p, proposed)

    def total(t) -> float:
        return t.work + t.rest + t.cardio

    estimated = [total(t) for t in parts_now]
    after = [total(time_parts(inputs, new_params)) for inputs, _, _ in rows]
    actual = [duration for _, duration, _ in rows]
    n = len(rows)
    return Calibration(
        sessions=n, estimated_avg=sum(estimated) / n, actual_avg=sum(actual) / n, factor=factor,
        current=current, proposed=proposed,
        error_before=sum(abs(e - a) for e, a in zip(estimated, actual)) / n,
        error_after=sum(abs(e - a) for e, a in zip(after, actual)) / n,
        per_set=sum(strength for _, _, strength in rows) / sum(t.sets for t in parts_now),
    )


# ---------- 快速添加：按训练日（计划）一次填入 ----------

@dataclass
class QuickDayResult:
    exercise: Exercise
    skipped: list[str]          # 没加进来的动作及原因


def quick_from_training_day(db: Session, template, day_text: str, duration_text: str = "",
                            name: str = "") -> QuickDayResult:
    """运动页「快速添加 → 训练日」：把训练日里的动作按顺序存成一次训练，各组优先带入每个动作上次的记录，
    从没练过的用训练日里的计划；之后在「编辑训练」里逐组微调。
    有动作既没有上次记录也没有计划时不保存，抛 NeedsInput，由页面转到「记录训练」表单让用户补上。"""
    drafts, skipped = drafts_for_training_day(db, template)
    if not drafts:
        raise WorkoutError(f"「{template.name}」里没有可用的动作。")
    missing = [d.name for d in drafts if d.missing]
    if missing:
        _parse_day(day_text)
        _num(duration_text, "总时长", 1, 600)
        raise NeedsInput(missing)
    wf = WorkoutForm(day=day_text, duration=duration_text, name=(name or workout_name_for_day(template.name))[:120],
                     entries=drafts)
    return QuickDayResult(exercise=save_workout(db, wf), skipped=skipped)


class NeedsInput(Exception):
    """快速添加训练日时，有动作没有可带入的组（从没练过，训练日里也没设计划）。"""

    def __init__(self, names: list[str]):
        super().__init__("、".join(names))
        self.names = names
