"""阶段 3 端到端：快速录入（规则解析 → 匹配 → AI 估算 → 确认后入库）。LLM 用假函数代替。"""

import re
from datetime import date

import pytest

from app.db import new_session
from app.llm.client import LLMError
from app.llm.schemas import FoodEstimate, ParsedFoodItem
from app.models import Food, MealEntry
from app.services import quick_entry

DAY = date(2026, 4, 1)


def _create_food(client, name, kcal, protein, fat, carbs, state="na", aliases="") -> int:
    resp = client.post("/foods", data={
        "name": name, "state": state, "aliases": aliases,
        "kcal": str(kcal), "protein": str(protein), "fat": str(fat), "carbs": str(carbs),
    })
    assert resp.status_code == 303, resp.text
    return int(re.search(r"/foods/(\d+)", resp.headers["location"]).group(1))


@pytest.fixture(scope="module")
def foods(client):
    return {
        "salmon_raw": _create_food(client, "三文鱼", 208, 20, 13, 0, state="raw"),
        "salmon_cooked": _create_food(client, "三文鱼", 230, 25, 14, 0, state="cooked"),
        "brown_rice": _create_food(client, "糙米饭", 123, 2.7, 1, 25.6, state="cooked", aliases="糙米"),
        "avocado": _create_food(client, "牛油果", 160, 2, 14.7, 8.5),
    }


@pytest.fixture
def llm(monkeypatch):
    """可配置的假 LLM。默认任何调用都算测试失败（证明确定性路径不碰 LLM）。"""
    state = {"parse": None, "estimate": None, "parse_calls": [], "estimate_calls": []}

    def parse_food_text(db, text):
        state["parse_calls"].append(text)
        if state["parse"] is None:
            raise AssertionError("不应该调用 LLM 解析")
        if isinstance(state["parse"], Exception):
            raise state["parse"]
        return state["parse"]

    def estimate_foods(db, foods):
        state["estimate_calls"].append(foods)
        if state["estimate"] is None:
            raise AssertionError("不应该调用 LLM 估算")
        if isinstance(state["estimate"], Exception):
            raise state["estimate"]
        return [state["estimate"].get(name) for name, _ in foods]

    monkeypatch.setattr(quick_entry.llm_tasks, "parse_food_text", parse_food_text)
    monkeypatch.setattr(quick_entry.llm_tasks, "estimate_foods", estimate_foods)
    return state


def _estimate(name, kcal=34, protein=2.8, fat=0.4, carbs=6.6, state="raw", confidence="high"):
    return FoodEstimate(name=name, state=state, kcal=kcal, protein=protein, fat=fat, carbs=carbs,
                        fiber=2.6, sugar=None, sodium_mg=None, basis="同类蔬菜的常见数值", confidence=confidence)


def _quick(client, text, meal="lunch"):
    return client.post("/diary/quick", data={"date": DAY.isoformat(), "meal": meal, "text": text})


def _entries(meal=None):
    with new_session() as db:
        q = db.query(MealEntry).filter(MealEntry.local_date == DAY)
        if meal:
            q = q.filter(MealEntry.meal == meal)
        return q.order_by(MealEntry.id).all()


def _food_by_name(name):
    with new_session() as db:
        return db.query(Food).filter(Food.name == name).all()


def _form_fields(html):
    """把确认面板里的表单字段取出来，模拟浏览器原样提交。"""
    start = html.index('id="quick-confirm"')
    panel = html[start:html.index("</article>", start)]
    data: dict[str, str] = {}
    for tag in re.findall(r"<input[^>]*>", panel):
        name = re.search(r'name="([^"]+)"', tag)
        if not name:
            continue
        kind = re.search(r'type="([^"]+)"', tag).group(1)
        value = re.search(r'value="([^"]*)"', tag)
        if kind in ("checkbox", "radio") and "checked" not in tag:
            continue
        data[name.group(1)] = value.group(1) if value else ""
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', panel, re.S):
        selected = re.search(r'<option value="([^"]*)" selected', body)
        data[name] = selected.group(1) if selected else re.search(r'<option value="([^"]*)"', body).group(1)
    return data


def _confirm(client, data, **over):
    return client.post("/diary/quick/confirm", data={**data, **over})


# ---------- 确定性路径：不调用 LLM，直接保存 ----------

def test_known_foods_are_saved_directly_without_llm(client, foods, llm):
    resp = _quick(client, "糙米饭 200g，牛油果 80")
    assert "已添加 2 条到午餐" in resp.text
    assert 'id="quick-confirm"' not in resp.text
    entries = _entries("lunch")
    assert [(e.food_name, e.grams) for e in entries] == [("糙米饭（熟）", 200), ("牛油果", 80)]
    assert sum(e.nutrition.kcal for e in entries) == pytest.approx(123 * 2 + 160 * 0.8)
    assert llm["parse_calls"] == [] and llm["estimate_calls"] == []


