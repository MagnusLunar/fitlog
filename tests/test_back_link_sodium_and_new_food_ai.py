"""任务 017：子页面返回链接、饮食页钠行、新建食物页 AI 估算。"""

from __future__ import annotations

from datetime import date

import pytest

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import tasks as llm_tasks
from app.llm.client import LLMTimeout
from app.llm.schemas import FoodEstimate
from app.models import Exercise, Food, MealEntry, Movement, Recipe, TrainingDay, WorkoutEntry, WorkoutSet
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services import movements as movement_service
from app.services import training_days as training_day_service
from app.services.foods import FoodData, RecipeData, RecipeLine
from app.services.movements import MovementData
from app.services.training_days import DayData
from app.settings_store import Goals, LLMSettings
from app.timeutil import today_local

PREFIX = "返钠估测"


def _configure_llm(configured: bool):
    with new_session() as db:
        if configured:
            settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="fake-m"))
        else:
            settings_store.save(db, LLMSettings(base_url="", api_key="", model=""))


def _make_food(
    db,
    name: str,
    *,
    sodium_mg: float | None = 500.0,
    kcal: float = 150.0,
    protein: float = 10.0,
    fat: float = 5.0,
    carbs: float = 15.0,
) -> Food:
    return food_service.create_food(
        db,
        FoodData(
            name=PREFIX + name,
            state="na",
            source="manual",
            category="菜肴",
            per100=Nutrition(
                kcal=kcal, protein=protein, fat=fat, carbs=carbs, sodium_mg=sodium_mg,
            ),
        ),
    )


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
            for r in db.query(Recipe).filter(Recipe.food_id.in_(fids)).all():
                db.delete(r)
            db.flush()
            for f in foods:
                db.delete(f)
        db.query(MealEntry).filter(MealEntry.food_name.like(PREFIX + "%")).delete(synchronize_session=False)
        for ex in db.query(Exercise).filter(Exercise.name.like(PREFIX + "%")).all():
            db.delete(ex)
        for td in db.query(TrainingDay).filter(TrainingDay.name.like(PREFIX + "%")).all():
            db.delete(td)
        for mv in db.query(Movement).filter(Movement.name.like(PREFIX + "%")).all():
            db.delete(mv)
        settings_store.save(db, prev_llm)
        settings_store.save(db, prev_goals)
        db.commit()


# ---------- A. 子页面返回链接（参数化覆盖全部子页面） ----------

@pytest.fixture
def subpage_ids(client):
    with new_session() as db:
        food = _make_food(db, "返回链接测试食物")
        recipe = food_service.create_recipe(
            db,
            RecipeData(
                name=PREFIX + "返回链接测试菜谱",
                cooked_weight_g=300.0,
                lines=[RecipeLine(food_id=food.id, food_name=food.name, grams=200.0, per100=food.per100)],
            ),
        )
        movement = movement_service.create_movement(
            db,
            MovementData(
                name=PREFIX + "返回链接测试动作",
                body_part="胸",
                equipment="哑铃",
                log_type="weight_reps",
                intensity="compound",
                source="custom",
            ),
        )
        tday = training_day_service.create_day(
            db,
            DayData(
                name=PREFIX + "返回链接测试训练日",
                note="",
                movement_ids=[movement.id],
                sets={movement.id: [{"w": "20", "r": "10", "kind": "work"}]},
            ),
        )
        workout = Exercise(
            local_date=today_local(),
            name=PREFIX + "返回链接测试训练",
            duration_min=45.0,
            kcal=200.0,
            method="met",
            source="workout",
        )
        entry = WorkoutEntry(
            movement_id=movement.id,
            movement_name=movement.name,
            log_type=movement.log_type,
            intensity=movement.intensity,
            per_side=movement.per_side,
            sort=0,
            note="",
            sets=[WorkoutSet(sort=0, weight_kg=20.0, reps=10, warmup=False)],
        )
        workout.entries.append(entry)
        db.add(workout)
        db.commit()
        return {
            "food_id": food.id,
            "recipe_id": recipe.id,
            "movement_id": movement.id,
            "day_id": tday.id,
            "workout_id": workout.id,
        }


