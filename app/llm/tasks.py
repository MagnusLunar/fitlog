"""具体的 LLM 任务：解析饮食描述、估算未知食物的每 100g 营养值、给新动作分类。"""

from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from app import settings_store
from app.llm import prompts
from app.llm.client import LLMError, complete_json
from app.llm.schemas import (
    FoodCategoryList,
    FoodEstimate,
    FoodEstimateList,
    MovementSuggestion,
    NutritionLabelScan,
    PhotoScan,
    ParsedFoodItem,
    ParsedFoodList,
)
from app.services.foods import CATEGORIES
from app.settings_store import LLMSettings

log = logging.getLogger(__name__)

MAX_INPUT_CHARS = 1000
MAX_ESTIMATE_BATCH = 20
MAX_CATEGORIZE_BATCH = 80


def load_llm(db: Session) -> LLMSettings:
    return settings_store.load(db, LLMSettings)


def _remember_mode(db: Session, settings: LLMSettings):
    def save(mode: str) -> None:
        settings.structured_mode = mode  # type: ignore[assignment]
        settings_store.save(db, settings)
        log.info("已记住该服务可用的结构化输出方式：%s", mode)

    return save


def parse_food_text(db: Session, text: str) -> list[ParsedFoodItem]:
    """把规则解析不了的饮食描述交给 LLM 拆成条目。失败抛 LLMError。"""
    settings = load_llm(db)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型")
    result = complete_json(
        settings,
        purpose="parse_foods",
        system=prompts.PARSE_FOODS_SYSTEM,
        user=text[:MAX_INPUT_CHARS],
        schema=ParsedFoodList,
        on_mode_resolved=_remember_mode(db, settings),
    )
    items = [item for item in result.items if item.name.strip()]
    return merge_split_names(text[:MAX_INPUT_CHARS], items)


def merge_split_names(text: str, items: list[ParsedFoodItem]) -> list[ParsedFoodItem]:
    """兜底：模型把一个没有分隔的名字拆成了几段时，合并回一个。

    条件（同时满足才合并）：连续两项以上都没有数量，它们的名字首尾相接正好等于输入里的某一整行。
    比如「糖烤板栗黑糖波波」被拆成「糖烤板栗」「黑糖波波」。行里有空格、「和」之类的分隔时拼不回原文，不会合并。
    """
    lines = {line.strip() for line in text.splitlines() if line.strip()}
    merged: list[ParsedFoodItem] = []
    i = 0
    while i < len(items):
        end = None
        joined = ""
        for j in range(i, len(items)):
            item = items[j]
            if item.grams is not None:
                break
            joined += item.name.strip()
            if not any(line.startswith(joined) for line in lines):
                break
            if j > i and joined in lines:
                end = j + 1
        if end is None:
            merged.append(items[i])
            i += 1
            continue
        parts = items[i:end]
        states = {p.state for p in parts}
        merged.append(ParsedFoodItem(name=_joined_name(parts), grams=None, grams_estimated=False,
                                     state=states.pop() if len(states) == 1 else "unknown"))
        log.info("模型把「%s」拆成了 %d 项，已合并回一个", _joined_name(parts), len(parts))
        i = end
    return merged


def _joined_name(parts: list[ParsedFoodItem]) -> str:
    return "".join(p.name.strip() for p in parts)


def estimate_foods(db: Session, foods: list[tuple[str, str]]) -> list[FoodEstimate | None]:
    """估算一批食物的每 100g 营养值。foods: [(名称, 状态提示 raw/cooked/unknown), ...]

    返回与输入等长的列表；某一项模型没有给出时为 None。失败抛 LLMError。
    这里只负责拿到估算，数值是否合理由调用方用代码校验，并且必须经用户确认后才入库。
    """
    if not foods:
        return []
    settings = load_llm(db)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型")
    foods = foods[:MAX_ESTIMATE_BATCH]
    payload = [{"name": name, "state_hint": hint} for name, hint in foods]
    result = complete_json(
        settings,
        purpose="estimate_foods",
        system=prompts.ESTIMATE_FOODS_SYSTEM,
        user=json.dumps(payload, ensure_ascii=False),
        schema=FoodEstimateList,
        on_mode_resolved=_remember_mode(db, settings),
    )
    estimates = list(result.foods)
    if len(estimates) == len(foods):
        return estimates
    # 数量对不上：按名称对应，对不上的留空
    by_name = {e.name.strip(): e for e in estimates}
    return [by_name.get(name.strip()) for name, _ in foods]