def test_alias_and_state_hint_are_deterministic(client, foods, llm):
    resp = _quick(client, "糙米 150，熟三文鱼 120g", meal="dinner")
    assert "已添加 2 条到晚餐" in resp.text
    assert [(e.food_name, e.grams) for e in _entries("dinner")] == [("糙米饭（熟）", 150), ("三文鱼（熟）", 120)]


def test_empty_and_invalid_input(client, foods, llm):
    assert "请输入要记录的食物" in _quick(client, "  ").text
    assert "餐次无效" in _quick(client, "糙米饭 100", meal="brunch").text


# ---------- 需要用户确认的情况 ----------

def test_raw_or_cooked_must_be_chosen(client, foods, llm):
    before = len(_entries())
    resp = _quick(client, "三文鱼 150g", meal="snack")
    assert 'id="quick-confirm"' in resp.text
    assert "请选择这次吃的是哪一种" in resp.text
    assert "三文鱼（生）" in resp.text and "三文鱼（熟）" in resp.text
    assert "都不是" not in resp.text       # 同名多状态：不提供"新建"
    assert len(_entries()) == before       # 还没保存

    data = _form_fields(resp.text)
    missing = _confirm(client, data, meal="snack")
    assert "请选择对应的食物" in missing.text and len(_entries()) == before

    done = _confirm(client, data, meal="snack", **{"item-0-food_id": str(foods["salmon_raw"])})
    assert "已添加 1 条到下午加餐" in done.text
    entry = _entries("snack")[-1]
    assert entry.food_name == "三文鱼（生）" and entry.nutrition.kcal == pytest.approx(208 * 1.5)


def test_unknown_food_gets_ai_estimate_and_needs_confirmation(client, foods, llm):
    llm["estimate"] = {"西兰花苗": _estimate("西兰花苗")}
    before = len(_entries())
    resp = _quick(client, "牛油果 50g，西兰花苗 120g", meal="snack")
    html = resp.text
    assert llm["estimate_calls"] == [[("西兰花苗", "unknown")]]  # 只为找不到的食物调用
    assert 'id="quick-confirm"' in html and "AI 估算" in html and "把握较大" in html
    assert 'name="item-1-kcal"' in html and 'value="34"' in html
    assert "同类蔬菜的常见数值" in html
    assert "→ 80 kcal" in html                       # 已匹配的那一项由代码算好预览
    # 确认之前：食物库和记录都没有变化
    assert _food_by_name("西兰花苗") == [] and len(_entries()) == before

    data = _form_fields(html)
    assert data["item-1-ai"] == "1" and data["item-1-state"] == "raw"
    # 用户把热量改成 36 再确认
    done = _confirm(client, data, meal="snack", **{"item-1-kcal": "36"})
    assert "已添加 2 条到下午加餐" in done.text
    food = _food_by_name("西兰花苗")[0]
    assert food.source == "ai" and food.kcal == 36 and food.state == "raw"
    assert food.note.startswith("AI 估算：")
    entry = _entries("snack")[-1]
    assert entry.food_id == food.id and entry.nutrition.kcal == pytest.approx(36 * 1.2)
    # 食物库里带着 AI 估算的标记
    assert "AI 估算" in client.get("/foods/table", params={"q": "西兰花苗"}).text

    # 第二次输入同一个食物：已在食物库里，直接保存，不再问 LLM
    llm["estimate"] = None
    assert "已添加 1 条" in _quick(client, "西兰花苗 100g", meal="snack").text


def test_ai_estimate_out_of_range_is_flagged_and_rejected_until_fixed(client, foods, llm):
    llm["estimate"] = {"怪味豆": _estimate("怪味豆", kcal=450, protein=60, fat=30, carbs=40, state="na")}
    resp = _quick(client, "怪味豆 30g", meal="snack")
    assert "AI 给出的数值不合理" in resp.text
    data = _form_fields(resp.text)
    rejected = _confirm(client, data, meal="snack")
    assert "不可能超过 100g" in rejected.text and _food_by_name("怪味豆") == []
    # 出错后用户填过的内容还在
    assert 'name="item-0-protein"' in rejected.text and 'value="60"' in rejected.text
    fixed = _confirm(client, _form_fields(rejected.text), meal="snack", **{"item-0-protein": "20"})
    assert "已添加 1 条" in fixed.text
    assert _food_by_name("怪味豆")[0].protein == 20


def test_llm_failure_still_allows_manual_entry(client, foods, llm):
    llm["estimate"] = LLMError("认证失败：API Key 无效或已过期（401）。")
    resp = _quick(client, "魔芋丝 200g", meal="snack")
    assert resp.status_code == 200
    assert "AI 估算不可用（认证失败" in resp.text
    data = _form_fields(resp.text)
    assert data["item-0-ai"] == "" and data["item-0-kcal"] == ""
    empty = _confirm(client, data, meal="snack")
    assert "请填写热量" in empty.text and _food_by_name("魔芋丝") == []
    done = _confirm(client, data, meal="snack", **{
        "item-0-kcal": "10", "item-0-protein": "0.2", "item-0-fat": "0", "item-0-carbs": "3",
    })
    assert "已添加 1 条" in done.text
    assert _food_by_name("魔芋丝")[0].source == "manual"  # 手填的不算 AI 估算


