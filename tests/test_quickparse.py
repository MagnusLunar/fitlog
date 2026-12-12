"""快速录入的规则解析与食物匹配。"""

import pytest

from app.core.matching import FoodRef, match_food, split_state_hint
from app.core.quickparse import parse_quick_text


def _flat(text):
    """[(名称, 克数), ...] 和解析不了的片段。"""
    segments = parse_quick_text(text)
    items = [(i.name, i.grams) for s in segments for i in s.items]
    unparsed = [s.raw for s in segments if not s.parsed]
    return items, unparsed


def test_example_from_requirements():
    items, unparsed = _flat("鸡胸肉 150g，米饭 210，西兰花 120g，橄榄油 8g")
    assert items == [("鸡胸肉", 150), ("米饭", 210), ("西兰花", 120), ("橄榄油", 8)]
    assert unparsed == []


@pytest.mark.parametrize("text, expected", [
    ("鸡胸肉150g", ("鸡胸肉", 150)),
    ("鸡胸肉 150 克", ("鸡胸肉", 150)),
    ("鸡胸肉：150G", ("鸡胸肉", 150)),
    ("牛肉 0.5kg", ("牛肉", 500)),
    ("牛肉 1公斤", ("牛肉", 1000)),
    ("排骨 1斤", ("排骨", 500)),
    ("面条 2两", ("面条", 100)),
    ("橄榄油 7.5g", ("橄榄油", 7.5)),
    ("150g 鸡胸肉", ("鸡胸肉", 150)),
    ("150克的鸡胸肉", ("鸡胸肉", 150)),
    ("0糖可乐 330", ("0糖可乐", 330)),
    ("85%黑巧克力 20g", ("85%黑巧克力", 20)),
])
def test_single_item_forms(text, expected):
    assert _flat(text) == ([expected], [])


def test_separators_and_whitespace():
    items, unparsed = _flat("  鸡蛋 60g、牛奶 250g；燕麦 40\n香蕉 110g。")
    assert items == [("鸡蛋", 60), ("牛奶", 250), ("燕麦", 40), ("香蕉", 110)]
    assert unparsed == []


def test_space_separated_items_in_one_segment():
    assert _flat("鸡胸肉150g 米饭210 西兰花 120g") == (
        [("鸡胸肉", 150), ("米饭", 210), ("西兰花", 120)], [])


@pytest.mark.parametrize("text", [
    "一个苹果",            # 没有数字
    "鸡蛋 2个",            # 不认识的单位
    "苹果 1",              # 没有单位的小数字更像个数
    "午饭吃了一碗牛肉面",
    "7分熟牛排",           # 数字是名称的一部分
    "150",                 # 只有数字
])
def test_uncertain_input_is_left_unparsed(text):
    assert _flat(text) == ([], [text])


def test_mixed_parsed_and_unparsed_keep_order():
    segments = parse_quick_text("鸡胸肉 150g，一个苹果，米饭 210")
    assert [s.parsed for s in segments] == [True, False, True]
    assert segments[1].raw == "一个苹果"


def test_empty_input():
    assert parse_quick_text("") == [] and parse_quick_text(" ，， ") == []


# ---------- 匹配 ----------

FOODS = [
    FoodRef(1, "鸡胸肉", "raw", (), 10),
    FoodRef(2, "鸡胸肉", "cooked", (), 3),
    FoodRef(3, "米饭", "cooked", ("白米饭", "大米饭"), 20),
    FoodRef(4, "生菜", "na", (), 1),
    FoodRef(5, "鸡腿肉", "raw", (), 2),
    FoodRef(6, "全脂牛奶", "na", ("牛奶",), 5),
    FoodRef(7, "花生", "na", (), 1),
]


def _ids(foods):
    return [f.id for f in foods]


def test_exact_name_unique():
    result = match_food("米饭", FOODS)
    assert result.unique.id == 3 and not result.similar


def test_exact_by_alias_and_normalization():
    assert match_food("白米饭", FOODS).unique.id == 3
    assert match_food(" 牛 奶 ", FOODS).unique.id == 6


def test_same_name_two_states_requires_choice():
    result = match_food("鸡胸肉", FOODS)
    assert result.unique is None
    assert _ids(result.exact) == [1, 2]  # 常用的排前面


@pytest.mark.parametrize("text, expected_id", [
    ("熟鸡胸肉", 2), ("鸡胸肉（熟）", 2), ("鸡胸肉(生)", 1), ("鸡胸肉熟重", 2), ("生鸡胸肉", 1),
])
def test_state_hint_picks_one(text, expected_id):
    assert match_food(text, FOODS).unique.id == expected_id


def test_state_words_inside_names_are_not_hints():
    assert match_food("生菜", FOODS).unique.id == 4   # 不是"生的菜"
    assert match_food("花生", FOODS).unique.id == 7   # 结尾的"生"不是标记
    assert split_state_hint("花生") == ("花生", None)
    assert split_state_hint("生抽") == ("生抽", None)


def test_state_hint_without_that_state_only_suggests():
    result = match_food("熟米饭", [FoodRef(1, "米饭", "raw")])
    assert not result.exact and _ids(result.similar) == [1]


def test_similar_is_only_a_suggestion():
    # 「鸡胸」不是完整名称：只给候选，不自动采用
    result = match_food("鸡胸", FOODS)
    assert not result.exact
    assert set(_ids(result.similar)) >= {1, 2}
    # 包含关系
    assert 3 in _ids(match_food("糙米饭", FOODS).similar) or not match_food("糙米饭", FOODS).exact


def test_no_match():
    result = match_food("西兰花", FOODS)
    assert not result.exact and not result.similar
    assert not match_food("", FOODS).exact


@pytest.mark.parametrize("text, expected", [
    ("牛奶 250ml", [("牛奶", 250)]),
    ("可乐 330mL", [("可乐", 330)]),
    ("豆浆 300毫升", [("豆浆", 300)]),
    ("橙汁 1.5L", [("橙汁", 1500)]),
    ("矿泉水 1升", [("矿泉水", 1000)]),
    ("250ml 牛奶", [("牛奶", 250)]),
    ("500毫升的酸奶", [("酸奶", 500)]),
    ("糖烤板栗黑糖波波 500ml", [("糖烤板栗黑糖波波", 500)]),
    ("鸡胸肉150g 牛奶250ml", [("鸡胸肉", 150), ("牛奶", 250)]),
])
def test_volume_units_as_grams(text, expected):
    """任务 066：体积按 1 ml ≈ 1 g 换算。"""
    assert _flat(text) == (expected, [])
