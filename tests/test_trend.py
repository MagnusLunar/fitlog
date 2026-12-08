"""移动平均与回归斜率。"""

from datetime import date, timedelta

import pytest

from app.core.trend import linear_regression, moving_average, slope_per_day

D = date(2026, 3, 1)


def day(offset: int) -> date:
    return D + timedelta(days=offset)


def test_moving_average_full_window():
    values = {day(i): 80.0 - i * 0.1 for i in range(7)}  # 80.0 … 79.4
    result = moving_average(values, [day(6)])
    assert result[day(6)] == pytest.approx(sum(values.values()) / 7)


def test_moving_average_uses_only_recorded_days():
    # 7 天窗口里只称了 3 次：只对这 3 次求平均，漏称的日子不当作 0
    values = {day(0): 80.0, day(3): 79.0, day(6): 78.0}
    assert moving_average(values, [day(6)])[day(6)] == pytest.approx(79.0)
    # 窗口右移一天后，第 0 天的记录滑出窗口
    assert moving_average(values, [day(7)])[day(7)] == pytest.approx(78.5)


def test_moving_average_window_is_calendar_days_including_today():
    values = {day(0): 82.0, day(7): 80.0}
    # 第 7 天的窗口是第 1–7 天，不包含第 0 天
    assert moving_average(values, [day(7)])[day(7)] == pytest.approx(80.0)
    assert moving_average(values, [day(6)])[day(6)] == pytest.approx(82.0)


def test_moving_average_none_when_no_data_in_window():
    values = {day(0): 80.0}
    result = moving_average(values, [day(0), day(6), day(7)])
    assert result[day(0)] == 80.0 and result[day(6)] == 80.0
    assert result[day(7)] is None
    assert moving_average({}, [day(0)])[day(0)] is None


def test_moving_average_min_points_and_window_validation():
    values = {day(0): 80.0, day(1): 81.0}
    assert moving_average(values, [day(1)], min_points=3)[day(1)] is None
    assert moving_average(values, [day(1)], window=1)[day(1)] == 81.0
    with pytest.raises(ValueError):
        moving_average(values, [day(1)], window=0)


def test_linear_regression_exact_line():
    slope, intercept = linear_regression([(0, 1.0), (1, 3.0), (2, 5.0)])
    assert slope == pytest.approx(2.0) and intercept == pytest.approx(1.0)


def test_linear_regression_degenerate():
    assert linear_regression([]) is None
    assert linear_regression([(1, 2.0)]) is None
    assert linear_regression([(1, 2.0), (1, 3.0)]) is None  # x 全相同


def test_slope_per_day_steady_loss():
    # 每天 −0.1 kg，中间漏称两天
    values = {day(i): 80.0 - 0.1 * i for i in range(15) if i not in (4, 9)}
    assert slope_per_day(values) == pytest.approx(-0.1)


def test_slope_per_day_is_robust_to_a_single_outlier():
    values = {day(i): 80.0 - 0.1 * i for i in range(15)}
    values[day(14)] += 1.5  # 最后一天吃多了、水分波动
    naive = (values[day(14)] - values[day(0)]) / 14      # "末 − 首"：+0.007，方向都反了
    assert naive > 0
    assert slope_per_day(values) < 0                      # 回归仍然看得出在下降
    assert slope_per_day({day(0): 80.0}) is None
