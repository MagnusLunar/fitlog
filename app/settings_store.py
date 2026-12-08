"""可在网页上修改的配置：按组存进 settings 表，每组一行 JSON。"""

from __future__ import annotations

import json
import logging
import math
import types
from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from typing import Any, ClassVar, Literal, TypeVar, Union, get_args, get_origin, get_type_hints

from sqlalchemy.orm import Session

from app.config import get_config
from app.models import Setting

log = logging.getLogger(__name__)


class ValidationError(ValueError):
    """配置 JSON 字段类型或取值不合法时抛出，由 load() 捕获并回退默认值。"""


def _coerce_value(value: Any, annotation: Any, field_name: str) -> Any:
    """把 JSON / Python 输入按字段类型转换成目标值（兼容原 Pydantic 存下的历史 JSON）。"""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        allows_none = len(non_none) != len(args)
        if value is None:
            if allows_none:
                return None
            raise ValidationError(f"字段 {field_name} 不能为空")
        if len(non_none) == 1:
            return _coerce_value(value, non_none[0], field_name)

    if value is None:
        raise ValidationError(f"字段 {field_name} 不能为空")

    if origin is Literal:
        allowed = get_args(annotation)
        if any(value == opt and type(value) is type(opt) for opt in allowed):
            return value
        raise ValidationError(f"字段 {field_name} 取值 {value!r} 不在允许范围 {allowed!r} 内")

    if annotation is str:
        if isinstance(value, str):
            return value
        raise ValidationError(f"字段 {field_name} 需要字符串，实际为 {type(value).__name__}")

    if annotation is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes", "on", "t", "y"}:
                return True
            if lowered in {"false", "0", "no", "off", "f", "n"}:
                return False
        raise ValidationError(f"字段 {field_name} 无法转为布尔值：{value!r}")

    if annotation is int:
        if isinstance(value, bool):
            raise ValidationError(f"字段 {field_name} 需要整数，不能是布尔值")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if math.isfinite(value) and value.is_integer():
                return int(value)
            raise ValidationError(f"字段 {field_name} 需要整数，实际为 {value!r}")
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                raise ValidationError(f"字段 {field_name} 无法转为整数：{value!r}") from None
        raise ValidationError(f"字段 {field_name} 需要整数，实际为 {type(value).__name__}")

    if annotation is float:
        if isinstance(value, bool):
            raise ValidationError(f"字段 {field_name} 需要数字，不能是布尔值")
        if isinstance(value, (int, float)):
            num = float(value)
            if not math.isfinite(num):
                raise ValidationError(f"字段 {field_name} 不能为 NaN 或无穷大")
            return num
        if isinstance(value, str):
            try:
                num = float(value.strip())
            except ValueError:
                raise ValidationError(f"字段 {field_name} 无法转为数字：{value!r}") from None
            if not math.isfinite(num):
                raise ValidationError(f"字段 {field_name} 不能为 NaN 或无穷大")
            return num
        raise ValidationError(f"字段 {field_name} 需要数字，实际为 {type(value).__name__}")

    if annotation is date:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                raise ValidationError(f"字段 {field_name} 日期格式无效：{value!r}") from None
        raise ValidationError(f"字段 {field_name} 需要日期，实际为 {type(value).__name__}")

    return value


