"""快速录入的规则解析：把「鸡胸肉 150g，米饭 210，西兰花 120g，橄榄油 8g」拆成（名称，克数）。

只处理确定无疑的写法；拿不准的片段原样返回，交给 LLM 或让用户改写。规则：

- 用逗号、顿号、分号、句号、换行分隔各项；一项里用空格连写多个「名称 数字」也可以。
- 数字后的单位：g / 克 = 克；kg / 千克 / 公斤 = ×1000；斤 = 500g；两 = 50g；不写单位按克。
- 体积：ml / 毫升按 1 ml ≈ 1 g，L / 升 = ×1000。饮品大多接近水的密度（牛奶约 1.03），误差很小；
  油、蜂蜜这类密度差得多的，要准就写克数。
- 不写单位且数字小于 10（如「苹果 1」）更像是"个数"，不按克数处理。
- 其他单位（个、碗、片、杯…）不在这里处理。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SEGMENT_SPLIT = re.compile(r"[,，、;；。\n]+")
_NUMBER = r"\d+(?:\.\d+)?"
_UNIT = r"(?:kg|千克|公斤|g|克|斤|两|ml|毫升|l|升)"
_UNIT_FACTORS = {"g": 1.0, "克": 1.0, "kg": 1000.0, "千克": 1000.0, "公斤": 1000.0, "斤": 500.0, "两": 50.0,
                 "ml": 1.0, "毫升": 1.0, "l": 1000.0, "升": 1000.0}

# 「名称 150g」「名称：150」
_SUFFIX = re.compile(rf"^(?P<name>.*?\S)\s*[:：]?\s*(?P<num>{_NUMBER})\s*(?P<unit>{_UNIT})?$", re.IGNORECASE)
# 「150g 名称」「150克的名称」——前置写法必须带单位，避免把「7分熟牛排」拆错
_PREFIX = re.compile(rf"^(?P<num>{_NUMBER})\s*(?P<unit>{_UNIT})\s*的?\s*(?P<name>\S.*)$", re.IGNORECASE)
# 一个片段里用空格连写多项：「鸡胸肉150g 米饭210」（名称里不能有数字）
_MULTI = re.compile(rf"\s*(?P<name>[^\d\s][^\d]*?)\s*[:：]?\s*(?P<num>{_NUMBER})\s*(?P<unit>{_UNIT})?(?=\s|$)", re.IGNORECASE)
# 名称中间还夹着一个"数字+单位"，说明这个片段没拆对
_EMBEDDED_AMOUNT = re.compile(rf"{_NUMBER}\s*{_UNIT}", re.IGNORECASE)

BARE_NUMBER_MIN_GRAMS = 10.0


@dataclass(frozen=True)
class ParsedItem:
    name: str
    grams: float


@dataclass
class Segment:
    """输入中的一个片段。items 为空表示规则解析不了。"""

    raw: str
    items: list[ParsedItem] = field(default_factory=list)

    @property
    def parsed(self) -> bool:
        return bool(self.items)


def _to_item(name: str, num: str, unit: str | None) -> ParsedItem | None:
    name = name.strip().strip(":：").strip()
    if not name or not re.search(r"[^\d\s.]", name):
        return None
    value = float(num)
    if unit:
        grams = value * _UNIT_FACTORS[unit.lower()]
    elif value < BARE_NUMBER_MIN_GRAMS:
        return None  # 「苹果 1」：没有单位的小数字不当作克数
    else:
        grams = value
    if grams <= 0:
        return None
    return ParsedItem(name=name, grams=grams)


def _parse_multi(text: str) -> list[ParsedItem] | None:
    """整个片段恰好由两个以上「名称 数字」首尾相接组成时，返回各项。"""
    items: list[ParsedItem] = []
    pos = 0
    for match in _MULTI.finditer(text):
        if match.start() != pos:
            return None
        item = _to_item(match["name"], match["num"], match["unit"])
        if item is None:
            return None
        items.append(item)
        pos = match.end()
    if text[pos:].strip() or len(items) < 2:
        return None
    return items


def _parse_segment(text: str) -> list[ParsedItem]:
    multi = _parse_multi(text)
    if multi:
        return multi
    for pattern in (_SUFFIX, _PREFIX):
        match = pattern.match(text)
        if not match:
            continue
        if _EMBEDDED_AMOUNT.search(match["name"]):
            return []
        item = _to_item(match["name"], match["num"], match["unit"])
        return [item] if item else []
    return []


def parse_quick_text(text: str) -> list[Segment]:
    """按输入顺序返回各片段。"""
    segments: list[Segment] = []
    for part in _SEGMENT_SPLIT.split(text or ""):
        raw = part.strip()
        if raw:
            segments.append(Segment(raw=raw, items=_parse_segment(raw)))
    return segments
