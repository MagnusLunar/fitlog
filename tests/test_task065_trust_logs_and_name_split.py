"""任务 065：
1. 「记全」不再按 800 kcal 判断：记了饮食就算，一条都没记才算没记录；设置里去掉这个阈值。
2. 快速录入：没有分隔的名字（如奶茶名「糖烤板栗黑糖波波」）不被 AI 拆成两个——提示词规则 + 程序合并兜底。
"""

from datetime import date

from app.core.energy import adaptive_tdee
from app.llm import prompts
from app.llm.schemas import ParsedFoodItem
from app.llm.tasks import merge_split_names
from app.settings_store import Goals


def _item(name, grams=None, state="unknown"):
    return ParsedFoodItem(name=name, grams=grams, grams_estimated=grams is not None, state=state)


def _names(items):
    return [(i.name, i.grams) for i in items]


# ---------- 1. 有记录就算 ----------

def test_low_intake_days_count_in_adaptive_tdee():
    start, end = date(2030, 3, 1), date(2030, 3, 28)
    days = [date(2030, 3, d) for d in range(1, 29)]
    intake = {d: (2500.0 if i % 2 == 0 else 600.0) for i, d in enumerate(days)}   # 暴食 / 节食交替
    weights = {d: 60.0 for d in days}
    result = adaptive_tdee(intake, weights, start, end)
    assert result.intake_days == 28
    assert result.avg_intake == 1550.0          # 节食日不被剔除，平均值不会被抬高到 2500


def test_old_saved_threshold_is_ignored_and_not_saved_again():
    old_json = '{"kcal":1800.0,"water_ml":2500.0,"complete_day_min_kcal":800.0}'
    loaded = Goals.model_validate_json(old_json)          # 旧版本存下的字段：读取时忽略，其他设置照常
    assert loaded.kcal == 1800.0 and loaded.water_ml == 2500.0
    assert "complete_day_min_kcal" not in loaded.model_dump_json()


def test_settings_page_has_no_threshold_field(client):
    html = client.get("/settings").text
    assert "complete_day_min_kcal" not in html and "完整记录日" not in html
    assert "完整记录日" not in client.get("/balance").text


# ---------- 2. 名字不被拆开 ----------

def test_prompt_keeps_unseparated_names_whole():
    text = prompts.PARSE_FOODS_SYSTEM
    assert "整段就是一个食物" in text and "糖烤板栗黑糖波波" in text
    assert "照常拆成多个" in text


def test_merge_joins_fragments_that_rebuild_the_line():
    merged = merge_split_names("糖烤板栗黑糖波波", [_item("糖烤板栗"), _item("黑糖波波")])
    assert _names(merged) == [("糖烤板栗黑糖波波", None)]
    assert merged[0].state == "unknown" and merged[0].grams_estimated is False


def test_merge_works_per_line_and_keeps_other_items():
    merged = merge_split_names("糖烤板栗黑糖波波\n苹果", [_item("糖烤板栗"), _item("黑糖波波"), _item("苹果")])
    assert _names(merged) == [("糖烤板栗黑糖波波", None), ("苹果", None)]


def test_merge_keeps_real_separate_items():
    # 各有数量的照常分开
    assert _names(merge_split_names("两个鸡蛋一杯牛奶", [_item("鸡蛋", 100.0), _item("牛奶", 250.0)])) == [
        ("鸡蛋", 100.0), ("牛奶", 250.0)]
    # 有空格或连接词：拼不回原文，不合并
    assert _names(merge_split_names("鸡蛋 牛奶", [_item("鸡蛋"), _item("牛奶")])) == [("鸡蛋", None), ("牛奶", None)]
    assert _names(merge_split_names("米饭和鸡蛋", [_item("米饭"), _item("鸡蛋")])) == [("米饭", None), ("鸡蛋", None)]
    # 只有一项、或者只拼出了一行的一部分
    assert _names(merge_split_names("苹果", [_item("苹果")])) == [("苹果", None)]
    assert _names(merge_split_names("糖烤板栗黑糖波波奶茶", [_item("糖烤板栗"), _item("黑糖波波")])) == [
        ("糖烤板栗", None), ("黑糖波波", None)]


def test_merge_keeps_shared_state():
    merged = merge_split_names("番茄炒蛋盖饭", [_item("番茄炒蛋", state="cooked"), _item("盖饭", state="cooked")])
    assert _names(merged) == [("番茄炒蛋盖饭", None)] and merged[0].state == "cooked"
