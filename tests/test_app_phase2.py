"""阶段 2 端到端：食物库、自制菜谱、每日饮食记录。"""

import re
from datetime import date, timedelta

import pytest

from app.db import new_session
from app.models import Food, MealEntry, Recipe

DAY = date(2026, 3, 10)
PREV = DAY - timedelta(days=1)


def _create_food(client, name, kcal, protein, fat, carbs, state="na", aliases="", **extra) -> int:
    resp = client.post("/foods", data={
        "name": name, "state": state, "aliases": aliases,
        "kcal": str(kcal), "protein": str(protein), "fat": str(fat), "carbs": str(carbs), **extra,
    })
    assert resp.status_code == 303, resp.text
    return int(re.search(r"/foods/(\d+)", resp.headers["location"]).group(1))


def _add(client, food_id, grams, meal="lunch", day=DAY):
    return client.post("/diary/entries", data={
        "date": day.isoformat(), "meal": meal, "food_id": str(food_id), "grams": str(grams),
    })


def _entries(day=DAY, meal=None):
    with new_session() as db:
        q = db.query(MealEntry).filter(MealEntry.local_date == day)
        if meal:
            q = q.filter(MealEntry.meal == meal)
        return q.order_by(MealEntry.id).all()


@pytest.fixture(scope="module")
def foods(client):
    return {
        "chicken": _create_food(client, "鸡胸肉", 120, 23, 2.5, 0, state="raw"),
        "rice": _create_food(client, "米饭", 116, 2.6, 0.3, 25.9, state="cooked", aliases="白米饭、大米饭"),
        "potato": _create_food(client, "土豆", 77, 2, 0.1, 17, state="raw"),
        "oil": _create_food(client, "橄榄油", 900, 0, 100, 0),
    }


# ---------- 食物库 ----------

def test_food_list_and_alias_search(client, foods):
    page = client.get("/foods").text
    for name in ("鸡胸肉", "米饭", "土豆", "橄榄油"):
        assert name in page
    by_alias = client.get("/foods/table", params={"q": "白米"}).text
    assert "米饭" in by_alias and "鸡胸肉" not in by_alias
    assert "新建这个食物" in client.get("/foods/table", params={"q": "不存在的食物"}).text


def test_picker_results(client, foods):
    html = client.get("/foods/pick", params={"q": "鸡"}).text
    assert f'data-id="{foods["chicken"]}"' in html and 'data-label="鸡胸肉（生）"' in html
    excluded = client.get("/foods/pick", params={"q": "鸡", "exclude": foods["chicken"]}).text
    assert f'data-id="{foods["chicken"]}"' not in excluded


def test_food_validation(client, foods):
    def post(**over):
        data = {"name": "测试食物", "state": "na", "kcal": "100", "protein": "10", "fat": "5", "carbs": "10"}
        data.update(over)
        return client.post("/foods", data=data)

    assert "请填写名称" in post(name=" ").text
    assert "热量必须是数字" in post(kcal="abc").text
    assert "不可能超过 100g" in post(protein="60", carbs="50").text
    assert "不能超过碳水" in post(sugar="20").text
    # 同名同状态：自动加序号存成"鸡胸肉 2"（规范化后相同也算同名）；同名不同状态可以并存
    dup = post(name=" 鸡 胸 肉 ", state="raw")
    assert dup.status_code == 303
    assert "%E9%B8%A1%E8%83%B8%E8%82%89%202" in dup.headers["location"]          # notice 里提到"鸡胸肉 2"
    dup_id = int(dup.headers["location"].split("/foods/")[1].split("?")[0])
    with new_session() as db:
        assert db.get(Food, dup_id).name == "鸡胸肉 2"
    cooked = post(name="鸡胸肉", state="cooked", kcal="165", protein="31", fat="3.6", carbs="0")
    assert cooked.status_code == 303
    cooked_id = int(cooked.headers["location"].split("/foods/")[1].split("?")[0])
    with new_session() as db:
        assert db.get(Food, cooked_id).name == "鸡胸肉"
        db.delete(db.get(Food, dup_id))   # 不影响后面按名称匹配的测试
        db.delete(db.get(Food, cooked_id))
        db.commit()


