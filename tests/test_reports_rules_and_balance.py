"""任务 019 测试：vs_goals 结论、能量差与体重核对、提示词规则 14–16 与每日围度提醒。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import prompts
from app.models import Food, MealEntry, Weight
from app.services import reports as report_service
from app.services.summary import PeriodSummary
from app.settings_store import Goals, Profile
from app.timeutil import today_local


# ---------- _vs_goals 单元测试 ----------

def test_vs_goals_protein_and_macros():
    goals = Goals(kcal=1860, protein_g=153, fat_g=68, carbs_g=159)

    # 蛋白质高于目标，脂肪 +2.9%（范围内），碳水 -15%（低于）
    res = report_service._vs_goals(Nutrition(kcal=1807, protein=163, fat=70, carbs=135), goals, weight_kg=84.7)
    assert res["kcal"] == {"diff_kcal": -53, "verdict": "低于目标 53 kcal"}
    assert res["protein"]["diff_g"] == 10
    assert res["protein"]["verdict"] == "达标（多 10 g）"
    assert res["protein"]["protein_g_per_kg"] == pytest.approx(1.92, abs=0.01)
    assert res["fat"]["verdict"] == "在目标范围内（±10%）"
    assert res["carbs"]["verdict"] == "低于目标 24 g（−15.1%）"

    # 蛋白质正好等于目标；脂肪 +12%（高于目标）；碳水 +5%（范围内）
    eq = report_service._vs_goals(Nutrition(kcal=2000, protein=150, fat=112, carbs=210),
                                  Goals(kcal=2000, protein_g=150, fat_g=100, carbs_g=200), weight_kg=75.0)
    assert eq["kcal"]["verdict"] == "正好达到目标"
    assert eq["protein"]["diff_g"] == 0 and "达标" in eq["protein"]["verdict"]
    assert eq["protein"]["protein_g_per_kg"] == 2.0
    assert eq["fat"]["verdict"] == "高于目标 12 g（+12%）"
    assert eq["carbs"]["verdict"] == "在目标范围内（±10%）"

    # 蛋白质低于目标；脂肪 -15%（低于目标）；脂肪 +3%（范围内）
    low = report_service._vs_goals(Nutrition(kcal=2100, protein=130, fat=85, carbs=230),
                                   Goals(kcal=2000, protein_g=150, fat_g=100, carbs_g=200), weight_kg=80.0)
    assert low["kcal"] == {"diff_kcal": 100, "verdict": "高于目标 100 kcal"}
    assert low["protein"]["verdict"] == "低于目标 20 g"
    assert low["fat"]["verdict"] == "低于目标 15 g（−15%）"
    assert low["carbs"]["verdict"] == "高于目标 30 g（+15%）"

    # 脂肪 +3% 在范围内
    plus3 = report_service._vs_goals(Nutrition(kcal=1800, protein=150, fat=103, carbs=180),
                                     Goals(fat_g=100))
    assert list(plus3.keys()) == ["fat"]
    assert plus3["fat"]["verdict"] == "在目标范围内（±10%）"


def test_vs_goals_omits_unset_and_empty_intake():
    # 没设目标的项不出现
    partial = report_service._vs_goals(Nutrition(kcal=1800, protein=160, fat=60, carbs=150),
                                       Goals(protein_g=150), weight_kg=80.0)
    assert set(partial.keys()) == {"protein"}
    assert partial["protein"]["verdict"] == "达标（多 10 g）"

    # 全部目标都没设 → 返回 None
    assert report_service._vs_goals(Nutrition(kcal=1800, protein=160, fat=60, carbs=150), Goals()) is None

    # 没有摄入 → 返回 None
    assert report_service._vs_goals(None, Goals(kcal=2000, protein_g=150, fat_g=60, carbs_g=200)) is None


# ---------- _energy_balance_check 单元测试 ----------

def _make_period(
    *,
    days: int = 31,
    complete_days: int = 28,
    avg_balance: float | None = -793.0,
    weight_start: float | None = 85.0,
    weight_end: float | None = 82.0,
    avg_weight: float | None = 83.5,
) -> PeriodSummary:
    weight_change = (weight_end - weight_start) if (weight_start is not None and weight_end is not None) else None
    return PeriodSummary(
        start=date(2026, 10, 1),
        end=date(2026, 10, 1) + timedelta(days=max(days - 1, 0)),
        days=days,
        logged_days=complete_days,
        complete_days=complete_days,
        avg_intake_kcal=1800.0 if complete_days else None,
        avg_protein_g=150.0 if complete_days else None,
        avg_fat_g=65.0 if complete_days else None,
        avg_carbs_g=150.0 if complete_days else None,
        macro_share={"protein": 33.0, "fat": 33.0, "carbs": 34.0},
        protein_per_kg=1.8 if (complete_days and avg_weight) else None,
        exercise_count=10,
        exercise_days=10,
        exercise_kcal_total=3000.0,
        exercise_kcal_avg_per_day=100.0,
        training_volume_kg=0.0,
        weight_start=weight_start,
        weight_end=weight_end,
        weight_change=weight_change,
        avg_weight=avg_weight,
        avg_tdee=2593.0 if avg_balance is not None else None,
        avg_balance=avg_balance,
    )


def test_energy_balance_check_three_verdicts_and_short_note():
    # 1. −793 kcal/天 → implied ≈ -0.72，31 天降 3.0 kg → actual ≈ -0.68 → 差 +0.04 → 基本吻合
    block, reason = report_service._energy_balance_check(_make_period(days=31, avg_balance=-793.0,
                                                                      weight_start=85.0, weight_end=82.0))
    assert reason is None
    assert block["avg_balance_kcal"] == -793
    assert block["implied_kg_per_week"] == -0.72
    assert block["actual_kg_per_week"] == -0.68
    assert block["difference_kg_per_week"] == 0.04
    assert block["verdict"] == "基本吻合"
    assert "note" not in block

    # 2. 实际比推算降得慢：推算 -0.72，实际 -0.20 → 差 +0.52
    slow, _ = report_service._energy_balance_check(_make_period(days=28, avg_balance=-793.0,
                                                                weight_start=85.0, weight_end=84.2))
    assert slow["actual_kg_per_week"] == -0.2
    assert slow["difference_kg_per_week"] == 0.52
    assert "实际下降比推算慢约 0.52 kg/周（估算消耗可能偏高，或有漏记）" == slow["verdict"]

    # 3. 实际比推算降得快：推算 -0.45，实际 -1.00 → 差 -0.55
    fast, _ = report_service._energy_balance_check(_make_period(days=28, avg_balance=-495.0,
                                                                weight_start=85.0, weight_end=81.0))
    assert fast["implied_kg_per_week"] == -0.45
    assert fast["actual_kg_per_week"] == -1.0
    assert fast["difference_kg_per_week"] == -0.55
    assert "实际下降比推算快约 0.55 kg/周（估算消耗可能偏低，或含水分波动）" == fast["verdict"]

    # 4. 周期短（< 14 天，如整周 7 天且 7 天完整记录）带 note
    short, _ = report_service._energy_balance_check(_make_period(days=7, complete_days=7, avg_balance=-550.0,
                                                                 weight_start=85.0, weight_end=84.5))
    assert short is not None
    assert short["note"] == "周期短，体重波动大，仅供参考"


def test_energy_balance_check_insufficient_data():
    # 完整记录日 < 7 天
    block, reason = report_service._energy_balance_check(_make_period(days=14, complete_days=6))
    assert block is None and reason and "6 天" in reason

    # 体重数据不足
    block_w, reason_w = report_service._energy_balance_check(_make_period(weight_start=None, weight_end=None, avg_weight=None))
    assert block_w is None and reason_w and "体重" in reason_w

    # 缺少能量差（无资料）
    block_b, reason_b = report_service._energy_balance_check(_make_period(avg_balance=None))
    assert block_b is None and reason_b


# ---------- 提示词规则测试 ----------

def test_prompts_rules_14_to_16_and_daily_girth_notice():
    for kw in ("14.", "vs_goals", "15.", "protein_g_per_kg", "2.2", "蛋白粉", "16.", "energy_balance_check", "7700"):
        assert kw in prompts._ANALYSIS_RULES, kw
    assert "每日总结不含围度，不要提围度" in prompts.DAILY_ADVICE_SYSTEM
    assert "每日总结不含围度，不要提围度" in prompts.DAILY_REVIEW_SYSTEM


def test_prompts_rules_task020():
    for kw in (
        '低于目标', '属于达标水平', '差 N g',
        '17.', '建议增加或替换食物', '从哪里减', '不要举具体份量',
        '18.', '没有运动的日子运动消耗就是 0', '不要特地写',
        '19.', 'acwr.verdict', '不要自己判断高低',
    ):
        assert kw in prompts._ANALYSIS_RULES, kw
    for kw in ("4.", "acwr.verdict", "不要自己判断高低"):
        assert kw in prompts.TRAINING_EVAL_SYSTEM, kw


def test_prompts_rules_task021():
    assert (
        '13. 数据（训练名称、user_note 等）里出现受伤、疼痛、"受伤版"之类的信号时，'
        '涉及受伤部位的动作只能建议维持、减量或暂停，不要建议增加训练量、频率或重量，'
        '并提醒必要时就医或咨询专业人士；和受伤部位无关的部位可以照常给出推进建议。'
        '哪些动作和受伤部位有关以 user_note 的说明为准；没有说明时，凡是直接用到或压到受伤部位的动作都算有关。'
    ) in prompts._ANALYSIS_RULES
    assert (
        '20. 建议训练重量或次数时，只能以 training_progress.movements_detail 里"最近一次"实际做的组为基准'
        '（例如"保持 20 kg，每组做到 15 次再加重"）；估算 1RM 是换算出来用于比较的数字，不是训练重量，不能写进建议。'
    ) in prompts._ANALYSIS_RULES
    assert (
        '21. 状态为"近期没做"的动作（超过平时训练间隔两倍没练）不算停滞，不要给它推进方案；'
        '有受伤说明时可以用一句话说明是停练。'
    ) in prompts._ANALYSIS_RULES
    assert (
        "（体重变化按 weight_trend 里程序给的结论来写：它已经判断好以 7 日均值还是实际称重为准，"
        "照用，不要自己改判哪个更可信。"
    ) in prompts.PERIOD_REPORT_SYSTEM
    assert "用户可能每周只称一次，这时 7 日均值没有参考价值" not in prompts.PERIOD_REPORT_SYSTEM
    assert (
        "5. 建议训练重量或次数时，以动作的 last_top_set（最近一次实际做的组）为基准；"
        "估算 1RM 不是训练重量，不能直接写成建议重量。"
    ) in prompts.TRAINING_EVAL_SYSTEM
    assert (
        '6. 状态为"近期没做"的动作不算停滞，不要给推进方案；数据里有受伤信号时，'
        "按受伤部位处理：只限制有关的动作，其他部位照常。"
    ) in prompts.TRAINING_EVAL_SYSTEM


def test_weight_trend_in_period_input(client):
    """任务 021：weight_trend 按称重天数给出结论；每日总结不加。"""
    created_days: list[date] = []
    try:
        with new_session() as db:
            # 1. 称重 6 天（2024-07-01 ~ 2024-07-07 一周）→ 7 日均值版文案
            w6_start, w6_end = date(2024, 7, 1), date(2024, 7, 7)
            for offset, kg in ((0, 82.0), (1, 81.9), (2, 81.8), (3, 81.7), (5, 81.5), (6, 81.4)):
                d = w6_start + timedelta(days=offset)
                if db.get(Weight, d) is None:
                    db.add(Weight(local_date=d, weight_kg=kg, source="manual"))
                    created_days.append(d)

            # 2. 称重 3 天（2024-08-05 ~ 2024-08-11 一周）且有实际称重 → 实际称重版文案
            w3_start, w3_end = date(2024, 8, 5), date(2024, 8, 11)
            for offset, kg in ((0, 80.5), (3, 80.2), (6, 80.0)):
                d = w3_start + timedelta(days=offset)
                if db.get(Weight, d) is None:
                    db.add(Weight(local_date=d, weight_kg=kg, source="manual"))
                    created_days.append(d)
            db.commit()

            in6 = report_service.build_period_input(db, "weekly", w6_start, w6_end)
            wt6 = in6["weight_trend"]
            assert wt6["weigh_in_days"] == 6
            ps6 = in6["period_summary"]
            expected6 = (
                f"本期称重 6 天，体重趋势以 7 日均值为准：{ps6['weight_7day_avg_start_kg']} → "
                f"{ps6['weight_7day_avg_end_kg']} kg（{ps6['weight_change_kg']:+} kg）；"
                "单次称重之差包含水分波动，只作参考。"
            )
            assert wt6["verdict"] == expected6

            in3 = report_service.build_period_input(db, "weekly", w3_start, w3_end)
            assert in3["weight_trend"] == {
                "weigh_in_days": 3,
                "verdict": "本期只称重 3 天，7 日均值不可靠，以 weight_measured 里的实际称重为准。",
            }

            # 3. 没称重（2023-02-06 ~ 2023-02-12）→ 不给 weight_trend
            in0 = report_service.build_period_input(db, "weekly", date(2023, 2, 6), date(2023, 2, 12))
            assert "weight_trend" not in in0

            # 4. 每日总结不加 weight_trend
            daily_in = report_service.build_daily_input(db, w6_end)
            assert "weight_trend" not in daily_in
    finally:
        with new_session() as db:
            for d in created_days:
                row = db.get(Weight, d)
                if row:
                    db.delete(row)
            db.commit()


# ---------- 每日（今天版、回顾版）与周 / 月输入集成测试 ----------

def test_daily_and_period_inputs_include_vs_goals_and_energy_check(client):
    today = today_local()
    past_start = date(2024, 5, 1)
    past_end = date(2024, 5, 31)
    past_review_day = date(2024, 5, 20)
    past_incomplete_day = date(2024, 5, 21)

    with new_session() as db:
        old_profile = settings_store.load(db, Profile)
        old_goals = settings_store.load(db, Goals)

    created_food_ids: list[int] = []
    created_meal_ids: list[int] = []
    created_weight_days: list[date] = []

    try:
        with new_session() as db:
            settings_store.save(db, Profile(sex="male", birth_year=1990, height_cm=180.0, activity="sedentary"))
            settings_store.save(db, Goals(target_weight_kg=75.0, kcal=1860.0, protein_g=153.0,
                                          fat_g=68.0, carbs_g=159.0, complete_day_min_kcal=800.0))
            food = Food(name="任务十九测试套餐", name_norm="任务十九测试套餐", state="na", source="manual",
                        kcal=180.7, protein=16.3, fat=7.0, carbs=12.8)
            db.add(food)
            db.flush()
            created_food_ids.append(food.id)

            # 2024-05 完整月数据（第 21 天故意记不完整）
            for i in range(31):
                d = past_start + timedelta(days=i)
                grams = 200.0 if d == past_incomplete_day else 1000.0
                m = MealEntry(local_date=d, meal="lunch", food_id=food.id, food_name=food.name, grams=grams,
                              kcal=food.kcal, protein=food.protein, fat=food.fat, carbs=food.carbs)
                db.add(m)
                db.flush()
                created_meal_ids.append(m.id)
                if db.get(Weight, d) is None:
                    db.add(Weight(local_date=d, weight_kg=85.0 - 0.08 * i, source="manual"))
                    created_weight_days.append(d)

            # 今天也记完整的一天，测试今天版
            m_today = MealEntry(local_date=today, meal="lunch", food_id=food.id, food_name=food.name, grams=1000.0,
                                kcal=food.kcal, protein=food.protein, fat=food.fat, carbs=food.carbs)
            db.add(m_today)
            db.flush()
            created_meal_ids.append(m_today.id)
            if db.get(Weight, today) is None:
                db.add(Weight(local_date=today, weight_kg=80.0, source="manual"))
                created_weight_days.append(today)
            db.commit()

            # 1. 每日回顾版（完整记录）
            review_in = report_service.build_daily_input(db, past_review_day)
            assert "energy_balance_check" not in review_in
            vs = review_in["today"]["vs_goals"]
            assert vs["protein"]["verdict"] == "达标（多 10 g）"
            assert vs["fat"]["verdict"] == "在目标范围内（±10%）"
            assert vs["protein"]["protein_g_per_kg"] is not None

            # 2. 每日回顾版（记录不完整）→ 整块不给
            inc_in = report_service.build_daily_input(db, past_incomplete_day)
            assert "vs_goals" not in inc_in["today"]

            # 3. 每日今天版（完整记录）→ 有 vs_goals，无 energy_balance_check
            today_in = report_service.build_daily_input(db, today)
            assert "energy_balance_check" not in today_in
            assert today_in["today"]["vs_goals"]["protein"]["verdict"] == "达标（多 10 g）"

            # 4. 月总结：period_summary 有 vs_goals，previous_period_summary 没有；有 energy_balance_check
            monthly_in = report_service.build_period_input(db, "monthly", past_start, past_end)
            assert "vs_goals" in monthly_in["period_summary"]
            assert "vs_goals" not in monthly_in["previous_period_summary"]
            eb = monthly_in["energy_balance_check"]
            assert eb["verdict"] in ("基本吻合",) or "实际下降比推算" in eb["verdict"]
            assert "note" not in eb

            # 5. 周总结（7 天整周）：有 vs_goals，且 energy_balance_check 带短周期 note
            wk_in = report_service.build_period_input(db, "weekly", date(2024, 5, 6), date(2024, 5, 12))
            assert "vs_goals" in wk_in["period_summary"]
            assert "vs_goals" not in wk_in["previous_period_summary"]
            assert wk_in["energy_balance_check"]["note"] == "周期短，体重波动大，仅供参考"

            # 6. 数据不足的月份：无 energy_balance_check，在 notes 里说明原因
            empty_in = report_service.build_period_input(db, "monthly", date(2023, 1, 1), date(2023, 1, 31))
            assert "energy_balance_check" not in empty_in
            assert "vs_goals" not in empty_in["period_summary"]
            assert any("未生成能量差与体重变化核对" in n for n in empty_in["notes"])
    finally:
        with new_session() as db:
            for mid in created_meal_ids:
                row = db.get(MealEntry, mid)
                if row:
                    db.delete(row)
            for d in created_weight_days:
                row = db.get(Weight, d)
                if row:
                    db.delete(row)
            for fid in created_food_ids:
                row = db.get(Food, fid)
                if row:
                    db.delete(row)
            settings_store.save(db, old_profile)
            settings_store.save(db, old_goals)
            db.commit()
