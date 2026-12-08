"""减重计划的纯计算：日期 ↔ 速度换算、每日缺口、建议摄入、风险分级、预计达标日期（app/core/energy.py）。"""

from datetime import date, timedelta

import pytest

from app.core.energy import (
    date_for_weekly_rate,
    daily_deficit_kcal,
    loss_plan,
    pace_risk,
    project_goal_date,
    weekly_rate_for_date,
)

TODAY = date(2027, 1, 4)


# ---------- 换算 ----------

def test_weekly_rate_for_date():
    assert weekly_rate_for_date(80, 76, TODAY, TODAY + timedelta(days=56)) == pytest.approx(0.5)
    assert weekly_rate_for_date(80, 79, TODAY, TODAY + timedelta(days=14)) == pytest.approx(0.5)
    for bad in (TODAY, TODAY - timedelta(days=1)):
        with pytest.raises(ValueError):
            weekly_rate_for_date(80, 76, TODAY, bad)


def test_date_for_weekly_rate_rounds_up():
    assert date_for_weekly_rate(80, 76, TODAY, 0.5) == TODAY + timedelta(days=56)
    # 1 kg ÷ 0.3 kg/周 = 23.33 天 → 24 天
    assert date_for_weekly_rate(80, 79, TODAY, 0.3) == TODAY + timedelta(days=24)
    # 很快也至少是明天
    assert date_for_weekly_rate(80, 79.99, TODAY, 3) == TODAY + timedelta(days=1)
    with pytest.raises(ValueError):
        date_for_weekly_rate(80, 76, TODAY, 0)


def test_round_trip():
    target_date = date_for_weekly_rate(83.4, 75, TODAY, 0.6)
    rate = weekly_rate_for_date(83.4, 75, TODAY, target_date)
    assert rate == pytest.approx(0.6, abs=0.01) and rate <= 0.6 + 1e-9


def test_daily_deficit():
    assert daily_deficit_kcal(0.5) == pytest.approx(550)
    assert daily_deficit_kcal(1.0) == pytest.approx(1100)


# ---------- 风险分级 ----------

def test_pace_risk_levels_by_percent():
    # 80 kg：1% = 0.8 kg/周，1.5% = 1.2 kg/周；"超过"才提示，等于不算
    assert pace_risk(0.8, 80).level == "ok"
    assert pace_risk(0.81, 80).level == "caution"
    assert pace_risk(1.2, 80).level == "caution"
    risk = pace_risk(1.21, 80)
    assert risk.level == "warning" and "1.5%" in risk.messages[0][1]


def test_pace_risk_intake_below_bmr_is_warning():
    risk = pace_risk(0.5, 80, intakes={"建议每日摄入": 1500, "设定的每日热量目标": 1700}, bmr=1600)
    assert risk.level == "warning"
    assert risk.messages == (("warning", "建议每日摄入 1500 kcal 低于基础代谢 1600 kcal。"),)
    # 速度提醒 + 摄入警告：每条各自标级别，总级别取最高
    risk = pace_risk(1.0, 80, intakes={"x": 1500}, bmr=1600)
    assert risk.level == "warning" and [lv for lv, _ in risk.messages] == ["caution", "warning"]
    # 没有 BMR（个人资料不全）时不检查摄入；None 的摄入跳过
    assert pace_risk(0.5, 80, intakes={"x": 900}).level == "ok"
    assert pace_risk(0.5, 80, intakes={"x": None}, bmr=1600).level == "ok"


# ---------- 整份计划 ----------

def test_plan_by_date_uses_adaptive_tdee_first():
    plan = loss_plan(80, 76, TODAY, mode="date", target_date=TODAY + timedelta(days=56),
                     adaptive_kcal=2504, formula_kcal=2300, bmr=1700, manual_kcal=1800)
    assert plan.error == ""
    assert plan.weekly_kg == pytest.approx(0.5) and plan.days_left == 56
    assert plan.daily_deficit == pytest.approx(550)
    assert plan.maintenance_source == "adaptive" and plan.maintenance_kcal == 2504
    assert plan.suggested_kcal == 1950                  # 2504 − 550 = 1954 → 取整到 10
    assert plan.pct == pytest.approx(0.625) and plan.risk.level == "ok"
    assert plan.to_lose_kg == pytest.approx(4)
    # 建议速度 0.5%–1%：0.4–0.8 kg/周 → 35 天（1%）到 70 天（0.5%）
    assert plan.suggest_min_kg == pytest.approx(0.4) and plan.suggest_max_kg == pytest.approx(0.8)
    assert plan.suggest_date_early == TODAY + timedelta(days=35)
    assert plan.suggest_date_late == TODAY + timedelta(days=70)


def test_plan_by_rate_falls_back_to_formula():
    plan = loss_plan(80, 76, TODAY, mode="rate", weekly_kg=1.0, formula_kcal=2300, bmr=1700)
    assert plan.target_date == TODAY + timedelta(days=28)
    assert plan.maintenance_source == "formula" and plan.suggested_kcal == 1200
    # 1.25%/周 → 提醒；1200 < BMR 1700 → 警告
    assert plan.risk.level == "warning"
    assert [lv for lv, _ in plan.risk.messages] == ["caution", "warning"]


