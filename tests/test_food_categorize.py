"""任务 014：食物库「菜肴」分类、AI 批量建议分类（预览后确认）、列表去掉「食卡卡」标签。"""

import json
import typing
from datetime import date

import pytest

from app import settings_store, templating
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import prompts, tasks as llm_tasks
from app.llm.client import LLMError, LLMTimeout
from app.llm.schemas import FoodCategory, FoodCategoryItem, FoodCategoryList, FoodEstimate
from app.models import Food, MealEntry
from app.services import foods as food_service
from app.services.foods import CATEGORIES, FoodData
from app.settings_store import LLMSettings

PREFIX = "分测"
DAY = date(2025, 4, 10)
EXPECTED_CATEGORIES = ("主食", "菜肴", "肉蛋", "蔬果", "奶豆", "油脂", "零食饮料", "调味", "其他")


def _make_food(db, name, *, category=None, source="shikaka", use_count=0,
               kcal=123.4, protein=12.5, fat=3.4, carbs=15.6, fiber=2.1, sugar=1.2, sodium_mg=280.0) -> Food:
    f = food_service.create_food(
        db,
        FoodData(
            name=PREFIX + name,
            state="na",
            source=source,
            category=category,
            note="从食卡卡导入" if source == "shikaka" else "测试备注",
            per100=Nutrition(
                kcal=kcal, protein=protein, fat=fat, carbs=carbs,
                fiber=fiber, sugar=sugar, sodium_mg=sodium_mg,
            ),
        ),
    )
    if use_count:
        f.use_count = use_count
        db.commit()
    return f


@pytest.fixture(autouse=True)
def cleanup(client):
    with new_session() as db:
        prev_llm = settings_store.load(db, LLMSettings)
    yield
    with new_session() as db:
        for f in db.query(Food).filter(Food.name.like(PREFIX + "%")).all():
            db.query(MealEntry).filter(MealEntry.food_id == f.id).delete()
            db.delete(f)
        settings_store.save(db, prev_llm)
        db.commit()


def _configure_llm(configured: bool):
    with new_session() as db:
        if configured:
            settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="m"))
        else:
            settings_store.save(db, LLMSettings(base_url="", api_key="", model=""))


# ---------- A. 新增「菜肴」分类，三处一致 ----------

def test_categories_consistent_across_three_places():
    assert CATEGORIES == EXPECTED_CATEGORIES
    assert templating.FOOD_CATEGORIES == EXPECTED_CATEGORIES
    assert templating.FOOD_CATEGORIES is CATEGORIES

    # FoodEstimate.category 是 Literal[...] | None
    union_args = typing.get_args(FoodEstimate.model_fields["category"].annotation)
    literal_type = next(a for a in union_args if typing.get_origin(a) is typing.Literal)
    assert typing.get_args(literal_type) == EXPECTED_CATEGORIES
    assert typing.get_args(FoodCategory) == EXPECTED_CATEGORIES

    # prompt 说明包含菜肴与边界示例
    for text in (prompts.ESTIMATE_FOODS_SYSTEM, prompts.SUGGEST_CATEGORIES_SYSTEM):
        assert "菜肴" in text
        assert "清炒丝瓜" in text
        assert "土豆丝炒肉" in text


# ---------- B. suggest_categories：分批、非法分类兜底、未匹配留空 ----------

def test_suggest_categories_batching_fallback_and_unmatched(client, monkeypatch):
    _configure_llm(True)
    calls = []

    def fake_complete_json(settings, *, purpose, system, user, schema, **kwargs):
        assert purpose == "suggest_categories"
        assert schema is FoodCategoryList
        batch = json.loads(user)
        assert isinstance(batch, list) and all(isinstance(x, str) for x in batch)
        calls.append(batch)
        items = []
        for idx, name in enumerate(batch):
            if name == "未知名称项":
                # 故意返回对不上的名称
                items.append(FoodCategoryItem(name="完全不同的名字", category="主食"))
            elif name == "非法分类项":
                items.append(FoodCategoryItem(name=name, category="家常小炒"))
            elif name == "本来就是其他项":
                items.append(FoodCategoryItem(name=name, category="其他"))
            elif idx % 2 == 0:
                items.append(FoodCategoryItem(name=name, category="菜肴"))
            else:
                items.append(FoodCategoryItem(name=name, category="蔬果"))
        return FoodCategoryList(items=items)

    monkeypatch.setattr(llm_tasks, "complete_json", fake_complete_json)

    names = [f"食物{i}" for i in range(167)] + ["未知名称项", "非法分类项", "本来就是其他项"]
    assert len(names) == 170

    fallbacks: dict[str, str] = {}
    with new_session() as db:
        result = llm_tasks.suggest_categories(db, names, fallbacks=fallbacks)

    assert [len(b) for b in calls] == [80, 80, 10]
    assert len(result) == 170
    assert result["食物0"] == "菜肴"
    assert result["食物1"] == "蔬果"
    assert result["非法分类项"] == "其他"
    assert result["本来就是其他项"] == "其他"
    assert fallbacks == {"非法分类项": "家常小炒"}
    assert result["未知名称项"] == ""