@pytest.mark.parametrize(
    ("path_template", "expected_label", "expected_href"),
    [
        ("/foods/new", "食物库", "/foods"),
        ("/foods/{food_id}", "食物库", "/foods"),
        ("/recipes/new", "食物库", "/foods"),
        ("/recipes/{recipe_id}", "食物库", "/foods"),
        ("/movements/new", "动作库", "/movements"),
        ("/movements/{movement_id}", "动作库", "/movements"),
        ("/exercise/days/new", "训练日", "/exercise/days"),
        ("/exercise/days/{day_id}", "训练日", "/exercise/days"),
        ("/exercise/workout/new", "运动", "/exercise"),
        ("/exercise/workout/{workout_id}", "运动", "/exercise"),
        ("/balance", "首页", "/"),
        ("/foods/categorize", "食物库", "/foods"),
    ],
)
def test_subpages_render_unified_back_link(client, subpage_ids, path_template, expected_label, expected_href):
    url = path_template.format(**subpage_ids)
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.text
    expected_anchor = (
        f'<a class="back-link" href="{expected_href}" data-back-href="{expected_href}">'
        f'<span class="back-chevron" aria-hidden="true">‹</span><span>{expected_label}</span></a>'
    )
    assert expected_anchor in html
    # 顶部分段标签保持不变
    assert 'class="folder-tabs"' in html
    if url == "/foods/categorize":
        assert "← 返回食物库" not in html


# ---------- B. 饮食页「这天摄入」卡片显示钠 ----------

def test_diary_card_displays_sodium_normal_over_missing_no_goal_and_live_refresh(client):
    day = date(2025, 5, 18)
    with new_session() as db:
        settings_store.save(db, Goals(kcal=2000, protein_g=140, fat_g=60, carbs_g=220, water_ml=2000, sodium_mg=2000))
        salty = _make_food(db, "酱牛肉", sodium_mg=820.0)
        no_sod = _make_food(db, "神秘无钠菜", sodium_mg=None)
        salty_id, no_sod_id = salty.id, no_sod.id

    # 1. 有钠记录且未超出：200g × 820 / 100 = 1640 mg（还可 360 mg）
    r_add = client.post("/diary/entries", data={
        "date": day.isoformat(), "meal": "lunch", "food_id": str(salty_id), "grams": "200",
    })
    assert r_add.status_code == 200
    assert 'class="dm-row b-macro m-sodium"' in r_add.text
    assert 'class="dot sodium"' in r_add.text
    assert "<strong>1640</strong> / 2000 mg" in r_add.text
    assert "还可 360 mg" in r_add.text
    assert "没有钠数据" not in r_add.text
    assert '<div class="dm-sub over">' not in r_add.text

    # 2. 追加 1 条无钠记录 → 显示「· 1 条没有钠数据」
    r_miss = client.post("/diary/entries", data={
        "date": day.isoformat(), "meal": "dinner", "food_id": str(no_sod_id), "grams": "100",
    })
    assert r_miss.status_code == 200
    assert "<strong>1640</strong> / 2000 mg" in r_miss.text
    assert "还可 360 mg · 1 条没有钠数据" in r_miss.text

    # 3. 改克数使钠超出目标：300g × 820 / 100 = 2460 mg（超出 460 mg），带警示 class
    with new_session() as db:
        salty_entry = db.query(MealEntry).filter(
            MealEntry.local_date == day, MealEntry.food_id == salty_id,
        ).one()
        salty_eid = salty_entry.id
    r_over = client.post(f"/diary/entries/{salty_eid}", data={"grams": "300"})
    assert r_over.status_code == 200
    assert "<strong>2460</strong> / 2000 mg" in r_over.text
    assert '<span class="over" style="width: 100' in r_over.text
    assert '<div class="dm-sub over">' in r_over.text
    assert "超出 460 mg · 1 条没有钠数据" in r_over.text

    # 4. 删除含钠记录，只剩无钠记录 → 显示「— / 2000 mg」和「1 条没有钠数据」
    r_del = client.post(f"/diary/entries/{salty_eid}/delete")
    assert r_del.status_code == 200
    assert "<strong>—</strong> / 2000 mg" in r_del.text
    assert "1 条没有钠数据" in r_del.text

    # 5. 没有设钠目标（sodium_mg=0）：只显示数值不画进度条，不标 over
    with new_session() as db:
        settings_store.save(db, Goals(kcal=2000, protein_g=140, fat_g=60, carbs_g=220, water_ml=2000, sodium_mg=0))
        diary_service.add_entry(db, day, "lunch", db.get(Food, salty_id), 200.0)
    r_nolimit = client.get("/diary", params={"date": day.isoformat()})
    assert r_nolimit.status_code == 200
    assert 'class="dm-top no-bar"' in r_nolimit.text
    assert "<strong>1640</strong> mg" in r_nolimit.text
    assert "/ 2000 mg" not in r_nolimit.text
    # 钠行自身不含进度条
    sodium_section = r_nolimit.text.split('class="dm-row b-macro m-sodium"')[1].split("</div>\n        </div>")[0]
    assert "dm-bar" not in sodium_section
    assert 'class="dm-sub over"' not in sodium_section


