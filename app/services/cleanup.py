"""清理：删除某一天录入的饮食记录（用于清掉测试时录的内容）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Food, MealEntry, RecipeItem
from app.services.foods import display_name
from app.timeutil import local_date_of


@dataclass
class CleanupResult:
    entries: list[tuple[date, str, str, float, float]] = field(default_factory=list)  # 日期, 餐次, 食物, 克数, kcal
    foods: list[str] = field(default_factory=list)
    foods_kept: list[str] = field(default_factory=list)


def delete_entered_on(db: Session, day: date, *, apply: bool = False) -> CleanupResult:
    """删除录入时间落在 day（本地自然日）的饮食记录，以及当天新建、删完后不再被使用的食物。

    从其他 App 导入的记录（external_ref 不为空）不动。apply=False 时只统计。
    """
    result = CleanupResult()
    entries = [e for e in db.scalars(select(MealEntry).where(MealEntry.external_ref.is_(None)).order_by(MealEntry.id))
               if e.created_at is not None and local_date_of(e.created_at) == day]
    for entry in entries:
        result.entries.append((entry.local_date, entry.meal, entry.food_name, entry.grams, entry.nutrition.kcal))
        db.delete(entry)
    db.flush()

    for food in db.scalars(select(Food).order_by(Food.id)):
        if food.created_at is None or local_date_of(food.created_at) != day:
            continue
        used = (db.scalars(select(MealEntry.id).where(MealEntry.food_id == food.id).limit(1)).first() is not None
                or db.scalars(select(RecipeItem.id).where(RecipeItem.food_id == food.id).limit(1)).first() is not None
                or food.recipe is not None)
        name = display_name(food.name, food.state)
        if used:
            result.foods_kept.append(name)
        else:
            result.foods.append(name)
            db.delete(food)

    if apply:
        db.commit()
    else:
        db.rollback()
    return result