@dataclass
class SettingsGroup:
    """设置分组基类：纯 Python dataclass 实现，保持与原 Pydantic JSON 格式完全兼容。"""

    KEY: ClassVar[str]
    _field_hints_cache: ClassVar[dict[type, dict[str, Any]]] = {}

    @classmethod
    def _field_hints(cls) -> dict[str, Any]:
        cached = SettingsGroup._field_hints_cache.get(cls)
        if cached is None:
            hints = get_type_hints(cls)
            cached = {f.name: hints[f.name] for f in fields(cls)}
            SettingsGroup._field_hints_cache[cls] = cached
        return cached

    def __post_init__(self) -> None:
        hints = self._field_hints()
        for f in fields(self):
            raw = getattr(self, f.name)
            coerced = _coerce_value(raw, hints[f.name], f.name)
            if coerced is not raw or type(coerced) is not type(raw):
                setattr(self, f.name, coerced)

    @classmethod
    def default(cls):
        return cls()

    @classmethod
    def model_validate(cls: type[G], data: Any) -> G:
        if not isinstance(data, dict):
            raise ValidationError(f"{cls.__name__} 需要 JSON 对象，实际为 {type(data).__name__}")
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in known}
        return cls(**kwargs)

    @classmethod
    def model_validate_json(cls: type[G], raw: str | bytes) -> G:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ValidationError(f"JSON 解析失败：{exc}") from exc
        return cls.model_validate(data)

    def model_dump(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def model_dump_json(self) -> str:
        payload: dict[str, Any] = {}
        for f in fields(self):
            val = getattr(self, f.name)
            payload[f.name] = val.isoformat() if isinstance(val, date) else val
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    def model_copy(self: G, *, update: dict[str, Any] | None = None) -> G:
        if not update:
            return replace(self)
        return replace(self, **update)


@dataclass
class AuthSettings(SettingsGroup):
    KEY: ClassVar[str] = "auth"

    password_hash: str = ""
    # 改密码时 +1，使其他设备上的旧会话失效
    session_version: int = 1


@dataclass
class LLMSettings(SettingsGroup):
    KEY: ClassVar[str] = "llm"

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    # 结构化输出方式。auto = 逐级尝试并记住该服务支持的方式
    structured_mode: Literal["auto", "json_schema", "json_object", "prompt"] = "auto"

    @classmethod
    def default(cls) -> "LLMSettings":
        cfg = get_config()
        return cls(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key, model=cfg.llm_model)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)


Sex = Literal["male", "female"]
ActivityLevel = Literal["sedentary", "light", "moderate", "high"]

SEX_LABELS: dict[str, str] = {"male": "男", "female": "女"}
ACTIVITY_LABELS: dict[str, str] = {
    "sedentary": "久坐（办公室工作，很少走动）",
    "light": "轻度（日常走动较多）",
    "moderate": "中度（工作需要经常站立或走动）",
    "high": "高度（体力劳动）",
}


@dataclass
class Profile(SettingsGroup):
    KEY: ClassVar[str] = "profile"

    sex: Sex | None = None
    birth_year: int | None = None
    height_cm: float | None = None
    activity: ActivityLevel = "sedentary"

    @property
    def complete(self) -> bool:
        return bool(self.sex and self.birth_year and self.height_cm)


@dataclass
class Goals(SettingsGroup):
    KEY: ClassVar[str] = "goals"

    target_weight_kg: float | None = None
    kcal: float | None = None
    protein_g: float | None = None
    fat_g: float | None = None
    carbs_g: float | None = None
    # "按体重自动推荐"使用的蛋白质系数（g/kg）
    protein_per_kg: float = 1.8
    # 当天摄入达到这个值才算"完整记录日"（用于自适应 TDEE 和报告里的平均值）
    complete_day_min_kcal: float = 800.0
    # 每日饮水目标（ml）和钠摄入上限（mg）。2000 mg 钠 ≈ 5 g 盐，是 WHO 建议的成人上限。
    water_ml: float = 2000.0
    sodium_mg: float = 2000.0
    # 减重计划：目标日期和每周减重互相换算，pace_mode 记录哪一个是用户定的（另一个由它算出）
    target_date: date | None = None
    weekly_loss_kg: float | None = None
    pace_mode: Literal["date", "rate"] = "date"


