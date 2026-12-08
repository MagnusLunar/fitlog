"""BMR / TDEE / 目标推荐。"""

import pytest

from app.core.energy import (
    activity_factor,
    bmr_mifflin_st_jeor,
    macro_kcal,
    recommend_goals,
    tdee_formula,
)


def test_bmr_male():
    # 10×80 + 6.25×180 − 5×30 + 5 = 1780
    assert bmr_mifflin_st_jeor("male", 80, 180, 30) == pytest.approx(1780.0)


def test_bmr_female():
    # 10×60 + 6.25×165 − 5×30 − 161 = 1320.25
    assert bmr_mifflin_st_jeor("female", 60, 165, 30) == pytest.approx(1320.25)


@pytest.mark.parametrize("args", [("other", 80, 180, 30), ("male", 0, 180, 30), ("male", 80, -1, 30), ("male", 80, 180, 0)])
def test_bmr_rejects_invalid_input(args):
    with pytest.raises(ValueError):
        bmr_mifflin_st_jeor(*args)


def test_activity_factors():
    assert activity_factor("sedentary") == 1.2
    assert activity_factor("light") == 1.375
    assert activity_factor("moderate") == 1.55
    assert activity_factor("high") == 1.725
    assert activity_factor("unknown") == 1.2  # 未知取值按久坐处理


def test_tdee_formula_adds_exercise():
    assert tdee_formula(1780, "sedentary") == pytest.approx(2136.0)
    assert tdee_formula(1780, "sedentary", exercise_kcal=400) == pytest.approx(2536.0)


def test_macro_kcal():
    assert macro_kcal(150, 60, 200) == pytest.approx(150 * 4 + 60 * 9 + 200 * 4)


def test_recommend_without_profile_only_gives_protein_and_fat():
    rec = recommend_goals(80, protein_per_kg=2.0)
    assert rec.protein_g == 160
    assert rec.fat_g == 64
    assert rec.kcal is None and rec.carbs_g is None


def test_recommend_cut():
    # BMR 1780，维持 = 1780 × 1.2 = 2136；减 20% = 427.2（< 500）→ 1708.8，
    # 低于 BMR，所以取 BMR 1780
    rec = recommend_goals(80, 75, sex="male", age=30, height_cm=180, activity="sedentary")
    assert rec.maintenance_kcal == 2136
    assert rec.kcal == 1780
    assert rec.protein_g == 144  # 80 × 1.8
    assert rec.fat_g == 64       # 80 × 0.8
    assert rec.carbs_g == round((1780 - 144 * 4 - 64 * 9) / 4)


def test_recommend_cut_caps_deficit_at_500():
    # 维持 = 1780 × 1.725 = 3070.5；20% = 614 > 500 → 减 500 → 2570.5 → 取整到 10
    rec = recommend_goals(80, 70, sex="male", age=30, height_cm=180, activity="high")
    assert rec.kcal == 2570


def test_recommend_maintain_and_bulk():
    maintain = recommend_goals(80, 80, sex="male", age=30, height_cm=180, activity="sedentary")
    assert maintain.kcal == 2140  # 2136 取整到 10
    bulk = recommend_goals(80, 85, sex="male", age=30, height_cm=180, activity="sedentary")
    assert bulk.kcal == 2350      # 2136 × 1.1 = 2349.6


def test_recommend_carbs_never_negative():
    rec = recommend_goals(150, 100, sex="female", age=60, height_cm=150, protein_per_kg=3.0)
    assert rec.carbs_g >= 0