# ---------- C. 新建食物页「AI 估算」 ----------

def test_new_food_ai_button_disabled_when_unconfigured_and_enabled_when_configured(client):
    _configure_llm(False)
    html_off = client.get("/foods/new").text
    assert "✨ AI 估算" in html_off
    assert 'disabled title="先在设置里配置 AI 模型"' in html_off
    assert 'formaction="/foods/new/estimate"' not in html_off

    _configure_llm(True)
    html_on = client.get("/foods/new").text
    assert "✨ AI 估算" in html_on
    assert 'formaction="/foods/new/estimate"' in html_on

    # 已有食物编辑页保持原样，不出现新建的 /foods/new/estimate 按钮
    with new_session() as db:
        f = _make_food(db, "已有编辑页检查")
        fid = f.id
    html_edit = client.get(f"/foods/{fid}").text
    assert 'formaction="/foods/new/estimate"' not in html_edit


def test_new_food_ai_estimate_fills_form_without_saving_and_saves_as_ai(client, monkeypatch):
    _configure_llm(True)
    captured: list[list[tuple[str, str]]] = []

    def fake_estimate(db, foods):
        captured.append(list(foods))
        return [
            FoodEstimate(
                name=foods[0][0],
                state="na",
                kcal=48.0,
                protein=2.4,
                fat=1.8,
                carbs=5.5,
                fiber=0.2,
                sugar=4.1,
                sodium_mg=52.0,
                basis="常见无糖冰拿铁",
                confidence="high",
                category="零食饮料",
                drink_water_pct=88.0,
            )
        ]

    monkeypatch.setattr(llm_tasks, "estimate_foods", fake_estimate)

    target_name = PREFIX + "冰拿铁"
    est_resp = client.post("/foods/new/estimate", data={
        "name": target_name,
        "state": "na",
        "aliases": "冰美式加奶、拿铁咖啡",
        "note": "自己常买的品牌",
        "category": "",
    })
    assert est_resp.status_code == 200
    html = est_resp.text

    # 传入的名称与状态提示正确（na -> unknown）
    assert captured == [[(target_name, "unknown")]]
    # 顶部提示语与隐藏标记
    assert "以下数值由 AI 估算，核对后点「添加到食物库」" in html
    assert '<input type="hidden" name="ai_estimated" value="1">' in html
    assert "放弃，保留原数值" not in html
    # 营养值、钠、饮品、分类全部回填
    assert 'name="kcal"' in html and 'value="48"' in html
    assert 'name="protein"' in html and 'value="2.4"' in html
    assert 'name="fat"' in html and 'value="1.8"' in html
    assert 'name="carbs"' in html and 'value="5.5"' in html
    assert 'name="fiber"' in html and 'value="0.2"' in html
    assert 'name="sugar"' in html and 'value="4.1"' in html
    assert 'name="sodium_mg"' in html and 'value="52"' in html
    assert 'name="is_drink" value="1" data-drink-toggle checked' in html
    assert 'name="drink_water_pct"' in html and 'value="88"' in html
    assert '<option value="零食饮料" selected>零食饮料</option>' in html
    # 名称和用户已填的别名 / 备注保持不动
    assert f'value="{target_name}"' in html
    assert 'value="冰美式加奶、拿铁咖啡"' in html
    assert 'value="自己常买的品牌"' in html

    # 没有写库
    with new_session() as db:
        assert db.query(Food).filter(Food.name == target_name).first() is None

    # 校验生/熟状态也会原样传给 estimate_foods
    client.post("/foods/new/estimate", data={"name": PREFIX + "鸡胸肉", "state": "raw"})
    assert captured[-1] == [(PREFIX + "鸡胸肉", "raw")]

    # 用户核对后点击「添加到食物库」保存，source 记为 ai
    save_resp = client.post("/foods", data={
        "ai_estimated": "1",
        "name": target_name,
        "state": "na",
        "category": "零食饮料",
        "aliases": "冰美式加奶、拿铁咖啡",
        "note": "自己常买的品牌",
        "kcal": "48",
        "protein": "2.4",
        "fat": "1.8",
        "carbs": "5.5",
        "fiber": "0.2",
        "sugar": "4.1",
        "sodium_mg": "52",
        "is_drink": "1",
        "drink_water_pct": "88",
    })
    assert save_resp.status_code == 303
    with new_session() as db:
        saved = db.query(Food).filter(Food.name == target_name).one()
        assert saved.source == "ai"
        assert saved.category == "零食饮料"
        assert saved.sodium_mg == pytest.approx(52.0)
        assert saved.drink_water_pct == pytest.approx(88.0)
        assert saved.note == "自己常买的品牌"


