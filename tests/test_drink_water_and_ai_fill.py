"""任务 016：饮品计入饮水、食物表单饮品设置、AI 估算带饮品、一次性 AI 补钠与饮品脚本。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, event

from app import settings_store
from app.config import BASE_DIR
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import prompts, tasks as llm_tasks
from app.llm.client import LLMError, strict_json_schema
from app.llm.schemas import FoodEstimate, FoodEstimateList, SodiumDrinkItem, SodiumDrinkList
from app.models import Food, MealEntry, WaterLog
from app.services import ai_fill_sodium_drinks as fill_svc
from app.services import dashboard as dash_service
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services import quick_entry
from app.services import water as water_service
from app.services.foods import FoodData
from app.settings_store import Goals, LLMSettings
from app.timeutil import today_local

PREFIX = "饮测"


def _make_food(
    db,
    name: str,
    *,
    category: str | None = "奶豆",
    source: str = "manual",
    kcal: float = 65.0,
    protein: float = 3.2,
    fat: float = 3.6,
    carbs: float = 4.8,
    fiber: float | None = None,
    sugar: float | None = 4.5,
    sodium_mg: float | None = 45.0,
    drink_water_pct: float | None = None,
    active: bool = True,
) -> Food:
    f = food_service.create_food(
        db,
        FoodData(
            name=PREFIX + name,
            state="na",
            source=source,
            category=category,
            drink_water_pct=drink_water_pct,
            per100=Nutrition(
                kcal=kcal, protein=protein, fat=fat, carbs=carbs,
                fiber=fiber, sugar=sugar, sodium_mg=sodium_mg,
            ),
        ),
    )
    if not active:
        f.active = False
        db.commit()
    return f


@pytest.fixture(autouse=True)
def cleanup(client):
    with new_session() as db:
        prev_llm = settings_store.load(db, LLMSettings)
        prev_goals = settings_store.load(db, Goals)
    yield
    with new_session() as db:
        foods = db.query(Food).filter(Food.name.like(PREFIX + "%")).all()
        fids = [f.id for f in foods]
        if fids:
            db.query(MealEntry).filter(MealEntry.food_id.in_(fids)).delete(synchronize_session=False)
        db.query(MealEntry).filter(MealEntry.food_name.like(PREFIX + "%")).delete(synchronize_session=False)
        for f in foods:
            db.delete(f)
        for d in (
            date(2025, 3, 10),
            date(2025, 3, 11),
            date(2025, 3, 12),
            date(2025, 3, 13),
            today_local(),
            today_local() - timedelta(days=1),
        ):
            w = db.get(WaterLog, d)
            if w is not None:
                db.delete(w)
        settings_store.save(db, prev_llm)
        settings_store.save(db, prev_goals)
        db.commit()


# ---------- A. 迁移 0017：加列且已有 meal_entries.food_id 不变 ----------

def test_migration_0017_adds_drink_water_pct_and_preserves_meal_entry_food_id(tmp_path: Path, monkeypatch):
    """在独立临时 SQLite 库中从 0016 升级到 0017，验证外键开启时 meal_entries.food_id 不被置空。"""
    db_file = tmp_path / "mig0017.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    import app.db as app_db

    monkeypatch.setattr(app_db, "get_engine", lambda: engine)
    alembic_cfg = AlembicConfig()
    alembic_cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())

    # 1. 先升级到 0016
    command.upgrade(alembic_cfg, "0016")
    with engine.begin() as conn:
        cols_before = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(foods)")).all()}
        assert "drink_water_pct" not in cols_before

        conn.execute(sa.text(
            "INSERT INTO foods (id, name, name_norm, state, source, note, favorite, active, use_count, "
            "kcal, protein, fat, carbs, created_at, updated_at) "
            "VALUES (101, '迁移牛奶', '迁移牛奶', 'na', 'manual', '', 0, 1, 1, 65, 3.2, 3.6, 4.8, "
            "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
        conn.execute(sa.text(
            "INSERT INTO meal_entries (id, local_date, meal, food_id, food_name, grams, "
            "kcal, protein, fat, carbs, created_at) "
            "VALUES (201, '2026-01-02', 'breakfast', 101, '迁移牛奶', 250, 65, 3.2, 3.6, 4.8, '2026-01-02 00:00:00')"
        ))

    # 2. 升级到 0017
    command.upgrade(alembic_cfg, "0017")
    with engine.connect() as conn:
        cols_after = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(foods)")).all()}
        assert "drink_water_pct" in cols_after
        food_pct = conn.execute(sa.text("SELECT drink_water_pct FROM foods WHERE id = 101")).scalar()
        assert food_pct is None
        entry_food_id = conn.execute(sa.text("SELECT food_id FROM meal_entries WHERE id = 201")).scalar()
        assert entry_food_id == 101

    engine.dispose()


# ---------- B. drink_ml / total / totals_between ----------

def test_water_drink_ml_total_and_totals_between(client):
    d1 = date(2025, 3, 10)
    d2 = date(2025, 3, 11)
    d3 = date(2025, 3, 12)
    d4 = date(2025, 3, 13)

    with new_session() as db:
        milk = _make_food(db, "纯牛奶", drink_water_pct=90.0)
        rice = _make_food(db, "米饭", category="主食", drink_water_pct=None)

        # d1: 牛奶 250g × 90% = 225 ml；非饮品米饭不算
        e_milk = diary_service.add_entry(db, d1, "breakfast", milk, 250.0)
        diary_service.add_entry(db, d1, "lunch", rice, 200.0)
        assert water_service.drink_ml(db, d1) == pytest.approx(225.0)
        assert water_service.total(db, d1) == pytest.approx(225.0)

        # 手动 +200 只改白水，总量变为 425
        water_service.add(db, d1, 200.0)
        assert water_service.get(db, d1) == pytest.approx(200.0)
        assert water_service.drink_ml(db, d1) == pytest.approx(225.0)
        assert water_service.total(db, d1) == pytest.approx(425.0)

        # d2: 只有白水 500
        water_service.set_total(db, d2, 500.0)
        # d3: 没有任何饮水或饮品（只有非饮品米饭）
        diary_service.add_entry(db, d3, "lunch", rice, 150.0)
        # d4: 只有一条 food_id 为空的孤儿记录，不算饮品
        orphan = MealEntry(
            local_date=d4, meal="lunch", food_id=None, food_name=PREFIX + "已删饮品",
            grams=300.0, kcal=50.0, protein=0.0, fat=0.0, carbs=12.0,
        )
        db.add(orphan)
        db.commit()

        totals = water_service.totals_between(db, d1, d4)
        assert set(totals.keys()) == {d1, d2}
        assert totals[d1] == pytest.approx(425.0)
        assert totals[d2] == pytest.approx(500.0)

        # 删掉牛奶记录后，饮品折算减少为 0，白水 200 不受影响
        diary_service.delete_entry(db, e_milk)
        assert water_service.drink_ml(db, d1) == pytest.approx(0.0)
        assert water_service.get(db, d1) == pytest.approx(200.0)
        assert water_service.total(db, d1) == pytest.approx(200.0)


# ---------- B. 饮食页 / 首页饮水卡拆分、饮食记录联动、周期回顾达标、导出 ----------

def test_diary_home_reports_and_export_with_drink_water(client):
    today = today_local()
    with new_session() as db:
        settings_store.save(db, Goals(kcal=2000, protein_g=150, water_ml=2000, sodium_mg=2000))
        milk = _make_food(db, "全脂牛奶", drink_water_pct=90.0)
        milk_id = milk.id
        water_service.set_total(db, today, 1800.0)

    # 1. 饮品为 0 时：饮食页 & 首页只显示白水，不显示「饮品」拆分；输入框是白水总量
    diary_0 = client.get("/diary").text
    assert "白水 1800 ml" in diary_0
    assert "· 饮品 " not in diary_0
    assert 'placeholder="白水总量"' in diary_0
    home_0 = client.get("/").text
    assert "1800 <small>/ 2000 ml</small>" in home_0
    assert "白水 1800 ml" in home_0

    # 2. 在饮食页添加 250g 牛奶（折算 225 ml）→ 总量 2025 ml，显示拆分并达标
    add_resp = client.post("/diary/entries", data={
        "date": today.isoformat(), "meal": "breakfast", "food_id": str(milk_id), "grams": "250",
    })
    assert add_resp.status_code == 200
    assert "<strong>2025</strong> / 2000 ml" in add_resp.text
    assert "白水 1800 · 饮品 225 ml" in add_resp.text
    assert "已达到目标" in add_resp.text

    # 3. 改克数：改成 100g（折算 90 ml）→ 总量 1890 ml
    with new_session() as db:
        entry = db.query(MealEntry).filter(MealEntry.food_id == milk_id, MealEntry.local_date == today).one()
        entry_id = entry.id
    upd_resp = client.post(f"/diary/entries/{entry_id}", data={"grams": "100"})
    assert "<strong>1890</strong> / 2000 ml" in upd_resp.text
    assert "白水 1800 · 饮品 90 ml" in upd_resp.text

    # 改回 250g 验证首页 & 周期回顾 & 导出
    client.post(f"/diary/entries/{entry_id}", data={"grams": "250"})
    home_1 = client.get("/").text
    assert "2025 <small>/ 2000 ml</small>" in home_1
    assert "白水 1800 · 饮品 225 ml" in home_1

    # 点 +200 只改白水（1800 -> 2000，总 2225）
    w_resp = client.post("/water", data={"add": "200", "date": today.isoformat()})
    assert "<strong>2225</strong> / 2000 ml" in w_resp.text
    assert "白水 2000 · 饮品 225 ml" in w_resp.text
    # 再设白水总量为 1800（总 2025，白水 1800 < 2000，但总量 >= 2000）
    client.post("/water", data={"total": "1800", "date": today.isoformat()})

    # 4. 周期回顾：白水只有 1800（不达标），加上饮品 225 = 2025 >= 2000 → 饮水达标！
    rep_html = client.get("/reports", params={"kind": "weekly", "date": today.isoformat()}).text
    assert "饮水" in rep_html
    assert "1 /" in rep_html or "不低于 2000 ml" in rep_html
    with new_session() as db:
        wt = water_service.totals_between(db, today, today)
        assert wt[today] == pytest.approx(2025.0)
        # 用 review_service 直接验证周期回顾传入 totals_between 后达标天数为 1（已结束的日子）
        from app.services import review as review_service
        from app.services import summary as summary_service
        basis = summary_service.energy_basis(db)
        days = summary_service.daily_summaries(db, today, today, basis)
        # 今天进行中不计入达标
        rows_today = {r.key: r for r in review_service.adherence(days, basis.goals, wt, {})}
        assert rows_today["water"].met == 0 and rows_today["water"].total == 0
        # 一天结束后，白水 1800 + 饮品 225 = 2025 >= 2000 算达标
        days[0].in_progress = False
        rows = {r.key: r for r in review_service.adherence(days, basis.goals, wt, {})}
        assert rows["water"].met == 1 and rows["water"].total == 1

    # 5. 导出 JSON：保留原 water，同时导出 water_from_drinks 与 foods.drink_water_pct
    exported = json.loads(client.get("/export/all.json").text)
    assert any(w["date"] == today.isoformat() and w["ml"] == 1800.0 for w in exported["water"])
    assert any(w["date"] == today.isoformat() and w["ml"] == 225.0 for w in exported["water_from_drinks"])
    exp_food = next(f for f in exported["foods"] if f["id"] == milk_id)
    assert exp_food["drink_water_pct"] == 90.0

    # 6. 删除记录后，饮水卡立即回落到 1800 ml 且只显示白水
    del_resp = client.post(f"/diary/entries/{entry_id}/delete")
    assert "<strong>1800</strong> / 2000 ml" in del_resp.text
    assert "白水 1800 ml" in del_resp.text
    assert "· 饮品 " not in del_resp.text


# ---------- B. 食物表单保存 / 清除 / 校验 + 食物库水滴标记 ----------

def test_food_form_drink_save_clear_validation_and_table_drop_icon(client):
    # 1. 新建饮品食物（范围校验先失败：0 和 120 和空）
    base = {
        "name": PREFIX + "冰美式", "state": "na", "category": "零食饮料",
        "kcal": "5", "protein": "0.2", "fat": "0", "carbs": "1",
    }
    for bad_pct in ("", "0", "105"):
        r = client.post("/foods", data={**base, "is_drink": "1", "drink_water_pct": bad_pct})
        assert r.status_code == 200
        assert "每 100g 计入饮水量" in r.text
        assert 'name="is_drink" value="1" data-drink-toggle checked' in r.text

    # 2. 合法值保存：99
    r_ok = client.post("/foods", data={**base, "is_drink": "1", "drink_water_pct": "99"})
    assert r_ok.status_code == 303
    fid = int(r_ok.headers["location"].split("/foods/")[1].split("?")[0])
    with new_session() as db:
        assert db.get(Food, fid).drink_water_pct == pytest.approx(99.0)

    # 3. 食物库表格名称旁显示水滴标记；非饮品不显示
    with new_session() as db:
        _make_food(db, "鸡胸肉块", category="肉蛋", drink_water_pct=None)
    tbl_drink = client.get("/foods/table", params={"q": PREFIX + "冰美式"}).text
    assert 'class="drink-drop"' in tbl_drink
    assert "每 100g 计入 99 ml 饮水" in tbl_drink
    tbl_solid = client.get("/foods/table", params={"q": PREFIX + "鸡胸肉块"}).text
    assert 'class="drink-drop"' not in tbl_solid

    # 4. 编辑页取消勾选 → 清除饮品属性
    r_clear = client.post(f"/foods/{fid}", data={**base})
    assert r_clear.status_code == 200
    with new_session() as db:
        assert db.get(Food, fid).drink_water_pct is None


# ---------- C. 新食物 AI 估算自带钠 / 饮品 ----------

def test_ai_estimate_schema_prompts_quick_entry_and_food_reestimate(client, monkeypatch):
    # 1. schema 和提示词校验
    schema = strict_json_schema(FoodEstimateList)
    props = schema["$defs"]["FoodEstimate"]["properties"]
    assert "drink_water_pct" in props
    assert "drink_water_pct" in schema["$defs"]["FoodEstimate"]["required"]
    assert "家常做法" in prompts.ESTIMATE_FOODS_SYSTEM
    assert "drink_water_pct" in prompts.ESTIMATE_FOODS_SYSTEM
    assert "酸奶" in prompts.ESTIMATE_FOODS_SYSTEM

    # 2. 快速录入确认：AI 给出 drink_water_pct 与 sodium_mg，确认后写入新食物
    def fake_estimate(db, foods):
        return [
            FoodEstimate(
                name=foods[0][0], state="na", kcal=42, protein=3.0, fat=1.5, carbs=4.2,
                fiber=0.5, sugar=1.0, sodium_mg=35.0, basis="常见无糖豆浆",
                confidence="high", category="奶豆", drink_water_pct=93.0,
            )
        ]

    monkeypatch.setattr(quick_entry.llm_tasks, "estimate_foods", fake_estimate)
    today = today_local()
    draft_resp = client.post("/diary/quick", data={
        "date": today.isoformat(), "meal": "breakfast", "text": f"{PREFIX}无糖鲜豆浆 300g",
    })
    assert draft_resp.status_code == 200
    assert 'name="item-0-is_drink" value="1" data-drink-toggle checked' in draft_resp.text
    assert 'name="item-0-drink_water_pct"' in draft_resp.text
    assert 'value="93"' in draft_resp.text

    confirm_resp = client.post("/diary/quick/confirm", data={
        "date": today.isoformat(), "meal": "breakfast", "text": f"{PREFIX}无糖鲜豆浆 300g", "count": "1",
        "item-0-kind": "new", "item-0-raw": f"{PREFIX}无糖鲜豆浆 300g", "item-0-include": "1",
        "item-0-name": f"{PREFIX}无糖鲜豆浆", "item-0-grams": "300", "item-0-state": "na",
        "item-0-kcal": "42", "item-0-protein": "3", "item-0-fat": "1.5", "item-0-carbs": "4.2",
        "item-0-fiber": "0.5", "item-0-sugar": "1", "item-0-sodium_mg": "35",
        "item-0-category": "奶豆", "item-0-note": "AI 估算：常见无糖豆浆", "item-0-ai": "1",
        "item-0-is_drink": "1", "item-0-drink_water_pct": "93",
    })
    assert confirm_resp.status_code == 200
    # 300g × 93% = 279 ml，饮水卡同步更新
    assert "饮品 279 ml" in confirm_resp.text
    with new_session() as db:
        created = db.query(Food).filter(Food.name == f"{PREFIX}无糖鲜豆浆").one()
        assert created.drink_water_pct == pytest.approx(93.0)
        assert created.sodium_mg == pytest.approx(35.0)

    # 3. 食物详情「AI 重新估算」也把 drink_water_pct 带进表单，保存后写入
    with new_session() as db:
        sk = _make_food(db, "食卡卡清汤", category="菜肴", source="shikaka", sodium_mg=None, drink_water_pct=None)
        sk_id = sk.id

    def fake_reestimate(db, foods):
        return [
            FoodEstimate(
                name=foods[0][0], state="na", kcal=18, protein=1.0, fat=0.6, carbs=2.0,
                fiber=0.2, sugar=0.5, sodium_mg=320.0, basis="家常清汤",
                confidence="medium", category="菜肴", drink_water_pct=92.0,
            )
        ]

    monkeypatch.setattr(llm_tasks, "estimate_foods", fake_reestimate)
    re_resp = client.post(f"/foods/{sk_id}/estimate")
    assert re_resp.status_code == 200
    assert 'name="is_drink" value="1" data-drink-toggle checked' in re_resp.text
    assert 'value="92"' in re_resp.text
    assert "AI 建议" in re_resp.text


# ---------- D. 一次性脚本 scripts/ai_fill_sodium_drinks.py ----------

def test_ai_fill_script_preview_apply_skip_preserve_and_rollback(client, tmp_path: Path, monkeypatch):
    # 准备测试食物：
    # - 1 个缺钠+缺饮品的饮品（牛奶）
    # - 1 个缺钠的炒菜（会被补钠）
    # - 1 个缺钠但会被标记 skip 的食物
    # - 9 个已有钠的食物（模拟主机的 9 种，不能被覆盖钠；其中 1 个是饮品，仅补饮品属性）
    # - 1 个返回可疑钠（>1500）的食物
    # - 1 个停用食物（不应进入预览）
    day = date(2025, 3, 10)
    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="fake-m"))
        f_milk = _make_food(db, "脚本牛奶", category="奶豆", sodium_mg=None, drink_water_pct=None, kcal=64, protein=3.1)
        f_dish = _make_food(db, "脚本番茄炒蛋", category="菜肴", sodium_mg=None, drink_water_pct=None, kcal=110, protein=6.5)
        f_skip = _make_food(db, "脚本跳过菜", category="菜肴", sodium_mg=None, drink_water_pct=None, kcal=95, protein=4.0)
        f_salty = _make_food(db, "脚本酱油", category="调味", sodium_mg=None, drink_water_pct=None, kcal=60, protein=5.0)
        f_inactive = _make_food(db, "脚本已停用", category="其他", sodium_mg=None, drink_water_pct=None, active=False)

        existing_9: list[Food] = []
        for i in range(9):
            existing_9.append(
                _make_food(
                    db,
                    f"脚本已有钠{i}",
                    category="肉蛋" if i > 0 else "奶豆",
                    sodium_mg=100.0 + i * 10,
                    drink_water_pct=None,
                    kcal=120 + i,
                )
            )

        # 历史饮食记录：
        # - 牛奶（原 sodium_mg 为空）→ 应补为 44.0
        # - 番茄炒蛋（原 sodium_mg 为空）→ 应补为 380.0
        # - 番茄炒蛋（已有 sodium_mg=400.0）→ 不覆盖
        # - 跳过菜（原 sodium_mg 为空）→ 因 skip 不补
        e_milk_null = diary_service.add_entry(db, day, "breakfast", f_milk, 250.0)
        e_dish_null = diary_service.add_entry(db, day, "lunch", f_dish, 180.0)
        e_dish_keep = diary_service.add_entry(db, day, "dinner", f_dish, 150.0)
        e_dish_keep.sodium_mg = 400.0
        e_skip_null = diary_service.add_entry(db, day, "night", f_skip, 100.0)
        db.commit()

        # 拍一张完整快照用于 rollback 逐字段比对
        all_ids = [f_milk.id, f_dish.id, f_skip.id, f_salty.id, f_inactive.id] + [f.id for f in existing_9]
        entry_ids = [e_milk_null.id, e_dish_null.id, e_dish_keep.id, e_skip_null.id]

        def snapshot_state():
            with new_session() as s:
                f_snap = {}
                for fid in all_ids:
                    f = s.get(Food, fid)
                    f_snap[fid] = (
                        f.name, f.state, f.source, f.category, f.note, f.active,
                        f.kcal, f.protein, f.fat, f.carbs, f.fiber, f.sugar,
                        f.sodium_mg, f.drink_water_pct,
                    )
                e_snap = {}
                for eid in entry_ids:
                    e = s.get(MealEntry, eid)
                    e_snap[eid] = (
                        e.local_date, e.meal, e.food_id, e.food_name, e.grams,
                        e.kcal, e.protein, e.fat, e.carbs, e.fiber, e.sugar, e.sodium_mg,
                    )
                return f_snap, e_snap

        before_foods, before_entries = snapshot_state()

    # 1. 假 LLM：断言只发送名称列表、分批不超过 80
    llm_calls = []

    def fake_complete_json(settings, *, purpose, system, user, schema, **kwargs):
        assert purpose == "fill_sodium_drinks"
        assert schema is SodiumDrinkList
        batch = json.loads(user)
        assert isinstance(batch, list) and len(batch) <= 80
        assert all(isinstance(x, str) for x in batch)
        llm_calls.append(batch)
        items = []
        for n in batch:
            if n == PREFIX + "脚本牛奶":
                items.append(SodiumDrinkItem(name=n, sodium_mg=44.0, drink_water_pct=89.0))
            elif n == PREFIX + "脚本番茄炒蛋":
                items.append(SodiumDrinkItem(name=n, sodium_mg=380.0, drink_water_pct=None))
            elif n == PREFIX + "脚本跳过菜":
                items.append(SodiumDrinkItem(name=n, sodium_mg=510.0, drink_water_pct=None))
            elif n == PREFIX + "脚本酱油":
                items.append(SodiumDrinkItem(name=n, sodium_mg=5600.0, drink_water_pct=None))
            elif n == PREFIX + "脚本已有钠0":
                # 试图给出不同的钠（999），但该食物已有钠 100.0，绝不能被覆盖；饮品比例 91 应写入
                items.append(SodiumDrinkItem(name=n, sodium_mg=999.0, drink_water_pct=91.0))
            elif n.startswith(PREFIX + "脚本已有钠"):
                items.append(SodiumDrinkItem(name=n, sodium_mg=888.0, drink_water_pct=None))
            else:
                items.append(SodiumDrinkItem(name=n, sodium_mg=120.0, drink_water_pct=None))
        return SodiumDrinkList(items=items)

    monkeypatch.setattr(fill_svc, "complete_json", fake_complete_json)

    # 2. 预览：不写库、生成 preview.json、有分类中位数 / 饮品清单 / 可疑项
    with new_session() as db:
        prev_rep = fill_svc.preview(db, tmp_path)
    assert len(llm_calls) >= 1
    assert (tmp_path / fill_svc.PREVIEW_FILENAME).exists()
    assert snapshot_state() == (before_foods, before_entries)  # 预览不改数据库
    names_in_preview = {it["name"] for it in prev_rep.items}
    assert PREFIX + "脚本已停用" not in names_in_preview
    assert any(name == PREFIX + "脚本牛奶" and pct == 89.0 for name, pct in prev_rep.drinks)
    assert any(name == PREFIX + "脚本酱油" for name, _ in prev_rep.suspicious)
    assert any(cat == "菜肴" for cat, _, _ in prev_rep.category_medians)

    # 3. 手动在 preview.json 里给「脚本跳过菜」加 skip: true，并禁用 LLM（验证 --apply 不再调 AI）
    preview_file = tmp_path / fill_svc.PREVIEW_FILENAME
    pdata = json.loads(preview_file.read_text(encoding="utf-8"))
    for it in pdata["items"]:
        if it["name"] == PREFIX + "脚本跳过菜":
            it["skip"] = True
    preview_file.write_text(json.dumps(pdata, ensure_ascii=False, indent=2), encoding="utf-8")

    def forbid_llm(*args, **kwargs):
        raise AssertionError("--apply 不应该调用 LLM")

    monkeypatch.setattr(fill_svc, "complete_json", forbid_llm)

    with new_session() as db:
        apply_rep = fill_svc.apply_preview(db, tmp_path)
    assert (tmp_path / fill_svc.BACKUP_FILENAME).exists()
    assert apply_rep.foods_skipped == 1
    assert apply_rep.foods_changed >= 4  # 牛奶、番茄炒蛋、酱油、已有钠0（饮品）
    assert apply_rep.entries_changed >= 2

    # 核对写入后的每一个字段
    after_foods, after_entries = snapshot_state()
    assert after_foods[f_milk.id][-2:] == (44.0, 89.0)
    assert after_foods[f_milk.id][:-2] == before_foods[f_milk.id][:-2]
    assert after_foods[f_dish.id][-2:] == (380.0, None)
    assert after_foods[f_dish.id][:-2] == before_foods[f_dish.id][:-2]
    assert after_foods[f_skip.id] == before_foods[f_skip.id]       # skip 生效
    assert after_foods[f_inactive.id] == before_foods[f_inactive.id]
    # 已有钠的 9 种：钠一个都没被覆盖；第 0 个只补了 drink_water_pct=91.0
    for idx, f in enumerate(existing_9):
        assert after_foods[f.id][-2] == 100.0 + idx * 10
        assert after_foods[f.id][:-2] == before_foods[f.id][:-2]
        assert after_foods[f.id][-1] == (91.0 if idx == 0 else None)
    # 历史记录：只补空钠，其他字段一概不变；已有钠的不覆盖；skip 的不补
    assert after_entries[e_milk_null.id][-1] == 44.0
    assert after_entries[e_milk_null.id][:-1] == before_entries[e_milk_null.id][:-1]
    assert after_entries[e_dish_null.id][-1] == 380.0
    assert after_entries[e_dish_null.id][:-1] == before_entries[e_dish_null.id][:-1]
    assert after_entries[e_dish_keep.id] == before_entries[e_dish_keep.id]
    assert after_entries[e_skip_null.id] == before_entries[e_skip_null.id]

    # 4. --rollback --apply：完全恢复（逐字段比对），并删除 backup 文件
    with new_session() as db:
        rb_preview = fill_svc.rollback(db, tmp_path, apply=False)
        assert not rb_preview.applied
        assert (tmp_path / fill_svc.BACKUP_FILENAME).exists()
        assert snapshot_state() == (after_foods, after_entries)

        rb_apply = fill_svc.rollback(db, tmp_path, apply=True)
        assert rb_apply.applied
        assert not (tmp_path / fill_svc.BACKUP_FILENAME).exists()

    assert snapshot_state() == (before_foods, before_entries)


def test_ai_fill_script_unconfigured_and_llm_error_writes_nothing(client, tmp_path: Path, monkeypatch):
    with new_session() as db:
        _make_food(db, "出错测试菜", sodium_mg=None, drink_water_pct=None)
        settings_store.save(db, LLMSettings(base_url="", api_key="", model=""))

    # 1. 未配置 LLM
    with new_session() as db:
        with pytest.raises(fill_svc.FillError, match="尚未配置 AI 模型"):
            fill_svc.preview(db, tmp_path)
    assert not (tmp_path / fill_svc.PREVIEW_FILENAME).exists()

    # 2. AI 报错
    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="m"))

    monkeypatch.setattr(fill_svc, "complete_json", lambda *a, **kw: (_ for _ in ()).throw(LLMError("服务超时")))
    with new_session() as db:
        with pytest.raises(fill_svc.FillError, match="服务超时"):
            fill_svc.preview(db, tmp_path)
    assert not (tmp_path / fill_svc.PREVIEW_FILENAME).exists()


def test_ai_fill_cli_entrypoint_and_batching(client, tmp_path: Path, monkeypatch, capsys):
    """测试 scripts/ai_fill_sodium_drinks.py 的 CLI 入口、>80 分批、负数可疑项与退出码。"""
    import scripts.ai_fill_sodium_drinks as cli
    from app import config as app_config

    orig_cfg = app_config.get_config()
    fake_cfg = app_config.Config(
        data_dir=tmp_path,
        tz_name=orig_cfg.tz_name,
        cookie_secure=orig_cfg.cookie_secure,
        log_level=orig_cfg.log_level,
        llm_base_url=orig_cfg.llm_base_url,
        llm_api_key=orig_cfg.llm_api_key,
        llm_model=orig_cfg.llm_model,
    )
    monkeypatch.setattr(app_config, "get_config", lambda: fake_cfg)

    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="cli-m"))
        for i in range(85):
            _make_food(db, f"批量{i}", category="蔬果", sodium_mg=None, drink_water_pct=None)

    batch_sizes = []

    def fake_complete(settings, *, purpose, system, user, schema, **kwargs):
        batch = json.loads(user)
        batch_sizes.append(len(batch))
        items = []
        for n in batch:
            if n == PREFIX + "批量0":
                items.append(SodiumDrinkItem(name=n, sodium_mg=-5.0, drink_water_pct=None))
            elif n == PREFIX + "批量1":
                items.append(SodiumDrinkItem(name=n, sodium_mg=30.0, drink_water_pct=92.0))
            else:
                items.append(SodiumDrinkItem(name=n, sodium_mg=50.0, drink_water_pct=None))
        return SodiumDrinkList(items=items)

    monkeypatch.setattr(fill_svc, "complete_json", fake_complete)

    # 预览
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "预览（没有写入数据库）" in out
    assert "钠建议分布" in out
    assert PREFIX + "批量1：92%" in out
    assert "[可疑]" in out and "-5" in out
    assert batch_sizes[0] == 80 and len(batch_sizes) >= 2

    # 写入（不调 LLM）
    monkeypatch.setattr(fill_svc, "complete_json", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应调 AI")))
    assert cli.main(["--apply"]) == 0
    out_apply = capsys.readouterr().out
    assert "已写入" in out_apply
    # 负数钠不应写入数据库
    with new_session() as db:
        f0 = db.query(Food).filter(Food.name == PREFIX + "批量0").one()
        f1 = db.query(Food).filter(Food.name == PREFIX + "批量1").one()
        assert f0.sodium_mg is None
        assert f1.sodium_mg == pytest.approx(30.0) and f1.drink_water_pct == pytest.approx(92.0)

    # 重复 --apply 被拦下，保护原备份
    assert cli.main(["--apply"]) == 1
    assert "已存在备份文件" in capsys.readouterr().err

    # 回滚
    assert cli.main(["--rollback", "--apply"]) == 0
    assert "已恢复" in capsys.readouterr().out
    with new_session() as db:
        f1 = db.query(Food).filter(Food.name == PREFIX + "批量1").one()
        assert f1.sodium_mg is None and f1.drink_water_pct is None