def suggest_movement(db: Session, name: str) -> MovementSuggestion:
    """新建动作：让 AI 按名称给出部位、器械、记录方式、强度分档等建议。失败抛 LLMError。
    结果只用来预填表单，用户核对后保存才入库；取值是否合法由调用方再校验一遍。"""
    settings = load_llm(db)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型")
    return complete_json(
        settings,
        purpose="suggest_movement",
        system=prompts.SUGGEST_MOVEMENT_SYSTEM,
        user=name.strip()[:60],
        schema=MovementSuggestion,
        on_mode_resolved=_remember_mode(db, settings),
    )


def suggest_categories(
    db: Session,
    names: list[str],
    *,
    fallbacks: dict[str, str] | None = None,
) -> dict[str, str]:
    """按食物名称批量让 AI 建议分类（不发营养值）。每次最多 80 个，分批按顺序请求。

    返回 {name: 分类名}：
    - 模型返回的分类在 CATEGORIES 中：原样返回；
    - 模型返回的分类不在 CATEGORIES 中：记为「其他」，并在 fallbacks（若传入）记录原值以便预览页标出；
    - 名称对不上或漏返回：留空字符串 ""，让用户在预览页自己选。
    失败抛 LLMError。
    """
    if not names:
        return {}
    settings = load_llm(db)
    if not settings.configured:
        raise LLMError("尚未配置 AI 模型")

    unique_names = list(dict.fromkeys(names))
    suggestions: dict[str, str] = {}
    for start in range(0, len(unique_names), MAX_CATEGORIZE_BATCH):
        batch = unique_names[start : start + MAX_CATEGORIZE_BATCH]
        result = complete_json(
            settings,
            purpose="suggest_categories",
            system=prompts.SUGGEST_CATEGORIES_SYSTEM,
            user=json.dumps(batch, ensure_ascii=False),
            schema=FoodCategoryList,
            on_mode_resolved=_remember_mode(db, settings),
        )
        returned: dict[str, str] = {}
        for item in result.items:
            key = item.name.strip()
            if key and key not in returned:
                returned[key] = (item.category or "").strip()
        for name in batch:
            raw = returned.get(name) if name in returned else returned.get(name.strip())
            if raw is None:
                suggestions[name] = ""
            elif raw in CATEGORIES:
                suggestions[name] = raw
            else:
                suggestions[name] = "其他"
                if fallbacks is not None:
                    fallbacks[name] = raw
    return suggestions


def scan_nutrition_label(
    db: Session,
    image_bytes: bytes,
    *,
    settings: LLMSettings | None = None,
) -> NutritionLabelScan:
    """拍照识别营养成分表：把图片直接发给多模态模型，只照抄原始数字，换算由代码完成。"""
    explicit = settings is not None
    cfg = settings if explicit else load_llm(db)
    if not cfg.configured:
        raise LLMError("尚未配置 AI 模型，请先到 设置 → AI 里配置。")
    return complete_json(
        cfg,
        purpose="scan_label",
        system=prompts.SCAN_LABEL_SYSTEM,
        user="请识别这张食品包装照片里的营养成分表，严格照抄原始数值和单位。",
        schema=NutritionLabelScan,
        images=[image_bytes],
        on_mode_resolved=None if explicit else _remember_mode(db, cfg),
    )



def scan_photo(db: Session, image_bytes: bytes, text: str, force: str | None = None) -> PhotoScan:
    cfg = load_llm(db)
    if not cfg.configured:
        raise LLMError("尚未配置 AI 模型，请先到 设置 → AI 里配置。")
    kind = {"label": "营养成分表", "meal": "一餐饭菜"}.get(force)
    if kind:
        text = f"{text}\n用户确认这是{kind}，请按这一类识别"
    return complete_json(
        cfg, purpose="scan_photo", system=prompts.SCAN_PHOTO_SYSTEM, user=text,
        schema=PhotoScan, images=[image_bytes], on_mode_resolved=_remember_mode(db, cfg),
    )
