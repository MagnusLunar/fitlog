"""食物名称的规范化与匹配。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

_SPACES = re.compile(r"\s+")
_ALIAS_SPLIT = re.compile(r"[,，、;；/\n]+")


def norm_name(text: str | None) -> str:
    """规范化名称用于比较：全角转半角、转小写、去掉所有空白。"""
    text = unicodedata.normalize("NFKC", text or "")
    return _SPACES.sub("", text).lower()


@dataclass(frozen=True)
class FoodRef:
    """匹配时用到的食物信息（与数据库模型解耦，方便测试）。"""

    id: int
    name: str
    state: str  # raw / cooked / na
    aliases: tuple[str, ...] = ()
    use_count: int = 0


@dataclass
class MatchResult:
    exact: list[FoodRef] = field(default_factory=list)    # 名称或别名完全一致
    similar: list[FoodRef] = field(default_factory=list)  # 只是相似，必须由用户确认
    state_hint: str | None = None                          # 从输入里读出的生 / 熟

    @property
    def unique(self) -> FoodRef | None:
        return self.exact[0] if len(self.exact) == 1 else None


_STATE_WORDS = {"生": "raw", "熟": "cooked"}
# 后缀必须是明确的写法：「（生）」「(熟)」「生重」「熟重」——单独一个结尾的"生"不算（花生）
_STATE_SUFFIX = re.compile(r"(?:[（(](?P<a>生|熟)重?[)）]|(?P<b>生|熟)重)$")
# 前缀「生 / 熟」后面至少还有两个字（生菜、生抽、生姜不拆）；拆出来的名称要在食物库里找得到才算数
_STATE_PREFIX = re.compile(r"^(生|熟)(?=.{2,})")

SIMILAR_THRESHOLD = 0.6
MAX_SIMILAR = 5


def split_state_hint(name: str) -> tuple[str, str | None]:
    """从名称里拆出生 / 熟标记：「鸡胸肉（熟）」「鸡胸肉熟重」「熟鸡胸肉」→（鸡胸肉, cooked）。"""
    text = norm_name(name)
    match = _STATE_SUFFIX.search(text)
    if match and match.start() > 0:
        return text[: match.start()], _STATE_WORDS[match["a"] or match["b"]]
    match = _STATE_PREFIX.match(text)
    if match:
        return text[1:], _STATE_WORDS[match.group(1)]
    return text, None


def _names(food: FoodRef) -> set[str]:
    return {norm_name(food.name), *(norm_name(a) for a in food.aliases)}


def _similarity(query: str, food: FoodRef) -> float:
    best = 0.0
    for candidate in _names(food):
        if not candidate:
            continue
        if len(query) >= 2 and len(candidate) >= 2 and (query in candidate or candidate in query):
            # 包含关系（「米饭」与「白米饭」）：按长度比例给一个较高的分
            score = 0.8 + 0.2 * min(len(query), len(candidate)) / max(len(query), len(candidate))
        else:
            score = SequenceMatcher(None, query, candidate).ratio()
        best = max(best, score)
    return best


def match_food(name: str, foods: Sequence[FoodRef]) -> MatchResult:
    """在食物库里找输入的名称。

    1. 整个名称与某个食物的名称或别名完全一致（规范化后）→ exact。
       这一步先于"拆生熟标记"，所以名叫「生菜」的食物不会被当成"生的菜"。
    2. 没有完全一致的：拆出生 / 熟标记后再比，例如「熟鸡胸肉」→ 名称「鸡胸肉」且状态为熟的食物。
    3. 同名有多种状态且输入带了生 / 熟标记 → 只保留该状态。
    4. 仍然没有 → 给出相似的候选（包含关系或相似度 ≥ 0.6），只作为建议，不会自动采用——
       「鸡胸肉」和「鸡腿肉」很像，但营养不同，自动匹配会悄悄算错。
    """
    full = norm_name(name)
    base, hint = split_state_hint(name)
    result = MatchResult(state_hint=hint)
    if not full:
        return result

    exact = [f for f in foods if full in _names(f)]
    if not exact and hint:
        by_base = [f for f in foods if base in _names(f)]
        exact = [f for f in by_base if f.state == hint]
        if not exact:
            result.similar = by_base[:MAX_SIMILAR]
            if result.similar:
                return result
    elif len(exact) > 1 and hint:
        narrowed = [f for f in exact if f.state == hint]
        exact = narrowed or exact

    if exact:
        result.exact = sorted(exact, key=lambda f: -f.use_count)
        return result

    queries = {full, base} - {""}
    scored = [
        (s, f) for f in foods
        if (s := max(_similarity(q, f) for q in queries)) >= SIMILAR_THRESHOLD
    ]
    scored.sort(key=lambda pair: (-pair[0], -pair[1].use_count))
    result.similar = [f for _, f in scored[:MAX_SIMILAR]]
    return result


def split_aliases(text: str | None, *, exclude: str = "") -> list[str]:
    """把"米饭、白米饭, 大米饭"拆成别名列表：去空、按规范化结果去重、排除与名称相同的。"""
    seen = {norm_name(exclude)} if exclude else set()
    result: list[str] = []
    for part in _ALIAS_SPLIT.split(text or ""):
        alias = part.strip()
        key = norm_name(alias)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(alias[:100])
    return result
