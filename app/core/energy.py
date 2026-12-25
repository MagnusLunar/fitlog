"""能量相关的确定性计算：BMR、TDEE、目标推荐、减重计划与预计达标日期。

所有数字都由这里的代码算出，LLM 不参与。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from app.core.body import lean_mass
from app.core.trend import linear_regression, slope_per_day

# 活动系数（Harris-Benedict 活动因子的常用取值）。
# 本应用把运动消耗单独记录并另行相加，所以这里的"活动水平"应按**不含训练**的
# 日常活动来选，否则训练会被算两次。
ACTIVITY_FACTORS: dict[str, float] = {
    "sedentary": 1.2,
    "light": 1.375,
    "moderate": 1.55,
    "high": 1.725,
}

KCAL_PER_G_PROTEIN = 4.0
KCAL_PER_G_CARBS = 4.0
KCAL_PER_G_FAT = 9.0

# 1 kg 体重变化约对应 7700 kcal（脂肪组织的常用近似值）
KCAL_PER_KG_BODY_WEIGHT = 7700.0


def bmr_mifflin_st_jeor(sex: str, weight_kg: float, height_cm: float, age: int) -> float:
    """基础代谢率（kcal/天），Mifflin-St Jeor 公式（Mifflin et al., 1990）：

        男：10 × 体重(kg) + 6.25 × 身高(cm) − 5 × 年龄 + 5
        女：10 × 体重(kg) + 6.25 × 身高(cm) − 5 × 年龄 − 161
    """
    if sex not in ("male", "female"):
        raise ValueError("sex 必须是 male 或 female")
    if weight_kg <= 0 or height_cm <= 0 or age <= 0:
        raise ValueError("体重、身高、年龄必须为正数")
    base = 10.0 * weight_kg + 6.25 * height_cm - 5.0 * age
    return base + (5.0 if sex == "male" else -161.0)


def bmr_katch_mcardle(lean_kg: float) -> float:
    return 370 + 21.6 * lean_kg


def bmr_for(sex: str | None, weight_kg: float, height_cm: float | None, age: int | None,
            body_fat_pct: float | None = None) -> float | None:
    """调用方仅在自动模式传入有效期内的体脂率。"""
    if body_fat_pct is not None:
        return bmr_katch_mcardle(lean_mass(weight_kg, body_fat_pct))
    if sex and height_cm and age and age > 0:
        return bmr_mifflin_st_jeor(sex, weight_kg, height_cm, age)
    return None


def activity_factor(level: str) -> float:
    return ACTIVITY_FACTORS.get(level, ACTIVITY_FACTORS["sedentary"])


def tdee_formula(bmr: float, level: str, exercise_kcal: float = 0.0) -> float:
    """公式估算的每日总消耗 = BMR × 活动系数 + 当日运动消耗。"""
    return bmr * activity_factor(level) + exercise_kcal


def macro_kcal(protein_g: float, fat_g: float, carbs_g: float) -> float:
    """三大营养素折合的热量（4 / 9 / 4 kcal 每克）。"""
    return protein_g * KCAL_PER_G_PROTEIN + fat_g * KCAL_PER_G_FAT + carbs_g * KCAL_PER_G_CARBS


ADAPTIVE_WINDOW_DAYS = 28
ADAPTIVE_MIN_INTAKE_DAYS = 14
ADAPTIVE_MIN_WEIGHT_DAYS = 4   # 每周称一次，28 天正好 4 次
ADAPTIVE_MIN_WEIGHT_SPAN = 10


@dataclass(frozen=True)
class AdaptiveTDEE:
    tdee: float | None            # None = 数据不足
    intake_days: int              # 用到的有饮食记录的天数
    weight_days: int              # 用到的体重记录数
    window_days: int
    avg_intake: float | None
    slope_kg_per_day: float | None
    reason: str = ""              # 数据不足时的原因
    warning: str = ""             # 结果看起来不合理时的提醒


def adaptive_tdee(
    intake_kcal: Mapping[date, float],
    weights: Mapping[date, float],
    start: date,
    end: date,
) -> AdaptiveTDEE:
    """用实际数据反推每日总消耗（"实测反推"的 TDEE）。

    原理：能量守恒。一段时间内吃进去的比消耗的多，多出来的会变成体重；
    按 1 kg 体重 ≈ 7700 kcal 折算：

        TDEE = 平均每日摄入 − 体重变化速度(kg/天) × 7700

    - 平均摄入统计 [start, end] 内所有有饮食记录的日子：记下的就当作吃了的，不按摄入多少去猜漏没漏记
      （吃得少的人、暴食和节食交替的人，按多少来判断都会误判）。一条都没记的日子不计入。
    - 体重变化速度用窗口内体重记录的线性回归斜率，而不是"末 − 首"：
      体重每天有 ±1 kg 的水分波动，回归能把它平均掉。
    - 需要至少 14 个有饮食记录的日子，以及至少 4 次、前后跨度至少 10 天的体重记录；不够就不给结果。
    """
    window_days = (end - start).days + 1
    complete = {d: v for d, v in intake_kcal.items() if start <= d <= end}
    in_window = {d: v for d, v in weights.items() if start <= d <= end}

    def insufficient(reason: str) -> AdaptiveTDEE:
        return AdaptiveTDEE(None, len(complete), len(in_window), window_days, None, None, reason=reason)

    if len(complete) < ADAPTIVE_MIN_INTAKE_DAYS:
        return insufficient(
            f"最近 {window_days} 天里记录了饮食的只有 {len(complete)} 天，至少需要 {ADAPTIVE_MIN_INTAKE_DAYS} 天。")
    if len(in_window) < ADAPTIVE_MIN_WEIGHT_DAYS:
        return insufficient(
            f"最近 {window_days} 天里只有 {len(in_window)} 次体重记录，至少需要 {ADAPTIVE_MIN_WEIGHT_DAYS} 次。")
    span = (max(in_window) - min(in_window)).days
    if span < ADAPTIVE_MIN_WEIGHT_SPAN:
        return insufficient(f"体重记录的前后跨度只有 {span} 天，至少需要 {ADAPTIVE_MIN_WEIGHT_SPAN} 天才能看出趋势。")

    slope = slope_per_day(in_window)
    if slope is None:
        return insufficient("体重记录不足以计算趋势。")
    avg_intake = sum(complete.values()) / len(complete)
    tdee = avg_intake - slope * KCAL_PER_KG_BODY_WEIGHT
    warning = ""
    if not (1000 <= tdee <= 5000):
        warning = "这个结果不太合理，多半是饮食记录不全或体重记录太少造成的，仅供参考。"
    return AdaptiveTDEE(tdee, len(complete), len(in_window), window_days, avg_intake, slope, warning=warning)


@dataclass(frozen=True)
class GoalRecommendation:
    protein_g: float
    fat_g: float
    kcal: float | None  # 个人资料不全时无法推荐热量
    carbs_g: float | None
    maintenance_kcal: float | None
    note: str


def recommend_goals(
    weight_kg: float,
    target_weight_kg: float | None = None,
    *,
    sex: str | None = None,
    age: int | None = None,
    height_cm: float | None = None,
    activity: str = "sedentary",
    protein_per_kg: float = 1.8,
    fat_per_kg: float = 0.8,
    body_fat_pct: float | None = None,
    manual_bmr: float | None = None,
) -> GoalRecommendation:
    """按体重推荐每日目标。规则：

    - 蛋白质 = 体重 × protein_per_kg（常用范围 1.6–2.2 g/kg）
    - 脂肪   = 体重 × 0.8 g/kg
    - 热量   = 维持热量（BMR × 活动系数）按目标调整：
        目标体重比当前低 0.5 kg 以上 → 减 20%（最多减 500 kcal），且不低于 BMR
        目标体重比当前高 0.5 kg 以上 → 加 10%
        否则 → 维持
    - 碳水   = （热量 − 蛋白质×4 − 脂肪×9）/ 4，不小于 0
    """
    if weight_kg <= 0:
        raise ValueError("体重必须为正数")
    protein = round(weight_kg * protein_per_kg)
    fat = round(weight_kg * fat_per_kg)

    bmr = manual_bmr if manual_bmr is not None else bmr_for(sex, weight_kg, height_cm, age, body_fat_pct)
    if bmr is None:
        return GoalRecommendation(
            protein_g=protein,
            fat_g=fat,
            kcal=None,
            carbs_g=None,
            maintenance_kcal=None,
            note="个人资料不完整，只推荐了蛋白质和脂肪；填写性别、出生年份、身高后可推荐热量和碳水。",
        )

    maintenance = bmr * activity_factor(activity)
    if target_weight_kg is not None and target_weight_kg < weight_kg - 0.5:
        kcal = max(bmr, maintenance - min(500.0, maintenance * 0.20))
        direction = "减重"
    elif target_weight_kg is not None and target_weight_kg > weight_kg + 0.5:
        kcal = maintenance * 1.10
        direction = "增重"
    else:
        kcal = maintenance
        direction = "维持"
    kcal = round(kcal / 10.0) * 10.0
    carbs = max(0.0, round((kcal - protein * KCAL_PER_G_PROTEIN - fat * KCAL_PER_G_FAT) / KCAL_PER_G_CARBS))
    return GoalRecommendation(
        protein_g=protein,
        fat_g=fat,
        kcal=kcal,
        carbs_g=carbs,
        maintenance_kcal=round(maintenance),
        note=f"按{direction}推荐：估算维持热量约 {round(maintenance)} kcal（不含训练消耗）。",
    )


# ---------- 减重计划：目标日期 ↔ 每周速度、每日缺口、建议摄入、风险提示 ----------

# 建议速度：每周减体重的 0.5%–1%
PACE_SUGGEST_MIN_PCT = 0.5
PACE_SUGGEST_MAX_PCT = 1.0
# 风险提示：每周超过体重的 1% 提醒，超过 1.5% 警告（每日摄入低于 BMR 也警告）
PACE_CAUTION_PCT = 1.0
PACE_WARNING_PCT = 1.5
# 预计达标日期：用最近 28 天的称重趋势，少于 3 次不给
PROJECTION_WINDOW_DAYS = 28
PROJECTION_MIN_WEIGH_INS = 3
# 预计超过这么多天就不给具体日期（趋势几乎是平的，日期没有意义）
PROJECTION_MAX_DAYS = 3 * 365


def weekly_rate_for_date(current_kg: float, target_kg: float, today: date, target_date: date) -> float:
    """按目标日期反推每周要减多少 kg：(当前 − 目标) ÷ 剩余周数。"""
    days = (target_date - today).days
    if days <= 0:
        raise ValueError("目标日期必须晚于今天")
    return (current_kg - target_kg) / (days / 7.0)


def date_for_weekly_rate(current_kg: float, target_kg: float, today: date, weekly_kg: float) -> date:
    """按每周速度推算达标日期：今天 + (当前 − 目标) ÷ 每周速度 × 7 天，不足一天按一天算。"""
    if weekly_kg <= 0:
        raise ValueError("每周减重必须大于 0")
    days = math.ceil((current_kg - target_kg) / weekly_kg * 7.0 - 1e-9)
    return today + timedelta(days=max(days, 1))


def daily_deficit_kcal(weekly_kg: float) -> float:
    """每周减 weekly_kg，对应的每日热量缺口 = weekly_kg × 7700 ÷ 7。"""
    return weekly_kg * KCAL_PER_KG_BODY_WEIGHT / 7.0


def weekly_pct(weekly_kg: float, weight_kg: float) -> float:
    """每周减重占当前体重的百分比。"""
    return weekly_kg / weight_kg * 100.0


@dataclass(frozen=True)
class PaceRisk:
    level: str                    # 最高一级："ok" / "caution"（提醒）/ "warning"（警告）
    messages: tuple[tuple[str, str], ...] = ()  # (级别, 文字)，每条单独标级别


def pace_risk(weekly_kg: float, weight_kg: float, *, intakes: Mapping[str, float | None] | None = None,
              bmr: float | None = None) -> PaceRisk:
    """风险分级（只提示，不拦保存）：

    - 每周减重超过体重的 1.5% → 警告；超过 1% → 提醒
    - intakes 里任何一个每日摄入（如"建议每日摄入""设定的每日热量目标"）低于 BMR → 警告
    """
    messages: list[tuple[str, str]] = []
    pct = weekly_pct(weekly_kg, weight_kg)
    if pct > PACE_WARNING_PCT:
        messages.append(("warning", f"每周减 {weekly_kg:.2f} kg，占体重的 {pct:.1f}%，超过 {PACE_WARNING_PCT:g}%。"
                                    "减得太快容易流失肌肉，也难以坚持。"))
    elif pct > PACE_CAUTION_PCT:
        messages.append(("caution", f"每周减 {weekly_kg:.2f} kg，占体重的 {pct:.1f}%，"
                                    f"超过建议上限 {PACE_CAUTION_PCT:g}%。"))
    if bmr is not None:
        for label, kcal in (intakes or {}).items():
            if kcal is not None and kcal < bmr:
                messages.append(("warning", f"{label} {kcal:.0f} kcal 低于基础代谢 {bmr:.0f} kcal。"))
    levels = {lv for lv, _ in messages}
    level = "warning" if "warning" in levels else "caution" if "caution" in levels else "ok"
    return PaceRisk(level, tuple(messages))


@dataclass(frozen=True)
class LossPlan:
    """一份减重计划的全部计算结果。error 不为空时其余数值可能为 None。"""

    current_kg: float
    target_kg: float
    today: date
    mode: str                              # "date" = 定了日期，"rate" = 定了每周速度
    target_date: date | None = None
    weekly_kg: float | None = None
    days_left: int | None = None
    daily_deficit: float | None = None
    maintenance_kcal: float | None = None
    maintenance_source: str | None = None  # "adaptive"（实测反推）/ "formula"（公式估算）/ None
    suggested_kcal: float | None = None
    bmr: float | None = None
    suggest_min_kg: float | None = None    # 建议速度（体重的 0.5%–1%），kg/周
    suggest_max_kg: float | None = None
    suggest_date_early: date | None = None  # 按 1% 的速度达标的日期
    suggest_date_late: date | None = None   # 按 0.5% 的速度达标的日期
    risk: PaceRisk = PaceRisk("ok")
    error: str = ""

    @property
    def to_lose_kg(self) -> float:
        return self.current_kg - self.target_kg

    @property
    def pct(self) -> float | None:
        return weekly_pct(self.weekly_kg, self.current_kg) if self.weekly_kg else None


def loss_plan(
    current_kg: float,
    target_kg: float,
    today: date,
    *,
    mode: str,
    target_date: date | None = None,
    weekly_kg: float | None = None,
    adaptive_kcal: float | None = None,
    formula_kcal: float | None = None,
    bmr: float | None = None,
    manual_kcal: float | None = None,
) -> LossPlan:
    """按当前体重、目标体重和期限算出减重计划。

    - mode="date"：用 target_date 反推每周速度；mode="rate"：用 weekly_kg 推算达标日期。
    - 每日缺口 = 每周速度 × 7700 ÷ 7
    - 维持热量：有实测反推的 TDEE（adaptive_kcal）就用它，否则用公式估算（formula_kcal，
      应为 BMR × 活动系数 + 近期平均每日运动消耗）；两个都没有就不给建议摄入。
    - 建议每日摄入 = 维持热量 − 每日缺口，取整到 10 kcal。只是建议，用户自己决定是否采用。
    - 风险提示见 pace_risk：同时检查建议摄入和用户手动设定的每日热量目标（manual_kcal）。
    暂不支持增重：目标体重不低于当前体重时只返回 error。
    """
    base = dict(current_kg=current_kg, target_kg=target_kg, today=today, mode=mode, bmr=bmr)
    if target_kg >= current_kg:
        return LossPlan(**base, target_date=target_date, weekly_kg=weekly_kg,
                        error="目标体重不低于当前体重。减重计划暂不考虑增重和维持。")
    try:
        if mode == "date":
            if target_date is None:
                return LossPlan(**base, error="请填写目标日期或每周减重。")
            weekly_kg = weekly_rate_for_date(current_kg, target_kg, today, target_date)
        else:
            if weekly_kg is None:
                return LossPlan(**base, error="请填写目标日期或每周减重。")
            target_date = date_for_weekly_rate(current_kg, target_kg, today, weekly_kg)
    except ValueError as exc:
        return LossPlan(**base, target_date=target_date, weekly_kg=weekly_kg, error=f"{exc}。")

    deficit = daily_deficit_kcal(weekly_kg)
    if adaptive_kcal is not None:
        maintenance, source = adaptive_kcal, "adaptive"
    elif formula_kcal is not None:
        maintenance, source = formula_kcal, "formula"
    else:
        maintenance, source = None, None
    suggested = round((maintenance - deficit) / 10.0) * 10.0 if maintenance is not None else None

    smin = current_kg * PACE_SUGGEST_MIN_PCT / 100.0
    smax = current_kg * PACE_SUGGEST_MAX_PCT / 100.0
    intakes = {"建议每日摄入": suggested}
    if manual_kcal is not None and (suggested is None or abs(manual_kcal - suggested) >= 1):
        intakes["设定的每日热量目标"] = manual_kcal   # 采用了建议值时两者相同，不重复提示
    return LossPlan(
        **base,
        target_date=target_date,
        weekly_kg=weekly_kg,
        days_left=(target_date - today).days,
        daily_deficit=deficit,
        maintenance_kcal=maintenance,
        maintenance_source=source,
        suggested_kcal=suggested,
        suggest_min_kg=smin,
        suggest_max_kg=smax,
        suggest_date_early=date_for_weekly_rate(current_kg, target_kg, today, smax),
        suggest_date_late=date_for_weekly_rate(current_kg, target_kg, today, smin),
        risk=pace_risk(weekly_kg, current_kg, intakes=intakes, bmr=bmr),
    )


@dataclass(frozen=True)
class WeightTrendToday:
    weigh_ins: int                       # 窗口内的称重次数
    kg: float | None = None              # 趋势线在今天的值；称重不够时为 None
    slope_per_day: float | None = None


def weight_trend_today(
    weights: Mapping[date, float],
    today: date,
    *,
    window_days: int = PROJECTION_WINDOW_DAYS,
    min_weigh_ins: int = PROJECTION_MIN_WEIGH_INS,
) -> WeightTrendToday:
    """最近 window_days 天（含今天）称重的线性回归，在今天的取值。

    体重每天有 ±1 kg 的水分波动，用趋势值比用最后一次称重稳定得多；称重少于 min_weigh_ins 次时不给。
    """
    start = today - timedelta(days=window_days - 1)
    recent = {d: v for d, v in weights.items() if start <= d <= today}
    n = len(recent)
    if n < min_weigh_ins:
        return WeightTrendToday(n)
    origin = min(recent)
    fit = linear_regression([((d - origin).days, v) for d, v in recent.items()])
    if fit is None:
        return WeightTrendToday(n)
    slope, intercept = fit
    return WeightTrendToday(n, intercept + slope * (today - origin).days, slope)


@dataclass(frozen=True)
class GoalProjection:
    """按最近 28 天的称重趋势推算的达标日期。projected_date 为 None 时看 reason。"""

    weigh_ins: int
    weekly_kg: float | None = None         # 趋势速度（kg/周，负数 = 在下降）
    trend_today_kg: float | None = None    # 趋势线在今天的值
    projected_date: date | None = None
    days_vs_target: int | None = None      # 预计日期 − 设定日期（负数 = 提前）
    reached: bool = False
    reason: str = ""


def project_goal_date(
    weights: Mapping[date, float],
    today: date,
    target_kg: float,
    *,
    target_date: date | None = None,
    window_days: int = PROJECTION_WINDOW_DAYS,
    min_weigh_ins: int = PROJECTION_MIN_WEIGH_INS,
) -> GoalProjection:
    """按"当前速度"预计哪天达到目标体重。

    当前速度 = 最近 window_days 天（含今天）称重的线性回归斜率；以趋势线在今天的值为起点，
    预计天数 = (趋势值 − 目标) ÷ 每天下降量，向上取整。称重少于 min_weigh_ins 次时不给结果。
    """
    trend = weight_trend_today(weights, today, window_days=window_days, min_weigh_ins=min_weigh_ins)
    n = trend.weigh_ins
    if trend.kg is None:
        return GoalProjection(n, reason=f"最近 {window_days} 天只称了 {n} 次，至少 {min_weigh_ins} 次才能推算。")
    slope, trend_today = trend.slope_per_day, trend.kg
    weekly = slope * 7.0
    if trend_today <= target_kg:
        return GoalProjection(n, weekly, trend_today, reached=True, reason="按趋势已经达到目标体重。")
    if slope >= 0:
        return GoalProjection(n, weekly, trend_today, reason="最近体重没有在下降，按目前趋势到不了目标。")
    days = math.ceil((trend_today - target_kg) / -slope - 1e-9)
    if days > PROJECTION_MAX_DAYS:
        return GoalProjection(n, weekly, trend_today, reason="最近体重下降得很慢，按目前趋势要三年以上。")
    projected = today + timedelta(days=days)
    return GoalProjection(
        n, weekly, trend_today, projected,
        days_vs_target=(projected - target_date).days if target_date else None,
    )
