"""自制菜谱的熟重换算。

称重用户的做法：做菜前称每种原料的**生重**，出锅后称整道菜的**熟后总重**。
烹饪只改变水分（蒸发或吸水），营养总量不变，所以：

    熟重每 100g 营养值 = Σ(原料每 100g 值 × 原料生重 / 100) / 熟后总重 × 100

之后吃多少克熟菜，就用这个每 100g 值按熟重计算。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.core.nutrition import Nutrition, add_all, for_grams


def recipe_totals(ingredients: Sequence[tuple[Nutrition, float]]) -> Nutrition:
    """整道菜的营养总量。ingredients: [(原料每 100g 值, 原料生重 g), ...]"""
    return add_all((for_grams(per100, grams) for per100, grams in ingredients), strict_optional=True)


def recipe_per_100g(ingredients: Sequence[tuple[Nutrition, float]], cooked_weight_g: float) -> Nutrition:
    """熟重每 100g 的营养值。"""
    if not ingredients:
        raise ValueError("至少需要一种原料")
    if cooked_weight_g <= 0:
        raise ValueError("熟后总重必须大于 0")
    return recipe_totals(ingredients).scaled(100.0 / cooked_weight_g)


def raw_weight(ingredients: Sequence[tuple[Nutrition, float]]) -> float:
    return sum(grams for _, grams in ingredients)
