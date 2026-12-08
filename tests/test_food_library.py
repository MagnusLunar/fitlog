"""食物库（第四批）：同名自动编号、停用、收藏、分类、常用份量、来源标记、表格、批量操作、AI 重新估算。

会话级数据库是共用的：这里建的食物名字都以"库测"开头，结束时全部删掉。
"""

import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Food, MealEntry
from app.services import foods as food_service
from app.services.foods import Created, FoodData, FoodQuery

PREFIX = "库测"
DAY = date(2025, 3, 3)


def _data(name, state="na", source="manual", kcal=100.0, **kw) -> FoodData:
    return FoodData(name=name, state=state, source=source,
                    per100=Nutrition(kcal=kcal, protein=10, fat=2, carbs=10), **kw)


@pytest.fixture(autouse=True)
def cleanup(client):
    yield
    with new_session() as db:
        for f in db.query(Food).filter(Food.name.like(PREFIX + "%")).all():
            db.query(MealEntry).filter(MealEntry.food_id == f.id).delete()
            db.delete(f)
        db.commit()


# ---------- 迁移 ----------

MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0008")
with get_engine().begin() as c:
    rows = [("a", "从食卡卡导入", "manual"), ("b", "从食卡卡导入（按毫升记录，1 毫升按 1 克计）", "manual"),
            ("c", "手动", "manual"), ("d", "从食卡卡导入", "ai")]
    for i, (name, note, source) in enumerate(rows, start=1):
        c.execute(text("INSERT INTO foods (id, name, name_norm, state, source, note, kcal, protein, fat, carbs, "
                       "use_count) VALUES (:i, :n, :n, 'na', :s, :note, 1, 0, 0, 0, 0)"),
                  {"i": i, "n": name, "s": source, "note": note})
    c.execute(text("INSERT INTO food_aliases (food_id, alias, alias_norm) VALUES (1, 'aa', 'aa')"))
    c.execute(text("INSERT INTO meal_entries (local_date, meal, food_id, food_name, grams, kcal, protein, fat, carbs) "
                   "VALUES ('2026-01-01', 'lunch', 1, 'a', 100, 1, 0, 0, 0)"))
    c.execute(text("INSERT INTO recipes (food_id, cooked_weight_g) VALUES (3, 500)"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    rows = c.execute(text("SELECT name, source, active, favorite, category FROM foods ORDER BY id")).all()
    print(";".join(f"{r[0]}={r[1]},{r[2]},{r[3]},{r[4]}" for r in rows))
    print(c.execute(text("SELECT food_id FROM meal_entries")).scalar(),
          c.execute(text("SELECT count(*) FROM food_aliases")).scalar(),
          c.execute(text("SELECT count(*) FROM recipes")).scalar())
"""


def test_migration_0009(tmp_path):
    """在独立的数据目录里：升级到 0008 → 插入数据 → 升级到最新。

    - 食卡卡导入的食物来源改为 shikaka；新列默认启用、未收藏、未分类
    - 不能动到引用 foods 的其他表（曾经用 batch_alter_table 重建 foods 表，外键动作把记录的 food_id 清空了）
    """
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(root)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    foods_line, kept_line = proc.stdout.strip().splitlines()[-2:]
    assert foods_line == "a=shikaka,1,0,None;b=shikaka,1,0,None;c=manual,1,0,None;d=ai,1,0,None"
    assert kept_line == "1 1 1"     # 记录仍指向食物 1，别名、菜谱都还在


# ---------- 同名 ----------

def test_same_name_gets_a_number(client):
    with new_session() as db:
        first = food_service.create_food(db, _data(PREFIX + "鸡蛋"))
        created = Created()
        second = food_service.create_food(db, _data(PREFIX + " 鸡 蛋"), created=created)
        assert second.name == PREFIX + "鸡蛋 2" and created.renamed_from == PREFIX + " 鸡 蛋"
        assert food_service.create_food(db, _data(PREFIX + "鸡蛋")).name == PREFIX + "鸡蛋 3"
        # 输入"鸡蛋 2"而它已存在：接着往后编
        assert food_service.create_food(db, _data(PREFIX + "鸡蛋 2")).name == PREFIX + "鸡蛋 4"
        # 生、熟不算同名
        assert food_service.create_food(db, _data(PREFIX + "鸡蛋", state="cooked")).name == PREFIX + "鸡蛋"
        # 编辑时改成已存在的名称：报错，不自动编号
        with pytest.raises(food_service.FoodError):
            food_service.update_food(db, second, _data(PREFIX + "鸡蛋"))
        db.rollback()
        assert first.name == PREFIX + "鸡蛋"


def test_new_food_takes_the_name_of_a_deactivated_one(client):
    with new_session() as db:
        old = food_service.create_food(db, _data(PREFIX + "牛奶", source="shikaka"))
        food_service.set_active(db, old, False)
        created = Created()
        new = food_service.create_food(db, _data(PREFIX + "牛奶", source="ai"), created=created)
        db.refresh(old)
        assert new.name == PREFIX + "牛奶" and old.name == PREFIX + "牛奶（食卡卡）"
        assert created.displaced == [f"{PREFIX}牛奶 → {PREFIX}牛奶（食卡卡）"] and created.renamed_from is None

        # 不是食卡卡来源的旧条目改成"（旧）"；再冲突就加序号
        food_service.set_active(db, new, False)
        newer = food_service.create_food(db, _data(PREFIX + "牛奶"))
        db.refresh(new)
        assert newer.name == PREFIX + "牛奶" and new.name == PREFIX + "牛奶（旧）"
        food_service.set_active(db, newer, False)
        food_service.create_food(db, _data(PREFIX + "牛奶"))
        db.refresh(newer)
        assert newer.name == PREFIX + "牛奶（旧） 2"

        # 有启用中的同名食物时，停用的旧条目不能直接重新启用（模拟用户把旧条目改回原名）
        renamed_back = food_service.find_same(db, PREFIX + "牛奶（旧）", "na")
        renamed_back.name, renamed_back.name_norm = PREFIX + "牛奶", PREFIX + "牛奶"
        db.flush()
        with pytest.raises(food_service.FoodError, match="先给这个食物改个名"):
            food_service.set_active(db, renamed_back, True)
        db.rollback()


# ---------- 停用 ----------

def test_deactivated_food_is_hidden_from_search_and_quick_entry(client):
    from app.services import quick_entry

    with new_session() as db:
        food = food_service.create_food(db, _data(PREFIX + "燕麦"))
        food_id = food.id
        assert food_id in [f.id for f in food_service.search_foods(db, PREFIX + "燕麦")]
        food_service.set_active(db, food, False)
        assert food_id not in [f.id for f in food_service.search_foods(db, PREFIX + "燕麦")]
        refs, _ = quick_entry._food_refs(db)
        assert food_id not in [r.id for r in refs]
    assert f'data-id="{food_id}"' not in client.get("/foods/pick", params={"q": PREFIX + "燕麦"}).text
    page = client.get(f"/foods/{food_id}").text
    assert "已停用" in page and "重新启用" in page
    resp = client.post(f"/foods/{food_id}/active", data={"active": "1"})
    assert resp.status_code == 303 and "重新启用" in client.get(resp.headers["location"]).text
    assert f'data-id="{food_id}"' in client.get("/foods/pick", params={"q": PREFIX + "燕麦"}).text


# ---------- 表格 ----------

def _seed_table(db):
    rows = [("甲", 300, 5, "主食", "manual", 9), ("乙", 100, 30, "肉蛋", "shikaka", 2),
            ("丙", 50, 1, None, "ai", 0), ("丁", 200, 20, "肉蛋", "shikaka", 5)]
    ids = {}
    for name, kcal, protein, cat, source, count in rows:
        f = food_service.create_food(db, FoodData(name=PREFIX + name, state="na", source=source, category=cat,
                                                  per100=Nutrition(kcal=kcal, protein=protein, fat=1, carbs=1)))
        for _ in range(count):
            db.add(MealEntry(local_date=DAY, meal="lunch", food_id=f.id, food_name=f.name, grams=100,
                             kcal=kcal, protein=protein, fat=1, carbs=1))
        ids[name] = f.id
    db.commit()
    return ids


def _names(page):
    return [f.name.removeprefix(PREFIX) for f in page.foods]


def test_list_sort_filter_and_pages(client):
    with new_session() as db:
        _seed_table(db)
        q = FoodQuery(q=PREFIX)
        assert _names(food_service.list_foods(db, q)) == ["甲", "丁", "乙", "丙"]              # 默认按常用
        assert _names(food_service.list_foods(db, FoodQuery(q=PREFIX, sort="kcal"))) == ["甲", "丁", "乙", "丙"]
        assert _names(food_service.list_foods(db, FoodQuery(q=PREFIX, sort="protein", desc=False))) == \
            ["丙", "甲", "丁", "乙"]
        assert _names(food_service.list_foods(db, FoodQuery(q=PREFIX, category="肉蛋"))) == ["丁", "乙"]
        assert _names(food_service.list_foods(db, FoodQuery(q=PREFIX, category="none"))) == ["丙"]
        assert _names(food_service.list_foods(db, FoodQuery(q=PREFIX, source="shikaka"))) == ["丁", "乙"]
        page = food_service.list_foods(db, FoodQuery(q=PREFIX, page=2), per_page=3)
        assert page.total == 4 and page.pages == 2 and page.page == 2 and _names(page) == ["丙"]
        assert food_service.list_foods(db, FoodQuery(q=PREFIX, page=99), per_page=3).page == 2


def test_foods_page_table_and_bulk(client):
    with new_session() as db:
        ids = _seed_table(db)
    html = client.get("/foods", params={"q": PREFIX}).text
    assert "food-table" in html and "按常用排序" in html and "食卡卡" in html
    resp = client.get("/foods/table", params={"q": PREFIX, "sort": "kcal", "dir": "asc"})
    assert resp.headers["HX-Push-Url"].startswith("/foods?") and "sort=kcal" in resp.headers["HX-Push-Url"]
    assert 'id="filter-sort" hx-swap-oob="true"' in resp.text and "按热量正序" in resp.text

    back = f"/foods?q={PREFIX}"
    resp = client.post("/foods/bulk", data={"ids": [str(ids["乙"]), str(ids["丁"])], "action": "category",
                                            "category": "奶豆", "back": back})
    assert resp.status_code == 303 and resp.headers["location"].startswith("/foods?q=")
    client.post("/foods/bulk", data={"ids": [str(ids["丙"])], "action": "favorite", "back": back})
    client.post("/foods/bulk", data={"ids": [str(ids["甲"])], "action": "deactivate", "back": back})
    with new_session() as db:
        assert {db.get(Food, ids[k]).category for k in ("乙", "丁")} == {"奶豆"}
        assert db.get(Food, ids["丙"]).favorite and not db.get(Food, ids["甲"]).active
    assert "请先勾选食物" in client.get(
        client.post("/foods/bulk", data={"action": "favorite", "back": back}).headers["location"]).text
    client.post("/foods/bulk", data={"ids": [str(ids["甲"])], "action": "activate", "back": back})
    with new_session() as db:
        assert db.get(Food, ids["甲"]).active


def test_favorite_toggle_and_picker_order(client):
    with new_session() as db:
        ids = _seed_table(db)
    resp = client.post(f"/foods/{ids['丙']}/favorite")
    assert resp.status_code == 200 and "★" in resp.text and 'aria-pressed="true"' in resp.text
    html = client.get("/foods/pick", params={"q": PREFIX}).text
    assert html.index(f'data-id="{ids["丙"]}"') < html.index(f'data-id="{ids["甲"]}"')   # 收藏的排最前
    assert "☆" in client.post(f"/foods/{ids['丙']}/favorite").text


# ---------- 编辑页：分类、常用份量、来源 ----------

def _form(**over):
    data = {"name": PREFIX + "全麦面包", "state": "na", "kcal": "250", "protein": "9", "fat": "3", "carbs": "45",
            "category": "主食", "portion_label": ["1 片", "", ""], "portion_grams": ["35", "", ""]}
    data.update(over)
    return data


def test_create_with_category_and_portions(client):
    resp = client.post("/foods", data=_form())
    assert resp.status_code == 303
    fid = int(resp.headers["location"].split("/foods/")[1].split("?")[0])
    with new_session() as db:
        food = db.get(Food, fid)
        assert food.category == "主食" and [(p.label, p.grams) for p in food.portions] == [("1 片", 35)]
    page = client.get(f"/foods/{fid}").text
    assert 'value="1 片"' in page and '<option value="主食" selected>' in page
    # 份量出现在逐条添加的搜索结果里
    pick = client.get("/foods/pick", params={"q": PREFIX + "全麦"}).text
    assert "data-portions=" in pick and r'"label": "1 \u7247"' in pick and '"grams": 35.0' in pick
    assert 'class="portion-chips"' in client.get("/diary").text
    # 只填了一半的份量报错；全清空即删除
    assert "要写名称" in client.post(f"/foods/{fid}", data=_form(portion_label=["", ""],
                                                                portion_grams=["30", ""])).text
    client.post(f"/foods/{fid}", data=_form(portion_label=["", ""], portion_grams=["", ""]))
    with new_session() as db:
        assert db.get(Food, fid).portions == []


def test_shikaka_source_after_edit(client):
    with new_session() as db:
        food = food_service.create_food(db, FoodData(
            name=PREFIX + "馒头", state="na", source="shikaka", note="从食卡卡导入",
            per100=Nutrition(kcal=223.456, protein=7, fat=1.1, carbs=47)))
        fid = food.id
    page = client.get(f"/foods/{fid}").text
    assert "从食卡卡导入的" in page and "AI 重新估算" in page
    same = {"name": PREFIX + "馒头", "state": "na", "kcal": "223.46", "protein": "7", "fat": "1.1", "carbs": "47",
            "category": "主食"}
    client.post(f"/foods/{fid}", data=same)              # 只改分类：仍是食卡卡
    with new_session() as db:
        assert db.get(Food, fid).source == "shikaka" and db.get(Food, fid).category == "主食"
    client.post(f"/foods/{fid}", data={**same, "kcal": "221"})   # 照配料表改了数值：手动录入
    with new_session() as db:
        assert db.get(Food, fid).source == "manual"


def test_ai_re_estimate_fills_form_without_saving(client, monkeypatch):
    from app.llm import tasks as llm_tasks
    from app.llm.schemas import FoodEstimate

    calls = []

    def fake(db, foods):
        calls.append(foods)
        return [FoodEstimate(name=foods[0][0], state="na", kcal=231, protein=7.8, fat=1.0, carbs=47.5, fiber=1.3,
                             sugar=None, sodium_mg=165, basis="普通白面馒头", confidence="high", category="主食")]

    monkeypatch.setattr(llm_tasks, "estimate_foods", fake)
    with new_session() as db:
        food = food_service.create_food(db, FoodData(
            name=PREFIX + "花卷", state="na", source="shikaka", note="从食卡卡导入",
            per100=Nutrition(kcal=200, protein=6, fat=2, carbs=40)))
        fid = food.id
        db.add(MealEntry(local_date=DAY, meal="lunch", food_id=fid, food_name=food.name, grams=100,
                         kcal=200, protein=6, fat=2, carbs=40))
        db.commit()
    html = client.post(f"/foods/{fid}/estimate").text
    assert calls == [[(PREFIX + "花卷", "unknown")]]
    assert 'name="ai_estimated" value="1"' in html and 'value="231"' in html and "尚未保存" in html
    assert "原来的数值：200 kcal" in html and '<option value="主食" selected>' in html
    with new_session() as db:
        assert db.get(Food, fid).kcal == 200 and db.get(Food, fid).source == "shikaka"   # 还没保存

    client.post(f"/foods/{fid}", data={"name": PREFIX + "花卷", "state": "na", "kcal": "231", "protein": "7.8",
                                       "fat": "1", "carbs": "47.5", "category": "主食", "ai_estimated": "1",
                                       "note": "AI 估算：普通白面馒头"})
    with new_session() as db:
        food = db.get(Food, fid)
        assert food.source == "ai" and food.kcal == 231 and food.category == "主食"
        entry = db.query(MealEntry).filter(MealEntry.food_id == fid).one()
        assert entry.kcal == 200                       # 默认不改历史记录


def test_quick_entry_ai_estimate_suggests_category(client):
    from app.llm.schemas import FoodEstimate
    from app.services.quick_entry import DraftItem, _apply_estimate

    item = DraftItem(index=0, raw="x", name=PREFIX + "豆浆", grams="250", kind="new")
    _apply_estimate(item, FoodEstimate(name=item.name, state="na", kcal=31, protein=3, fat=1.6, carbs=1.2,
                                       fiber=None, sugar=None, sodium_mg=None, basis="无糖豆浆",
                                       confidence="high", category="奶豆"))
    assert item.new["category"] == "奶豆"
    html = client.post("/diary/quick/confirm", data={
        "date": DAY.isoformat(), "meal": "breakfast", "count": "1",
        "item-0-kind": "new", "item-0-include": "1", "item-0-name": PREFIX + "豆浆", "item-0-raw": "豆浆 250",
        "item-0-grams": "250", "item-0-state": "na", "item-0-kcal": "31", "item-0-protein": "3",
        "item-0-fat": "1.6", "item-0-carbs": "1.2", "item-0-category": "奶豆", "item-0-ai": "1",
    })
    assert html.status_code == 200
    with new_session() as db:
        food = db.query(Food).filter(Food.name == PREFIX + "豆浆").one()
        assert food.category == "奶豆" and food.source == "ai"
