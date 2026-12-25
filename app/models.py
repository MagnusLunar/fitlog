"""数据表定义。新增或修改表时，在 migrations/versions/ 下加一个迁移脚本。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

import json

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.nutrition import Nutrition, for_grams
from app.db import Base
from app.timeutil import day_start_hour, hhmm_logical_minutes, utcnow


def _loads(text: str | None, default):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


class BodyFat(Base):
    """手动记录的体脂率，与由围度推算的体成分独立。"""

    __tablename__ = "body_fat"

    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    pct: Mapped[float] = mapped_column(Float)


class BmrSetting(Base):
    """从当天开始使用的设置。冻结联动时采用的体脂值，补录或删除时不回算过去。"""

    __tablename__ = "bmr_settings"

    start: Mapped[date] = mapped_column(Date, primary_key=True)
    previous_formula: Mapped[str] = mapped_column(String(16))
    formula: Mapped[str] = mapped_column(String(16))
    manual_kcal: Mapped[Optional[float]] = mapped_column(Float)
    link_fat: Mapped[bool] = mapped_column(Boolean)
    fat_day: Mapped[Optional[date]] = mapped_column(Date)
    fat_pct: Mapped[Optional[float]] = mapped_column(Float)


class Setting(Base):
    """键值配置。value 是一组配置的 JSON（见 settings_store.py）。"""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class _Per100Mixin:
    """每 100g 营养值的一组列。fiber / sugar / sodium_mg 为空表示"未知"，不是 0。"""

    kcal: Mapped[float] = mapped_column(Float, default=0.0)
    protein: Mapped[float] = mapped_column(Float, default=0.0)
    fat: Mapped[float] = mapped_column(Float, default=0.0)
    carbs: Mapped[float] = mapped_column(Float, default=0.0)
    fiber: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sugar: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sodium_mg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    @property
    def per100(self) -> Nutrition:
        return Nutrition(
            kcal=self.kcal, protein=self.protein, fat=self.fat, carbs=self.carbs,
            fiber=self.fiber, sugar=self.sugar, sodium_mg=self.sodium_mg,
        )

    def set_per100(self, n: Nutrition) -> None:
        self.kcal, self.protein, self.fat, self.carbs = n.kcal, n.protein, n.fat, n.carbs
        self.fiber, self.sugar, self.sodium_mg = n.fiber, n.sugar, n.sodium_mg


class Food(_Per100Mixin, Base):
    """食物库条目，营养值按每 100g 记。"""

    __tablename__ = "foods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    name_norm: Mapped[str] = mapped_column(String(100), index=True)  # 规范化后的名称，用于匹配
    state: Mapped[str] = mapped_column(String(10), default="na")      # raw 生 / cooked 熟 / na 不适用
    source: Mapped[str] = mapped_column(String(10), default="manual")  # manual / ai / recipe / shikaka（食卡卡导入）
    note: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # 固定分类之一，空 = 未分类
    # NULL = 不是饮品；1～100 = 饮品，每 100g 计入多少 ml 饮水
    drink_water_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    # 停用的食物不出现在搜索和快速录入的匹配里，历史记录不受影响，可以重新启用
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0)  # 已不再读取，次数与最近使用按记录现算
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # 已不再读取，次数与最近使用按记录现算
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    aliases: Mapped[list["FoodAlias"]] = relationship(
        "FoodAlias", back_populates="food", cascade="all, delete-orphan", lazy="selectin",
        order_by="FoodAlias.id",
    )
    recipe: Mapped[Optional["Recipe"]] = relationship(
        "Recipe", back_populates="food", cascade="all, delete-orphan", uselist=False,
    )
    portions: Mapped[list["FoodPortion"]] = relationship(
        "FoodPortion", back_populates="food", cascade="all, delete-orphan", lazy="selectin",
        order_by="FoodPortion.sort",
    )

    @property
    def alias_text(self) -> str:
        return "、".join(a.alias for a in self.aliases)


class FoodPortion(Base):
    """常用份量，如"1 个 = 50 g"。只用于逐条添加时的快捷按钮。"""

    __tablename__ = "food_portions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    food_id: Mapped[int] = mapped_column(ForeignKey("foods.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(30))
    grams: Mapped[float] = mapped_column(Float)
    sort: Mapped[int] = mapped_column(Integer, default=0)

    food: Mapped[Food] = relationship("Food", back_populates="portions")


class FoodAlias(Base):
    __tablename__ = "food_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    food_id: Mapped[int] = mapped_column(ForeignKey("foods.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(100))
    alias_norm: Mapped[str] = mapped_column(String(100), index=True)

    food: Mapped[Food] = relationship("Food", back_populates="aliases")


class Recipe(Base):
    """自制菜谱：原料生重 + 烹饪后总重 → 对应食物的熟重每 100g 营养值。"""

    __tablename__ = "recipes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    food_id: Mapped[int] = mapped_column(ForeignKey("foods.id", ondelete="CASCADE"), unique=True)
    cooked_weight_g: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    food: Mapped[Food] = relationship("Food", back_populates="recipe")
    items: Mapped[list["RecipeItem"]] = relationship(
        "RecipeItem", back_populates="recipe", cascade="all, delete-orphan", lazy="selectin",
        order_by="RecipeItem.id",
    )


class RecipeItem(_Per100Mixin, Base):
    """菜谱原料。保存当时的名称和每 100g 数值快照，原料食物被删除后菜谱仍可用。"""

    __tablename__ = "recipe_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    food_id: Mapped[Optional[int]] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"), nullable=True)
    food_name: Mapped[str] = mapped_column(String(120))
    grams: Mapped[float] = mapped_column(Float)

    recipe: Mapped[Recipe] = relationship("Recipe", back_populates="items")


class Weight(Base):
    """体重：每天一条，重复记录则覆盖（以最后一次为准），并标记来源。"""

    __tablename__ = "weights"

    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    weight_kg: Mapped[float] = mapped_column(Float)
    # manual 手动 / shikaka 食卡卡导入；opengym_webhook / opengym_workout / opengym_sync 是早先从 openGym 导入的历史记录
    source: Mapped[str] = mapped_column(String(20), default="manual")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Measurement(Base):
    """身体围度（厘米）：每天每个部位一条，重复记录则覆盖。部位见 services/measurement.py。"""

    __tablename__ = "measurements"

    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(12), primary_key=True)
    value_cm: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class WaterLog(Base):
    """每日饮水量（毫升）：每天一个累计值。"""

    __tablename__ = "water_logs"

    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    ml: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Exercise(Base):
    """一次运动：手动添加的运动，或早先从 openGym 导入的历史训练（source = opengym，消耗不再重算）。"""

    __tablename__ = "exercises"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    local_date: Mapped[date] = mapped_column(Date, index=True)
    source: Mapped[str] = mapped_column(String(10))            # manual 手动 / opengym 历史导入
    origin: Mapped[str] = mapped_column(String(10), default="")  # 历史导入时的途径 webhook / sync；手动为 ""
    # 历史导入的 openGym 训练的 workout id（只作留档）
    opengym_workout_id: Mapped[Optional[str]] = mapped_column(String(80), unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    activity_key: Mapped[str] = mapped_column(String(40), default="")
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # UTC
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    duration_min: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    kcal: Mapped[float] = mapped_column(Float, default=0.0)
    kcal_net: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 扣除静息部分；手表实测值没有
    method: Mapped[str] = mapped_column(String(10), default="met")  # met 估算 / watch 手表实测
    is_estimate: Mapped[bool] = mapped_column(Boolean, default=True)
    weight_kg_used: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    breakdown_json: Mapped[str] = mapped_column(Text, default="{}")   # 计算明细
    # 历史导入的 openGym 训练的原始内容（webhook 里 data.workout 的结构），只作留档
    workout_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    volume: Mapped[Optional[float]] = mapped_column(Float, nullable=True)   # 总训练量，单位 kg
    sets: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reps: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    prs_json: Mapped[str] = mapped_column(Text, default="[]")
    # 从其他 App 导入的记录的来源标识，如 "shikaka:10246688"；同一条不会重复导入
    external_ref: Mapped[Optional[str]] = mapped_column(String(60), unique=True, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @property
    def breakdown(self) -> dict:
        return _loads(self.breakdown_json, {})

    @property
    def prs(self) -> list:
        return _loads(self.prs_json, [])

    entries: Mapped[list["WorkoutEntry"]] = relationship(
        "WorkoutEntry", back_populates="exercise", cascade="all, delete-orphan", lazy="selectin",
        order_by="WorkoutEntry.sort",
    )

    @property
    def workout(self) -> dict | None:
        return _loads(self.workout_json, None) if self.workout_json else None


class Movement(Base):
    """动作库条目（如"杠铃深蹲"）。按动作记录训练时从这里选；热量估算用它的记录方式和强度分档。"""

    __tablename__ = "movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    name_norm: Mapped[str] = mapped_column(String(60), index=True)   # 规范化后的名称，用于查重和搜索
    name_en: Mapped[str] = mapped_column(String(100), default="")
    body_part: Mapped[str] = mapped_column(String(10))       # 胸 / 背 / 肩 / 手臂 / 腿 / 臀 / 核心 / 全身 / 有氧
    equipment: Mapped[str] = mapped_column(String(10))       # 杠铃 / 哑铃 / 绳索 / 器械 / ……
    log_type: Mapped[str] = mapped_column(String(20))        # weight_reps / bodyweight_reps / time / cardio
    intensity: Mapped[str] = mapped_column(String(20))       # 强度分档，见 services/movements.py
    per_side: Mapped[bool] = mapped_column(Boolean, default=False)   # 重量按单手 / 单侧填写
    met: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 指定的 MET（有氧的默认值）；空 = 按分档
    # 主要 / 次要肌群，逗号分隔的代码（见 core/progress.py 的 MUSCLES）；训练评估按它统计每周组数
    primary_muscles: Mapped[str] = mapped_column(String(80), default="")
    secondary_muscles: Mapped[str] = mapped_column(String(80), default="")
    source: Mapped[str] = mapped_column(String(10), default="custom")   # builtin 内置 / custom 自建 / ai AI 建议
    builtin_key: Mapped[Optional[str]] = mapped_column(String(10), unique=True, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0)  # 已不再读取，次数与最近使用按记录现算
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # 已不再读取，次数与最近使用按记录现算
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    aliases: Mapped[list["MovementAlias"]] = relationship(
        "MovementAlias", back_populates="movement", cascade="all, delete-orphan", lazy="selectin",
        order_by="MovementAlias.id",
    )

    @property
    def alias_text(self) -> str:
        return "、".join(a.alias for a in self.aliases)


class MovementAlias(Base):
    __tablename__ = "movement_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    movement_id: Mapped[int] = mapped_column(ForeignKey("movements.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(60))
    alias_norm: Mapped[str] = mapped_column(String(60), index=True)

    movement: Mapped[Movement] = relationship("Movement", back_populates="aliases")


class WorkoutEntry(Base):
    """一次训练（Exercise.source = workout）里的一个动作。动作的名称、记录方式等存一份快照，
    以后动作库改名、停用都不影响历史记录。minutes / kcal 是上次计算的结果。"""

    __tablename__ = "workout_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exercise_id: Mapped[int] = mapped_column(ForeignKey("exercises.id", ondelete="CASCADE"), index=True)
    movement_id: Mapped[Optional[int]] = mapped_column(ForeignKey("movements.id", ondelete="SET NULL"),
                                                      nullable=True, index=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    movement_name: Mapped[str] = mapped_column(String(60))
    log_type: Mapped[str] = mapped_column(String(20))
    intensity: Mapped[str] = mapped_column(String(20))
    per_side: Mapped[bool] = mapped_column(Boolean, default=False)
    met: Mapped[Optional[float]] = mapped_column(Float, nullable=True)       # 实际使用的 MET
    minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    kcal: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    volume_kg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")

    exercise: Mapped[Exercise] = relationship("Exercise", back_populates="entries")
    movement: Mapped[Optional[Movement]] = relationship("Movement", lazy="joined")
    sets: Mapped[list["WorkoutSet"]] = relationship(
        "WorkoutSet", back_populates="entry", cascade="all, delete-orphan", lazy="selectin", order_by="WorkoutSet.sort",
    )


class WorkoutSet(Base):
    """一组。重量单位 kg；单侧动作是一侧的重量；自重 × 次数时是额外负重。"""

    __tablename__ = "workout_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("workout_entries.id", ondelete="CASCADE"), index=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    weight_kg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    reps: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    distance_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    speed_kmh: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    incline: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    rpe: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    warmup: Mapped[bool] = mapped_column(Boolean, default=False)

    entry: Mapped[WorkoutEntry] = relationship("WorkoutEntry", back_populates="sets")


class TrainingDay(Base):
    """训练日模板（如"胸部日"）：一组按顺序排列的动作。选它就把这些动作加进当天的训练，
    各组带入每个动作上次的记录（从没练过的动作用训练日里的计划）。名称不允许重复。"""

    __tablename__ = "training_days"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40))
    name_norm: Mapped[str] = mapped_column(String(40), index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    items: Mapped[list["TrainingDayItem"]] = relationship(
        "TrainingDayItem", back_populates="training_day", cascade="all, delete-orphan", lazy="selectin",
        order_by="TrainingDayItem.sort",
    )


class TrainingDayItem(Base):
    __tablename__ = "training_day_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    training_day_id: Mapped[int] = mapped_column(ForeignKey("training_days.id", ondelete="CASCADE"), index=True)
    movement_id: Mapped[int] = mapped_column(ForeignKey("movements.id", ondelete="CASCADE"), index=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    # 计划的各组（与记录训练表单的组同一格式：w/r/s/m/d/v/i/rpe/kind → 字符串）。
    # 导入时优先用这个动作上次的记录，从没练过时才用计划。
    sets_json: Mapped[str] = mapped_column(Text, default="[]")

    training_day: Mapped[TrainingDay] = relationship("TrainingDay", back_populates="items")
    movement: Mapped[Movement] = relationship("Movement", lazy="joined")

    @property
    def planned(self) -> list[dict]:
        try:
            rows = json.loads(self.sets_json or "[]")
        except ValueError:
            return []
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


class AIReport(Base):
    """LLM 生成的总结：每日总结、周总结、月总结。每次生成存一条，可以重新生成，也可以删除。
    input_json 是当时发给 LLM 的数据（由代码汇总），便于核对 LLM 有没有照着数据说话。"""

    __tablename__ = "ai_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)   # daily / weekly / monthly / training（训练评估）
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_end: Mapped[date] = mapped_column(Date)
    model: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    output_md: Mapped[str] = mapped_column(Text, default="")
    # 附加内容：训练评估里 AI 提出的修改建议及其状态（采用 / 忽略）
    extra_json: Mapped[str] = mapped_column(Text, default="{}")

    @property
    def extra(self) -> dict:
        return _loads(self.extra_json, {})


class MealEntry(_Per100Mixin, Base):
    """一条饮食记录 = 食物 + 克数。

    保存记录当时的食物名和每 100g 数值快照：之后修改或删除食物，历史记录不会悄悄变化
    （修改食物时可以选择"同时更新历史记录"）。实际摄入量 = 每 100g 值 × 克数 / 100。
    """

    __tablename__ = "meal_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    local_date: Mapped[date] = mapped_column(Date, index=True)
    meal: Mapped[str] = mapped_column(String(10))  # breakfast / snack_am / lunch / snack（下午加餐）/ dinner / night
    food_id: Mapped[Optional[int]] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"), nullable=True)
    food_name: Mapped[str] = mapped_column(String(120))
    grams: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 从其他 App 导入的记录的来源标识，如 "shikaka:10246688"；同一条不会重复导入
    external_ref: Mapped[Optional[str]] = mapped_column(String(60), unique=True, index=True, nullable=True)

    @property
    def nutrition(self) -> Nutrition:
        return for_grams(self.per100, self.grams)


class Plan(Base):
    """每日计划：按次数打卡（count）或饮水（water）。"""

    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30))
    emoji: Mapped[str] = mapped_column(String(16), default="📋")
    kind: Mapped[str] = mapped_column(String(10), default="count")   # count 打卡 / water 饮水
    times: Mapped[str] = mapped_column(Text, default="[]")           # JSON: 升序去重的 "HH:MM" 列表
    daily_count: Mapped[int] = mapped_column(Integer, default=1)     # 仅不设时间的打卡计划使用
    amount_ml: Mapped[int] = mapped_column(Integer, default=300)     # 饮水每次量（ml）
    weekdays: Mapped[str] = mapped_column(String(7), default="1111111")  # 周一到周日
    remind: Mapped[bool] = mapped_column(Boolean, default=True)
    behind_only: Mapped[bool] = mapped_column(Boolean, default=True)  # 仅饮水计划使用
    # 打卡计划和记录联动（任务 059）：weight = 这天记了体重就算完成；exercise = 这天有运动记录就算完成；空 = 不关联
    link: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    checkins: Mapped[list["PlanCheckin"]] = relationship(
        "PlanCheckin", back_populates="plan", cascade="all, delete-orphan", passive_deletes=True,
    )
    alerts: Mapped[list["PlanAlert"]] = relationship(
        "PlanAlert", back_populates="plan", cascade="all, delete-orphan", passive_deletes=True,
    )

    @property
    def time_list(self) -> list[str]:
        raw = _loads(self.times, [])
        slots = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
        if day_start_hour() > 0:
            # 分界时间之前的时刻（如分界 4 点时的 00:30）算这一天的末尾，按逻辑时钟排；分界为 0 时保持存的顺序
            slots.sort(key=hhmm_logical_minutes)
        return slots


class PlanCheckin(Base):
    """打卡记录：一次打卡一行，当天完成次数 = 当天行数。"""

    __tablename__ = "plan_checkins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id", ondelete="CASCADE"), index=True)
    local_date: Mapped[date] = mapped_column(Date, index=True)
    done_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    plan: Mapped[Plan] = relationship("Plan", back_populates="checkins")


class PlanAlert(Base):
    """提醒检查记录：用于多标签页去重和在时间线上显示提醒状态。"""

    __tablename__ = "plan_alerts"
    __table_args__ = (UniqueConstraint("plan_id", "local_date", "slot", name="uq_plan_alerts_slot"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id", ondelete="CASCADE"), index=True)
    local_date: Mapped[date] = mapped_column(Date)
    slot: Mapped[str] = mapped_column(String(5))         # "HH:MM"
    status: Mapped[str] = mapped_column(String(10))      # fired / quiet / missed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    drunk_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    plan: Mapped[Plan] = relationship("Plan", back_populates="alerts")