def test_suggest_categories_empty_and_unconfigured(client, monkeypatch):
    _configure_llm(False)
    called = []
    monkeypatch.setattr(llm_tasks, "complete_json", lambda *a, **kw: called.append(1))
    with new_session() as db:
        assert llm_tasks.suggest_categories(db, []) == {}
        with pytest.raises(LLMError, match="尚未配置 AI 模型"):
            llm_tasks.suggest_categories(db, ["番茄炒蛋"])
    assert called == []


# ---------- B. 预览页、错误处理、确认写入 ----------

def test_categorize_preview_and_apply_preserves_nutrition_and_manual_edits(client, monkeypatch):
    _configure_llm(True)
    with new_session() as db:
        f_dish = _make_food(db, "土豆丝炒肉", use_count=8, kcal=145.5, protein=9.2, fat=7.8, carbs=10.1,
                            fiber=1.5, sugar=0.8, sodium_mg=520.0)
        f_veg = _make_food(db, "清炒丝瓜", use_count=5, kcal=42.0, protein=1.4, fat=2.2, carbs=4.5)
        f_bad = _make_food(db, "神秘小吃", use_count=1, kcal=210.0, protein=5.0, fat=8.0, carbs=30.0)
        f_miss = _make_food(db, "怪名字", use_count=0, kcal=88.0, protein=2.0, fat=1.0, carbs=18.0)
        f_race = _make_food(db, "番茄炒蛋", use_count=3, kcal=115.0, protein=6.5, fat=7.2, carbs=5.5)
        ids = {
            "dish": f_dish.id, "veg": f_veg.id, "bad": f_bad.id,
            "miss": f_miss.id, "race": f_race.id,
        }

    # 1. 打开预览页：含 HTMX 自动加载提示
    page = client.get("/foods/categorize")
    assert page.status_code == 200
    assert 'hx-post="/foods/categorize/suggest"' in page.text
    assert "AI 正在分类" in page.text and "约需半分钟" in page.text

    # 2. 请求建议
    def fake_complete_json(settings, *, purpose, system, user, schema, **kwargs):
        batch = json.loads(user)
        mapping = {
            PREFIX + "土豆丝炒肉": "菜肴",
            PREFIX + "清炒丝瓜": "蔬果",
            PREFIX + "神秘小吃": "特色小吃",  # 不在列表 -> 其他
            PREFIX + "番茄炒蛋": "菜肴",
            # PREFIX + "怪名字" 故意不返回 -> 留空
        }
        items = [FoodCategoryItem(name=n, category=mapping[n]) for n in batch if n in mapping]
        return FoodCategoryList(items=items)

    monkeypatch.setattr(llm_tasks, "complete_json", fake_complete_json)
    suggest_resp = client.post("/foods/categorize/suggest")
    assert suggest_resp.status_code == 200
    html = suggest_resp.text
    assert "土豆丝炒肉" in html and "清炒丝瓜" in html and "用过 8 次" in html
    assert "原建议「特色小吃」已归为其他" in html
    assert "未匹配，请手动选" in html
    assert "save-bar" in html and "确认写入" in html

    # 3. 模拟在提交前用户手动给「番茄炒蛋」设好了分类
    with new_session() as db:
        race_food = db.get(Food, ids["race"])
        race_food.category = "肉蛋"
        db.commit()

    # 4. 提交确认：只勾选 dish、bad、race（不勾 veg；miss 没选分类）
    apply_resp = client.post("/foods/categorize/apply", data={
        "ids": [str(ids["dish"]), str(ids["bad"]), str(ids["race"]), str(ids["miss"])],
        f"cat_{ids['dish']}": "菜肴",
        f"cat_{ids['veg']}": "蔬果",
        f"cat_{ids['bad']}": "其他",
        f"cat_{ids['race']}": "菜肴",
        f"cat_{ids['miss']}": "",
    })
    assert apply_resp.status_code == 303
    loc = apply_resp.headers["location"]
    assert loc.startswith("/foods?notice=")
    assert "已为 2 个食物设置分类" in client.get(loc).text

    # 5. 校验结果：只改勾选且原未分类的 category，营养值和其他字段完全不动
    with new_session() as db:
        dish = db.get(Food, ids["dish"])
        assert dish.category == "菜肴"
        assert (dish.kcal, dish.protein, dish.fat, dish.carbs, dish.fiber, dish.sugar, dish.sodium_mg) == (
            145.5, 9.2, 7.8, 10.1, 1.5, 0.8, 520.0
        )
        assert dish.name == PREFIX + "土豆丝炒肉" and dish.state == "na" and dish.source == "shikaka"

        assert db.get(Food, ids["bad"]).category == "其他"
        assert db.get(Food, ids["veg"]).category is None        # 未勾选不写
        assert db.get(Food, ids["miss"]).category is None       # 未选分类不写
        assert db.get(Food, ids["race"]).category == "肉蛋"      # 提交前已手动分类的不覆盖


