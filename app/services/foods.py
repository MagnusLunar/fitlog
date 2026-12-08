"""食物库与自制菜谱。"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.matching import norm_name, split_aliases
from app.core.nutrition import Nutrition
from app.core.recipe import recipe_per_100g
from app.models import Food, FoodAlias, FoodPortion, MealEntry, Recipe, RecipeItem
from app.timeutil import utcnow

STATE_LABELS: dict[str, str] = {"raw": "生", "cooked": "熟", "na": "不适用"}
SOURCE_LABELS: dict[str, str] = {"manual": "手动录入", "ai": "AI 估算", "recipe": "自制菜谱", "shikaka": "食卡卡"}
# 固定的一组分类。存的就是这几个中文名；空 = 未分类
CATEGORIES: tuple[str, ...] = ("主食", "菜肴", "肉蛋", "蔬果", "奶豆", "油脂", "零食饮料", "调味", "其他")
MAX_PORTIONS = 8


class FoodError(ValueError):
    """可以直接显示给用户的错误。"""


@dataclass
class FoodData:
    name: str
    state: str
    per100: Nutrition
    aliases: list[str] = field(default_factory=list)
    source: str = "manual"
    note: str = ""
    category: str | None = None
    drink_water_pct: float | None = None
    # None = 不改动已有的常用份量；列表 = 整体替换为这些 (名称, 克数)
    portions: list[tuple[str, float]] | None = None


def display_name(name: str, state: str) -> str:
    """带生 / 熟标记的显示名，如"鸡胸肉（生）"。"""
    return f"{name}（{STATE_LABELS[state]}）" if state in ("raw", "cooked") else name


def find_same(db: Session, name: str, state: str, exclude_id: int | None = None,
              *, active_only: bool = False) -> Food | None:
    """同名且同状态的食物（食物库里不允许重复；生、熟各一条不算重复）。"""
    stmt = select(Food).where(Food.name_norm == norm_name(name), Food.state == state)
    if exclude_id is not None:
        stmt = stmt.where(Food.id != exclude_id)
    if active_only:
        stmt = stmt.where(Food.active.is_(True))
    return db.scalars(stmt.order_by(Food.id)).first()


def find_active_by_name(db: Session, name: str, preferred_state: str | None = None) -> Food | None:
    """按名称查启用中的已有食物（优先匹配同状态；用于拍标签重名检测，不新建重名食物）。"""
    key = norm_name(name)
    if not key:
        return None
    if preferred_state:
        exact = find_same(db, name, preferred_state, active_only=True)
        if exact is not None:
            return exact
    stmt = select(Food).where(Food.name_norm == key, Food.active.is_(True)).order_by(Food.id)
    return db.scalars(stmt).first()


def _ensure_unique(db: Session, name: str, state: str, exclude_id: int | None = None) -> None:
    other = find_same(db, name, state, exclude_id)
    if other is not None:
        raise FoodError(f"食物库里已有「{display_name(other.name, other.state)}」，可以直接编辑它，或换一个名称。")


_NUMBERED = re.compile(r"^(.*\S)\s+(\d+)$")


def _free_name(db: Session, base: str, state: str, start: int = 2) -> str:
    """base 2、base 3……里第一个没被占用的名称（同状态下）。"""
    n = start
    while find_same(db, f"{base} {n}", state) is not None:
        n += 1
    return f"{base} {n}"


def _set_aliases(food: Food, aliases: list[str]) -> None:
    wanted = split_aliases("、".join(aliases), exclude=food.name)
    food.aliases[:] = [FoodAlias(alias=a, alias_norm=norm_name(a)) for a in wanted]


def _set_portions(food: Food, portions: list[tuple[str, float]]) -> None:
    food.portions[:] = [FoodPortion(label=label, grams=grams, sort=i)
                        for i, (label, grams) in enumerate(portions[:MAX_PORTIONS])]


def _rename(db: Session, food: Food, name: str) -> None:
    food.name = name
    food.name_norm = norm_name(name)
    db.flush()


@dataclass
class Created:
    """create_food 的附带信息：名称有没有被改、哪些停用的旧条目被改了名。"""

    renamed_from: str | None = None
    displaced: list[str] = field(default_factory=list)


def unique_name_for_new(db: Session, name: str, state: str, created: Created | None = None) -> str:
    """新食物不能和已有的同名（同生熟状态）：

    - 同名的只有停用的旧条目：新食物用这个名字，旧条目改名为"名称（食卡卡）"（来自食卡卡的）
      或"名称（旧）"，再冲突就加序号。历史记录存的是当时的名称快照，显示不受影响。
    - 有启用中的同名食物：新食物自动加序号，存成"名称 2""名称 3"……
    """
    same = list(db.scalars(select(Food).where(Food.name_norm == norm_name(name), Food.state == state)))
    if not same:
        return name
    if all(not f.active for f in same):
        for old in same:
            suffix = "（食卡卡）" if old.source == "shikaka" else "（旧）"
            new_old = f"{old.name}{suffix}"
            if find_same(db, new_old, state) is not None:
                new_old = _free_name(db, new_old, state)
            if created is not None:
                created.displaced.append(f"{display_name(old.name, state)} → {display_name(new_old, state)}")
            _rename(db, old, new_old)
        return name
    match = _NUMBERED.match(name)
    if match and find_same(db, match.group(1), state) is not None:
        base, start = find_same(db, match.group(1), state).name, int(match.group(2)) + 1
    else:
        base, start = same[0].name, 2   # 以库里已有的写法为准（输入"鸡 胸 肉"也存成"鸡胸肉 2"）
    numbered = _free_name(db, base, state, start)
    if created is not None:
        created.renamed_from = name
    return numbered


def create_food(db: Session, data: FoodData, *, commit: bool = True, created: Created | None = None) -> Food:
    """新建食物。名称已存在时自动处理（见 unique_name_for_new），created 里记录改了什么。"""
    name = unique_name_for_new(db, data.name, data.state, created)
    food = Food(
        name=name, name_norm=norm_name(name), state=data.state,
        source=data.source, note=data.note, category=data.category,
        drink_water_pct=data.drink_water_pct,
    )
    food.set_per100(data.per100)
    _set_aliases(food, data.aliases)
    if data.portions:
        _set_portions(food, data.portions)
    db.add(food)
    if commit:
        db.commit()
    else:
        db.flush()
    return food


def update_food(db: Session, food: Food, data: FoodData, *, recalc_history: bool = False) -> int:
    """修改食物。recalc_history=True 时把使用该食物的历史记录也更新为新数值，返回更新的条数。
    改名改成已存在的名称时直接报错（不自动编号）。"""
    _ensure_unique(db, data.name, data.state, exclude_id=food.id)
    food.name = data.name
    food.name_norm = norm_name(data.name)
    food.state = data.state
    food.source = data.source
    food.note = data.note
    food.category = data.category
    food.drink_water_pct = data.drink_water_pct
    food.set_per100(data.per100)
    _set_aliases(food, data.aliases)
    if data.portions is not None:
        _set_portions(food, data.portions)
    updated = 0
    if recalc_history:
        updated = sync_entries_to_food(db, food)
    db.commit()
    return updated


def sync_entries_to_food(db: Session, food: Food) -> int:
    """把引用该食物的饮食记录的名称和每 100g 快照更新为食物当前的值（不提交）。"""
    result = db.execute(
        update(MealEntry)
        .where(MealEntry.food_id == food.id)
        .values(
            food_name=display_name(food.name, food.state),
            kcal=food.kcal, protein=food.protein, fat=food.fat, carbs=food.carbs,
            fiber=food.fiber, sugar=food.sugar, sodium_mg=food.sodium_mg,
        )
    )
    return result.rowcount or 0


def delete_food(db: Session, food: Food) -> None:
    """删除食物。只允许删除从没用过的；用过的请停用。已有记录保留各自的数值快照。"""
    if count_entries_using(db, food):
        raise FoodError("这个食物已经有饮食记录，不能删除，可以停用它。")
    db.delete(food)
    db.commit()


def set_active(db: Session, food: Food, active: bool) -> None:
    """停用 / 重新启用。重新启用时如果已有启用中的同名食物，报错（请先改名）。"""
    if active and not food.active:
        other = find_same(db, food.name, food.state, exclude_id=food.id, active_only=True)
        if other is not None:
            raise FoodError(f"已有启用中的「{display_name(other.name, other.state)}」，请先给这个食物改个名再启用。")
    food.active = active
    db.commit()


def merge_foods(db: Session, source: Food, target: Food) -> None:
    """把 source 合并进 target：source 的记录和菜谱原料改指向 target，名称和别名变成 target 的别名，
    使用次数相加，然后删除 source。历史记录的数值快照不变。"""
    if source.id == target.id:
        raise FoodError("不能把食物合并到它自己")
    if source.recipe is not None:
        raise FoodError("自制菜谱不能合并到其他食物，请直接删除不需要的那一个。")
    db.execute(update(MealEntry).where(MealEntry.food_id == source.id).values(food_id=target.id))
    db.execute(update(RecipeItem).where(RecipeItem.food_id == source.id).values(food_id=target.id))
    aliases = [a.alias for a in target.aliases] + [source.name] + [a.alias for a in source.aliases]
    _set_aliases(target, aliases)
    target.use_count += source.use_count
    if source.last_used_at and (not target.last_used_at or source.last_used_at > target.last_used_at):
        target.last_used_at = source.last_used_at
    db.delete(source)
    db.commit()


def _search_filter(stmt, query: str):
    key = norm_name(query)
    if key:
        pattern = f"%{key}%"
        alias_match = select(FoodAlias.food_id).where(FoodAlias.alias_norm.like(pattern))
        stmt = stmt.where(or_(Food.name_norm.like(pattern), Food.id.in_(alias_match)))
    return stmt


def _usage_subquery():
    """按饮食记录现算每个食物的使用次数与最近使用日期（饮食日期）。"""
    return (
        select(
            MealEntry.food_id.label("food_id"),
            func.count(MealEntry.id).label("use_count"),
            func.max(MealEntry.local_date).label("last_used_date"),
        )
        .where(MealEntry.food_id.is_not(None))
        .group_by(MealEntry.food_id)
        .subquery()
    )


def usage_stats(db: Session, food_ids: Iterable[int] | None = None) -> dict[int, tuple[int, date | None]]:
    """批量现算食物的使用次数与最近饮食日期 → {food_id: (次数, 最近日期)}。"""
    stmt = (
        select(
            MealEntry.food_id,
            func.count(MealEntry.id),
            func.max(MealEntry.local_date),
        )
        .where(MealEntry.food_id.is_not(None))
        .group_by(MealEntry.food_id)
    )
    if food_ids is not None:
        ids = list(food_ids)
        if not ids:
            return {}
        stmt = stmt.where(MealEntry.food_id.in_(ids))
    return {fid: (int(cnt), last_day) for fid, cnt, last_day in db.execute(stmt).all()}


def search_foods(db: Session, query: str = "", limit: int = 200, *, favorites_first: bool = False) -> list[Food]:
    """按名称 / 别名搜索启用中的食物；常用的排前面（按真实饮食记录现算使用次数和最近使用日期）。
    favorites_first=True 时收藏的排在最前（逐条添加的搜索结果）。"""
    u = _usage_subquery()
    cnt = func.coalesce(u.c.use_count, 0)
    last = u.c.last_used_date
    never_used_last = case((last.is_(None), 1), else_=0)
    stmt = _search_filter(
        select(Food).outerjoin(u, Food.id == u.c.food_id).where(Food.active.is_(True)),
        query,
    )
    order = [Food.favorite.desc()] if favorites_first else []
    stmt = stmt.order_by(*order, cnt.desc(), never_used_last, last.desc(), Food.name_norm).limit(limit)
    return list(db.scalars(stmt))


def count_foods(db: Session, *, active: bool = True) -> int:
    return db.scalar(select(func.count(Food.id)).where(Food.active.is_(active))) or 0


def count_uncategorized(db: Session) -> int:
    """启用中且尚未分类的食物数量。"""
    return db.scalar(select(func.count(Food.id)).where(Food.active.is_(True), Food.category.is_(None))) or 0


def list_uncategorized(db: Session) -> list[Food]:
    """列出启用中且尚未分类的食物（常用的排前）。"""
    u = _usage_subquery()
    stmt = (
        select(Food)
        .outerjoin(u, Food.id == u.c.food_id)
        .where(Food.active.is_(True), Food.category.is_(None))
        .order_by(func.coalesce(u.c.use_count, 0).desc(), Food.name_norm, Food.state)
    )
    return list(db.scalars(stmt))


def apply_suggested_categories(db: Session, categories_by_id: dict[int, str]) -> int:
    """批量写入 AI 建议分类：只给提交时仍未分类的食物写合法分类，只改 category 字段。"""
    valid = {fid: cat for fid, cat in categories_by_id.items() if cat in CATEGORIES}
    if not valid:
        return 0
    foods = list(db.scalars(select(Food).where(Food.id.in_(valid.keys()))))
    changed = 0
    for food in foods:
        if food.category:
            continue
        food.category = valid[food.id]
        changed += 1
    if changed:
        db.commit()
    return changed


# ---------- 食物库表格：筛选、排序、分页 ----------

SORTS: dict[str, str] = {"use": "常用", "name": "名称", "kcal": "热量", "protein": "蛋白质",
                         "count": "使用次数", "last": "最近使用"}
PER_PAGE = 50


@dataclass
class FoodQuery:
    q: str = ""
    category: str = ""        # 分类名；"none" = 未分类；空 = 全部
    source: str = ""          # SOURCE_LABELS 的键；空 = 全部
    favorite: bool = False    # 只看收藏
    inactive: bool = False    # 只看已停用（默认只看启用中的）
    sort: str = "use"
    desc: bool = True
    page: int = 1

    def params(self, **override) -> dict:
        """生成链接用的查询参数（只带非默认值）。"""
        values = {**self.__dict__, **override}
        out: dict = {}
        for key, default in (("q", ""), ("category", ""), ("source", ""), ("sort", "use"), ("page", 1)):
            if values[key] != default:
                out[key] = values[key]
        for key in ("favorite", "inactive"):
            if values[key]:
                out[key] = 1
        if values["sort"] != "use":
            out["dir"] = "desc" if values["desc"] else "asc"
        return out


@dataclass
class FoodPage:
    foods: list[Food]
    total: int
    page: int
    pages: int
    usage: dict[int, tuple[int, date | None]] = field(default_factory=dict)


def list_foods(db: Session, fq: FoodQuery, per_page: int = PER_PAGE) -> FoodPage:
    base = _search_filter(select(Food).where(Food.active.is_(not fq.inactive)), fq.q)
    if fq.category == "none":
        base = base.where(Food.category.is_(None))
    elif fq.category in CATEGORIES:
        base = base.where(Food.category == fq.category)
    if fq.source in SOURCE_LABELS:
        base = base.where(Food.source == fq.source)
    if fq.favorite:
        base = base.where(Food.favorite.is_(True))
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0

    def directed(col):
        return col.desc() if fq.desc else col.asc()

    u = _usage_subquery()
    cnt = func.coalesce(u.c.use_count, 0)
    last = u.c.last_used_date
    never_used_last = case((last.is_(None), 1), else_=0)
    if fq.sort == "name":
        order = [directed(Food.name_norm), Food.state]
    elif fq.sort == "kcal":
        order = [directed(Food.kcal), Food.name_norm]
    elif fq.sort == "protein":
        order = [directed(Food.protein), Food.name_norm]
    elif fq.sort == "count":
        order = [directed(cnt), never_used_last, last.desc(), Food.name_norm]
    elif fq.sort == "last":
        order = [never_used_last, directed(last), Food.name_norm]
    else:  # 常用：使用次数多的在前，同样次数的最近用过的在前
        order = [cnt.desc(), never_used_last, last.desc(), Food.name_norm]
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, fq.page), pages)
    stmt = base.add_columns(cnt, last).outerjoin(u, Food.id == u.c.food_id)
    rows = db.execute(stmt.order_by(*order).offset((page - 1) * per_page).limit(per_page)).all()
    foods = [row[0] for row in rows]
    usage = {row[0].id: (int(row[1]), row[2]) for row in rows}
    return FoodPage(foods, total, page, pages, usage)


BULK_ACTIONS = {"category": "设分类", "favorite": "收藏", "unfavorite": "取消收藏",
                "deactivate": "停用", "activate": "启用"}


def bulk_update(db: Session, ids: list[int], action: str, category: str | None = None) -> tuple[int, list[str]]:
    """批量操作，返回 (改动的条数, 没能处理的说明)。"""
    if action not in BULK_ACTIONS:
        raise FoodError("请选择要做的操作")
    if action == "category" and category not in CATEGORIES and category != "":
        raise FoodError("请选择分类")
    foods = list(db.scalars(select(Food).where(Food.id.in_(ids)))) if ids else []
    if not foods:
        raise FoodError("请先勾选食物")
    changed, skipped = 0, []
    for food in foods:
        if action == "category":
            food.category = category or None
        elif action in ("favorite", "unfavorite"):
            food.favorite = action == "favorite"
        elif action == "deactivate":
            food.active = False
        else:
            other = find_same(db, food.name, food.state, exclude_id=food.id, active_only=True)
            if other is not None:
                skipped.append(display_name(food.name, food.state))
                continue
            food.active = True
        changed += 1
    db.commit()
    return changed, skipped


def count_entries_using(db: Session, food: Food) -> int:
    return db.scalar(select(func.count(MealEntry.id)).where(MealEntry.food_id == food.id)) or 0


def mark_used(food: Food) -> None:
    food.use_count += 1
    food.last_used_at = utcnow()


# ---------- 自制菜谱 ----------

@dataclass
class RecipeLine:
    """菜谱的一行原料：食物名、生重、每 100g 数值（取自食物当前值或旧快照）。"""

    food_id: int | None
    food_name: str
    grams: float
    per100: Nutrition


@dataclass
class RecipeData:
    name: str
    cooked_weight_g: float
    lines: list[RecipeLine]
    aliases: list[str] = field(default_factory=list)
    note: str = ""


def recipe_result(lines: list[RecipeLine], cooked_weight_g: float) -> Nutrition:
    try:
        return recipe_per_100g([(line.per100, line.grams) for line in lines], cooked_weight_g)
    except ValueError as exc:
        raise FoodError(str(exc)) from None


def _recipe_items(lines: list[RecipeLine]) -> list[RecipeItem]:
    items = []
    for line in lines:
        item = RecipeItem(food_id=line.food_id, food_name=line.food_name, grams=line.grams)
        item.set_per100(line.per100)
        items.append(item)
    return items


def create_recipe(db: Session, data: RecipeData, created: Created | None = None) -> Recipe:
    per100 = recipe_result(data.lines, data.cooked_weight_g)
    food = create_food(
        db,
        FoodData(name=data.name, state="cooked", per100=per100, aliases=data.aliases,
                 source="recipe", note=data.note),
        commit=False, created=created,
    )
    recipe = Recipe(food=food, cooked_weight_g=data.cooked_weight_g, items=_recipe_items(data.lines))
    db.add(recipe)
    db.commit()
    return recipe


def update_recipe(db: Session, recipe: Recipe, data: RecipeData, *, recalc_history: bool = False) -> int:
    if any(line.food_id == recipe.food_id for line in data.lines):
        raise FoodError("菜谱不能把自己当作原料")
    per100 = recipe_result(data.lines, data.cooked_weight_g)
    food = recipe.food
    _ensure_unique(db, data.name, "cooked", exclude_id=food.id)
    food.name = data.name
    food.name_norm = norm_name(data.name)
    food.state = "cooked"
    food.source = "recipe"
    food.note = data.note
    food.set_per100(per100)
    _set_aliases(food, data.aliases)
    recipe.cooked_weight_g = data.cooked_weight_g
    recipe.items[:] = _recipe_items(data.lines)
    updated = sync_entries_to_food(db, food) if recalc_history else 0
    db.commit()
    return updated
