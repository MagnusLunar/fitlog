"""每日 / 周期汇总。仪表盘、能量平衡、周报月报、以及发给 LLM 的数据都从这里取。

这里的每一个数字都由代码算出。LLM 只会收到这里汇总好的结果，不参与计算。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app import settings_store
from app.core.energy import (
    ADAPTIVE_WINDOW_DAYS,
    AdaptiveTDEE,
    activity_factor,
    adaptive_tdee,
    bmr_for,
)
from app.core.nutrition import Nutrition, add_all, macro_kcal_share
from app.core.trend import moving_average
from app.models import Exercise
from app.services import body_comp
from app.services import diary as diary_service
from app.services import exercise as exercise_service
from app.services import weight as weight_service
from app.settings_store import ExerciseSettings, Goals, Profile
from app.timeutil import date_span, today_local


@dataclass
class DaySummary:
    day: date
    intake: Nutrition | None          # None = 这一天没有任何饮食记录
    complete: bool                    # 当天有饮食记录（记下的就当作吃了的，不按多少判断漏记）
    exercise_kcal: float              # 运动消耗（按 MET × 体重 × 时长，页面上显示的值）
    exercise_for_balance: float       # 计入能量平衡的运动消耗（任务 060 起等于 exercise_kcal）
    exercises: list[Exercise] = field(default_factory=list)
    weight: float | None = None       # 当天的体重记录
    weight_avg7: float | None = None  # 7 日均值
    bmr: float | None = None
    tdee: float | None = None         # 公式估算：BMR × 活动系数 + 当日运动
    balance: float | None = None      # 净差值 = 摄入 − 总消耗（正数 = 盈余）
    in_progress: bool = False         # 这一天还没过完（= 今天）
    body_fat_pct: float | None = None

    @property
    def intake_kcal(self) -> float | None:
        return self.intake.kcal if self.intake is not None else None

    @property
    def counted(self) -> bool:
        """计入周期平均和达标的日子（有饮食记录且这一天已经结束）。"""
        return self.complete and not self.in_progress


@dataclass
class EnergyBasis:
    """计算 BMR / TDEE 用到的个人数据，以及缺了什么。"""

    profile: Profile
    goals: Goals
    net_exercise: bool
    missing: list[str]
    body_points: list[body_comp.Point] = field(default_factory=list)


def energy_basis(db: Session) -> EnergyBasis:
    profile = settings_store.load(db, Profile)
    goals = settings_store.load(db, Goals)
    missing = [label for value, label in (
        (profile.sex, "性别"), (profile.birth_year, "出生年份"), (profile.height_cm, "身高")) if not value]
    if weight_service.latest(db) is None:
        missing.append("体重记录")
    history = body_comp.points(db, profile) if profile.bmr_formula == "auto" else []
    if not profile.birth_year and body_comp.recent_point(history, today_local()):
        missing.remove("出生年份")
    # 任务 060：「扣除静息部分」已停用，能量平衡一律用运动原值（MET × 体重 × 时长），和页面上显示的一致
    return EnergyBasis(profile, goals, False, missing, history)


def _weight_for_bmr(day: date, weights: dict[date, float], average: float | None) -> float | None:
    """算 BMR 用的体重：优先当天的 7 日均值（更稳），否则当天之前最近的一次，再否则最早的一次。"""
    if average is not None:
        return average
    earlier = [d for d in weights if d <= day]
    if earlier:
        return weights[max(earlier)]
    return weights[min(weights)] if weights else None


def daily_summaries(db: Session, start: date, end: date, basis: EnergyBasis | None = None) -> list[DaySummary]:
    """[start, end] 每一天的汇总（含没有任何记录的日子）。"""
    basis = basis or energy_basis(db)
    profile, goals = basis.profile, basis.goals
    days = date_span(start, end)
    intake = diary_service.day_totals(db, start, end)
    weights = weight_service.all_weights(db)
    average = moving_average(weights, days)
    by_day: dict[date, list[Exercise]] = {}
    for exercise in exercise_service.list_between(db, start, end):
        by_day.setdefault(exercise.local_date, []).append(exercise)

    today = today_local()
    result: list[DaySummary] = []
    for day in days:
        exercises = sorted(by_day.get(day, []), key=lambda e: e.id)
        nutrition = intake.get(day)
        summary = DaySummary(
            day=day,
            intake=nutrition,
            complete=nutrition is not None,
            exercise_kcal=sum(e.kcal for e in exercises),
            exercise_for_balance=sum(exercise_service.balance_kcal(e, basis.net_exercise) for e in exercises),
            exercises=exercises,
            weight=weights.get(day),
            weight_avg7=average[day],
            in_progress=(day == today),
        )
        bmr_weight = _weight_for_bmr(day, weights, average[day])
        if bmr_weight:
            age = day.year - profile.birth_year if profile.birth_year else None
            summary.body_fat_pct = body_comp.body_fat_on(basis.body_points, day)
            summary.bmr = bmr_for(profile.sex, bmr_weight, profile.height_cm, age, summary.body_fat_pct)
            if summary.bmr is not None:
                # 公式估算的每日总消耗 = BMR × 活动系数 + 当日运动消耗
                summary.tdee = summary.bmr * activity_factor(profile.activity) + summary.exercise_for_balance
                if nutrition is not None:
                    summary.balance = nutrition.kcal - summary.tdee
        result.append(summary)
    return result


def adaptive(db: Session, end: date | None = None, window_days: int = ADAPTIVE_WINDOW_DAYS) -> AdaptiveTDEE:
    """实测反推的 TDEE：默认取截至昨天的最近 28 天（今天还没吃完，不算）。"""
    end = end or (today_local() - timedelta(days=1))
    start = end - timedelta(days=window_days - 1)
    intake = {day: n.kcal for day, n in diary_service.day_totals(db, start, end).items()}
    return adaptive_tdee(intake, weight_service.all_weights(db), start, end)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


@dataclass
class PeriodSummary:
    """一段时间的汇总（周报 / 月报的汇总表，也发给 LLM）。平均摄入只统计有饮食记录的日子。"""

    start: date
    end: date
    days: int
    logged_days: int                  # 有饮食记录的天数
    complete_days: int                # 有饮食记录的天数（已结束的）
    avg_intake_kcal: float | None
    avg_protein_g: float | None
    avg_fat_g: float | None
    avg_carbs_g: float | None
    macro_share: dict[str, float]     # 周期平均的三大营养素供能占比（%）
    protein_per_kg: float | None      # 平均蛋白质 ÷ 周期平均体重
    exercise_count: int
    exercise_days: int
    exercise_kcal_total: float
    exercise_kcal_avg_per_day: float
    training_volume_kg: float         # 训练的总训练量（目前只有历史导入的训练有）
    weight_start: float | None        # 周期内第一个和最后一个 7 日均值
    weight_end: float | None
    weight_change: float | None
    avg_weight: float | None
    avg_tdee: float | None            # 公式估算的平均每日总消耗
    avg_balance: float | None         # 平均能量差（负数 = 缺口），只统计已结束的有记录日
    in_progress_day: bool = False     # 传入的日子里包含今天（进行中，不计入饮食平均和记录天数）


def period_summary(days: list[DaySummary]) -> PeriodSummary:
    in_progress_day = any(d.in_progress for d in days)
    finished = [d for d in days if not d.in_progress]
    counted = [d for d in days if d.counted]
    logged = [d for d in finished if d.intake is not None]
    total = add_all(d.intake for d in counted)
    count = len(counted)
    avg_protein = total.protein / count if count else None
    averages = [d.weight_avg7 for d in days if d.weight_avg7 is not None]
    recorded = [d.weight for d in days if d.weight is not None]
    avg_weight = _mean(recorded)
    exercises = [e for d in days for e in d.exercises]
    return PeriodSummary(
        start=days[0].day, end=days[-1].day, days=len(finished),
        logged_days=len(logged), complete_days=count,
        avg_intake_kcal=total.kcal / count if count else None,
        avg_protein_g=avg_protein,
        avg_fat_g=total.fat / count if count else None,
        avg_carbs_g=total.carbs / count if count else None,
        macro_share=macro_kcal_share(total.protein, total.fat, total.carbs),
        protein_per_kg=(avg_protein / avg_weight) if (avg_protein is not None and avg_weight) else None,
        exercise_count=len(exercises),
        exercise_days=sum(1 for d in days if d.exercises),
        exercise_kcal_total=sum(d.exercise_kcal for d in days),
        exercise_kcal_avg_per_day=sum(d.exercise_kcal for d in days) / len(days),
        training_volume_kg=sum(e.volume or 0.0 for e in exercises),
        weight_start=averages[0] if averages else None,
        weight_end=averages[-1] if averages else None,
        weight_change=(averages[-1] - averages[0]) if len(averages) >= 2 else None,
        avg_weight=avg_weight,
        avg_tdee=_mean([d.tdee for d in days if d.tdee is not None]),
        avg_balance=_mean([d.balance for d in counted if d.balance is not None]),
        in_progress_day=in_progress_day,
    )
