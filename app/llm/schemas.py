"""LLM 结构化输出的格式定义。

这里不写数值范围约束（部分服务的严格 JSON Schema 模式不支持），范围由代码在拿到结果后校验。
所有字段都必填；"未知"用 null 表示。
"""

from __future__ import annotations

import inspect
import math
import types
from dataclasses import MISSING, dataclass, field, fields
from typing import Any, ClassVar, Literal, TypeVar, Union, get_args, get_origin, get_type_hints


class SchemaValidationError(ValueError):
    """LLM 输出的 JSON 不符合目标 schema 时抛出。"""


@dataclass(frozen=True)
class FieldInfo:
    """字段元信息（提供 .annotation，兼容原模型字段反射用法）。"""

    annotation: Any


class _SchemaMeta(type):
    @property
    def model_fields(cls) -> dict[str, FieldInfo]:
        hints = cls._get_field_hints()  # type: ignore[attr-defined]
        return {name: FieldInfo(annotation=ann) for name, ann in hints.items()}


S = TypeVar("S", bound="SchemaModel")


def _validate_value(value: Any, annotation: Any, path: str) -> Any:
    """按字段类型标注递归校验并转换 JSON 数据。"""
    origin = get_origin(annotation)

    if origin in (Union, types.UnionType):
        args = get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        allows_none = len(non_none) != len(args)
        if value is None:
            if allows_none:
                return None
            raise SchemaValidationError(f"{path}: 不能为空")
        if len(non_none) == 1:
            return _validate_value(value, non_none[0], path)
        for option in non_none:
            try:
                return _validate_value(value, option, path)
            except SchemaValidationError:
                continue
        raise SchemaValidationError(f"{path}: 类型不匹配（实际值 {value!r}）")

    if value is None:
        raise SchemaValidationError(f"{path}: 不能为空")

    if origin is Literal:
        allowed = get_args(annotation)
        if any(value == opt and type(value) is type(opt) for opt in allowed):
            return value
        raise SchemaValidationError(f"{path}: 取值 {value!r} 不在允许范围 {allowed!r} 内")

    if origin is list:
        if not isinstance(value, list):
            raise SchemaValidationError(f"{path}: 需要列表，实际为 {type(value).__name__}")
        item_type = get_args(annotation)[0] if get_args(annotation) else Any
        return [_validate_value(item, item_type, f"{path}[{idx}]") for idx, item in enumerate(value)]

    if isinstance(annotation, type) and issubclass(annotation, SchemaModel):
        return annotation.model_validate(value)

    if annotation is str:
        if isinstance(value, str):
            return value
        raise SchemaValidationError(f"{path}: 需要字符串，实际为 {type(value).__name__}")

    if annotation is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes"}:
                return True
            if lowered in {"false", "0", "no"}:
                return False
        raise SchemaValidationError(f"{path}: 需要布尔值，实际为 {value!r}")

    if annotation is int:
        if isinstance(value, bool):
            raise SchemaValidationError(f"{path}: 需要整数，不能是布尔值")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                pass
        raise SchemaValidationError(f"{path}: 需要整数，实际为 {value!r}")

    if annotation is float:
        if isinstance(value, bool):
            raise SchemaValidationError(f"{path}: 需要数字，不能是布尔值")
        if isinstance(value, (int, float)):
            num = float(value)
            if math.isfinite(num):
                return num
            raise SchemaValidationError(f"{path}: 不能为 NaN 或无穷大")
        if isinstance(value, str):
            try:
                num = float(value.strip())
            except ValueError:
                raise SchemaValidationError(f"{path}: 需要数字，实际为 {value!r}") from None
            if math.isfinite(num):
                return num
            raise SchemaValidationError(f"{path}: 不能为 NaN 或无穷大")
        raise SchemaValidationError(f"{path}: 需要数字，实际为 {type(value).__name__}")

    return value


