"""任务 010：日期条第二圈圆环、饮食页周日期条、饮食单行记录、食物详情标记、训练评估折叠。"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Exercise, Food, MealEntry, Movement, WorkoutEntry, WorkoutSet
from app.routers.dashboard import _week_strip
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services import summary as summary_service
from app.services.foods import FoodData
from app.settings_store import Goals
from app.timeutil import today_local, week_range


@pytest.fixture()
def db(app):
    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_week_strip_second_ring_math_and_statuses(client, db):
    """_week_strip：135% → over 外圈满圈且内圈≈35%内圈周长；250% 封顶；105% → ok 无内圈；无记录 → none。"""
    monday = date(2024, 6, 3)  # 周一
    sunday = monday + timedelta(days=6)
    old_goals = settings_store.load(db, Goals)
    food = Food(name="010测热量食物", name_norm="010测热量食物", state="na", source="manual")
    food.set_per100(Nutrition(kcal=100, protein=10, fat=2, carbs=10))
    db.add(food)
    db.commit()
    try:
        settings_store.save(db, old_goals.model_copy(update={"kcal": 2000}))
        # 周一 135% (2700 kcal)，周二 250% (5000 kcal)，周三 105% (2100 kcal)，周四无记录
        diary_service.add_entry(db, monday, "lunch", food, 2700)
        diary_service.add_entry(db, monday + timedelta(days=1), "lunch", food, 5000)
        diary_service.add_entry(db, monday + timedelta(days=2), "lunch", food, 2100)

        basis = summary_service.energy_basis(db)
        strip = _week_strip(db, monday, sunday, basis)
        by_day = {w["day"]: w for w in strip}

        d135 = by_day[monday]
        assert d135["status"] == "over"
        assert d135["ring"]["filled"] == d135["ring"]["c"]
        assert d135["inner"] is not None
        assert d135["inner"]["r"] < d135["ring"]["r"]
        assert d135["inner"]["filled"] == pytest.approx(d135["inner"]["c"] * 0.35, abs=0.2)
        assert d135["over_kcal"] == pytest.approx(700.0)

        d250 = by_day[monday + timedelta(days=1)]
        assert d250["status"] == "over"
        assert d250["ring"]["filled"] == d250["ring"]["c"]
        assert d250["inner"] is not None
        assert d250["inner"]["filled"] == d250["inner"]["c"]  # 200% 及以上封顶一整圈
        assert d250["over_kcal"] == pytest.approx(3000.0)

        d105 = by_day[monday + timedelta(days=2)]
        assert d105["status"] == "ok"
        assert d105["ring"]["filled"] == d105["ring"]["c"]
        assert d105["inner"] is None
        assert d105["over_kcal"] is None

        d_none = by_day[monday + timedelta(days=3)]
        assert d_none["status"] == "none"
        assert d_none["inner"] is None

        # 页面渲染：over 的天包含内圈轨道/衬底/正红弧与「超出 Z kcal」提示
        home = client.get("/", params={"date": monday.isoformat()}).text
        assert 'class="mini-inner-track"' in home
        assert 'class="mini-inner-halo"' in home
        assert 'class="mini-over"' in home
        assert f'r="{d135["inner"]["r"]}"' in home
        assert "目标的 135%） · 超出 700 kcal" in home
    finally:
        db.rollback()
        db.query(MealEntry).filter(MealEntry.food_id == food.id).delete()
        row = db.get(Food, food.id)
        if row:
            db.delete(row)
        db.commit()
        settings_store.save(db, old_goals)


def test_week_strip_shared_on_home_and_diary_and_refreshes_on_add(client, db):
    """首页和饮食页共用 week-strip，首页带 range，饮食页链接 /diary?date=...，加记录后百分比刷新。"""
    today = today_local()
    monday = week_range(today)[0]
    past = today - timedelta(days=1) if today > monday else today - timedelta(days=7)
    old_goals = settings_store.load(db, Goals)
    food = Food(name="010测饮食周条", name_norm="010测饮食周条", state="na", source="manual")
    food.set_per100(Nutrition(kcal=400, protein=20, fat=10, carbs=50))
    db.add(food)
    db.commit()
    try:
        settings_store.save(db, old_goals.model_copy(update={"kcal": 2000}))

        home = client.get("/", params={"range": "90"}).text
        assert 'class="week-strip"' in home
        assert 'range=90' in home.split('class="week-strip"')[1].split("</nav>")[0]

        diary = client.get("/diary", params={"date": past.isoformat()}).text
        assert 'class="week-strip"' in diary
        strip_html = diary.split('class="week-strip"')[1].split("</nav>")[0]
        assert f'href="/diary?date={past.isoformat()}"' in strip_html
        assert 'data-goto="/diary?date="' in strip_html
        assert 'max="' not in strip_html  # 饮食页日期框不设 max
        assert 'aria-label="前一天"' not in diary and 'aria-label="后一天"' not in diary

        # 在饮食页给一个原本空日期加一条 250g（= 1000 kcal = 50%），返回片段里日期条百分比应更新
        test_day = date(2024, 5, 15)
        before_html = client.get("/diary", params={"date": test_day.isoformat()}).text
        assert f"{test_day.isoformat()}：没有饮食记录" in before_html

        after_resp = client.post(
            "/diary/entries",
            data={"date": test_day.isoformat(), "meal": "lunch", "food_id": str(food.id), "grams": "250"},
        )
        assert after_resp.status_code == 200
        after_html = after_resp.text
        assert 'class="week-strip"' in after_html
        assert f"{test_day.isoformat()}：摄入 1000 kcal（目标的 50%）" in after_html

        # 饮食记录单行结构：只有一层 li.entry.entry-row，无 entry-main / entry-sub，有 entry-kcal 列
        assert 'class="entry entry-row"' in after_html
        assert 'class="entry-main"' not in after_html
        assert 'class="entry-sub"' not in after_html
        assert 'class="entry-kcal num"' in after_html
        assert '<strong>1000</strong><small>kcal</small>' in after_html
        assert "蛋 50 · 脂 25 · 碳 125" in after_html
        assert f'title="{food.name}"' in after_html
    finally:
        db.rollback()
        db.query(MealEntry).filter(MealEntry.food_id == food.id).delete()
        row = db.get(Food, food.id)
        if row:
            db.delete(row)
        db.commit()
        settings_store.save(db, old_goals)


def test_food_detail_unverified_tag_replaces_warn_banner(client, db):
    """食物详情页：食卡卡和 AI 估算显示「未核对」标记且无 notice warn；手动录入无未核对标记。"""
    created_ids = []
    try:
        f_sh = food_service.create_food(db, FoodData(
            name="010食卡卡食物", state="na", source="shikaka",
            per100=Nutrition(kcal=150, protein=10, fat=5, carbs=15),
        ))
        f_ai = food_service.create_food(db, FoodData(
            name="010AI食物", state="na", source="ai",
            per100=Nutrition(kcal=180, protein=12, fat=6, carbs=20),
        ))
        f_man = food_service.create_food(db, FoodData(
            name="010手动食物", state="na", source="manual",
            per100=Nutrition(kcal=120, protein=8, fat=3, carbs=15),
        ))
        created_ids = [f_sh.id, f_ai.id, f_man.id]

        sh_html = client.get(f"/foods/{f_sh.id}").text
        assert "食卡卡 · 未核对" in sh_html
        assert 'class="tag shikaka"' in sh_html
        assert 'class="notice warn"' not in sh_html

        ai_html = client.get(f"/foods/{f_ai.id}").text
        assert "AI 估算 · 未核对" in ai_html
        assert 'class="tag ai"' in ai_html
        assert 'class="notice warn"' not in ai_html
        assert "对照包装或可靠资料核对后勾选" in ai_html

        man_html = client.get(f"/foods/{f_man.id}").text
        assert "未核对" not in man_html
        assert 'class="tag ai"' not in man_html
        assert 'class="tag shikaka"' not in man_html
        assert 'class="notice warn"' not in man_html
    finally:
        db.rollback()
        for fid in created_ids:
            row = db.get(Food, fid)
            if row:
                db.delete(row)
        db.commit()


def test_evaluation_sections_collapsible_and_default_open_state(client, db):
    """训练评估页 8 个分区均有可折叠结构，且默认折叠的 4 个没有 open 属性。"""
    today = today_local()
    mv = db.query(Movement).filter(Movement.name == "哑铃平板卧推").one()
    ex = Exercise(local_date=today - timedelta(days=2), source="workout", origin="", name="010评估折叠测试", kcal=200.0)
    ex.entries.append(WorkoutEntry(
        movement_id=mv.id, sort=0, movement_name=mv.name, log_type=mv.log_type,
        intensity=mv.intensity, per_side=mv.per_side,
        sets=[WorkoutSet(sort=0, weight_kg=20, reps=10)],
    ))
    db.add(ex)
    db.commit()
    ex_id = ex.id
    try:
        html = client.get("/exercise/evaluation").text
        tags = dict(re.findall(r'<details class="eval-sec" data-eval-sec="([^"]+)"([^>]*)>', html))
        assert set(tags) == {"flags", "recovery", "movements", "muscles", "balance", "volume", "prs", "ai"}
        for key in ("flags", "recovery", "movements", "ai"):
            assert "open" in tags[key], f"{key} 应默认展开"
        for key in ("muscles", "balance", "volume", "prs"):
            assert "open" not in tags[key], f"{key} 应默认折叠"
    finally:
        db.rollback()
        row = db.get(Exercise, ex_id)
        if row:
            db.delete(row)
        db.commit()