def test_food_edit_and_kcal_hint(client, foods):
    fid = _create_food(client, "燕麦片", 100, 13, 7, 60)  # 折算约 355 kcal，明显对不上
    page = client.get(f"/foods/{fid}").text
    assert "相差较大" in page
    saved = client.post(f"/foods/{fid}", data={
        "name": "燕麦片", "state": "na", "aliases": "燕麦", "kcal": "367", "protein": "13", "fat": "7", "carbs": "60",
    })
    assert "已保存" in saved.text and "相差较大" not in saved.text
    with new_session() as db:
        food = db.get(Food, fid)
        assert food.kcal == 367 and food.alias_text == "燕麦"


def test_delete_food_keeps_history(client, foods):
    # 没用过的可以直接删除
    unused = _create_food(client, "没用过的食物", 50, 1, 1, 9)
    assert client.post(f"/foods/{unused}/delete").status_code == 303
    assert client.get(f"/foods/{unused}").status_code == 404
    # 用过的不能删除，只能停用
    fid = _create_food(client, "临时食物", 50, 1, 1, 9)
    assert _add(client, fid, 200, meal="snack", day=date(2026, 1, 5)).status_code == 200
    resp = client.post(f"/foods/{fid}/delete")
    assert resp.status_code == 303 and resp.headers["location"].startswith(f"/foods/{fid}?")
    assert "不能删除" in client.get(resp.headers["location"]).text
    # 早期版本删除过用过的食物：记录保留当时的名称和数值，显示"食物已删除"
    with new_session() as db:
        db.delete(db.get(Food, fid))
        db.commit()
    kept = _entries(date(2026, 1, 5))
    assert len(kept) == 1 and kept[0].food_id is None
    assert kept[0].food_name == "临时食物" and kept[0].nutrition.kcal == pytest.approx(100)
    assert "食物已删除" in client.get("/diary", params={"date": "2026-01-05"}).text


def test_merge_foods(client, foods):
    dup = _create_food(client, "大米饭（熟）", 118, 2.6, 0.3, 26, state="cooked", aliases="蒸米饭")
    _add(client, dup, 100, meal="snack", day=date(2026, 1, 6))
    resp = client.post(f"/foods/{dup}/merge", data={"food_id": str(foods["rice"])})
    assert resp.status_code == 303 and resp.headers["location"].startswith(f"/foods/{foods['rice']}")
    with new_session() as db:
        assert db.get(Food, dup) is None
        rice = db.get(Food, foods["rice"])
        assert {"白米饭", "大米饭", "大米饭（熟）", "蒸米饭"} <= {a.alias for a in rice.aliases}
        assert rice.use_count >= 1
    moved = _entries(date(2026, 1, 6))
    assert moved[0].food_id == foods["rice"]
    assert moved[0].kcal == 118  # 历史记录的数值快照不变
    # 没选目标 / 合并到自己
    assert "请先从搜索结果里选择" in client.post(f"/foods/{foods['rice']}/merge", data={"food_id": ""}).text
    assert "不能把食物合并到它自己" in client.post(
        f"/foods/{foods['rice']}/merge", data={"food_id": str(foods["rice"])}).text


# ---------- 每日饮食 ----------

def test_diary_add_and_totals(client, foods):
    client.post("/settings/goals", data={
        "kcal": "2000", "protein_g": "150", "fat_g": "60", "carbs_g": "215", "protein_per_kg": "1.8",
    })
    assert _add(client, foods["chicken"], 150).status_code == 200
    assert _add(client, foods["rice"], 210).status_code == 200
    resp = _add(client, foods["oil"], 8)
    # 鸡胸肉 180 + 米饭 243.6 + 橄榄油 72 = 495.6 kcal
    entries = _entries(meal="lunch")
    assert [e.food_name for e in entries] == ["鸡胸肉（生）", "米饭（熟）", "橄榄油"]
    assert sum(e.nutrition.kcal for e in entries) == pytest.approx(495.6)
    assert 'class="b-big num">496<small>' in resp.text
    assert "/ 2000 kcal" in resp.text and "还可摄入 1504 kcal" in resp.text
    # 蛋白质 34.5 + 5.46 = 39.96 → 显示 40
    assert "<strong>40</strong> / 150 g" in resp.text
    page = client.get("/diary", params={"date": DAY.isoformat()}).text
    assert "鸡胸肉（生）" in page and "午餐" in page


def test_diary_validation(client, foods):
    no_food = client.post("/diary/entries", data={"date": DAY.isoformat(), "meal": "lunch", "food_id": "", "grams": "100"})
    assert "请先从搜索结果里选择食物" in no_food.text
    assert "请填写克数" in _add(client, foods["rice"], "").text
    assert "克数不能大于" in _add(client, foods["rice"], 99999).text
    assert "餐次无效" in _add(client, foods["rice"], 100, meal="brunch").text
    assert len(_entries(meal="lunch")) == 3  # 都没有入库


