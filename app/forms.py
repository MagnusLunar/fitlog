"""表单取值与校验的小工具。校验失败抛 FormError，消息直接显示给用户。"""

from __future__ import annotations


from app.web import Request
from starlette.datastructures import FormData

from app.core.nutrition import Nutrition, kcal_from_macros


class FormError(ValueError):
    pass


async def form_data(request: Request) -> FormData:
    """路由依赖：取整个表单（字段多、或有重复字段的表单用它，比逐个声明参数清楚）。"""
    return await request.form()


def text_field(form: FormData, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def per100_from_form(form: FormData, prefix: str = "") -> Nutrition:
    """读取并校验一组每 100g 营养值。手动录入和 AI 估算的确认都走这里——
    LLM 给出的数字同样要过这道校验，并由用户确认后才入库。"""
    def field(name: str, label: str, max_value: float, required: bool = False) -> float | None:
        return parse_float(form.get(prefix + name), label, min_value=0, max_value=max_value, required=required)

    kcal = field("kcal", "热量", 900, required=True)
    protein = field("protein", "蛋白质", 100, required=True)
    fat = field("fat", "脂肪", 100, required=True)
    carbs = field("carbs", "碳水", 100, required=True)
    fiber = field("fiber", "膳食纤维", 100)
    sugar = field("sugar", "糖", 100)
    sodium = field("sodium_mg", "钠", 40000)
    if protein + fat + carbs > 100.5:
        raise FormError("每 100g 食物里，蛋白质 + 脂肪 + 碳水不可能超过 100g，请检查是否填成了整包的数值")
    if sugar is not None and sugar > carbs + 0.5:
        raise FormError("糖是碳水的一部分，不能超过碳水")
    return Nutrition(kcal=kcal, protein=protein, fat=fat, carbs=carbs,
                     fiber=fiber, sugar=sugar, sodium_mg=sodium)


def drink_water_pct_from_form(form: FormData, prefix: str = "") -> float | None:
    """读取并校验饮品含水比例：勾选「饮品」时必填且范围为 1～100；未勾选返回 None。"""
    if not form.get(prefix + "is_drink"):
        return None
    return parse_float(
        form.get(prefix + "drink_water_pct"),
        "每 100g 计入饮水量",
        min_value=1,
        max_value=100,
        required=True,
    )


def kcal_hint(n: Nutrition) -> str | None:
    """热量与三大营养素折算值差得多时给个提醒（不阻止保存：含酒精、高纤维的食物本来就对不上）。"""
    estimated = kcal_from_macros(n.protein, n.fat, n.carbs)
    if abs(estimated - n.kcal) > max(20.0, 0.2 * max(n.kcal, estimated)):
        return (f"按三大营养素折算约 {estimated:.0f} kcal（蛋白质 ×4 + 脂肪 ×9 + 碳水 ×4），"
                f"与填写的 {n.kcal:.0f} kcal 相差较大，请核对。")
    return None


def parse_float(
    raw: str | None,
    label: str,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    required: bool = False,
) -> float | None:
    text = (raw or "").strip().replace(",", ".").replace("，", ".")
    if not text:
        if required:
            raise FormError(f"请填写{label}")
        return None
    try:
        value = float(text)
    except ValueError:
        raise FormError(f"{label}必须是数字") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise FormError(f"{label}必须是数字")
    if min_value is not None and value < min_value:
        raise FormError(f"{label}不能小于 {min_value:g}")
    if max_value is not None and value > max_value:
        raise FormError(f"{label}不能大于 {max_value:g}")
    return value


def parse_int(
    raw: str | None,
    label: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    required: bool = False,
) -> int | None:
    value = parse_float(raw, label, min_value=min_value, max_value=max_value, required=required)
    if value is None:
        return None
    if value != int(value):
        raise FormError(f"{label}必须是整数")
    return int(value)


def parse_choice(raw: str | None, label: str, choices, *, required: bool = False) -> str | None:
    text = (raw or "").strip()
    if not text:
        if required:
            raise FormError(f"请选择{label}")
        return None
    if text not in choices:
        raise FormError(f"{label}的取值无效")
    return text