def test_plan_manual_kcal_is_checked_against_bmr():
    plan = loss_plan(80, 76, TODAY, mode="rate", weekly_kg=0.5, formula_kcal=2600, bmr=1700, manual_kcal=1500)
    assert plan.suggested_kcal == 2050
    assert plan.risk.messages == (("warning", "设定的每日热量目标 1500 kcal 低于基础代谢 1700 kcal。"),)
    # 采用了建议值（两者相同）时只提示一次
    plan = loss_plan(80, 76, TODAY, mode="rate", weekly_kg=0.5, formula_kcal=2100, bmr=1700, manual_kcal=1550)
    assert plan.suggested_kcal == 1550
    assert plan.risk.messages == (("warning", "建议每日摄入 1550 kcal 低于基础代谢 1700 kcal。"),)


def test_plan_without_maintenance_has_no_suggestion():
    plan = loss_plan(80, 76, TODAY, mode="rate", weekly_kg=0.5)
    assert plan.error == "" and plan.daily_deficit == pytest.approx(550)
    assert plan.maintenance_kcal is None and plan.suggested_kcal is None and plan.maintenance_source is None


def test_plan_errors():
    assert "暂不考虑增重" in loss_plan(76, 80, TODAY, mode="rate", weekly_kg=0.5).error
    assert "暂不考虑增重" in loss_plan(76, 76, TODAY, mode="rate", weekly_kg=0.5).error
    assert "请填写" in loss_plan(80, 76, TODAY, mode="date").error
    assert "请填写" in loss_plan(80, 76, TODAY, mode="rate").error
    assert "晚于今天" in loss_plan(80, 76, TODAY, mode="date", target_date=TODAY).error
    assert "大于 0" in loss_plan(80, 76, TODAY, mode="rate", weekly_kg=0).error


# ---------- 预计达标日期 ----------

def _line(end: date, n: int, step_days: int, start_kg: float, per_day: float) -> dict[date, float]:
    """从 end 往前每 step_days 天一个称重点，体重按 per_day 线性变化，end 当天为 start_kg。"""
    return {end - timedelta(days=i * step_days): start_kg - per_day * i * step_days for i in range(n)}


def test_projection_on_a_straight_line():
    # 每天降 0.1 kg，今天在 80 → 目标 78 需要 20 天
    weights = _line(TODAY, 5, 3, 80.0, -0.1)
    assert weights[TODAY] == pytest.approx(80.0) and weights[TODAY - timedelta(days=3)] == pytest.approx(80.3)
    p = project_goal_date(weights, TODAY, 78, target_date=TODAY + timedelta(days=30))
    assert p.weigh_ins == 5 and p.weekly_kg == pytest.approx(-0.7)
    assert p.trend_today_kg == pytest.approx(80.0)
    assert p.projected_date == TODAY + timedelta(days=20)
    assert p.days_vs_target == -10                       # 比设定日期早 10 天
    assert project_goal_date(weights, TODAY, 78).days_vs_target is None


def test_projection_starts_from_trend_not_last_weigh_in():
    # 最后一次称重比趋势高（喝了水），推算从趋势线在今天的值开始
    weights = {TODAY - timedelta(days=14): 81.4, TODAY - timedelta(days=7): 80.7, TODAY - timedelta(days=2): 80.6}
    p = project_goal_date(weights, TODAY, 78)
    assert p.trend_today_kg < 80.6 and p.projected_date is not None


def test_projection_needs_three_weigh_ins_in_28_days():
    weights = {TODAY: 80.0, TODAY - timedelta(days=5): 80.5, TODAY - timedelta(days=28): 82.0}  # 28 天前的不算
    p = project_goal_date(weights, TODAY, 78)
    assert p.weigh_ins == 2 and p.projected_date is None and "至少 3 次" in p.reason
    weights[TODAY - timedelta(days=27)] = 82.0                                                  # 窗口第一天算
    assert project_goal_date(weights, TODAY, 78).weigh_ins == 3


def test_projection_when_not_losing_or_already_there():
    flat = {TODAY - timedelta(days=i): 80.0 for i in (0, 7, 14)}
    p = project_goal_date(flat, TODAY, 78)
    assert p.projected_date is None and "没有在下降" in p.reason
    rising = _line(TODAY, 4, 5, 80.0, 0.05)
    assert "没有在下降" in project_goal_date(rising, TODAY, 78).reason
    reached = project_goal_date(_line(TODAY, 4, 5, 77.5, -0.1), TODAY, 78)
    assert reached.reached and reached.projected_date is None
    slow = project_goal_date(_line(TODAY, 4, 7, 90.0, -0.001), TODAY, 78)
    assert slow.projected_date is None and "三年" in slow.reason


# ---------- 趋势体重 ----------

def test_weight_trend_today():
    from app.core.energy import weight_trend_today

    weights = _line(TODAY, 4, 7, 80.0, -0.1)            # 每周一次，每天 −0.1 kg，今天 80.0
    trend = weight_trend_today(weights, TODAY)
    assert trend.weigh_ins == 4 and trend.kg == pytest.approx(80.0) and trend.slope_per_day == pytest.approx(-0.1)
    # 今天没称：趋势线外推到今天
    del weights[TODAY]
    assert weight_trend_today(weights, TODAY).kg == pytest.approx(80.0)
    # 不够 3 次不给
    few = {TODAY: 80.0, TODAY - timedelta(days=3): 80.5}
    assert weight_trend_today(few, TODAY).kg is None and weight_trend_today(few, TODAY).weigh_ins == 2