@dataclass
class ExerciseSettings(SettingsGroup):
    """运动消耗估算的参数（算法见 core/met.py）。"""

    KEY: ClassVar[str] = "exercise"

    strength_met: float = 5.0          # 力量训练的基础 MET
    default_cardio_met: float = 7.0    # 判断不出类型的有氧运动用的 MET
    adjust_strength: bool = True       # 按 RPE / RIR 和训练密度微调力量 MET
    # 已停用（任务 060）：能量平衡一律用运动原值。保留字段只为读旧设置 / 旧备份不报错。
    net_in_balance: bool = False
    # 训练记录和训练日编辑里是否显示 RPE 和组类型（热身 / 正式）两列
    show_set_details: bool = False
    # 按组记录的训练估算用时（见 core/workout.py）
    rep_seconds: float = 3.0           # 每次动作的秒数
    rest_major: float = 120.0          # 组间休息：大复合
    rest_compound: float = 90.0        # 组间休息：一般复合 / 器械
    rest_other: float = 60.0           # 组间休息：其他


@dataclass
class TrainingEvalSettings(SettingsGroup):
    """训练评估的阈值（算法见 core/progress.py）。AI 评估提出的修改也要用户确认后才写进这里。"""

    KEY: ClassVar[str] = "training_eval"

    window_weeks: int = 8              # 评估窗口（周）
    e1rm_max_reps: int = 12            # 估算 1RM 只用不超过这么多次的组
    sets_low: float = 10.0             # 每周组数参考区间（大肌群；小肌群按一半）
    sets_high: float = 20.0
    plateau_weeks: int = 4             # 这么多周没有超过之前的最好成绩算停滞
    acwr_high: float = 1.5             # 急慢性负荷比警戒线
    spike_pct: float = 50.0            # 肌群组数骤增（%）
    pull_push_min: float = 0.7         # 上肢拉 ÷ 推 的最低比值
    ham_quad_min: float = 0.6          # 腘绳肌 ÷ 股四头肌 的最低比值
    protein_min_per_kg: float = 1.6    # 蛋白质下限（g/kg）
    deficit_high: float = 750.0        # 平均每日缺口上限（kcal）
    loss_rate_high: float = 1.0        # 每周减重占体重的百分比上限


QUICK_WATER_MIN_ML = 50
QUICK_WATER_MAX_ML = 2000
QUICK_WATER_DEFAULT_ML = 300


@dataclass
class QuickSettings(SettingsGroup):
    """手机「＋」面板的快捷项。quick_water_ml 是快捷喝水按钮的默认量，和饮水计划的每次量无关。"""

    KEY: ClassVar[str] = "quick"

    quick_water_ml: int = QUICK_WATER_DEFAULT_ML

    def __post_init__(self) -> None:
        super().__post_init__()
        if not QUICK_WATER_MIN_ML <= self.quick_water_ml <= QUICK_WATER_MAX_ML:
            raise ValidationError(f"字段 quick_water_ml 超出范围 {QUICK_WATER_MIN_ML}–{QUICK_WATER_MAX_ML}")


DAY_START_MIN_HOUR = 0
DAY_START_MAX_HOUR = 6


@dataclass
class DaySettings(SettingsGroup):
    """「一天从几点开始」：这个钟点之前记的都算前一天（0 = 自然日，默认）。"""

    KEY: ClassVar[str] = "day"

    day_start_hour: int = 0

    def __post_init__(self) -> None:
        super().__post_init__()
        if not DAY_START_MIN_HOUR <= self.day_start_hour <= DAY_START_MAX_HOUR:
            raise ValidationError(f"字段 day_start_hour 超出范围 {DAY_START_MIN_HOUR}–{DAY_START_MAX_HOUR}")


G = TypeVar("G", bound=SettingsGroup)


def load(db: Session, cls: type[G]) -> G:
    row = db.get(Setting, cls.KEY)
    if row is None:
        return cls.default()
    try:
        return cls.model_validate_json(row.value)
    except ValidationError:
        log.exception("配置 %s 无法解析，使用默认值", cls.KEY)
        return cls.default()


def save(db: Session, obj: SettingsGroup) -> None:
    row = db.get(Setting, obj.KEY)
    payload = obj.model_dump_json()
    if row is None:
        db.add(Setting(key=obj.KEY, value=payload))
    else:
        row.value = payload
    db.commit()
    if isinstance(obj, DaySettings):
        # 分界小时有进程内缓存（timeutil），保存后立刻清掉
        from app import timeutil

        timeutil.reset_day_start_cache()