def test_new_food_ai_estimate_empty_name_and_llm_error_preserve_inputs(client, monkeypatch):
    _configure_llm(True)
    called = []

    def forbid_call(*args, **kwargs):
        called.append(1)
        raise AssertionError("名称为空时不应调用 LLM")

    monkeypatch.setattr(llm_tasks, "estimate_foods", forbid_call)

    # 1. 名称为空：提示先填名称，不调 LLM，其他已填内容保留
    r_empty = client.post("/foods/new/estimate", data={
        "name": "   ",
        "state": "cooked",
        "aliases": "已有别名",
        "note": "已有备注",
        "kcal": "123",
    })
    assert r_empty.status_code == 200
    assert called == []
    assert "请先填写名称" in r_empty.text
    assert 'value="已有别名"' in r_empty.text
    assert 'value="已有备注"' in r_empty.text
    assert 'value="123"' in r_empty.text

    # 2. LLM 出错：用 friendly_error 显示错误，已填字段保留不丢，不写库
    def boom(*args, **kwargs):
        raise LLMTimeout("timeout")

    monkeypatch.setattr(llm_tasks, "estimate_foods", boom)
    err_name = PREFIX + "报错保留菜"
    r_err = client.post("/foods/new/estimate", data={
        "name": err_name,
        "state": "cooked",
        "aliases": "测试别名",
        "note": "测试备注保留",
        "kcal": "200",
        "protein": "15",
    })
    assert r_err.status_code == 200
    assert "请求超时" in r_err.text
    assert f'value="{err_name}"' in r_err.text
    assert 'value="测试别名"' in r_err.text
    assert 'value="测试备注保留"' in r_err.text
    assert 'value="200"' in r_err.text
    assert 'value="15"' in r_err.text
    with new_session() as db:
        assert db.query(Food).filter(Food.name == err_name).first() is None