def test_categorize_suggest_error_shows_friendly_message_and_writes_nothing(client, monkeypatch):
    _configure_llm(True)
    with new_session() as db:
        f = _make_food(db, "超时测试菜")
        fid = f.id

    def boom(*args, **kwargs):
        raise LLMTimeout("timeout")

    monkeypatch.setattr(llm_tasks, "complete_json", boom)
    resp = client.post("/foods/categorize/suggest")
    assert resp.status_code == 200
    assert "请求超时" in resp.text
    assert "重试" in resp.text
    with new_session() as db:
        assert db.get(Food, fid).category is None


# ---------- B. 食物库顶部按钮显隐与禁用 ----------

def test_foods_page_ai_categorize_button_states(client):
    with new_session() as db:
        _make_food(db, "未分类测试")

    # 没配置 LLM：显示按钮但禁用，并带提示
    _configure_llm(False)
    html_off = client.get("/foods").text
    assert "AI 补分类" in html_off
    assert 'disabled title="先在设置里配置 AI 模型"' in html_off
    assert 'href="/foods/categorize"' not in html_off

    # 配置 LLM：显示可点击的描边按钮
    _configure_llm(True)
    html_on = client.get("/foods").text
    assert 'href="/foods/categorize"' in html_on
    assert "个未分类）" in html_on

    # 没有未分类食物：不显示按钮（临时补齐库里其他测试留下的未分类食物，测完立即恢复）
    with new_session() as db:
        others = db.query(Food).filter(Food.active.is_(True), Food.category.is_(None)).all()
        other_ids = [f.id for f in others]
        for f in others:
            f.category = "其他"
        db.commit()
    try:
        html_none = client.get("/foods").text
        assert "AI 补分类" not in html_none
    finally:
        with new_session() as db:
            for f in db.query(Food).filter(Food.id.in_(other_ids)).all():
                f.category = None
            db.commit()


# ---------- C. 列表去掉「食卡卡」标签，详情页和筛选下拉框保留 ----------

def test_shikaka_tag_hidden_in_lists_and_kept_in_detail_and_filter(client):
    with new_session() as db:
        f = _make_food(db, "食卡卡测试鸡腿", category="肉蛋", source="shikaka")
        fid = f.id

    # 食物库页：下拉框保留「食卡卡」，表格里不再输出 tag shikaka
    foods_html = client.get("/foods", params={"q": PREFIX + "食卡卡测试鸡腿"}).text
    assert '<option value="shikaka"' in foods_html
    assert 'class="tag shikaka"' not in foods_html

    # 食物库表格片段：没有食卡卡标签
    table_html = client.get("/foods/table", params={"q": PREFIX + "食卡卡测试鸡腿"}).text
    assert 'class="tag shikaka"' not in table_html
    assert "食卡卡测试鸡腿" in table_html

    # 添加食物搜索结果：没有食卡卡标签
    pick_html = client.get("/foods/pick", params={"q": PREFIX + "食卡卡测试鸡腿"}).text
    assert "食卡卡测试鸡腿" in pick_html
    assert 'class="tag shikaka"' not in pick_html

    # 食物详情页：保留「食卡卡 · 未核对」
    detail_html = client.get(f"/foods/{fid}").text
    assert 'class="tag shikaka"' in detail_html
    assert "食卡卡 · 未核对" in detail_html