def test_diary_update_grams_and_swap_food(client, foods):
    entry = _entries(meal="lunch")[0]  # 鸡胸肉 150g
    resp = client.post(f"/diary/entries/{entry.id}", data={"grams": "200"})
    assert resp.status_code == 200
    updated = _entries(meal="lunch")[0]
    assert updated.grams == 200 and updated.nutrition.kcal == pytest.approx(240)
    # 换成土豆
    client.post(f"/diary/entries/{entry.id}", data={"food_id": str(foods["potato"])})
    swapped = _entries(meal="lunch")[0]
    assert swapped.food_name == "土豆（生）" and swapped.grams == 200
    assert swapped.nutrition.kcal == pytest.approx(154)
    # 换回来，改回 150g
    client.post(f"/diary/entries/{entry.id}", data={"food_id": str(foods["chicken"]), "grams": "150"})
    bad = client.post(f"/diary/entries/{entry.id}", data={"grams": "0"})
    assert "克数不能小于" in bad.text
    assert _entries(meal="lunch")[0].grams == 150


def test_food_edit_recalc_history_is_optional(client, foods):
    data = {"name": "鸡胸肉", "state": "raw", "kcal": "133", "protein": "24", "fat": "3", "carbs": "0"}
    # 不勾选：历史记录保持当时的数值
    client.post(f"/foods/{foods['chicken']}", data=data)
    assert _entries(meal="lunch")[0].kcal == 120
    # 勾选：历史记录更新
    resp = client.post(f"/foods/{foods['chicken']}", data={**data, "recalc_history": "1"})
    assert "并更新了" in resp.text
    assert _entries(meal="lunch")[0].kcal == 133
    # 恢复原值，免得影响后面的断言
    client.post(f"/foods/{foods['chicken']}", data={
        "name": "鸡胸肉", "state": "raw", "kcal": "120", "protein": "23", "fat": "2.5", "carbs": "0",
        "recalc_history": "1",
    })


def test_copy_previous_day_meal(client, foods):
    _add(client, foods["rice"], 180, meal="dinner", day=PREV)
    _add(client, foods["chicken"], 120, meal="dinner", day=PREV)
    page = client.get("/diary", params={"date": DAY.isoformat()}).text
    # 「复制前一天」在晚餐卡片的标题行里
    dinner = page[page.index('id="meal-dinner"'):page.index('id="meal-night"')]
    assert "复制前一天 2 条" in dinner and 'class="meal-copy"' in dinner
    resp = client.post("/diary/copy", data={"date": DAY.isoformat(), "meal": "dinner"})
    assert "已复制昨天晚餐的 2 条记录" in resp.text
    copied = _entries(meal="dinner")
    assert [(e.food_name, e.grams) for e in copied] == [("米饭（熟）", 180), ("鸡胸肉（生）", 120)]
    empty = client.post("/diary/copy", data={"date": DAY.isoformat(), "meal": "breakfast"})
    assert "昨天的早餐没有记录" in empty.text


def test_single_add_entry_card(client, foods):
    """全页只有一个添加入口：「添加食物」卡片里的「快速录入 | 逐条添加」；餐卡里不再有添加行。"""
    day = DAY + timedelta(days=30)
    page = client.get("/diary", params={"date": day.isoformat()}).text
    assert "添加食物" in page and 'data-quick-tab="one"' in page
    assert page.count('class="add-entry"') == 1 and page.count('hx-post="/diary/entries"') == 1
    assert "添加食物到" not in page
    # 默认停在快速录入；两个餐次下拉框会同步
    assert 'data-quick-tab="quick" aria-selected="true"' in page
    assert page.count("data-meal-sync") == 2
    # 空的餐次是矮卡片，仍可拖入
    assert 'class="meal is-empty" id="meal-lunch" data-drop-meal="lunch"' in page and "还没有记录" in page

    # 逐条添加后：停在逐条添加，餐次保持，光标回到搜索框
    resp = client.post("/diary/entries", data={"date": day.isoformat(), "meal": "snack", "food_id": foods["rice"],
                                               "grams": "100"})
    html = resp.text
    assert 'data-quick-tab="one" aria-selected="true"' in html
    assert '<form class="add-entry" data-quick-panel="one"' in html and 'data-quick-panel="quick"' in html
    assert re.search(r'<form data-quick-panel="quick"[^>]*\shidden>', html)
    assert not re.search(r'<form class="add-entry" data-quick-panel="one"[^>]*\shidden>', html)
    assert html.count('<input type="hidden" name="meal" value="snack" data-meal-sync>') == 2
    assert "data-autofocus" in html
    assert 'class="meal" id="meal-snack"' in html
    # 出错时也停在逐条添加
    bad = client.post("/diary/entries", data={"date": day.isoformat(), "meal": "dinner", "food_id": foods["rice"],
                                              "grams": "0"}).text
    assert 'data-quick-tab="one" aria-selected="true"' in bad and "data-autofocus" not in bad