def _type_to_json_schema(annotation: Any, defs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """把 Python 类型标注转成与原 Pydantic 严格模式完全一致的 JSON Schema 片段。"""
    origin = get_origin(annotation)

    if origin in (Union, types.UnionType):
        args = get_args(annotation)
        return {"anyOf": [_type_to_json_schema(a, defs) for a in args]}

    if annotation is type(None):
        return {"type": "null"}

    if origin is Literal:
        values = list(get_args(annotation))
        node: dict[str, Any] = {"enum": values}
        if values and all(isinstance(v, str) for v in values):
            node["type"] = "string"
        elif values and all(isinstance(v, bool) for v in values):
            node["type"] = "boolean"
        elif values and all(isinstance(v, int) and not isinstance(v, bool) for v in values):
            node["type"] = "integer"
        elif values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            node["type"] = "number"
        return node

    if origin is list:
        item_type = get_args(annotation)[0] if get_args(annotation) else Any
        return {"items": _type_to_json_schema(item_type, defs), "type": "array"}

    if isinstance(annotation, type) and issubclass(annotation, SchemaModel):
        name = annotation.__name__
        if name not in defs:
            defs[name] = annotation._build_object_schema(defs)
        return {"$ref": f"#/$defs/{name}"}

    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    raise TypeError(f"不支持生成 JSON Schema 的类型标注：{annotation!r}")


class SchemaModel(metaclass=_SchemaMeta):
    """LLM 结构化输出基类：纯 Python dataclass + 手写校验与 JSON Schema 生成。"""

    _raw_doc: ClassVar[str | None] = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # 在 @dataclass 生成默认签名 docstring 之前记住源码里手写的类说明
        cls._raw_doc = cls.__dict__.get("__doc__")

    @classmethod
    def _get_field_hints(cls) -> dict[str, Any]:
        hints = get_type_hints(cls)
        return {f.name: hints[f.name] for f in fields(cls)}

    @classmethod
    def _build_object_schema(cls, defs: dict[str, dict[str, Any]]) -> dict[str, Any]:
        hints = cls._get_field_hints()
        props: dict[str, Any] = {}
        for name, ann in hints.items():
            props[name] = _type_to_json_schema(ann, defs)
        schema: dict[str, Any] = {}
        if cls._raw_doc:
            schema["description"] = inspect.cleandoc(cls._raw_doc)
        schema["properties"] = props
        schema["required"] = list(props.keys())
        schema["type"] = "object"
        schema["additionalProperties"] = False
        return schema

    @classmethod
    def model_json_schema(cls) -> dict[str, Any]:
        defs: dict[str, dict[str, Any]] = {}
        body = cls._build_object_schema(defs)
        if defs:
            return {"$defs": defs, **body}
        return body

    @classmethod
    def model_validate(cls: type[S], data: Any) -> S:
        if not isinstance(data, dict):
            raise SchemaValidationError(f"{cls.__name__}: 需要 JSON 对象，实际为 {type(data).__name__}")
        hints = cls._get_field_hints()
        kwargs: dict[str, Any] = {}
        for f in fields(cls):
            if f.name in data:
                kwargs[f.name] = _validate_value(data[f.name], hints[f.name], f"{cls.__name__}.{f.name}")
            elif f.default is not MISSING:
                kwargs[f.name] = f.default
            elif f.default_factory is not MISSING:
                kwargs[f.name] = f.default_factory()
            else:
                raise SchemaValidationError(f"{cls.__name__}.{f.name}: 缺少必填字段")
        return cls(**kwargs)


@dataclass
class ParsedFoodItem(SchemaModel):
    name: str
    grams: float | None
    grams_estimated: bool
    state: Literal["raw", "cooked", "unknown"]


@dataclass
class ParsedFoodList(SchemaModel):
    items: list[ParsedFoodItem]


FoodCategory = Literal["主食", "菜肴", "肉蛋", "蔬果", "奶豆", "油脂", "零食饮料", "调味", "其他"]


@dataclass
class FoodEstimate(SchemaModel):
    name: str
    state: Literal["raw", "cooked", "na"]
    kcal: float
    protein: float
    fat: float
    carbs: float
    fiber: float | None
    sugar: float | None
    sodium_mg: float | None
    basis: str
    confidence: Literal["high", "medium", "low"]
    # 分类建议（固定 9 类之一，须与 services/foods.py::CATEGORIES 一致），只是建议，用户确认后才保存
    category: FoodCategory | None = None
    # 饮品含水比例（1～100，每 100g 计入多少 ml 饮水）；非饮品为 null
    drink_water_pct: float | None = None


@dataclass
class FoodEstimateList(SchemaModel):
    foods: list[FoodEstimate]


@dataclass
class SodiumDrinkItem(SchemaModel):
    name: str
    sodium_mg: float | None
    drink_water_pct: float | None


@dataclass
class SodiumDrinkList(SchemaModel):
    items: list[SodiumDrinkItem]


@dataclass
class FoodCategoryItem(SchemaModel):
    name: str
    category: str


@dataclass
class FoodCategoryList(SchemaModel):
    items: list[FoodCategoryItem]


MuscleCode = Literal["chest", "front_delt", "side_delt", "rear_delt", "lats", "upper_back", "lower_back", "biceps",
                     "triceps", "forearms", "abs", "quads", "hamstrings", "glutes", "adductors", "calves"]


@dataclass
class MovementSuggestion(SchemaModel):
    """新建动作时 AI 给出的分类建议（只是建议，用户确认后才保存）。"""

    name: str
    name_en: str
    aliases: list[str]
    body_part: Literal["胸", "背", "肩", "手臂", "腿", "臀", "核心", "全身", "有氧"]
    equipment: Literal["杠铃", "哑铃", "绳索", "器械", "史密斯", "自重", "壶铃", "弹力带", "有氧器械", "其他"]
    log_type: Literal["weight_reps", "bodyweight_reps", "time", "cardio"]
    intensity: Literal["major", "compound", "isolation", "bodyweight", "power", "core", "cardio"]
    per_side: bool
    met: float | None
    basis: str
    confidence: Literal["high", "medium", "low"]
    # 主要 / 次要肌群（训练评估按它统计每周组数）；旧的服务没给时为空
    primary_muscles: list[MuscleCode] = field(default_factory=list)
    secondary_muscles: list[MuscleCode] = field(default_factory=list)


@dataclass
class TrainingProposal(SchemaModel):
    """训练评估里 AI 提出的一条修改建议。由代码校验，用户点「采用」才生效。"""

    kind: Literal["kcal_param", "threshold", "movement", "training_day"]
    target: str            # 参数代码 / 阈值代码 / 动作名称 / 训练日名称
    field: str             # movement：intensity / primary_muscles / secondary_muscles；training_day：add / remove / replace；其他填 ""
    value: str             # 新的值；肌群用逗号分隔的代码；training_day 是要加入或换上的动作名（remove 时填要去掉的动作名）
    old_value: str | None  # training_day 的 replace：被换掉的动作名；其他填 null
    reason: str


@dataclass
class TrainingEvaluationOut(SchemaModel):
    report_md: str
    proposals: list[TrainingProposal]


@dataclass
class NutritionLabelScan(SchemaModel):
    """拍照识别食品包装营养成分表的原始读数（不做单位或每份换算）。"""

    found: bool
    basis: Literal["per100g", "per100ml", "perServing"] | None
    serving_size: float | None
    serving_unit: Literal["g", "ml"] | None
    energy_value: float | None
    energy_unit: Literal["kJ", "kcal"] | None
    protein_g: float | None
    fat_g: float | None
    carbs_g: float | None
    fiber_g: float | None
    sugar_g: float | None
    sodium_value: float | None
    sodium_unit: Literal["mg", "g"] | None
    name_guess: str | None
    notes: str | None


@dataclass
class PhotoItem(SchemaModel):
    name: str
    grams: float
    weighed: bool
    state: Literal["raw", "cooked", "na"]
    kcal_100g: float
    protein_100g: float
    fat_100g: float
    carb_100g: float


@dataclass
class PhotoScan(SchemaModel):
    kind: Literal["label", "meal", "none"]
    label: NutritionLabelScan | None
    items: list[PhotoItem]
