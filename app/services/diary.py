"""每日饮食记录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.nutrition import Nutrition, add_all, for_grams, macro_kcal_share
from app.models import Food, MealEntry
from app.services.foods import display_name, mark_used
from app.settings_store import Goals
from app.timeutil import day_start_hour, now_local, today_local

MEALS: list[tuple[str, str]] = [
    ("breakfast", "早餐"),
    ("snack_am", "上午加餐"),
    ("lunch", "午餐"),
    ("snack", "下午加餐"),   # 键名沿用最初唯一的"加餐"，已有记录不需要迁移
    ("dinner", "晚餐"),
    ("night", "夜宵"),
]
MEAL_LABELS: dict[str, str] = dict(MEALS)

MAX_GRAMS = 5000.0


def default_meal(now: datetime | None = None) -> str:
    """快速录入默认的餐次：按当前时间猜。"""
    hour = (now if now is not None else now_local()).hour
    # 「一天从几点开始」大于 4 时，分界之前记的算前一天，也按夜宵猜（任务 056 第 2 轮）
    if hour < max(4, day_start_hour()):
        return "night"
    if hour < 10:
        return "breakfast"
    if hour < 11:
        return "snack_am"
    if hour < 14:
        return "lunch"
    if hour < 17:
        return "snack"
    if hour < 21:
        return "dinner"
    return "night"


DEFAULT_QUICK_GRAMS = 100.0


@dataclass
class QuickFood:
    food_id: int
    name: str
    grams: float
    kcal: float


def last_grams_for_food(db: Session, food_id: int) -> float | None:
    """某食物最后一次记录的克数；没记录过返回 None。"""
    stmt = (
        select(MealEntry.grams)
        .where(MealEntry.food_id == food_id)
        .order_by(MealEntry.local_date.desc(), MealEntry.created_at.desc(), MealEntry.id.desc())
        .limit(1)
    )
    return db.scalar(stmt)


def default_grams_for_food(db: Session, food: Food) -> float:
    """快捷添加使用的默认克数：最后一次记录 → 第一个常用份量 → 100 g。"""
    grams = last_grams_for_food(db, food.id)
    if grams is not None:
        return grams
    if food.portions:
        return food.portions[0].grams
    return DEFAULT_QUICK_GRAMS


def frequent_foods(db: Session, days: int = 30, limit: int = 6) -> list[QuickFood]:
    """近 days 天内记录次数最多的启用食物（次数相同时最近吃过的在前），克数取该食物最后一次记录。"""
    if limit <= 0 or days <= 0:
        return []
    cutoff = today_local() - timedelta(days=days - 1)
    stmt = (
        select(Food)
        .join(MealEntry, MealEntry.food_id == Food.id)
        .where(Food.active.is_(True), MealEntry.local_date >= cutoff)
        .group_by(Food.id)
        .order_by(
            func.count(MealEntry.id).desc(),
            func.max(MealEntry.local_date).desc(),
            func.max(MealEntry.created_at).desc(),
            func.max(MealEntry.id).desc(),
        )
        .limit(limit)
    )
    items: list[QuickFood] = []
    for food in db.scalars(stmt):
        grams = last_grams_for_food(db, food.id)
        if grams is None:
            continue
        items.append(QuickFood(
            food_id=food.id,
            name=display_name(food.name, food.state),
            grams=grams,
            kcal=for_grams(food.per100, grams).kcal,
        ))
    return items


def favorite_foods(db: Session, limit: int = 6) -> tuple[list[QuickFood], bool]:
    """食物库里收藏的启用食物：最近吃过的排前面，没吃过的按名称排。返回 (最多 limit 个, 是否超过 limit)。"""
    if limit <= 0:
        return [], False
    last_eaten = (
        select(
            MealEntry.food_id.label("food_id"),
            func.max(MealEntry.local_date).label("last_day"),
            func.max(MealEntry.created_at).label("last_at"),
            func.max(MealEntry.id).label("last_id"),
        )
        .where(MealEntry.food_id.is_not(None))
        .group_by(MealEntry.food_id)
        .subquery()
    )
    stmt = (
        select(Food)
        .outerjoin(last_eaten, last_eaten.c.food_id == Food.id)
        .where(Food.active.is_(True), Food.favorite.is_(True))
        .order_by(
            case((last_eaten.c.last_day.is_(None), 1), else_=0),
            last_eaten.c.last_day.desc(),
            last_eaten.c.last_at.desc(),
            last_eaten.c.last_id.desc(),
            Food.name.asc(),
            Food.id.asc(),
        )
        .limit(limit + 1)
    )
    rows = list(db.scalars(stmt))
    has_more = len(rows) > limit
    items: list[QuickFood] = []
    for food in rows[:limit]:
        grams = default_grams_for_food(db, food)
        items.append(QuickFood(
            food_id=food.id,
            name=display_name(food.name, food.state),
            grams=grams,
            kcal=for_grams(food.per100, grams).kcal,
        ))
    return items, has_more


class DiaryError(ValueError):
    """可以直接显示给用户的错误。"""


def _check_grams(grams: float) -> None:
    if not (0 < grams <= MAX_GRAMS):
        raise DiaryError(f"克数必须在 0 到 {MAX_GRAMS:g} 之间")


def _check_meal(meal: str) -> None:
    if meal not in MEAL_LABELS:
        raise DiaryError("餐次无效")


def _snapshot(entry: MealEntry, food: Food) -> None:
    entry.food_id = food.id
    entry.food_name = display_name(food.name, food.state)
    entry.set_per100(food.per100)


def add_entry(db: Session, day: date, meal: str, food: Food, grams: float, *, commit: bool = True) -> MealEntry:
    _check_meal(meal)
    _check_grams(grams)
    entry = MealEntry(local_date=day, meal=meal, grams=grams)
    _snapshot(entry, food)
    mark_used(food)
    db.add(entry)
    if commit:
        db.commit()
    return entry


def update_entry(db: Session, entry: MealEntry, *, grams: float | None = None, food: Food | None = None) -> None:
    """改克数和 / 或更换食物。只改克数时沿用这条记录自己的每 100g 快照。"""
    if grams is not None:
        _check_grams(grams)
        entry.grams = grams
    if food is not None and food.id != entry.food_id:
        _snapshot(entry, food)
        mark_used(food)
    db.commit()


def move_entry(db: Session, entry: MealEntry, meal: str) -> bool:
    """把一条记录移到同一天的另一餐。只改餐次，克数和营养快照不变。返回是否真的移动了。"""
    _check_meal(meal)
    if entry.meal == meal:
        return False
    entry.meal = meal
    db.commit()
    return True


def delete_entry(db: Session, entry: MealEntry) -> None:
    db.delete(entry)
    db.commit()


def entries_for(db: Session, day: date, meal: str | None = None) -> list[MealEntry]:
    stmt = select(MealEntry).where(MealEntry.local_date == day)
    if meal:
        stmt = stmt.where(MealEntry.meal == meal)
    return list(db.scalars(stmt.order_by(MealEntry.id)))


def copy_meal_entries(db: Session, from_day: date, to_day: date, meal: str) -> list[MealEntry]:
    """把 from_day 某一餐的记录复制到 to_day 的同一餐，返回新建记录列表。

    食物还在食物库里的，用它**当前**的数值（如果之后修正过食物，复制出来的就是修正后的）；
    食物已删除的，沿用原记录的快照。
    """
    _check_meal(meal)
    source = entries_for(db, from_day, meal)
    created: list[MealEntry] = []
    for old in source:
        food = db.get(Food, old.food_id) if old.food_id else None
        if food is not None:
            created.append(add_entry(db, to_day, meal, food, old.grams, commit=False))
        else:
            new = MealEntry(local_date=to_day, meal=meal, grams=old.grams,
                            food_id=None, food_name=old.food_name)
            new.set_per100(old.per100)
            db.add(new)
            created.append(new)
    db.commit()
    return created


def copy_meal(db: Session, from_day: date, to_day: date, meal: str) -> int:
    """把 from_day 某一餐的记录复制到 to_day 的同一餐，返回复制的条数。"""
    return len(copy_meal_entries(db, from_day, to_day, meal))


# ---------- 汇总（全部由代码计算） ----------

@dataclass
class MealView:
    key: str
    label: str
    entries: list[MealEntry]
    total: Nutrition
    yesterday_count: int  # 昨天这一餐有几条记录（决定是否显示"复制昨天"）


@dataclass
class MacroProgress:
    key: str
    label: str
    grams: float
    target: float | None
    percent_of_target: float | None  # 可能超过 100
    kcal_share: float                # 占三大营养素供能的百分比


@dataclass
class DayProgress:
    kcal: float
    kcal_target: float | None
    kcal_remaining: float | None     # 负数表示超出
    kcal_percent: float | None
    macros: list[MacroProgress]


@dataclass
class DayView:
    day: date
    meals: list[MealView]
    total: Nutrition
    progress: DayProgress
    entry_count: int


def _percent(value: float, target: float | None) -> float | None:
    if not target or target <= 0:
        return None
    return value / target * 100.0


def build_progress(total: Nutrition, goals: Goals) -> DayProgress:
    share = macro_kcal_share(total.protein, total.fat, total.carbs)
    macros = [
        MacroProgress("protein", "蛋白质", total.protein, goals.protein_g,
                      _percent(total.protein, goals.protein_g), share["protein"]),
        MacroProgress("fat", "脂肪", total.fat, goals.fat_g,
                      _percent(total.fat, goals.fat_g), share["fat"]),
        MacroProgress("carbs", "碳水", total.carbs, goals.carbs_g,
                      _percent(total.carbs, goals.carbs_g), share["carbs"]),
    ]
    return DayProgress(
        kcal=total.kcal,
        kcal_target=goals.kcal,
        kcal_remaining=(goals.kcal - total.kcal) if goals.kcal else None,
        kcal_percent=_percent(total.kcal, goals.kcal),
        macros=macros,
    )


def day_view(db: Session, day: date, goals: Goals) -> DayView:
    entries = entries_for(db, day)
    yesterday = entries_for(db, day - timedelta(days=1))
    meals = []
    for key, label in MEALS:
        mine = [e for e in entries if e.meal == key]
        meals.append(MealView(
            key=key, label=label, entries=mine,
            total=add_all(e.nutrition for e in mine),
            yesterday_count=sum(1 for e in yesterday if e.meal == key),
        ))
    total = add_all(e.nutrition for e in entries)
    return DayView(day=day, meals=meals, total=total,
                   progress=build_progress(total, goals), entry_count=len(entries))


def day_totals(db: Session, start: date, end: date) -> dict[date, Nutrition]:
    """[start, end] 内每天的摄入合计；没有记录的日期不在结果里。"""
    stmt = select(MealEntry).where(MealEntry.local_date >= start, MealEntry.local_date <= end)
    by_day: dict[date, list[Nutrition]] = {}
    for entry in db.scalars(stmt):
        by_day.setdefault(entry.local_date, []).append(entry.nutrition)
    return {day: add_all(items) for day, items in by_day.items()}
