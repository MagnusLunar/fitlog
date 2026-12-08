"""趋势计算：移动平均、线性回归斜率。用于平滑体重的日常波动。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta


def moving_average(
    values: Mapping[date, float],
    days: Iterable[date],
    window: int = 7,
    min_points: int = 1,
) -> dict[date, float | None]:
    """按自然日的移动平均。

    对 days 里的每一天 d，取 [d − (window−1), d] 这 window 个自然日内**有记录**的值求平均。
    漏称的日子不补值、不算 0；窗口内的记录数少于 min_points 时结果为 None。
    """
    if window < 1:
        raise ValueError("window 必须 ≥ 1")
    result: dict[date, float | None] = {}
    for day in days:
        window_values = [
            values[d] for i in range(window)
            if (d := day - timedelta(days=i)) in values
        ]
        result[day] = sum(window_values) / len(window_values) if len(window_values) >= min_points else None
    return result


def linear_regression(points: Sequence[tuple[float, float]]) -> tuple[float, float] | None:
    """最小二乘直线 y = slope × x + intercept。少于 2 个点或 x 全相同时返回 None。"""
    n = len(points)
    if n < 2:
        return None
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    if sxx == 0:
        return None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    slope = sxy / sxx
    return slope, mean_y - slope * mean_x


def slope_per_day(values: Mapping[date, float]) -> float | None:
    """数值随日期变化的回归斜率（单位 / 天）。用回归而不是"末 − 首"，单日波动的影响小得多。"""
    if len(values) < 2:
        return None
    origin = min(values)
    fit = linear_regression([((day - origin).days, value) for day, value in values.items()])
    return fit[0] if fit else None