def test_delete_entry(client, foods):
    before = _entries(meal="dinner")
    resp = client.post(f"/diary/entries/{before[0].id}/delete")
    assert resp.status_code == 200
    assert len(_entries(meal="dinner")) == len(before) - 1
    assert client.post("/diary/entries/999999/delete").status_code == 404


def test_move_entry_to_another_meal(client, foods):
    day = date(2026, 3, 20)
    _add(client, foods["rice"], 180, meal="lunch", day=day)
    _add(client, foods["chicken"], 150, meal="lunch", day=day)
    entry = _entries(day, "lunch")[0]
    page = client.get("/diary", params={"date": day.isoformat()}).text
    assert 'data-drop-meal="dinner"' in page and 'class="drag-handle"' in page
    # 每条记录只留一个删除图标；换餐靠拖动（移到… / 换食物 按钮已去掉）
    assert "移到…" not in page and "换食物" not in page and 'class="icon-del"' in page

    resp = client.post(f"/diary/entries/{entry.id}/move", data={"meal": "dinner"})
    assert resp.status_code == 200
    assert "已把「米饭（熟）」移到晚餐" in resp.text or "移到晚餐" in resp.text
    moved = _entries(day, "dinner")
    assert [e.id for e in moved] == [entry.id]
    assert moved[0].grams == 180 and moved[0].local_date == day
    assert len(_entries(day, "lunch")) == 1

    # 同一餐：不变也不报错；无效餐次：报错不改
    assert client.post(f"/diary/entries/{entry.id}/move", data={"meal": "dinner"}).status_code == 200
    bad = client.post(f"/diary/entries/{entry.id}/move", data={"meal": "brunch"})
    assert "餐次无效" in bad.text
    assert _entries(day, "dinner")[0].id == entry.id
    assert client.post("/diary/entries/999999/move", data={"meal": "lunch"}).status_code == 404


def test_usage_count_orders_foods(client, foods):
    with new_session() as db:
        assert db.get(Food, foods["rice"]).use_count >= 2
    html = client.get("/foods/pick").text  # 不带关键字：按常用程度排序
    assert html.index("米饭") < html.index("土豆")


# ---------- 自制菜谱 ----------

def _recipe_form(foods, cooked="720", name="土豆炖鸡胸", **over):
    data = {
        "name": name, "aliases": "", "cooked_weight_g": cooked, "note": "",
        "item_food_id": [str(foods["chicken"]), str(foods["potato"]), str(foods["oil"]), ""],
        "item_snapshot_id": ["", "", "", ""],
        "item_grams": ["500", "300", "15", ""],
        "q": ["鸡胸肉（生）", "土豆（生）", "橄榄油", ""],
    }
    data.update(over)
    return data


def test_recipe_preview(client, foods):
    html = client.post("/recipes/preview", data=_recipe_form(foods)).text
    assert "生 815 g" in html and "966 kcal" in html
    assert "134.2 kcal" in html  # 966 / 720 × 100 = 134.17
    assert "88%" in html         # 720 / 815
    assert "请至少添加一种原料" in client.post("/recipes/preview", data={
        "name": "", "cooked_weight_g": "", "item_food_id": [""], "item_snapshot_id": [""], "item_grams": [""], "q": [""],
    }).text


def test_recipe_create_and_use(client, foods):
    resp = client.post("/recipes", data=_recipe_form(foods))
    assert resp.status_code == 303, resp.text
    recipe_id = int(re.search(r"/recipes/(\d+)", resp.headers["location"]).group(1))
    with new_session() as db:
        recipe = db.get(Recipe, recipe_id)
        food = recipe.food
        assert food.source == "recipe" and food.state == "cooked"
        assert food.kcal == pytest.approx(966 / 720 * 100)
        assert food.protein == pytest.approx(121 / 720 * 100)
        assert len(recipe.items) == 3
        food_id = food.id
    # 食物页跳到菜谱页
    assert client.get(f"/foods/{food_id}").headers["location"] == f"/recipes/{recipe_id}"
    assert "土豆炖鸡胸" in client.get(f"/recipes/{recipe_id}").text
    # 吃 250g 熟菜
    _add(client, food_id, 250, meal="snack")
    entry = _entries(meal="snack")[-1]
    assert entry.food_name == "土豆炖鸡胸（熟）"
    assert entry.nutrition.kcal == pytest.approx(966 / 720 * 250)


