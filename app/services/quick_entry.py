"""快速录入：一句话 → 待确认的草稿 → 用户确认后入库。

流程（对应需求里的两条原则）：
1. 先用规则解析「名称 + 数字」；规则解析不了的片段才交给 LLM。
2. 每一项在食物库里找：名称 / 别名完全一致的直接采用；只是相似的列为候选让用户选；
   找不到的调用 LLM 估算每 100g 营养值。
3. 只有"全部由规则解析、且都唯一匹配到食物库"时才直接保存——这种情况没有任何 LLM 产生的数据。
   其余情况一律生成草稿，显示给用户，可编辑，点确认后才写库。
4. 所有营养数值都由代码按「每 100g 值 × 克数 / 100」计算；LLM 给的估算值也要过代码校验。

草稿不落库：它完整地放在确认表单里，提交时再由 draft_from_form 还原。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.matching import FoodRef, match_food, norm_name
from app.core.nutrition import Nutrition, for_grams
from app.core.quickparse import parse_quick_text
from app.forms import FormError, drink_water_pct_from_form, kcal_hint, parse_float, per100_from_form, text_field
from app.llm import tasks as llm_tasks
from app.llm.client import LLMError
from app.llm.schemas import FoodEstimate, PhotoScan
from app.models import Food
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services.foods import CATEGORIES, STATE_LABELS, FoodData, FoodError

log = logging.getLogger(__name__)

MAX_ITEMS = 40
NEW_FIELDS = ("name", "state", "kcal", "protein", "fat", "carbs", "fiber", "sugar", "sodium_mg", "note", "category",
              "is_drink", "drink_water_pct")
CONFIDENCE_LABELS = {"high": "把握较大", "medium": "把握一般", "low": "把握较小"}


@dataclass
class DraftItem:
    index: int
    raw: str                      # 用户输入的原始片段
    name: str                     # 解析出的名称
    grams: str                    # 文本形式，便于原样回显
    kind: str = "new"             # existing 已匹配 / choose 需要选择 / new 新食物
    include: bool = True
    from_llm: bool = False        # 这一项是 LLM 从自然语言里解析出来的
    grams_estimated: bool = False  # 克数是 LLM 按"一个 / 一碗"估计的
    state_hint: str = "unknown"
    food: Food | None = None                      # kind = existing
    candidates: list[Food] = field(default_factory=list)  # kind = choose
    must_choose: bool = False     # 同名多种状态（生 / 熟）：必须选一个
    chosen_id: str = ""
    new: dict = field(default_factory=dict)       # kind = new：待确认的每 100g 数值
    ai: bool = False              # new 里的数值来自 AI 估算
    confidence: str = ""
    message: str = ""             # 给用户的说明（如 AI 不可用）
    hint: str = ""                # 数值提醒（如热量与三大营养素对不上）
    error: str = ""

    @property
    def grams_value(self) -> float | None:
        try:
            value = float(self.grams)
        except (TypeError, ValueError):
            return None
        return value if 0 < value <= diary_service.MAX_GRAMS else None

    @property
    def preview(self) -> Nutrition | None:
        """已匹配的条目按当前克数算出的营养值（代码计算）。"""
        grams = self.grams_value
        if self.kind == "existing" and self.food is not None and grams:
            return for_grams(self.food.per100, grams)
        return None


@dataclass
class Draft:
    items: list[DraftItem] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)  # 规则和 LLM 都没能解析的片段
    source: str = ""
    llm_error: str = ""
    error: str = ""

    @property
    def deterministic(self) -> bool:
        """整个草稿没有任何需要用户确认的内容，可以直接保存。"""
        return bool(self.items) and not self.unparsed and all(
            item.kind == "existing" and not item.from_llm and item.grams_value is not None
            for item in self.items
        )


def _fmt_grams(value: float | None) -> str:
    return "" if value is None else f"{value:g}"


def _food_refs(db: Session) -> tuple[list[FoodRef], dict[int, Food]]:
    # 停用的食物不参与匹配；使用次数按真实饮食记录现算
    foods = list(db.scalars(select(Food).where(Food.active.is_(True))))
    usage = food_service.usage_stats(db)
    refs = [
        FoodRef(id=f.id, name=f.name, state=f.state,
                aliases=tuple(a.alias for a in f.aliases), use_count=usage.get(f.id, (0, None))[0])
        for f in foods
    ]
    return refs, {f.id: f for f in foods}


def _resolve(item: DraftItem, refs: list[FoodRef], by_id: dict[int, Food]) -> None:
    """在食物库里匹配，决定这一项是 existing / choose / new。"""
    result = match_food(item.name, refs)
    exact = result.exact
    hint = result.state_hint or (item.state_hint if item.state_hint in ("raw", "cooked") else None)
    if len(exact) > 1 and hint:
        narrowed = [f for f in exact if f.state == hint]
        exact = narrowed or exact
    if result.state_hint:
        item.state_hint = result.state_hint

    if len(exact) == 1:
        item.kind, item.food = "existing", by_id[exact[0].id]
    elif len(exact) > 1:
        item.kind, item.must_choose = "choose", True
        item.candidates = [by_id[f.id] for f in exact]
    elif result.similar:
        item.kind = "choose"
        item.candidates = [by_id[f.id] for f in result.similar]
    else:
        item.kind = "new"


def _check_estimate(item: DraftItem) -> None:
    """检查 AI 数值，并用通过校验的每 100g 值生成提醒。"""
    form = FormData([(k, "" if v is None else str(v)) for k, v in item.new.items()])
    try:
        per100 = per100_from_form(form)
        drink_water_pct_from_form(form)
    except FormError as exc:
        item.message = f"AI 给出的数值不合理（{exc}），请核对后修改。"
    else:
        item.hint = kcal_hint(per100) or ""


def _apply_estimate(item: DraftItem, estimate: FoodEstimate | None) -> None:
    default_state = item.state_hint if item.state_hint in ("raw", "cooked") else "na"
    if estimate is None:
        item.new = {"name": item.name, "state": default_state}
        item.message = "AI 没有给出这个食物的估算，请手动填写每 100g 数值。"
        return
    item.ai = True
    item.confidence = estimate.confidence
    item.new = {
        "name": item.name, "state": estimate.state,
        "kcal": estimate.kcal, "protein": estimate.protein, "fat": estimate.fat, "carbs": estimate.carbs,
        "fiber": estimate.fiber, "sugar": estimate.sugar, "sodium_mg": estimate.sodium_mg,
        "note": ("AI 估算：" + estimate.basis.strip())[:500],
        "category": estimate.category or "",
        "is_drink": "1" if estimate.drink_water_pct is not None else "",
        "drink_water_pct": estimate.drink_water_pct,
    }
    _check_estimate(item)


def fill_estimates(db: Session, items: list[DraftItem]) -> None:
    """为 kind = new 的条目批量取 AI 估算（同名只问一次）。AI 不可用时留空让用户手填。"""
    pending = [item for item in items if item.kind == "new" and not item.new]
    if not pending:
        return
    unique: dict[str, tuple[str, str]] = {}
    for item in pending:
        unique.setdefault(norm_name(item.name), (item.name, item.state_hint))
    try:
        estimates = llm_tasks.estimate_foods(db, list(unique.values()))
    except LLMError as exc:
        for item in pending:
            state = item.state_hint if item.state_hint in ("raw", "cooked") else "na"
            item.new = {"name": item.name, "state": state}
            item.message = f"AI 估算不可用（{exc}）。可以手动填写每 100g 数值，或取消勾选后先到食物库添加。"
        return
    by_key = dict(zip(unique.keys(), list(estimates) + [None] * (len(unique) - len(estimates))))
    for item in pending:
        _apply_estimate(item, by_key.get(norm_name(item.name)))


def build_photo_draft(db: Session, scan: PhotoScan, text: str) -> Draft:
    """照片已经带了每 100g 估值，只有精确匹配时优先用库里的值。"""
    draft = Draft(source="photo")
    refs, by_id = _food_refs(db)
    for index, row in enumerate(scan.items[:MAX_ITEMS]):
        item = DraftItem(
            index=index, raw=row.name, name=row.name.strip(), grams=_fmt_grams(row.grams),
            from_llm=True, grams_estimated=not row.weighed, state_hint=row.state,
        )
        _resolve(item, refs, by_id)
        if item.kind != "existing" and not item.must_choose:
            item.ai = True
            item.new = {
                "name": item.name, "state": row.state, "category": "", "note": "AI 估算（照片识别）",
                "kcal": row.kcal_100g, "protein": row.protein_100g,
                "fat": row.fat_100g, "carbs": row.carb_100g,
            }
            if item.kind == "choose":
                item.chosen_id = "new"
            _check_estimate(item)
        draft.items.append(item)
    return draft


def build_draft(db: Session, text: str) -> Draft:
    """把一句输入变成草稿。这里不写库。"""
    draft = Draft()
    segments = parse_quick_text(text)
    if not segments:
        draft.error = "请输入要记录的食物，例如：鸡胸肉 150g，米饭 210"
        return draft

    items: list[DraftItem] = []
    leftovers: list[str] = []
    for segment in segments:
        if segment.parsed:
            for parsed in segment.items:
                items.append(DraftItem(index=0, raw=segment.raw, name=parsed.name, grams=_fmt_grams(parsed.grams)))
        else:
            leftovers.append(segment.raw)

    if leftovers:
        # 规则解析不了的片段才交给 LLM
        try:
            for parsed in llm_tasks.parse_food_text(db, "\n".join(leftovers)):
                items.append(DraftItem(
                    index=0, raw=parsed.name, name=parsed.name.strip(), grams=_fmt_grams(parsed.grams),
                    from_llm=True, grams_estimated=parsed.grams_estimated, state_hint=parsed.state,
                ))
        except LLMError as exc:
            draft.unparsed = leftovers
            draft.llm_error = str(exc)

    items = items[:MAX_ITEMS]
    refs, by_id = _food_refs(db)
    for index, item in enumerate(items):
        item.index = index
        _resolve(item, refs, by_id)
        if item.from_llm and item.grams_estimated:
            item.message = "克数是 AI 按常见分量估计的，请核对。"
    fill_estimates(db, items)  # 只对食物库里找不到的条目调用 LLM
    draft.items = items
    if not items and draft.unparsed:
        reason = draft.llm_error.strip().rstrip("。.；;")
        draft.error = (f"无法解析「{'、'.join(draft.unparsed)}」：{reason}。"
                       "也可以改用『逐条添加』，或改成「名称 克数」的写法，例如：鸡胸肉 150g，米饭 210")
    return draft


def save_deterministic(db: Session, draft: Draft, day: date, meal: str) -> int:
    for item in draft.items:
        diary_service.add_entry(db, day, meal, item.food, item.grams_value, commit=False)
    db.commit()
    return len(draft.items)


# ---------- 确认表单 ⇄ 草稿 ----------

def item_from_form(db: Session, form: FormData, index: int) -> DraftItem | None:
    prefix = f"item-{index}-"
    kind = text_field(form, prefix + "kind")
    if kind not in ("existing", "choose", "new"):
        return None
    item = DraftItem(
        index=index,
        raw=text_field(form, prefix + "raw"),
        name=text_field(form, prefix + "name"),
        grams=text_field(form, prefix + "grams"),
        kind=kind,
        include=bool(form.get(prefix + "include")),
        from_llm=text_field(form, prefix + "from_llm") == "1",
        grams_estimated=text_field(form, prefix + "grams_estimated") == "1",
        state_hint=text_field(form, prefix + "state_hint") or "unknown",
    )
    food_id = text_field(form, prefix + "food_id")
    if kind == "existing":
        item.food = db.get(Food, int(food_id)) if food_id.isdigit() else None
    elif kind == "choose":
        ids = [part for part in text_field(form, prefix + "candidates").split(",") if part.isdigit()]
        item.candidates = [f for f in (db.get(Food, int(i)) for i in ids) if f is not None]
        item.must_choose = text_field(form, prefix + "must_choose") == "1"
        item.chosen_id = food_id
    photo = text_field(form, "source") == "photo"
    if kind == "new" or (photo and kind == "choose" and not item.must_choose):
        item.new = {key: text_field(form, prefix + key) for key in NEW_FIELDS}
        item.ai = text_field(form, prefix + "ai") == "1"
        item.confidence = text_field(form, prefix + "confidence")
        if photo and item.chosen_id in ("", "new"):
            _check_estimate(item)
    return item


def draft_from_form(db: Session, form: FormData) -> Draft:
    count_text = text_field(form, "count")
    count = min(int(count_text), MAX_ITEMS) if count_text.isdigit() else 0
    items = [item for i in range(count) if (item := item_from_form(db, form, i)) is not None]
    return Draft(items=items, source="photo" if text_field(form, "source") == "photo" else "")


def confirm(db: Session, form: FormData, day: date, meal: str) -> tuple[int, Draft | None]:
    """用户点了"确认并保存"。全部校验通过才在一个事务里写库；否则返回带错误信息的草稿。
    返回 (保存的条数, 需要重新显示的草稿或 None)。"""
    draft = draft_from_form(db, form)
    included = [item for item in draft.items if item.include]
    if not included:
        draft.error = "没有勾选任何条目。"
        return 0, draft

    plan: list[tuple[DraftItem, float, Food | None, FoodData | None]] = []
    for item in included:
        prefix = f"item-{item.index}-"
        try:
            grams = parse_float(item.grams, "克数", min_value=0.1, max_value=diary_service.MAX_GRAMS, required=True)
            if item.kind == "existing":
                if item.food is None:
                    raise FormError("这个食物已不在食物库里，请重新输入")
                plan.append((item, grams, item.food, None))
            elif item.kind == "choose" and not (item.new and item.chosen_id in ("", "new")):
                chosen = db.get(Food, int(item.chosen_id)) if item.chosen_id.isdigit() else None
                if chosen is None:
                    raise FormError("请选择对应的食物")
                plan.append((item, grams, chosen, None))
            else:
                name = item.new.get("name", "")
                if not name:
                    raise FormError("请填写食物名称")
                if len(name) > 100:
                    raise FormError("名称不能超过 100 个字")
                state = item.new.get("state", "")
                if state not in STATE_LABELS:
                    raise FormError("请选择状态")
                per100 = per100_from_form(form, prefix)
                drink_pct = drink_water_pct_from_form(form, prefix)
                data = FoodData(
                    name=name, state=state, per100=per100,
                    source="ai" if item.ai else "manual",
                    note=item.new.get("note", "")[:2000],
                    category=item.new.get("category") if item.new.get("category") in CATEGORIES else None,
                    drink_water_pct=drink_pct,
                )
                plan.append((item, grams, None, data))
        except FormError as exc:
            item.error = str(exc)

    if any(item.error for item in included):
        draft.error = "有条目需要修改，见下方标出的位置。"
        return 0, draft

    created: dict[tuple[str, str], Food] = {}
    current: DraftItem | None = None
    try:
        for item, grams, food, data in plan:
            current = item
            if data is not None:
                key = (norm_name(data.name), data.state)
                # 同一批里重复出现的新食物只建一次
                food = created.get(key) or food_service.create_food(db, data, commit=False)
                created[key] = food
            diary_service.add_entry(db, day, meal, food, grams, commit=False)
        db.commit()
    except (FoodError, diary_service.DiaryError) as exc:
        db.rollback()
        if current is not None:
            current.error = str(exc)
        draft = draft_from_form(db, form)  # 回滚后重新取对象
        for item in draft.items:
            if current is not None and item.index == current.index:
                item.error = str(exc)
        draft.error = "保存失败，见下方标出的位置。"
        return 0, draft
    log.info("快速录入已确认保存 %d 条（新建食物 %d 个）", len(plan), len(created))
    return len(plan), None
