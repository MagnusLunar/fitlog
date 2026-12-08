"""营养计算与菜谱熟重换算。"""

import pytest

from app.core.matching import norm_name, split_aliases
from app.core.nutrition import Nutrition, add_all, for_grams, kcal_from_macros, macro_kcal_share
from app.core.recipe import raw_weight, recipe_per_100g, recipe_totals

CHICKEN_RAW = Nutrition(kcal=120, protein=23, fat=2.5, carbs=0, fiber=0, sugar=0, sodium_mg=60)
POTATO_RAW = Nutrition(kcal=77, protein=2, fat=0.1, carbs=17, fiber=2.2, sugar=0.8, sodium_mg=6)
OIL = Nutrition(kcal=900, protein=0, fat=100, carbs=0)  # 纤维 / 糖 / 钠未知
RICE_COOKED = Nutrition(kcal=116, protein=2.6, fat=0.3, carbs=25.9)


def test_for_grams_is_per100_times_grams_over_100():
    n = for_grams(RICE_COOKED, 210)
    assert n.kcal == pytest.approx(116 * 210 / 100)
    assert n.protein == pytest.approx(2.6 * 2.1)
    assert n.fat == pytest.approx(0.3 * 2.1)
    assert n.carbs == pytest.approx(25.9 * 2.1)


def test_for_grams_keeps_unknown_optional_as_none():
    n = for_grams(OIL, 8)
    assert n.kcal == pytest.approx(72)
    assert n.fat == pytest.approx(8)
    assert n.fiber is None and n.sugar is None and n.sodium_mg is None


def test_for_grams_zero_and_negative():
    assert for_grams(CHICKEN_RAW, 0).kcal == 0
    with pytest.raises(ValueError):
        for_grams(CHICKEN_RAW, -1)


def test_add_all_sums_a_meal():
    # 鸡胸肉 150g + 米饭 210g + 橄榄油 8g
    total = add_all([for_grams(CHICKEN_RAW, 150), for_grams(RICE_COOKED, 210), for_grams(OIL, 8)])
    assert total.kcal == pytest.approx(180 + 243.6 + 72)
    assert total.protein == pytest.approx(34.5 + 5.46)
    assert total.fat == pytest.approx(3.75 + 0.63 + 8)
    assert total.carbs == pytest.approx(54.39)
    # 宽松模式：可选项只加已知的（这里只有鸡胸肉有钠）
    assert total.sodium_mg == pytest.approx(90)


def test_add_all_optional_all_unknown_is_none():
    total = add_all([for_grams(OIL, 10), for_grams(RICE_COOKED, 100)])
    assert total.fiber is None and total.sodium_mg is None


def test_add_all_empty():
    total = add_all([])
    assert (total.kcal, total.protein, total.fat, total.carbs) == (0, 0, 0, 0)
    assert total.fiber is None


def test_macro_kcal_share():
    share = macro_kcal_share(protein=100, fat=50, carbs=200)
    # 400 + 450 + 800 = 1650
    assert share["protein"] == pytest.approx(400 / 1650 * 100)
    assert share["fat"] == pytest.approx(450 / 1650 * 100)
    assert share["carbs"] == pytest.approx(800 / 1650 * 100)
    assert sum(share.values()) == pytest.approx(100)
    assert macro_kcal_share(0, 0, 0) == {"protein": 0.0, "fat": 0.0, "carbs": 0.0}


def test_kcal_from_macros():
    assert kcal_from_macros(23, 2.5, 0) == pytest.approx(114.5)


# ---------- 菜谱熟重换算 ----------

RECIPE = [(CHICKEN_RAW, 500), (POTATO_RAW, 300), (OIL, 15)]


def test_recipe_totals_and_raw_weight():
    totals = recipe_totals(RECIPE)
    # 600 + 231 + 135 = 966 kcal
    assert totals.kcal == pytest.approx(966)
    assert totals.protein == pytest.approx(115 + 6)
    assert totals.fat == pytest.approx(12.5 + 0.3 + 15)
    assert totals.carbs == pytest.approx(51)
    assert raw_weight(RECIPE) == 815


def test_recipe_per_100g_uses_cooked_weight():
    # 原料生重 815g，出锅 720g：每 100g 熟重 = 总量 / 720 × 100
    per100 = recipe_per_100g(RECIPE, 720)
    assert per100.kcal == pytest.approx(966 / 720 * 100)
    assert per100.protein == pytest.approx(121 / 720 * 100)
    assert per100.fat == pytest.approx(27.8 / 720 * 100)
    assert per100.carbs == pytest.approx(51 / 720 * 100)


def test_eating_whole_dish_equals_ingredient_totals():
    # 换算自洽：把整道菜（720g 熟重）吃完 = 原料营养总量
    per100 = recipe_per_100g(RECIPE, 720)
    eaten = for_grams(per100, 720)
    totals = recipe_totals(RECIPE)
    assert eaten.kcal == pytest.approx(totals.kcal)
    assert eaten.protein == pytest.approx(totals.protein)


def test_recipe_water_loss_concentrates_and_added_water_dilutes():
    reduced = recipe_per_100g(RECIPE, 600)
    soup = recipe_per_100g(RECIPE, 1500)
    assert reduced.kcal > recipe_per_100g(RECIPE, 815).kcal > soup.kcal


def test_recipe_optional_unknown_if_any_ingredient_unknown():
    # 油的纤维 / 钠未知 → 整道菜的纤维 / 钠标为未知，而不是给一个偏低的数
    per100 = recipe_per_100g(RECIPE, 720)
    assert per100.fiber is None and per100.sodium_mg is None
    known = recipe_per_100g([(CHICKEN_RAW, 500), (POTATO_RAW, 300)], 700)
    assert known.fiber == pytest.approx(6.6 / 700 * 100)
    assert known.sodium_mg == pytest.approx((300 + 18) / 700 * 100)


@pytest.mark.parametrize("cooked", [0, -5])
def test_recipe_rejects_bad_cooked_weight(cooked):
    with pytest.raises(ValueError):
        recipe_per_100g(RECIPE, cooked)


def test_recipe_requires_ingredients():
    with pytest.raises(ValueError):
        recipe_per_100g([], 500)


# ---------- 名称规范化 ----------

def test_norm_name():
    assert norm_name(" 鸡胸肉 ") == "鸡胸肉"
    assert norm_name("Ｏａｔｓ　燕麦") == "oats燕麦"  # 全角转半角、去空白、转小写
    assert norm_name(None) == ""


def test_split_aliases():
    assert split_aliases("白米饭、大米饭, 米饭；  白米饭", exclude="米饭") == ["白米饭", "大米饭"]
    assert split_aliases("") == []
