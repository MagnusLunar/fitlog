"""AI 训练评估：把 services/progress.py 算好的结果发给 LLM，拿回评估文字和修改建议。

修改建议（四类：热量估算参数、评估阈值、动作属性、训练日）一律先由代码校验，
显示成卡片，用户点「采用」时再按当时的数据校验一次才写入；也可以「忽略」。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store
from app.core import progress as pg
from app.core.matching import norm_name
from app.llm import prompts
from app.llm.client import LLMError, complete_json
from app.llm.schemas import TrainingEvaluationOut, TrainingProposal
from app.llm.tasks import _remember_mode
from app.models import AIReport, Movement, MovementAlias, TrainingDay, TrainingDayItem
from app.services import movements as mv
from app.services import progress as progress_service
from app.services import training_days as td
from app.services import workouts as workout_service
from app.settings_store import ExerciseSettings, LLMSettings, TrainingEvalSettings

log = logging.getLogger(__name__)

KIND = "training"
KIND_LABELS = {"kcal_param": "热量估算参数", "threshold": "评估阈值", "movement": "动作属性", "training_day": "训练日"}


@dataclass(frozen=True)
class Spec:
    label: str
    lo: float
    hi: float
    unit: str = ""
    integer: bool = False


KCAL_PARAMS: dict[str, Spec] = {
    "rep_seconds": Spec("每次动作的秒数", 1, 10, "秒"),
    "rest_major": Spec("组间休息：大复合", 0, 600, "秒", True),
    "rest_compound": Spec("组间休息：一般复合 / 器械", 0, 600, "秒", True),
    "rest_other": Spec("组间休息：其他", 0, 600, "秒", True),
}
THRESHOLDS: dict[str, Spec] = {
    "window_weeks": Spec("评估窗口", 4, 26, "周", True),
    "e1rm_max_reps": Spec("估算 1RM 用的最多次数", 3, 20, "次", True),
    "sets_low": Spec("每周组数下限（大肌群）", 1, 40, "组"),
    "sets_high": Spec("每周组数上限（大肌群）", 4, 60, "组"),
    "plateau_weeks": Spec("停滞判定", 2, 12, "周", True),
    "acwr_high": Spec("ACWR 警戒线", 1.1, 3.0),
    "spike_pct": Spec("肌群组数骤增", 10, 300, "%"),
    "pull_push_min": Spec("拉 ÷ 推 最低比值", 0.3, 2.0),
    "ham_quad_min": Spec("腘绳肌 ÷ 股四头肌 最低比值", 0.2, 2.0),
    "protein_min_per_kg": Spec("蛋白质下限", 0.8, 3.0, "g/kg"),
    "deficit_high": Spec("每日缺口上限", 200, 1500, "kcal"),
    "loss_rate_high": Spec("每周减重上限", 0.2, 2.0, "%"),
}
MOVEMENT_FIELDS = {"intensity": "强度分档", "primary_muscles": "主要肌群", "secondary_muscles": "次要肌群"}
DAY_ACTIONS = {"add": "加入", "remove": "去掉", "replace": "替换"}
MUSCLE_BY_LABEL = {label: code for code, label in pg.MUSCLES.items()}
INTENSITY_BY_LABEL = {label: key for key, (label, _) in mv.INTENSITIES.items()}


class ProposalError(ValueError):
    """建议不能采用的原因，直接显示给用户。"""


def fmt(value: float, spec: Spec | None = None) -> str:
    text = f"{int(round(value))}" if spec and spec.integer else f"{value:g}"
    return text + (f" {spec.unit}" if spec and spec.unit else "")


def muscles_text(codes) -> str:
    return "、".join(pg.MUSCLES[c] for c in codes) or "无"


def _number(text: str, spec: Spec) -> float:
    try:
        value = float(str(text).replace("，", ".").strip())
    except ValueError:
        raise ProposalError(f"「{text}」不是数字") from None
    if not (spec.lo <= value <= spec.hi):
        raise ProposalError(f"{spec.label}必须在 {spec.lo:g} 到 {spec.hi:g} 之间")
    return float(round(value)) if spec.integer else value


def _muscles(text: str) -> tuple[str, ...]:
    codes = []
    for part in str(text).replace("、", ",").replace("，", ",").split(","):
        part = part.strip()
        code = part if part in pg.MUSCLES else MUSCLE_BY_LABEL.get(part)
        if part and code is None:
            raise ProposalError(f"不认识的肌群「{part}」")
        if code and code not in codes:
            codes.append(code)
    return tuple(codes)


def find_movement(db: Session, name: str, *, active_only: bool = False) -> Movement | None:
    key = norm_name(name)
    if not key:
        return None
    stmt = select(Movement).where(Movement.name_norm == key)
    if active_only:
        stmt = stmt.where(Movement.active.is_(True))
    found = db.scalars(stmt.order_by(Movement.active.desc(), Movement.id)).first()
    if found is None:
        alias = select(MovementAlias.movement_id).where(MovementAlias.alias_norm == key)
        stmt = select(Movement).where(Movement.id.in_(alias))
        if active_only:
            stmt = stmt.where(Movement.active.is_(True))
        found = db.scalars(stmt.order_by(Movement.active.desc(), Movement.id)).first()
    return found


def find_day(db: Session, name: str) -> TrainingDay | None:
    return td.find_same(db, name.strip())


def describe(db: Session, p: dict) -> dict:
    """校验一条建议（不写入），返回带显示文字的 dict：title、before、after、error。"""
    out = {**p, "title": "", "before": "", "after": "", "error": ""}
    try:
        kind, target, field_, value = p["kind"], p["target"].strip(), p.get("field", "").strip(), p["value"]
        if kind == "kcal_param":
            spec = KCAL_PARAMS.get(target)
            if spec is None:
                raise ProposalError(f"没有参数「{target}」")
            current = getattr(settings_store.load(db, ExerciseSettings), target)
            out.update(title=spec.label, before=fmt(current, spec), after=fmt(_number(value, spec), spec))
        elif kind == "threshold":
            spec = THRESHOLDS.get(target)
            if spec is None:
                raise ProposalError(f"没有阈值「{target}」")
            current = getattr(settings_store.load(db, TrainingEvalSettings), target)
            out.update(title=spec.label, before=fmt(current, spec), after=fmt(_number(value, spec), spec))
        elif kind == "movement":
            m = find_movement(db, target)
            if m is None:
                raise ProposalError(f"动作库里没有「{target}」")
            if field_ not in MOVEMENT_FIELDS:
                raise ProposalError(f"不能修改动作的「{field_}」")
            out["title"] = f"{m.name} · {MOVEMENT_FIELDS[field_]}"
            if field_ == "intensity":
                new = value.strip() if value.strip() in mv.INTENSITIES else INTENSITY_BY_LABEL.get(value.strip())
                if new is None or new == "cardio":
                    raise ProposalError(f"不认识的强度分档「{value}」")
                if m.log_type == "cardio":
                    raise ProposalError("有氧动作不调整强度分档")
                out.update(before=mv.INTENSITIES[m.intensity][0], after=mv.INTENSITIES[new][0])
            else:
                codes = _muscles(value)
                if field_ == "primary_muscles" and not codes:
                    raise ProposalError("主要肌群不能为空")
                out.update(before=muscles_text(pg.parse_muscles(getattr(m, field_))), after=muscles_text(codes))
        elif kind == "training_day":
            day = find_day(db, target)
            if day is None:
                raise ProposalError(f"没有训练日「{target}」")
            if field_ not in DAY_ACTIONS:
                raise ProposalError(f"不认识的操作「{field_}」")
            names = [i.movement.name for i in day.items]
            out["title"] = f"{day.name} · {DAY_ACTIONS[field_]}动作"
            out["before"] = "、".join(names)
            new_ids = [i.movement_id for i in day.items]
            if field_ in ("add", "replace"):
                new_m = find_movement(db, value, active_only=True)
                if new_m is None:
                    raise ProposalError(f"动作库里没有启用中的「{value}」，可以先到动作库新建")
                if new_m.id in new_ids:
                    raise ProposalError(f"「{day.name}」里已经有「{new_m.name}」")
            if field_ in ("remove", "replace"):
                old_name = (p.get("old_value") or "") if field_ == "replace" else value
                old_m = find_movement(db, old_name)
                if old_m is None or old_m.id not in new_ids:
                    raise ProposalError(f"「{day.name}」里没有「{old_name}」")
            if field_ == "add":
                new_ids.append(new_m.id)
            elif field_ == "remove":
                new_ids.remove(old_m.id)
                if not new_ids:
                    raise ProposalError("训练日至少要保留一个动作")
            else:
                new_ids[new_ids.index(old_m.id)] = new_m.id
            by_id = {m.id: m.name for m in db.scalars(select(Movement).where(Movement.id.in_(new_ids)))}
            out["after"] = "、".join(by_id[i] for i in new_ids)
            out["_ids"] = new_ids
        else:
            raise ProposalError("不认识的建议类型")
        if out["before"] == out["after"]:
            raise ProposalError(f"现在已经是 {out['after']}，不需要修改")
    except ProposalError as exc:
        out["error"] = str(exc)
    except (KeyError, TypeError, AttributeError):
        out["error"] = "建议的格式不对"
    return out


def apply(db: Session, p: dict) -> str:
    """采用一条建议：按当前数据重新校验后写入。返回提示文字。"""
    d = describe(db, p)
    if d["error"]:
        raise ProposalError(d["error"])
    kind, target, field_ = p["kind"], p["target"].strip(), p.get("field", "").strip()
    if kind == "kcal_param":
        s = settings_store.load(db, ExerciseSettings)
        setattr(s, target, _number(p["value"], KCAL_PARAMS[target]))
        settings_store.save(db, s)
        count = workout_service.recalc_all(db)
        return f"已把{d['title']}改为 {d['after']}" + (f"，并重新计算了 {count} 次训练" if count else "")
    if kind == "threshold":
        s = settings_store.load(db, TrainingEvalSettings)
        value = _number(p["value"], THRESHOLDS[target])
        setattr(s, target, int(value) if THRESHOLDS[target].integer else value)
        if s.sets_low >= s.sets_high:
            raise ProposalError("每周组数下限必须小于上限")
        settings_store.save(db, s)
        return f"已把{d['title']}改为 {d['after']}"
    if kind == "movement":
        m = find_movement(db, target)
        if field_ == "intensity":
            value = p["value"].strip()
            m.intensity = value if value in mv.INTENSITIES else INTENSITY_BY_LABEL[value]
        else:
            setattr(m, field_, ",".join(_muscles(p["value"])))
        db.commit()
        if field_ == "intensity":
            workout_service.recalc_all(db)
        return f"已把「{m.name}」的{MOVEMENT_FIELDS[field_]}改为 {d['after']}"
    day = find_day(db, target)
    day.items[:] = [TrainingDayItem(movement_id=mid, sort=i) for i, mid in enumerate(d["_ids"])]
    db.commit()
    return f"已更新训练日「{day.name}」：{d['after']}"


# ---------- 发给 LLM 的数据 ----------

def build_input(db: Session, ev: progress_service.Evaluation) -> dict:
    data = progress_service.to_ai_input(ev)
    ex = settings_store.load(db, ExerciseSettings)
    th = settings_store.load(db, TrainingEvalSettings)
    used = {p.name for p in ev.progress} | set(ev.unlabeled)
    days = td.all_days(db)
    for d in days:
        used |= {i.movement.name for i in d.items}
    movements = list(db.scalars(select(Movement).where(Movement.name.in_(used))))
    data.update({
        "kcal_params": {k: {"label": s.label, "value": getattr(ex, k), "range": [s.lo, s.hi], "unit": s.unit}
                        for k, s in KCAL_PARAMS.items()},
        "thresholds": {k: {"label": s.label, "value": getattr(th, k), "range": [s.lo, s.hi], "unit": s.unit}
                       for k, s in THRESHOLDS.items()},
        "training_days": [{"name": d.name, "movements": [i.movement.name for i in d.items]} for d in days],
        "movement_attributes": [{
            "name": m.name, "body_part": m.body_part, "equipment": m.equipment, "intensity": m.intensity,
            "primary_muscles": list(pg.parse_muscles(m.primary_muscles)),
            "secondary_muscles": list(pg.parse_muscles(m.secondary_muscles)),
        } for m in sorted(movements, key=lambda m: m.name)],
        "muscle_codes": pg.MUSCLES,
    })
    return data


def generate(db: Session, weeks: int | None = None) -> AIReport:
    settings = settings_store.load(db, LLMSettings)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型，请先到设置页填写 Base URL 和模型名。")
    ev = progress_service.evaluate(db, weeks=weeks)
    if not ev.has_data:
        raise LLMError("评估窗口内还没有按组记录的训练")
    payload = json.dumps(build_input(db, ev), ensure_ascii=False, default=str)
    result: TrainingEvaluationOut = complete_json(
        settings, purpose="training_eval", system=prompts.TRAINING_EVAL_SYSTEM, user=payload,
        schema=TrainingEvaluationOut, on_mode_resolved=_remember_mode(db, settings))
    proposals = []
    for raw in result.proposals[:8]:
        item = _proposal_dict(raw)
        item["status"] = "pending"
        proposals.append(item)
    report = AIReport(kind=KIND, period_start=ev.start, period_end=ev.end, model=settings.model, input_json=payload,
                      output_md=result.report_md.strip(), extra_json=json.dumps({"proposals": proposals}, ensure_ascii=False))
    db.add(report)
    db.commit()
    log.info("已生成训练评估 period=%s~%s model=%s 建议 %d 条", ev.start, ev.end, settings.model, len(proposals))
    return report


def _proposal_dict(p: TrainingProposal) -> dict:
    return {"kind": p.kind, "target": p.target.strip()[:60], "field": p.field.strip()[:30], "value": p.value.strip()[:200],
            "old_value": (p.old_value or "").strip()[:60] or None, "reason": p.reason.strip()[:500]}


def reports(db: Session, limit: int = 30) -> list[AIReport]:
    return list(db.scalars(select(AIReport).where(AIReport.kind == KIND)
                           .order_by(AIReport.created_at.desc(), AIReport.id.desc()).limit(limit)))


def proposals_view(db: Session, report: AIReport) -> list[dict]:
    """页面显示用：每条建议当前能否采用（待处理的按当前数据重新校验）。"""
    items = []
    for i, p in enumerate(report.extra.get("proposals", [])):
        d = describe(db, p) if p.get("status") == "pending" else {**p, "title": p.get("title", p["target"]),
                                                                      "before": p.get("before", ""),
                                                                      "after": p.get("after", ""), "error": ""}
        d["index"] = i
        d["kind_label"] = KIND_LABELS.get(p["kind"], p["kind"])
        items.append(d)
    return items


def set_status(db: Session, report: AIReport, index: int, status: str, shown: dict | None = None) -> None:
    extra = report.extra
    proposals = extra.get("proposals", [])
    if not (0 <= index < len(proposals)):
        raise ProposalError("建议不存在")
    proposals[index]["status"] = status
    if shown:
        # 采用时记下当时的前后值，之后再看也知道改了什么
        proposals[index].update({k: shown[k] for k in ("title", "before", "after")})
    report.extra_json = json.dumps(extra, ensure_ascii=False)
    db.commit()


def apply_proposal(db: Session, report: AIReport, index: int) -> str:
    proposals = report.extra.get("proposals", [])
    if not (0 <= index < len(proposals)):
        raise ProposalError("建议不存在")
    p = proposals[index]
    if p.get("status") != "pending":
        raise ProposalError("这条建议已经处理过了")
    shown = describe(db, p)
    message = apply(db, p)
    set_status(db, report, index, "applied", shown)
    return message
