"""减重计划：从数据库取当前体重、个人资料、近期运动和实测 TDEE，交给 core/energy.py 计算。

这里只负责取数，所有公式都在 app/core/energy.py。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.core.energy import (
    ADAPTIVE_WINDOW_DAYS,
    PROJECTION_MIN_WEIGH_INS,
    GoalProjection,
    LossPlan,
    activity_factor,
    bmr_mifflin_st_jeor,
    date_for_weekly_rate,
    loss_plan,
    project_goal_date,
    weight_trend_today,
)
from app.services import summary as summary_service
from app.services import weight as weight_service
from app.settings_store import Goals
from app.timeutil import today_local

SOURCE_LABELS = {"adaptive": "实测反推", "formula": "公式估算"}


@dataclass
class CurrentWeight:
    """减重计划用的"当前体重"：最近 28 天称重 ≥ 3 次时取趋势线在今天的值，否则取最近一次称重。"""

    kg: float
    basis: str            # "trend" / "latest"
    label: str            # 页面上的说明


def current_weight(db: Session, today: date | None = None) -> CurrentWeight | None:
    today = today or today_local()
    weights = weight_service.all_weights(db)
    trend = weight_trend_today(weights, today)
    if trend.kg is not None:
        return CurrentWeight(round(trend.kg, 1), "trend", f"近 28 天 {trend.weigh_ins} 次称重的趋势值")
    last = weight_service.latest(db, on_or_before=today)
    if last is None:
        return None
    return CurrentWeight(last.weight_kg, "latest", f"最近一次称重（{last.local_date.isoformat()}）")


def latest_weigh_in(db: Session, today: date | None = None) -> CurrentWeight | None:
    """设置页「当前体重」的默认值：最新一次称重和它的日期（不用趋势值，免得和刚称的数对不上）。"""
    last = weight_service.latest(db, on_or_before=today or today_local())
    if last is None:
        return None
    return CurrentWeight(last.weight_kg, "latest", f"{last.local_date.month}/{last.local_date.day} 的最新称重")


def effective_target_date(goals: Goals, current_kg: float | None, today: date | None = None) -> date | None:
    """计划的期限。按"每周减重"定的计划，期限按当前体重和速度现算（存下来的只是保存那天的换算结果）。"""
    today = today or today_local()
    if (goals.pace_mode == "rate" and goals.weekly_loss_kg and goals.target_weight_kg
            and current_kg and current_kg > goals.target_weight_kg):
        return date_for_weekly_rate(current_kg, goals.target_weight_kg, today, goals.weekly_loss_kg)
    if goals.target_date and goals.target_date > today:
        return goals.target_date
    return None


@dataclass
class Maintenance:
    """维持热量的两种来源。adaptive 为 None 时说明为什么（adaptive_reason）。"""

    adaptive_kcal: float | None
    adaptive_reason: str
    formula_kcal: float | None
    bmr: float | None
    avg_exercise_kcal: float | None   # 公式估算里加上的近期平均每日运动消耗
    window_days: int


def maintenance(db: Session, current_kg: float, today: date | None = None) -> Maintenance:
    """实测反推的 TDEE（截至昨天的 28 天），以及公式估算：BMR × 活动系数 + 同一窗口内平均每天的运动消耗。

    公式里要加上平均运动消耗，是因为实测反推的值本身就包含了运动，两种来源口径要一致。
    平均按窗口内的全部天数算，没运动的日子按 0 计。
    """
    today = today or today_local()
    end = today - timedelta(days=1)
    start = end - timedelta(days=ADAPTIVE_WINDOW_DAYS - 1)
    basis = summary_service.energy_basis(db)
    adaptive = summary_service.adaptive(db, end)
    # 结果不合理（摄入记录不全等）时不用它，退回公式估算
    adaptive_kcal = adaptive.tdee if adaptive.tdee is not None and not adaptive.warning else None
    reason = adaptive.reason or adaptive.warning

    profile = basis.profile
    bmr = formula = avg_ex = None
    if profile.complete:
        age = today.year - profile.birth_year
        bmr = bmr_mifflin_st_jeor(profile.sex, current_kg, profile.height_cm, age)
        days = summary_service.daily_summaries(db, start, end, basis)
        avg_ex = sum(d.exercise_for_balance for d in days) / len(days) if days else 0.0
        formula = bmr * activity_factor(profile.activity) + avg_ex
    return Maintenance(adaptive_kcal, reason, formula, bmr, avg_ex, ADAPTIVE_WINDOW_DAYS)


def build_plan(db: Session, goals: Goals, current_kg: float | None, *,
               today: date | None = None, maint: Maintenance | None = None) -> LossPlan | None:
    """目标体重、当前体重、目标日期 / 每周减重三者齐了才有计划，否则返回 None。"""
    if not goals.target_weight_kg or not current_kg:
        return None
    if goals.target_date is None and goals.weekly_loss_kg is None:
        return None
    today = today or today_local()
    mode = goals.pace_mode
    if mode == "date" and goals.target_date is None:
        mode = "rate"
    elif mode == "rate" and goals.weekly_loss_kg is None:
        mode = "date"
    maint = maint or maintenance(db, current_kg, today)
    return loss_plan(
        current_kg, goals.target_weight_kg, today,
        mode=mode, target_date=goals.target_date, weekly_kg=goals.weekly_loss_kg,
        adaptive_kcal=maint.adaptive_kcal, formula_kcal=maint.formula_kcal, bmr=maint.bmr,
        manual_kcal=goals.kcal,
    )


def deadline(db: Session, goals: Goals, today: date | None = None) -> date | None:
    """首页、体重页显示的期限（没设目标体重时为 None）。"""
    if not goals.target_weight_kg:
        return None
    current = current_weight(db, today)
    return effective_target_date(goals, current.kg if current else None, today)


@dataclass(frozen=True)
class WeeklyTrend:
    """最近 28 天称重算出的每周变化速度（与 projection.weekly_kg 同源，不依赖减重目标）。"""

    weigh_ins: int
    weekly_kg: float | None = None
    reason: str = ""


def weekly_trend_28d(db: Session, today: date | None = None) -> WeeklyTrend:
    today = today or today_local()
    t = weight_trend_today(weight_service.all_weights(db), today)
    if t.slope_per_day is None:
        return WeeklyTrend(t.weigh_ins, None,
                           f"近 28 天只称了 {t.weigh_ins} 次，至少 {PROJECTION_MIN_WEIGH_INS} 次才能算")
    return WeeklyTrend(t.weigh_ins, t.slope_per_day * 7.0)


def projection(db: Session, goals: Goals, today: date | None = None) -> GoalProjection | None:
    """首页用：按最近 28 天称重趋势的预计达标日期。没设目标体重时返回 None。"""
    if not goals.target_weight_kg:
        return None
    today = today or today_local()
    current = current_weight(db, today)
    deadline = effective_target_date(goals, current.kg if current else None, today)
    return project_goal_date(weight_service.all_weights(db), today, goals.target_weight_kg, target_date=deadline)


@dataclass
class Progress:
    """计划与实际进度（周期回顾的卡片、AI 总结的输入共用）。"""

    plan: LossPlan
    current: CurrentWeight
    projection: GoalProjection    # 按 as_of 当天往前 28 天的称重
    as_of: date


def progress(db: Session, goals: Goals, as_of: date, today: date | None = None) -> Progress | None:
    """计划按现在的设置和当前体重（趋势值）计算；实际速度和预计达标日期按 as_of 当天算。没有计划时返回 None。"""
    today = today or today_local()
    current = current_weight(db, today)
    if current is None:
        return None
    plan = build_plan(db, goals, current.kg, today=today)
    if plan is None:
        return None
    projection = project_goal_date(weight_service.all_weights(db), as_of, goals.target_weight_kg,
                                   target_date=plan.target_date if not plan.error else None)
    return Progress(plan, current, projection, as_of)
