"""营养成分表识别结果的纯函数换算（把标签原始数值统一换算成每 100g）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

KJ_PER_KCAL = 4.184

NOT_FOUND_MESSAGE = "没认出营养成分表，换个角度、拍清楚一点再试"


class LabelScanError(ValueError):
    """无法从识别结果得到有效营养成分表数据时抛出。"""


class LabelScanLike(Protocol):
    found: bool
    basis: str | None
    serving_size: float | None
    serving_unit: str | None
    energy_value: float | None
    energy_unit: str | None
    protein_g: float | None
    fat_g: float | None
    carbs_g: float | None
    fiber_g: float | None
    sugar_g: float | None
    sodium_value: float | None
    sodium_unit: str | None
    name_guess: str | None
    notes: str | None


@dataclass(frozen=True)
class LabelPer100:
    """换算后的每 100g 表单预填值（数值已按表单精度取整；未识别出的为 None）。"""

    kcal: float | None
    protein: float | None
    fat: float | None
    carbs: float | None
    fiber: float | None
    sugar: float | None
    sodium_mg: float | None
    name_guess: str
    hints: tuple[str, ...]
    notes: str


def _fmt_size(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _scale_round(value: float | None, factor: float, digits: int) -> float | None:
    if value is None:
        return None
    clamped = max(0.0, float(value))
    return round(clamped * factor, digits)


def convert_label_to_per100(scan: LabelScanLike) -> LabelPer100:
    """把 AI 照抄的标签原始值换算成每 100g（表单精度：热量/宏量/纤维/糖 2 位小数，钠 1 位小数）。"""
    if not scan.found:
        raise LabelScanError(NOT_FOUND_MESSAGE)

    has_any_core = any(
        v is not None for v in (scan.energy_value, scan.protein_g, scan.fat_g, scan.carbs_g)
    )
    if not has_any_core:
        raise LabelScanError(NOT_FOUND_MESSAGE)

    basis = scan.basis or "per100g"
    hints: list[str] = []

    if basis == "perServing":
        if scan.serving_size is None or scan.serving_size <= 0:
            raise LabelScanError("标签按每份标注，但没认出每份重量，换个角度、拍清楚一点再试")
        factor = 100.0 / float(scan.serving_size)
        unit = scan.serving_unit if scan.serving_unit in ("g", "ml") else "g"
        hints.append(f"标签按每份 {_fmt_size(float(scan.serving_size))}{unit} 标注，已换算成每 100g")
        if unit == "ml":
            hints.append("标签以 ml 为单位，已按 1ml ≈ 1g 处理")
    elif basis == "per100ml":
        factor = 1.0
        hints.append("标签按每 100ml 标注，已按 1ml ≈ 1g 处理")
    else:
        factor = 1.0

    # 能量：kJ ÷ 4.184 = kcal；未标单位时按中文国标默认 kJ
    kcal: float | None = None
    if scan.energy_value is not None:
        raw_energy = max(0.0, float(scan.energy_value))
        energy_unit = scan.energy_unit or "kJ"
        raw_kcal = raw_energy / KJ_PER_KCAL if energy_unit == "kJ" else raw_energy
        kcal = round(raw_kcal * factor, 2)

    protein = _scale_round(scan.protein_g, factor, 2)
    fat = _scale_round(scan.fat_g, factor, 2)
    carbs = _scale_round(scan.carbs_g, factor, 2)
    fiber = _scale_round(scan.fiber_g, factor, 2)
    sugar = _scale_round(scan.sugar_g, factor, 2)

    # 钠：单位为 g 时 ×1000 变成 mg
    sodium_mg: float | None = None
    if scan.sodium_value is not None:
        raw_sodium = max(0.0, float(scan.sodium_value))
        mg = raw_sodium * 1000.0 if scan.sodium_unit == "g" else raw_sodium
        sodium_mg = round(mg * factor, 1)

    return LabelPer100(
        kcal=kcal,
        protein=protein,
        fat=fat,
        carbs=carbs,
        fiber=fiber,
        sugar=sugar,
        sodium_mg=sodium_mg,
        name_guess=(scan.name_guess or "").strip()[:100],
        hints=tuple(hints),
        notes=(scan.notes or "").strip()[:300],
    )
