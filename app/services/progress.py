"""训练评估：从数据库取按组记录的训练，交给 core/progress.py 计算；再结合饮食和体重看恢复。

页面和 AI 评估用的是同一份结果（Evaluation）；AI 只拿到 to_ai_input() 汇总好的数字。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store
from app.core import progress as pg
from app.core.energy import weight_trend_today
from app.models import Exercise, Movement
from app.services import summary as summary_service
from app.services import weight as weight_service
from app.settings_store import TrainingEvalSettings
from app.timeutil import today_local

RECOVERY_DAYS = 14


def eval_params(db: Session) -> pg.EvalParams:
    s = settings_store.load(db, TrainingEvalSettings)
    return pg.EvalParams(**s.model_dump())


def _weight_on(weights: dict[date, float], day: date) -> float | None:
    earlier = [d for d in weights if d <= day]
    if earlier:
        return weights[max(earlier)]
    return weights[min(weights)] if weights else None


def load_entries(db: Session, end: date | None = None) -> list[pg.EntryRec]:
    """所有按组记录的训练（到 end 为止），每个动作一条。肌群按动作库当前的标注。"""
    stmt = select(Exercise).where(Exercise.source == "workout")
    if end is not None:
        stmt = stmt.where(Exercise.local_date <= end)
    weights = weight_service.all_weights(db)
    entries: list[pg.EntryRec] = []
    for ex in db.scalars(stmt.order_by(Exercise.local_date, Exercise.id)):
        bw = _weight_on(weights, ex.local_date)
        for e in ex.entries:
            m: Movement | None = e.movement
            entries.append(pg.EntryRec(
                day=ex.local_date, exercise_id=ex.id,
                movement_key=str(e.movement_id) if e.movement_id else "name:" + e.movement_name,
                name=m.name if m else e.movement_name, log_type=e.log_type, per_side=e.per_side, body_weight=bw,
                primary=pg.parse_muscles(m.primary_muscles) if m else (),
                secondary=pg.parse_muscles(m.secondary_muscles) if m else (),
                sets=[pg.SetRec(weight_kg=s.weight_kg, reps=s.reps, seconds=s.seconds, rpe=s.rpe, warmup=s.warmup)
                      for s in e.sets],
            ))
    return entries


@dataclass
class Evaluation:
    start: date
    end: date
    params: pg.EvalParams
    weeks: list[date]
    workouts: int                               # 窗口内的训练次数
    work_sets: int
    volume_kg: float
    weekly_volume: list[float]
    progress: list[pg.MovementProgress]
    prs: list[pg.PR]                            # 窗口内的个人纪录
    muscles: list[pg.MuscleWeek]
    load: dict | None
    balance: dict
    recovery: dict
    flags: list[pg.Flag]
    unlabeled: list[str] = field(default_factory=list)   # 没有标注肌群、未计入肌群统计的动作

    @property
    def has_data(self) -> bool:
        return self.workouts > 0

    def counts(self) -> dict[str, int]:
        result = {k: 0 for k in pg.STATUS_LABELS}
        for p in self.progress:
            result[p.status] += 1
        return result


def recovery_block(db: Session, end: date, params: pg.EvalParams) -> dict:
    start = end - timedelta(days=RECOVERY_DAYS - 1)
    period = summary_service.period_summary(summary_service.daily_summaries(db, start, end))
    trend = weight_trend_today(weight_service.all_weights(db), end)
    loss_kg = loss_pct = None
    if trend.slope_per_day is not None and trend.kg:
        loss_kg = -trend.slope_per_day * 7
        loss_pct = loss_kg / trend.kg * 100
    issues = pg.recovery_issues(avg_balance=period.avg_balance, protein_per_kg=period.protein_per_kg,
                                loss_pct_per_week=loss_pct, params=params)
    return {
        "days": period.days,
        "complete_days": period.complete_days,
        "avg_intake_kcal": None if period.avg_intake_kcal is None else round(period.avg_intake_kcal),
        "avg_balance_kcal": None if period.avg_balance is None else round(period.avg_balance),
        "avg_protein_g": None if period.avg_protein_g is None else round(period.avg_protein_g),
        "protein_per_kg": None if period.protein_per_kg is None else round(period.protein_per_kg, 2),
        "weekly_loss_kg": None if loss_kg is None else round(loss_kg, 2),
        "weekly_loss_pct": None if loss_pct is None else round(loss_pct, 2),
        "trend_weight_kg": None if trend.kg is None else round(trend.kg, 1),
        "issues": issues,
        "strained": bool(issues),
    }


def evaluate(db: Session, end: date | None = None, weeks: int | None = None) -> Evaluation:
    params = eval_params(db)
    end = end or today_local()
    if weeks:
        params.window_weeks = weeks
    week_list = pg.week_starts(end, params.window_weeks)
    entries = load_entries(db, end)
    # 窗口比训练历史还长时，从第一次训练所在的那周开始：不留空列，空周也不拉低每周平均
    if entries:
        first_day = min(e.day for e in entries)
        week_list = [w for w in week_list if w + timedelta(days=6) >= first_day] or week_list[-1:]
    start = week_list[0]
    window = [e for e in entries if e.day >= start]

    history = pg.history_by_movement(entries, params.e1rm_max_reps)
    progress = [p for rec, sessions in history.values()
                if (p := pg.movement_progress(rec, sessions, start, end, params)) is not None]
    status_order = {"regress": 0, "plateau": 1, "progress": 2, "steady": 3, "idle": 4, "few": 5}
    progress.sort(key=lambda p: (status_order[p.status], -p.sessions, p.name))
    prs = [p for p in pg.find_prs(history) if p.day >= start]

    muscles = pg.weekly_muscles(entries, week_list, end, params)
    window_muscles = pg.muscle_sets(entries, start, end)
    bal = pg.balance(entries, start, end, window_muscles)
    load = pg.acwr(entries, end)
    if load is not None:
        load["verdict"] = pg.acwr_verdict(load["ratio"], params.acwr_high)
    recovery = recovery_block(db, end, params)
    flags = pg.build_flags(progress=progress, muscles=muscles, load=load, bal=bal, recovery=recovery, params=params)
    unlabeled = sorted({e.name for e in window if not e.primary and e.log_type != "cardio"})
    weekly_volume = [round(sum(pg.entry_volume(e) for e in window if w <= e.day <= w + timedelta(days=6)))
                     for w in week_list]
    return Evaluation(
        start=start, end=end, params=params, weeks=week_list,
        workouts=len({e.exercise_id for e in window}), work_sets=sum(len(e.work_sets) for e in window),
        volume_kg=round(sum(pg.entry_volume(e) for e in window)), weekly_volume=weekly_volume,
        progress=progress, prs=prs, muscles=muscles, load=load, balance=bal, recovery=recovery, flags=flags,
        unlabeled=unlabeled,
    )


def prs_by_exercise(db: Session, exercise_ids: list[int]) -> dict[int, list[pg.PR]]:
    """运动页当天详情里的 PR 标记。"""
    if not exercise_ids:
        return {}
    entries = load_entries(db)
    result: dict[int, list[pg.PR]] = {}
    for pr in pg.find_prs(pg.history_by_movement(entries, eval_params(db).e1rm_max_reps)):
        if pr.exercise_id in exercise_ids:
            result.setdefault(pr.exercise_id, []).append(pr)
    return result


def to_ai_input(ev: Evaluation) -> dict:
    """发给 LLM 的数据：全部是上面算好的数字。"""
    p = ev.params
    return {
        "window": {"start": ev.start.isoformat(), "end": ev.end.isoformat(), "weeks": len(ev.weeks),
                   "note": "最后一周可能还没过完；每周组数的平均只算已过完的周"},
        "totals": {"workouts": ev.workouts, "work_sets": ev.work_sets, "volume_kg": ev.volume_kg,
                   "weekly_volume_kg": dict(zip((w.isoformat() for w in ev.weeks), ev.weekly_volume))},
        "movements": [{
            "name": m.name, "sessions": m.sessions,
            "metric": "估算 1RM（kg）" if m.unit == "kg" else "自重动作：单组最多次数",
            "first": m.first, "latest": m.latest, "best": m.best,
            "ref_best": m.ref_best, "recent_avg": m.recent_avg,
            "change_pct": m.change_pct, "trend_pct_per_week": m.per_week_pct, "status": m.status_label,
            "last_top_set": m.top_set, "last_day": m.last_day.isoformat(),
        } for m in ev.progress],
        "personal_records": [{"day": r.day.isoformat(), "movement": r.movement, "type": r.label, "value": r.value,
                              "previous": r.previous, "unit": r.unit} for r in ev.prs],
        "weekly_sets_by_muscle": [{
            "muscle": m.label, "code": m.muscle, "average_per_week": m.average,
            "recent_14_days_weekly_avg": m.recent_weekly,
            "prior_4_weeks_avg": m.prior_weekly, "reference": f"{m.low:g}-{m.high:g}", "status": m.status_label,
        } for m in ev.muscles if m.average or m.recent_weekly],
        "weekly_sets_note": "recent_14_days_weekly_avg 为最近 14 天的周平均组数；prior_4_weeks_avg 为之前 4 周（28 天）的周平均组数（按开始按组记录后的有效天数折算，不足 14 天为 null）",
        "acwr": ev.load,
        "balance": ev.balance,
        "recovery_last_14_days": {k: v for k, v in ev.recovery.items() if k != "strained"},
        "flags": [{"level": f.level, "category": f.category, "title": f.title, "detail": f.detail} for f in ev.flags],
        "movements_without_muscles": ev.unlabeled,
    }
