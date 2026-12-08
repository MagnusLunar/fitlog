"""营养计算。核心公式只有一个：

    营养值 = 每 100g 值 × 克数 / 100

kcal、蛋白质、脂肪、碳水是必填项；膳食纤维、糖、钠是可选项，None 表示"未知"而不是 0。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

OPTIONAL_FIELDS = ("fiber", "sugar", "sodium_mg")

KCAL_PER_G = {"protein": 4.0, "fat": 9.0, "carbs": 4.0}


@dataclass(frozen=True)
class Nutrition:
    kcal: float = 0.0
    protein: float = 0.0
    fat: float = 0.0
    carbs: float = 0.0
    fiber: float | None = None
    sugar: float | None = None
    sodium_mg: float | None = None

    def scaled(self, factor: float) -> "Nutrition":
        def opt(value: float | None) -> float | None:
            return None if value is None else value * factor

        return Nutrition(
            kcal=self.kcal * factor,
            protein=self.protein * factor,
            fat=self.fat * factor,
            carbs=self.carbs * factor,
            fiber=opt(self.fiber),
            sugar=opt(self.sugar),
            sodium_mg=opt(self.sodium_mg),
        )


def for_grams(per100: Nutrition, grams: float) -> Nutrition:
    """某食物 grams 克的营养值 = 每 100g 值 × 克数 / 100。"""
    if grams < 0:
        raise ValueError("克数不能为负")
    return per100.scaled(grams / 100.0)


def add_all(items: Iterable[Nutrition], *, strict_optional: bool = False) -> Nutrition:
    """求和。

    可选项（纤维 / 糖 / 钠）的处理：
    - strict_optional=False（每日汇总）：只加已知的；全部未知时结果为 None。
    - strict_optional=True（菜谱）：只要有一项未知，结果就是 None——
      部分已知的和会低估真实值，不如如实标为未知。
    """
    items = list(items)
    kcal = sum(n.kcal for n in items)
    protein = sum(n.protein for n in items)
    fat = sum(n.fat for n in items)
    carbs = sum(n.carbs for n in items)

    optional: dict[str, float | None] = {}
    for field in OPTIONAL_FIELDS:
        values = [getattr(n, field) for n in items]
        known = [v for v in values if v is not None]
        if not known or (strict_optional and len(known) != len(values)):
            optional[field] = None
        else:
            optional[field] = sum(known)
    return Nutrition(kcal=kcal, protein=protein, fat=fat, carbs=carbs, **optional)


def macro_kcal_share(protein: float, fat: float, carbs: float) -> dict[str, float]:
    """三大营养素的供能占比（%）：蛋白质 4、脂肪 9、碳水 4 kcal/g。全为 0 时占比都是 0。"""
    parts = {
        "protein": protein * KCAL_PER_G["protein"],
        "fat": fat * KCAL_PER_G["fat"],
        "carbs": carbs * KCAL_PER_G["carbs"],
    }
    total = sum(parts.values())
    if total <= 0:
        return {k: 0.0 for k in parts}
    return {k: v / total * 100.0 for k, v in parts.items()}


def kcal_from_macros(protein: float, fat: float, carbs: float) -> float:
    return protein * KCAL_PER_G["protein"] + fat * KCAL_PER_G["fat"] + carbs * KCAL_PER_G["carbs"]
