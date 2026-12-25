"""AI 总结：每日总结、周总结、月总结。

分工：代码先把数据汇总成一份精简的 JSON（build_daily_input / build_period_input），
LLM 只负责读这份数据写分析——它拿不到数据库，也不做任何计算。
生成的报告连同当时发给 LLM 的数据一起存库，可以随时核对。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import date, timedelta

from markdown_it import MarkdownIt
from markupsafe import Markup
from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app import settings_store
from app.core.energy import activity_factor
from app.core.nutrition import Nutrition
from app.llm import prompts
from app.llm.client import LLMError, complete_text
from app.models import AIReport, Exercise, MealEntry
from app.services import body_comp
from app.services import diary as diary_service
from app.services import goal_plan as goal_plan_service
from app.services import review as review_service
from app.services import summary as summary_service
from app.services import weight as weight_service
from app.services.summary import DaySummary, EnergyBasis, PeriodSummary
from app.settings_store import ACTIVITY_LABELS, SEX_LABELS, Goals, LLMSettings
from app.timeutil import logical_day, month_range, now_local, week_range

log = logging.getLogger(__name__)

KIND_LABELS = {"daily": "每日总结", "weekly": "周总结", "monthly": "月总结", "training": "训练评估"}
WEEKDAYS = "一二三四五六日"

# 脂肪、碳水与目标的偏差在 ±10% 以内视为在目标范围内
MACRO_TOLERANCE_PCT = 10.0
# 1 kg 体重变化约对应 7700 kcal，用于由期间平均能量差推算理论每周体重变化
ENERGY_BALANCE_KCAL_PER_KG = 7700.0
# 实际每周体重变化与理论推算相差不超过 0.25 kg/周时，视为基本吻合（吸收估算误差与水分波动）
ENERGY_BALANCE_MATCH_TOLERANCE_KG_PER_WEEK = 0.25
ENERGY_BALANCE_MIN_COMPLETE_DAYS = 7
ENERGY_BALANCE_SHORT_PERIOD_DAYS = 14
WEIGHT_TREND_MIN_DAYS = 4

# 禁用原始 HTML：LLM 输出里的标签会被转义后原样显示，不会被浏览器执行
_markdown = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")


def render_markdown(text: str) -> Markup:
    return Markup(_markdown.render(text or ""))


def _r(value: float | None, digits: int = 0) -> float | int | None:
    if value is None:
        return None
    rounded = round(value, digits)
    return int(rounded) if digits == 0 else rounded


def _profile_block(basis: EnergyBasis, today: date) -> dict:
    profile, goals = basis.profile, basis.goals
    return {
        "sex": SEX_LABELS.get(profile.sex or "", None),
        "age": (today.year - profile.birth_year) if profile.birth_year else None,
        "height_cm": profile.height_cm,
        "daily_activity_level": ACTIVITY_LABELS.get(profile.activity),
        "activity_factor": activity_factor(profile.activity),
        "goals": {
            "target_weight_kg": goals.target_weight_kg,
            "daily_kcal": goals.kcal,
            "protein_g": goals.protein_g,
            "fat_g": goals.fat_g,
            "carbs_g": goals.carbs_g,
        },
    }


def _day_row(d: DaySummary) -> dict:
    n = d.intake
    row = {
        "date": d.day.isoformat(),
        "weekday": "周" + WEEKDAYS[d.day.weekday()],
        "intake_kcal": _r(n.kcal) if n else None,
        "protein_g": _r(n.protein) if n else None,
        "fat_g": _r(n.fat) if n else None,
        "carbs_g": _r(n.carbs) if n else None,
        "complete": d.complete,
        "exercise_kcal_est": _r(d.exercise_kcal),
        "weight_kg": _r(d.weight, 1),
        "weight_7day_avg_kg": _r(d.weight_avg7, 1),
        "tdee_kcal_est": _r(d.tdee),
        "balance_kcal": _r(d.balance),
    }
    if d.custom_bmr:
        row["bmr_source"] = d.bmr_source
    if d.in_progress:
        row["in_progress"] = True
    return row


def _period_block(p: PeriodSummary) -> dict:
    return {
        "start": p.start.isoformat(), "end": p.end.isoformat(), "days": p.days,
        "days_with_any_food_log": p.logged_days,
        "complete_log_days": p.complete_days,
        "avg_intake_kcal": _r(p.avg_intake_kcal),
        "avg_protein_g": _r(p.avg_protein_g),
        "avg_fat_g": _r(p.avg_fat_g),
        "avg_carbs_g": _r(p.avg_carbs_g),
        "avg_protein_g_per_kg": _r(p.protein_per_kg, 2),
        "macro_energy_share_percent": {k: _r(v) for k, v in p.macro_share.items()},
        "workouts": p.exercise_count,
        "days_with_exercise": p.exercise_days,
        "exercise_kcal_total_est": _r(p.exercise_kcal_total),
        "training_volume_kg": _r(p.training_volume_kg),
        "weight_7day_avg_start_kg": _r(p.weight_start, 1),
        "weight_7day_avg_end_kg": _r(p.weight_end, 1),
        "weight_change_kg": _r(p.weight_change, 2),
        "avg_tdee_kcal_est": _r(p.avg_tdee),
        "avg_balance_kcal": _r(p.avg_balance),
    }


def _adaptive_block(db: Session, end: date | None = None) -> dict:
    a = summary_service.adaptive(db, end)
    return {
        "tdee_kcal": _r(a.tdee),
        "based_on_complete_log_days": a.intake_days,
        "based_on_weigh_ins": a.weight_days,
        "window_days": a.window_days,
        "weight_trend_kg_per_week": _r(a.slope_kg_per_day * 7, 2) if a.slope_kg_per_day is not None else None,
        "not_available_reason": a.reason or None,
        "warning": a.warning or None,
    }


def _plan_block(db: Session, basis: EnergyBasis, as_of: date) -> dict | None:
    """减重计划与实际进度。没设目标体重、或目标日期和每周减重都没填时不给（提示词要求这时不谈计划）。

    计划按现在的设置和当前体重（近 28 天趋势值）计算；"实际趋势"和"预计达标日期"按 as_of 当天往前 28 天的称重计算。
    """
    goals = basis.goals
    prog = goal_plan_service.progress(db, goals, as_of)
    if prog is None:
        return None
    plan, projection = prog.plan, prog.projection
    return {
        "target_weight_kg": goals.target_weight_kg,
        "current_weight_kg": _r(plan.current_kg, 1),
        "current_weight_basis": prog.current.label,
        "set_by": "目标日期" if plan.mode == "date" else "每周减重速度",
        "target_date": plan.target_date.isoformat() if plan.target_date else None,
        "planned_weekly_loss_kg": _r(plan.weekly_kg, 2),
        "planned_weekly_loss_percent_of_body_weight": _r(plan.pct, 2),
        "planned_daily_deficit_kcal": _r(plan.daily_deficit),
        "maintenance_kcal_used": _r(plan.maintenance_kcal),
        "maintenance_source": goal_plan_service.SOURCE_LABELS.get(plan.maintenance_source or ""),
        "plan_suggested_daily_kcal": _r(plan.suggested_kcal),
        "daily_kcal_target_set_by_user": goals.kcal,
        "risk_notes": [text for _, text in plan.risk.messages] or None,
        "plan_problem": plan.error or None,
        "actual_progress": {
            "as_of": as_of.isoformat(),
            "weigh_ins_last_28_days": projection.weigh_ins,
            "trend_kg_per_week_last_28_days": _r(projection.weekly_kg, 2),
            "projected_goal_date_at_current_pace": (projection.projected_date.isoformat()
                                                    if projection.projected_date else None),
            "projected_minus_target_days": projection.days_vs_target,
            "note": projection.reason or None,
        },
    }


def _workout_rows(days: list[DaySummary]) -> list[dict]:
    rows = []
    for d in days:
        for e in d.exercises:
            rows.append({
                "date": d.day.isoformat(),
                "name": e.name,
                "source": {"opengym": "历史导入", "workout": "按组记录的训练"}.get(e.source, "手动记录"),
                "duration_min": _r(e.duration_min),
                "kcal": _r(e.kcal),
                "kcal_is_estimate": e.is_estimate,
                "work_sets": e.sets,
                "volume_kg": _r(e.volume),
                "personal_records": [r.get("name") for r in e.prs if isinstance(r, dict)],
            })
    return rows


def _body_change_row(c: review_service.BodyChange, digits: int) -> dict:
    """体重 / 围度的变化：周期内最后一次测量，和周期开始前最近的一次比。"""
    unit = c.unit
    return {
        "part": c.label,
        f"before_period_{unit}": _r(c.start_value, digits),
        "before_period_date": c.start_date.isoformat() if c.start_date else None,
        f"latest_in_period_{unit}": _r(c.end_value, digits),
        "latest_in_period_date": c.end_date.isoformat(),
        f"change_{unit}": _r(c.change, digits),
    }


_DAILY_NOTES = [
    "所有数值由程序计算；带 est 的是估算值",
    "complete=false 表示当天没有饮食记录，不代表没吃；记了的日子按记录如实计算",
    "balance_kcal = 摄入 − 估算总消耗，负数为缺口",
    "平均摄入和平均能量差只统计有饮食记录的日子",
]

_NOTES = [
    *_DAILY_NOTES,
    "in_progress=true 的那一天还没结束，不计入 period_summary 的平均值、有记录天数和能量差核对。",
]


def _vs_goals(
    intake: Nutrition | None,
    goals: Goals,
    weight_kg: float | None = None,
    *,
    protein_g_per_kg: float | None = None,
) -> dict | None:
    """把摄入与目标的对比算成程序结论（热量差值、蛋白质下限、脂肪/碳水 ±10% 范围）。

    没设目标的项不出现；没有摄入或所有目标都未设时返回 None。
    """
    if intake is None:
        return None
    out: dict = {}
    if goals.kcal and goals.kcal > 0:
        diff = _r(intake.kcal - goals.kcal)
        if diff > 0:
            verdict = f"高于目标 {diff} kcal"
        elif diff < 0:
            verdict = f"低于目标 {-diff} kcal"
        else:
            verdict = "正好达到目标"
        out["kcal"] = {"diff_kcal": diff, "verdict": verdict}
    if goals.protein_g and goals.protein_g > 0:
        diff = _r(intake.protein - goals.protein_g)
        if diff > 0:
            verdict = f"达标（多 {diff} g）"
        elif diff == 0:
            verdict = "达标（正好达到目标）"
        else:
            verdict = f"低于目标 {-diff} g"
        per_kg = protein_g_per_kg
        if per_kg is None and weight_kg and weight_kg > 0:
            per_kg = intake.protein / weight_kg
        out["protein"] = {
            "diff_g": diff,
            "verdict": verdict,
            "protein_g_per_kg": _r(per_kg, 2),
        }
    for key, actual, target in (
        ("fat", intake.fat, goals.fat_g),
        ("carbs", intake.carbs, goals.carbs_g),
    ):
        if not target or target <= 0:
            continue
        raw_diff = actual - target
        diff = _r(raw_diff)
        pct = raw_diff / target * 100.0
        pct_1 = round(pct, 1)
        if abs(pct) <= MACRO_TOLERANCE_PCT:
            verdict = "在目标范围内（±10%）"
        elif pct > 0:
            verdict = f"高于目标 {diff} g（+{abs(pct_1):g}%）"
        else:
            verdict = f"低于目标 {-diff} g（−{abs(pct_1):g}%）"
        out[key] = {"diff_g": diff, "diff_pct": pct_1, "verdict": verdict}
    return out or None


def _daily_weight_kg(db: Session, today: DaySummary) -> float | None:
    """计算每日每公斤蛋白质用的体重：当天体重 → 7 日均值 → 当天及之前最近一次称重。"""
    if today.weight:
        return today.weight
    if today.weight_avg7:
        return today.weight_avg7
    last = weight_service.latest(db, on_or_before=today.day) or weight_service.latest(db)
    return last.weight_kg if last else None


def _energy_balance_check(period: PeriodSummary) -> tuple[dict | None, str | None]:
    """用期间平均能量差推算理论每周体重变化，并与本期 7 日均值实际变化对比。

    返回 (energy_balance_check 块, 不给块时的原因说明)。
    """
    if period.complete_days < ENERGY_BALANCE_MIN_COMPLETE_DAYS:
        return None, (
            f"未生成能量差与体重变化核对：本期有饮食记录的日子只有 {period.complete_days} 天"
            f"（至少需要 {ENERGY_BALANCE_MIN_COMPLETE_DAYS} 天）"
        )
    if period.avg_balance is None:
        return None, "未生成能量差与体重变化核对：缺少个人资料或估算消耗，无法计算能量差"
    if (period.days <= 0 or period.avg_weight is None
            or period.weight_start is None or period.weight_end is None or period.weight_change is None):
        return None, "未生成能量差与体重变化核对：本期体重数据不足，无法对比变化趋势"

    implied = round(period.avg_balance * 7.0 / ENERGY_BALANCE_KCAL_PER_KG, 2)
    actual = round((period.weight_end - period.weight_start) / (period.days / 7.0), 2)
    diff = round(actual - implied, 2)
    if abs(diff) <= ENERGY_BALANCE_MATCH_TOLERANCE_KG_PER_WEEK:
        verdict = "基本吻合"
    elif diff > 0:
        verdict = f"实际下降比推算慢约 {abs(diff):.2f} kg/周（估算消耗可能偏高，或有漏记）"
    else:
        verdict = f"实际下降比推算快约 {abs(diff):.2f} kg/周（估算消耗可能偏低，或含水分波动）"

    block: dict = {
        "avg_balance_kcal": _r(period.avg_balance),
        "implied_kg_per_week": implied,
        "actual_kg_per_week": actual,
        "difference_kg_per_week": diff,
        "verdict": verdict,
    }
    if period.days < ENERGY_BALANCE_SHORT_PERIOD_DAYS:
        block["note"] = "周期短，体重波动大，仅供参考"
    return block, None


def day_has_records(db: Session, day: date) -> bool:
    """某一天是否有任何饮食记录或运动记录。"""
    if db.scalar(select(MealEntry.id).where(MealEntry.local_date == day).limit(1)) is not None:
        return True
    return db.scalar(select(Exercise.id).where(Exercise.local_date == day).limit(1)) is not None


def build_daily_input(db: Session, day: date) -> dict:
    """每日建议（今天）或每日回顾（过去某一天）的输入：当天（含每餐明细）+ 之前 7 天。"""
    basis = summary_service.energy_basis(db)
    days = summary_service.daily_summaries(db, day - timedelta(days=7), day, basis)
    today, previous = days[-1], days[:-1]
    view = diary_service.day_view(db, day, basis.goals)
    meals = [{
        "meal": meal.label,
        "kcal": _r(meal.total.kcal),
        "protein_g": _r(meal.total.protein),
        "items": [{"food": e.food_name, "grams": _r(e.grams), "kcal": _r(e.nutrition.kcal)} for e in meal.entries],
    } for meal in view.meals if meal.entries]
    goals = basis.goals
    n = today.intake
    now = now_local()
    today_row = _day_row(today)
    today_row.pop("in_progress", None)
    if day < logical_day(now):
        data = {
            "notes": list(_DAILY_NOTES) + [
                "today 字段是被总结的那一天（已经结束）；kcal_vs_goal / protein_g_vs_goal = 摄入 − 目标（正数为超出）",
            ],
            "day_is_over": True,
            "profile": _profile_block(basis, day),
            "today": {
                **today_row,
                "meals": meals,
                "kcal_vs_goal": _r(n.kcal - goals.kcal) if (goals.kcal and n is not None) else None,
                "protein_g_vs_goal": _r(n.protein - goals.protein_g) if (goals.protein_g and n is not None) else None,
                "workouts": _workout_rows([today]),
            },
            "previous_7_days": [_day_row(d) for d in previous],
            "previous_7_days_summary": _period_block(summary_service.period_summary(previous)),
            "adaptive_tdee": _adaptive_block(db, day),
        }
    else:
        data = {
            "notes": list(_DAILY_NOTES),
            "now_local_time": now.strftime("%Y-%m-%d %H:%M"),
            "profile": _profile_block(basis, day),
            "today": {
                **today_row,
                "meals": meals,
                "remaining_kcal_vs_goal": _r(goals.kcal - (n.kcal if n else 0)) if goals.kcal else None,
                "remaining_protein_g_vs_goal": _r(goals.protein_g - (n.protein if n else 0)) if goals.protein_g else None,
                "workouts": _workout_rows([today]),
            },
            "previous_7_days": [_day_row(d) for d in previous],
            "previous_7_days_summary": _period_block(summary_service.period_summary(previous)),
            "adaptive_tdee": _adaptive_block(db),
        }
    if today.complete and n is not None:
        vs = _vs_goals(n, goals, _daily_weight_kg(db, today))
        if vs:
            data["today"]["vs_goals"] = vs
    plan = _plan_block(db, basis, day)
    if plan:
        data["weight_loss_plan"] = plan
    return data


def period_bounds(kind: str, anchor: date) -> tuple[date, date]:
    """周报 = 周一到周日；月报 = 当月 1 号到月末。"""
    return week_range(anchor) if kind == "weekly" else month_range(anchor)


def previous_bounds(kind: str, start: date) -> tuple[date, date]:
    return period_bounds(kind, start - timedelta(days=1))


def comparison_bounds(kind: str, start: date, end: date, today: date) -> tuple[date, date, bool]:
    """「本期对上期」里上期取哪几天 → (开始, 结束, 是否只取了同期)。

    本期还没结束时（end >= today），上期取到与今天对应的那一天（如周三对上周三、周日对上周日、
    11-18 对 10-18；上个月较短就到它的月底）；配合 mark_comparison_in_progress 把对应今天的那一天
    标为 in_progress=True，使饮食平均不含该日、运动统计包含该日，与本期口径完全一致。
    本期结束后（end < today）就是整期对整期。
    """
    prev_start, prev_end = previous_bounds(kind, start)
    if end < today:
        return prev_start, prev_end, False
    same_day = prev_start + timedelta(days=(today - start).days)
    return prev_start, min(prev_end, same_day), True


def mark_comparison_in_progress(days: list[DaySummary], start: date, end: date, today: date) -> list[DaySummary]:
    """本期还没结束时，把上期中与今天对应的那一天标为 in_progress=True（返回浅拷贝，不修改原对象）。"""
    if end < today or not days:
        return days
    offset = (today - start).days
    if 0 <= offset < len(days):
        marked = list(days)
        marked[offset] = replace(days[offset], in_progress=True)
        return marked
    return days


def _training_block(db: Session, start: date, end: date) -> dict | None:
    """周报 / 月报里的训练进步与风险（与训练评估页同一套计算，窗口取最近 8 周，只列这个周期的个人纪录）。"""
    from app.services import progress as progress_service

    if end < start:
        return None
    ev = progress_service.evaluate(db, end=end)
    if not ev.has_data:
        return None
    movements_detail = [
        {
            "动作": p.name,
            "状态": p.status_label,
            "最近一次": f"{p.last_day.month}-{p.last_day.day} {p.top_set}".strip(),
            "窗口内最好的一次": (
                f"{p.best_day.month}-{p.best_day.day} {p.best_top_set}".strip()
                if p.best_day is not None else ""
            ),
        }
        for p in ev.progress if p.status in ("plateau", "regress", "idle")
    ]
    return {
        "note": (f"按组记录的训练，评估窗口 {ev.start.isoformat()} ~ {ev.end.isoformat()}；"
                 "详细见训练评估页；movements_detail 里是实际做的组（重量×次数）"),
        "personal_records_this_period": [{"day": r.day.isoformat(), "movement": r.movement, "type": r.label,
                                          "value": r.value, "previous": r.previous, "unit": r.unit}
                                         for r in ev.prs if r.day >= start],
        "movement_status": {label: [p.name for p in ev.progress if p.status == key]
                            for key, label in (("progress", "进步"), ("plateau", "停滞"),
                                               ("regress", "下降"), ("idle", "近期没做"))},
        "movements_detail": movements_detail,
        "weekly_sets_by_muscle": {m.label: m.average for m in ev.muscles if m.average},
        "acwr": ev.load,
        "flags": [f"{f.title}：{f.detail_sets or f.detail}" for f in ev.flags],
    }


def _weight_trend_block(elapsed: list[DaySummary], period_block: dict, has_measured: bool) -> dict | None:
    """由程序判断本期体重趋势应以 7 日均值还是实际称重为准。"""
    n = sum(1 for d in elapsed if d.weight is not None)
    w_start = period_block.get("weight_7day_avg_start_kg")
    w_end = period_block.get("weight_7day_avg_end_kg")
    w_change = period_block.get("weight_change_kg")
    if n >= WEIGHT_TREND_MIN_DAYS and w_start is not None and w_end is not None and w_change is not None:
        return {
            "weigh_in_days": n,
            "verdict": (
                f"本期称重 {n} 天，体重趋势以 7 日均值为准：{w_start} → {w_end} kg（{w_change:+} kg）；"
                "单次称重之差包含水分波动，只作参考。"
            ),
        }
    if has_measured:
        return {
            "weigh_in_days": n,
            "verdict": f"本期只称重 {n} 天，7 日均值不可靠，以 weight_measured 里的实际称重为准。",
        }
    return None


def build_period_input(db: Session, kind: str, start: date, end: date) -> dict:
    """周报 / 月报的输入：个人资料与目标 + 每日汇总行 + 周期汇总 + 上一周期对比 + 训练摘要。"""
    basis = summary_service.energy_basis(db)
    days = summary_service.daily_summaries(db, start, end, basis)
    today = logical_day(now_local())
    prev_start, prev_end, same_days = comparison_bounds(kind, start, end, today)
    previous = summary_service.daily_summaries(db, prev_start, prev_end, basis)
    previous = mark_comparison_in_progress(previous, start, end, today)
    previous_block = _period_block(summary_service.period_summary(previous))
    if same_days:
        previous_block["note"] = "本期还没结束，上期只取同样的天数来对比"
    elapsed = [d for d in days if d.day <= today]
    period = summary_service.period_summary(elapsed)
    period_block = _period_block(period)
    if period.complete_days > 0 and period.avg_intake_kcal is not None:
        period_intake = Nutrition(
            kcal=period.avg_intake_kcal,
            protein=period.avg_protein_g or 0.0,
            fat=period.avg_fat_g or 0.0,
            carbs=period.avg_carbs_g or 0.0,
        )
        vs = _vs_goals(period_intake, basis.goals, protein_g_per_kg=period.protein_per_kg)
        if vs:
            period_block["vs_goals"] = vs
    notes = list(_NOTES)
    data = {
        "notes": notes,
        "report_type": KIND_LABELS[kind],
        "profile": _profile_block(basis, end),
        "period_summary": period_block,
        "previous_period_summary": previous_block,
        "daily_rows": [_day_row(d) for d in elapsed],
        "workouts": _workout_rows(days),
        "adaptive_tdee": _adaptive_block(db, min(end, today - timedelta(days=1))),
    }
    eb_check, eb_reason = _energy_balance_check(period)
    if eb_check is not None:
        data["energy_balance_check"] = eb_check
    elif eb_reason:
        notes.append(eb_reason)
    # 实际称重和围度：只给这个周期里量过的；没量过的不出现，提示词要求 AI 不提没给的部位
    measured_weight = review_service.weight_change(db, start, min(end, today))
    if measured_weight is not None:
        data["weight_measured"] = _body_change_row(measured_weight, 1)
    weight_trend = _weight_trend_block(elapsed, period_block, measured_weight is not None)
    if weight_trend is not None:
        data["weight_trend"] = weight_trend
    girths = review_service.girth_changes(db, start, min(end, today))
    if girths:
        data["measurements"] = [_body_change_row(c, 1) for c in girths]
    history = basis.metabolism.points if basis.profile.bmr_formula == "auto" else body_comp.points(db, basis.profile)
    points = [p for p in history if start <= p.day <= min(end, today)]
    if points:
        data["body_composition"] = {
            "note": "围度法（海军公式）估算，误差约 ±3–4%，只看趋势",
            "points": [
                {"date": p.day.isoformat(), "body_fat_pct": round(p.body_fat_pct, 1),
                 "lean_kg": round(p.lean_kg, 1), "fat_kg": round(p.fat_kg, 1),
                 "normalized_ffmi": round(p.normalized_ffmi, 1)}
                for p in ([points[0], points[-1]] if len(points) > 1 else points)
            ],
        }
    manual = body_comp.manual_points(db, start, min(end, today))
    if manual:
        notes.append("manual_body_fat 是手填体脂率，请与围度估算分开看，不跨来源比较或推断体型。")
        data["manual_body_fat"] = [
            {"date": p.local_date.isoformat(), "body_fat_pct": p.pct}
            for p in ([manual[0], manual[-1]] if len(manual) > 1 else manual)
        ]
    plan = _plan_block(db, basis, min(end, today))
    if plan:
        data["weight_loss_plan"] = plan
    training = _training_block(db, start, min(end, today))
    if training:
        data["training_progress"] = training
    if end >= today:
        notes.append(f"这个周期还没有结束（今天是 {today.isoformat()}），数据只到今天")
    return data


MAX_NOTE_LENGTH = 300
_USER_NOTE_HINT = "user_note 是用户自己写的本期情况说明（不是测量数据）"


def generate(db: Session, kind: str, start: date, end: date, *, note: str = "", cancel=None) -> AIReport:
    """生成并保存一份 AI 分析。失败或取消抛 LLMError / LLMCancelled（不保存）。"""
    settings = settings_store.load(db, LLMSettings)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型，请先到设置页填写 Base URL 和模型名。")
    if kind == "daily":
        is_past = start < logical_day(now_local())
        data = build_daily_input(db, start)
        system = prompts.DAILY_REVIEW_SYSTEM if is_past else prompts.DAILY_ADVICE_SYSTEM
    else:
        data, system = build_period_input(db, kind, start, end), prompts.PERIOD_REPORT_SYSTEM
    clean_note = (note or "").strip()[:MAX_NOTE_LENGTH]
    if clean_note:
        data["user_note"] = clean_note
        data["notes"] = list(data["notes"]) + [_USER_NOTE_HINT]
    payload = json.dumps(data, ensure_ascii=False)
    text = complete_text(settings, purpose=f"report_{kind}", system=system, user=payload, cancel=cancel)
    report = AIReport(kind=kind, period_start=start, period_end=end, model=settings.model,
                      input_json=payload, output_md=text)
    db.add(report)
    db.commit()
    log.info("已生成 AI 分析 kind=%s period=%s~%s model=%s", kind, start, end, settings.model)
    return report


def report_note(report: AIReport | None) -> str:
    """从保存的 input_json 里读出本期备注；没有或 JSON 损坏时返回空串。"""
    if report is None or not report.input_json:
        return ""
    try:
        data = json.loads(report.input_json)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    value = data.get("user_note")
    return value.strip() if isinstance(value, str) else ""


def all_reports(db: Session, kind: str | None = None, limit: int = 300) -> list[AIReport]:
    """AI 总结页的历史列表：按所属周期的开始日期倒序（新的在上）。kind 为 None 时全部种类都要。

    同一个开始日期时，月 > 周 > 日 > 训练评估；再相同就按生成时间倒序（最新生成的在前）。
    """
    stmt = select(AIReport)
    if kind:
        stmt = stmt.where(AIReport.kind == kind)
    kind_rank = case({"monthly": 0, "weekly": 1, "daily": 2}, value=AIReport.kind, else_=3)
    return list(db.scalars(stmt.order_by(AIReport.period_start.desc(), kind_rank,
                                         AIReport.created_at.desc(), AIReport.id.desc()).limit(limit)))


def delete(db: Session, report: AIReport) -> None:
    db.delete(report)
    db.commit()


def period_label(kind: str, start: date, end: date) -> str:
    """周期的显示名：某一天 / 某一周 / 某个月。"""
    if kind == "daily":
        return f"{start.month} 月 {start.day} 日 周{WEEKDAYS[start.weekday()]}"
    if kind == "monthly":
        return f"{start.year} 年 {start.month} 月"
    return f"{start.month}/{start.day} ~ {end.month}/{end.day}"


_MD_MARKS = re.compile(r"[#*_`>|]+|^\s*[-+]\s+|^\s*\d+\.\s+", re.M)


def preview(markdown: str, length: int = 90) -> str:
    """列表里的预览：去掉 Markdown 记号后的开头一段纯文本。"""
    text = " ".join(_MD_MARKS.sub(" ", markdown or "").split())
    return text if len(text) <= length else text[:length].rstrip() + "…"


def pretty_input(input_json: str) -> str:
    """把保存的输入数据排成容易读的样子（只是换行缩进，内容不变）。"""
    try:
        return json.dumps(json.loads(input_json), ensure_ascii=False, indent=2)
    except ValueError:
        return input_json


def history(db: Session, kind: str, start: date, end: date) -> list[AIReport]:
    """某个周期的所有版本，最新的在前。"""
    stmt = (select(AIReport)
            .where(AIReport.kind == kind, AIReport.period_start == start, AIReport.period_end == end)
            .order_by(AIReport.created_at.desc(), AIReport.id.desc()))
    return list(db.scalars(stmt))
