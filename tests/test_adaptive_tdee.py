"""自适应 TDEE：用摄入和体重趋势反推每日总消耗。"""

from datetime import date, timedelta

import pytest

from app.core.energy import adaptive_tdee

START = date(2026, 3, 1)
END = START + timedelta(days=27)   # 28 天窗口


def _days(n=28):
    return [START + timedelta(days=i) for i in range(n)]


def test_stable_weight_means_tdee_equals_intake():
    intake = {d: 2400.0 for d in _days()}
    weights = {d: 80.0 for d in _days()}
    result = adaptive_tdee(intake, weights, START, END)
    assert result.tdee == pytest.approx(2400)
    assert (result.intake_days, result.weight_days, result.window_days) == (28, 28, 28)
    assert result.slope_kg_per_day == pytest.approx(0) and result.reason == ""


def test_losing_weight_means_tdee_above_intake():
    # 每天吃 2000，体重每天掉 0.05 kg（每周 0.35 kg）：缺口 = 0.05 × 7700 = 385 kcal/天
    intake = {d: 2000.0 for d in _days()}
    weights = {d: 80.0 - 0.05 * i for i, d in enumerate(_days())}
    result = adaptive_tdee(intake, weights, START, END)
    assert result.slope_kg_per_day == pytest.approx(-0.05)
    assert result.avg_intake == pytest.approx(2000)
    assert result.tdee == pytest.approx(2000 + 0.05 * 7700)   # 2385


def test_gaining_weight_means_tdee_below_intake():
    intake = {d: 3000.0 for d in _days()}
    weights = {d: 70.0 + 0.03 * i for i, d in enumerate(_days())}
    assert adaptive_tdee(intake, weights, START, END).tdee == pytest.approx(3000 - 0.03 * 7700)


def test_incomplete_days_are_excluded_from_average_intake():
    intake = {d: 2200.0 for d in _days()}
    for d in _days()[:6]:
        intake[d] = 300.0          # 这 6 天只记了一点：不算完整记录日
    del intake[_days()[10]]        # 有一天完全没记
    weights = {d: 80.0 for d in _days()}
    result = adaptive_tdee(intake, weights, START, END, min_complete_kcal=800)
    assert result.intake_days == 21
    assert result.avg_intake == pytest.approx(2200)   # 没有被 300 kcal 的日子拉低
    assert result.tdee == pytest.approx(2200)
    # 阈值调低后，那 6 天也算进来
    lowered = adaptive_tdee(intake, weights, START, END, min_complete_kcal=200)
    assert lowered.intake_days == 27 and lowered.avg_intake < 2200


def test_regression_ignores_single_day_fluctuation():
    intake = {d: 2000.0 for d in _days()}
    weights = {d: 80.0 - 0.05 * i for i, d in enumerate(_days())}
    weights[END] += 1.2            # 最后一天水分波动 +1.2 kg
    result = adaptive_tdee(intake, weights, START, END)
    # "末 − 首"会得出体重几乎没变（TDEE ≈ 2040）；回归的结果仍然接近 2385
    assert result.tdee == pytest.approx(2385, abs=130)
    assert result.tdee > 2250


def test_sparse_weigh_ins_are_enough_if_spread_out():
    intake = {d: 2000.0 for d in _days()}
    weights = {START + timedelta(days=i): 80.0 - 0.05 * i for i in (0, 5, 11, 16, 22, 27)}
    result = adaptive_tdee(intake, weights, START, END)
    assert result.weight_days == 6 and result.tdee == pytest.approx(2385)


def test_weekly_weigh_ins_are_enough():
    # 每周称一次：28 天窗口里正好 4 次，跨度 21 天
    intake = {d: 2000.0 for d in _days()}
    weights = {START + timedelta(days=i): 80.0 - 0.05 * i for i in (0, 7, 14, 21)}
    result = adaptive_tdee(intake, weights, START, END)
    assert result.weight_days == 4 and result.tdee == pytest.approx(2385)


def test_requires_14_complete_days():
    intake = {d: 2000.0 for d in _days()[:13]}
    weights = {d: 80.0 for d in _days()}
    result = adaptive_tdee(intake, weights, START, END)
    assert result.tdee is None and result.intake_days == 13
    assert "只有 13 天" in result.reason and "14" in result.reason
    intake[_days()[13]] = 2000.0
    assert adaptive_tdee(intake, weights, START, END).tdee == pytest.approx(2000)


def test_requires_enough_weigh_ins_and_span():
    intake = {d: 2000.0 for d in _days()}
    few = {START + timedelta(days=i): 80.0 for i in (0, 10, 20)}
    result = adaptive_tdee(intake, few, START, END)
    assert result.tdee is None and "3 次体重记录" in result.reason and "4" in result.reason
    clustered = {d: 80.0 for d in _days()[:8]}        # 8 次，但都挤在前 8 天
    result = adaptive_tdee(intake, clustered, START, END)
    assert result.tdee is None and "跨度只有 7 天" in result.reason


def test_only_data_inside_the_window_counts():
    intake = {START - timedelta(days=i): 5000.0 for i in range(1, 30)}   # 窗口之前的数据
    intake.update({d: 2000.0 for d in _days()})
    weights = {START - timedelta(days=40): 95.0}
    weights.update({d: 80.0 for d in _days()})
    result = adaptive_tdee(intake, weights, START, END)
    assert result.tdee == pytest.approx(2000) and result.weight_days == 28


def test_implausible_result_carries_a_warning():
    intake = {d: 900.0 for d in _days()}
    weights = {d: 80.0 + 0.05 * i for i, d in enumerate(_days())}   # 吃 900 还每天涨 50 g：记录肯定不全
    result = adaptive_tdee(intake, weights, START, END)
    assert result.tdee == pytest.approx(900 - 385) and "不太合理" in result.warning
    normal = adaptive_tdee({d: 2000.0 for d in _days()}, {d: 80.0 for d in _days()}, START, END)
    assert normal.warning == ""