def test_natural_language_goes_to_llm_and_estimated_grams_are_flagged(client, foods, llm):
    llm["parse"] = [ParsedFoodItem(name="牛油果", grams=150, grams_estimated=True, state="unknown")]
    before = len(_entries())
    resp = _quick(client, "糙米饭 100g，吃了一个牛油果", meal="snack")
    assert llm["parse_calls"] == ["吃了一个牛油果"]  # 规则能解析的部分不交给 LLM
    assert "AI 解析" in resp.text and "克数是 AI 按常见分量估计的" in resp.text
    assert len(_entries()) == before  # 含 LLM 解析的内容：整批都要确认
    done = _confirm(client, _form_fields(resp.text), meal="snack", **{"item-1-grams": "135"})
    assert "已添加 2 条" in done.text
    assert _entries("snack")[-1].grams == 135


def test_llm_parse_failure_is_reported_not_crashed(client, foods, llm):
    llm["parse"] = LLMError("连不上 AI：请检查网络，或到『设置 → AI 模型』检查地址")
    only_unparsed = _quick(client, "吃了一个牛油果", meal="snack")
    assert only_unparsed.status_code == 200
    assert "无法解析「吃了一个牛油果」：连不上 AI" in only_unparsed.text
    assert "也可以改用『逐条添加』" in only_unparsed.text and "。）。" not in only_unparsed.text
    # 错误只在添加抽屉里显示一次，页面顶部不再重复（任务 056 A6）
    assert only_unparsed.text.count("无法解析「吃了一个牛油果」") == 1
    assert 'id="quick-confirm"' not in only_unparsed.text
    assert "吃了一个牛油果</textarea>" in only_unparsed.text  # 输入保留，方便修改

    mixed = _quick(client, "糙米饭 100g，吃了一个牛油果", meal="snack")
    assert 'id="quick-confirm"' in mixed.text and "这些内容没能解析，已跳过" in mixed.text


def test_similar_foods_are_only_suggested(client, foods, llm):
    llm["estimate"] = {"牛油果酱": _estimate("牛油果酱", kcal=150, protein=2, fat=13, carbs=8, state="na",
                                         confidence="medium")}
    before = len(_entries())
    resp = _quick(client, "牛油果酱 30g", meal="snack")
    assert "食物库里没有完全同名的食物" in resp.text and "牛油果" in resp.text and "都不是" in resp.text
    assert llm["estimate_calls"] == []      # 有候选时不急着估算
    assert len(_entries()) == before
    data = _form_fields(resp.text)

    # 选"都不是"：只把这一项换成新食物卡片
    card = client.post("/diary/quick/estimate", data={**data, "index": "0", "item-0-food_id": "new"})
    assert card.status_code == 200
    assert 'id="quick-item-0"' in card.text and 'name="item-0-kind" value="new"' in card.text
    assert 'value="150"' in card.text and "把握一般" in card.text
    assert llm["estimate_calls"] == [[("牛油果酱", "unknown")]]

    # 或者直接选候选
    done = _confirm(client, data, meal="snack", **{"item-0-food_id": str(foods["avocado"])})
    assert "已添加 1 条" in done.text
    assert _entries("snack")[-1].food_name == "牛油果"


def test_unchecked_items_are_skipped_and_duplicates_created_once(client, foods, llm):
    llm["estimate"] = {"毛豆": _estimate("毛豆", kcal=131, protein=13, fat=5, carbs=10.5)}
    resp = _quick(client, "毛豆 100g，毛豆 50g，牛油果 40g", meal="snack")
    assert len(llm["estimate_calls"][0]) == 1  # 同名只问一次
    data = _form_fields(resp.text)
    del data["item-2-include"]                 # 取消勾选牛油果
    before = len(_entries())
    done = _confirm(client, data, meal="snack")
    assert "已添加 2 条" in done.text
    assert len(_food_by_name("毛豆")) == 1
    added = _entries()[before:]
    assert [(e.food_name, e.grams) for e in added] == [("毛豆（生）", 100), ("毛豆（生）", 50)]

    nothing = _confirm(client, {k: v for k, v in data.items() if not k.endswith("-include")}, meal="snack")
    assert "没有勾选任何条目" in nothing.text


def test_cancel_returns_plain_day(client, foods):
    resp = client.get("/diary/day", params={"date": DAY.isoformat()})
    assert resp.status_code == 200 and 'id="diary-day"' in resp.text and 'id="quick-confirm"' not in resp.text