def test_recipe_validation(client, foods):
    def post(**over):
        return client.post("/recipes", data=_recipe_form(foods, name="另一道菜", **over)).text

    assert "请填写烹饪后总重" in post(cooked_weight_g="")
    assert "第 2 行的生重" in post(item_grams=["500", "", "15", ""])
    typed = post(item_food_id=[str(foods["chicken"]), "", "", ""], item_grams=["500", "100", "", ""],
                 q=["鸡胸肉（生）", "胡萝卜", "", ""])
    assert "第 2 行：请从搜索结果里选择原料" in typed and "胡萝卜" in typed
    # 出错后已填的内容还在
    assert 'value="500"' in typed
    # 同名菜谱自动加序号
    dup = client.post("/recipes", data=_recipe_form(foods))
    assert dup.status_code == 303
    with new_session() as db:
        recipes = db.query(Recipe).all()
        numbered = [r for r in recipes if r.food.name == "土豆炖鸡胸 2"]
        assert len(recipes) == 2 and len(numbered) == 1
        db.delete(numbered[0].food)   # 后面的测试假设只有一个菜谱
        db.commit()


def test_recipe_update_recalculates_and_survives_deleted_ingredient(client, foods):
    with new_session() as db:
        recipe = db.query(Recipe).one()
        recipe_id, food_id = recipe.id, recipe.food_id
        snapshot_ids = [str(i.id) for i in recipe.items]

    # 原料"橄榄油"被删除（早期版本可以删除用过的食物）：菜谱保留它的快照
    with new_session() as db:
        db.delete(db.get(Food, foods["oil"]))
        db.commit()
    page = client.get(f"/recipes/{recipe_id}").text
    assert "已从食物库删除" in page

    # 改熟后总重为 700g，并勾选更新历史
    form = _recipe_form(
        foods, cooked="700",
        item_food_id=[str(foods["chicken"]), str(foods["potato"]), "", ""],
        item_snapshot_id=snapshot_ids + [""],
        q=["鸡胸肉（生）", "土豆（生）", "橄榄油", ""],
        recalc_history="1",
    )
    resp = client.post(f"/recipes/{recipe_id}", data=form)
    assert "已保存" in resp.text and "更新了 1 条历史记录" in resp.text
    with new_session() as db:
        food = db.get(Food, food_id)
        assert food.kcal == pytest.approx(966 / 700 * 100)  # 橄榄油的 135 kcal 仍然计入
        assert len(db.get(Recipe, recipe_id).items) == 3
    assert _entries(meal="snack")[-1].nutrition.kcal == pytest.approx(966 / 700 * 250)

    # 菜谱不能把自己当原料
    self_ref = _recipe_form(foods, item_food_id=[str(food_id), "", "", ""], item_snapshot_id=["", "", "", ""],
                            item_grams=["100", "", "", ""], q=["土豆炖鸡胸（熟）", "", "", ""])
    assert "不能把自己当作原料" in client.post(f"/recipes/{recipe_id}", data=self_ref).text

    # 用过的菜谱不能删除，只能停用；停用后搜索不到，重新启用后又能搜到
    resp = client.post(f"/foods/{food_id}/delete")
    assert resp.status_code == 303
    with new_session() as db:
        assert db.get(Recipe, recipe_id) is not None
    assert "停用这个菜谱" in client.get(f"/recipes/{recipe_id}").text
    client.post(f"/foods/{food_id}/active", data={"active": "0"})
    assert f'data-id="{food_id}"' not in client.get("/foods/pick", params={"q": "土豆炖"}).text
    assert "重新启用" in client.get(f"/recipes/{recipe_id}").text
    client.post(f"/foods/{food_id}/active", data={"active": "1"})
    assert f'data-id="{food_id}"' in client.get("/foods/pick", params={"q": "土豆炖"}).text
    # 早期版本删除过用过的菜谱：记录还在
    with new_session() as db:
        db.delete(db.get(Food, food_id))
        db.commit()
        assert db.get(Recipe, recipe_id) is None
    assert _entries(meal="snack")[-1].food_id is None
