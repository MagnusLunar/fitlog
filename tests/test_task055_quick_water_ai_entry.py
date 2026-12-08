"""任务 055：快捷喝水默认量（quick_water_ml）、＋ 面板顺序、AI 总结只留顶栏一个入口、新 AI 图标、顶栏小圆点。"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from app import settings_store
from app.models import AIReport, Food, MealEntry, Plan, PlanAlert, PlanCheckin, WaterLog
from app.services import diary as diary_service
from app.services import plans as plan_service
from app.settings_store import QuickSettings
from app.templating import NAV_ICONS
from app.timeutil import today_local

NEW_AI_ICON = (
    "M7 4.5h10A3.5 3.5 0 0 1 20.5 8v8a3.5 3.5 0 0 1-3.5 3.5H7A3.5 3.5 0 0 1 3.5 16V8A3.5 3.5 0 0 1 7 4.5z"
    "M7.6 15.5 10 8.5l2.4 7M8.4 13.2h3.2M16 8.5v7"
)
OLD_AI_ICON_START = "M12 3l1.8 4.7"


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture(autouse=True)
def _clean(client, app):
    """每条测试前后：快捷量回到 300、清掉计划 / 总结 / 今天的饮食和饮水，互不干扰。"""
    from app.db import new_session

    def wipe():
        with new_session() as s:
            for model in (PlanAlert, PlanCheckin, Plan, WaterLog, AIReport):
                for row in s.query(model).all():
                    s.delete(row)
            for row in s.query(MealEntry).all():
                s.delete(row)
            s.commit()
            settings_store.save(s, QuickSettings())

    wipe()
    yield
    wipe()


def _plus_block(html: str) -> str:
    m = re.search(r'<div class="plus-acts">(.*?)<div class="plus-water-edit"', html, re.S)
    assert m, "未找到 ＋ 面板的四个入口"
    return m.group(1)


def _top_bar(html: str) -> str:
    m = re.search(r'<div class="hm-top">(.*?)<span class="hm-ib hm-cal-btn">', html, re.S)
    assert m, "未找到首页手机顶栏"
    return m.group(1)


def _add_today_meal(db) -> None:
    food = Food(name="055测试食物", name_norm="055测试食物", state="na", source="manual",
                kcal=100.0, protein=1.0, fat=1.0, carbs=1.0)
    db.add(food)
    db.commit()
    diary_service.add_entry(db, today_local(), "lunch", food, 100.0)


def _add_daily_report(db, day) -> int:
    row = AIReport(kind="daily", period_start=day, period_end=day, model="test", output_md="## 小结\n测试")
    db.add(row)
    db.commit()
    return row.id


# ---------- ＋ 面板：顺序与默认量 ----------

def test_plus_panel_order_is_diary_exercise_weight_water(client):
    block = _plus_block(client.get("/").text)
    i_diary = block.index('data-plus-kind="diary"')
    i_exercise = block.index('data-plus-kind="exercise"')
    i_weight = block.index('data-plus-kind="weight"')
    i_water = block.index("data-plus-water=")
    assert i_diary < i_exercise < i_weight < i_water
    assert block.count('class="plus-act"') == 4


def test_quick_water_default_and_button_text(client, db):
    assert settings_store.load(db, QuickSettings).quick_water_ml == 300
    block = _plus_block(client.get("/").text)
    assert 'data-plus-water="300"' in block and "+300ml" in block
    # 长按输入框的外壳在页面里（默认隐藏）
    html = client.get("/").text
    assert 'data-plus-water-edit hidden' in html and "data-plus-water-input" in html
    assert 'inputmode="numeric"' in html and "data-plus-water-submit" in html and "data-plus-water-cancel" in html


def test_quick_water_save_and_button_follows(client, db):
    resp = client.post("/settings/quick-water", data={"ml": "450"})
    assert resp.status_code == 200 and resp.json() == {"ok": True, "ml": 450}
    db.expire_all()
    assert settings_store.load(db, QuickSettings).quick_water_ml == 450
    for path in ("/", "/diary", "/exercise", "/more"):
        block = _plus_block(client.get(path).text)
        assert 'data-plus-water="450"' in block and "+450ml" in block and "+300ml" not in block, path


@pytest.mark.parametrize("raw", ["20", "49", "2001", "3000", "0", "-100", "", "abc", "450.5"])
def test_quick_water_rejects_out_of_range(client, db, raw):
    client.post("/settings/quick-water", data={"ml": "400"})
    resp = client.post("/settings/quick-water", data={"ml": raw})
    assert resp.status_code == 400 and resp.json().get("detail")
    db.expire_all()
    assert settings_store.load(db, QuickSettings).quick_water_ml == 400   # 没有被改


@pytest.mark.parametrize("raw,expect", [("50", 50), ("2000", 2000)])
def test_quick_water_accepts_bounds(client, db, raw, expect):
    resp = client.post("/settings/quick-water", data={"ml": raw})
    assert resp.status_code == 200 and resp.json()["ml"] == expect


def test_quick_water_corrupt_value_falls_back_to_default(db):
    from app.models import Setting

    db.merge(Setting(key="quick", value='{"quick_water_ml": 99999}'))
    db.commit()
    assert settings_store.load(db, QuickSettings).quick_water_ml == 300


def test_quick_water_is_independent_of_plan_amount(client, db):
    plan = plan_service.create_plan(db, name="喝水", kind="water", amount_ml=300, times=["09:00", "15:00"])
    plan_id = plan.id
    client.post("/settings/quick-water", data={"ml": "450"})
    db.expire_all()
    assert db.get(Plan, plan_id).amount_ml == 300
    html = client.get("/").text
    assert 'data-plan-amount="300"' in html and 'data-plan-amount="450"' not in html
    # 计划圈每次加的还是计划的量
    plan_service.water_tap(db, db.get(Plan, plan_id))
    water = db.get(WaterLog, today_local())
    assert water is not None and water.ml == 300.0


def test_water_endpoint_supports_undo_with_negative_add(client, db):
    today = today_local().isoformat()
    client.post("/water", data={"add": "450", "date": today})
    client.post("/water", data={"add": "-450", "date": today})
    db.expire_all()
    assert db.get(WaterLog, today_local()) is None   # 回到 0 就清掉记录


# ---------- AI 总结只留一个入口 ----------

def test_home_has_no_bottom_ai_line(client, db):
    _add_today_meal(db)
    html = client.get("/").text
    assert "home-ai-line" not in html
    assert "今日 AI 总结" not in html and "去生成" not in html and "尚未生成" not in html
    # 顶栏入口还在
    assert 'class="hm-ib" href="/ai"' in html and "data-ai-entry" in html


def test_diary_page_has_no_ai_entries(client, db):
    _add_today_meal(db)
    today = today_local()
    for day in (today, today - timedelta(days=3)):
        for url in ("/diary", "/diary/day"):
            html = client.get(url, params={"date": day.isoformat()}).text
            assert "/ai?kind=daily" not in html
            assert "AI 总结这一天" not in html and "查看 AI 总结" not in html and "✨ 查看" not in html
            assert 'class="today-link"' not in html or day != today   # 今天没有「回到今天」，过去才有，且不是 AI 链接


def test_other_ai_entries_remain(client):
    more = client.get("/more").text
    assert 'href="/ai"' in more
    home = client.get("/").text
    assert re.search(r'<a href="/ai"[^>]*>.*?AI 总结', home, re.S)   # 电脑侧栏


# ---------- 图标 ----------

def test_ai_nav_icon_is_the_new_ai_box(client):
    assert NAV_ICONS["/ai"] == NEW_AI_ICON
    for path in ("/", "/more"):
        html = client.get(path).text
        assert NEW_AI_ICON in html, path
        assert OLD_AI_ICON_START not in html, path


# ---------- 顶栏小圆点 ----------

def test_dot_orange_when_today_has_meal_but_no_summary(client, db):
    _add_today_meal(db)
    bar = _top_bar(client.get("/").text)
    assert 'data-ai-dot-state="pending"' in bar and "is-pending" in bar
    assert 'aria-label="今天还没有 AI 总结"' in bar
    assert "data-ai-dot=" not in bar          # 橙点不带「已看」判断用的 id
    assert 'href="/ai"' in bar


def test_no_dot_when_today_has_no_meal(client):
    bar = _top_bar(client.get("/").text)
    assert "hm-dot" not in bar and "data-ai-dot" not in bar


def test_dot_green_when_selected_day_has_summary(client, db):
    _add_today_meal(db)
    rid = _add_daily_report(db, today_local())
    bar = _top_bar(client.get("/").text)
    assert f'data-ai-dot="{rid}"' in bar and 'data-ai-dot-state="new"' in bar and "is-new" in bar
    assert 'aria-label="有新的 AI 总结"' in bar
    assert "is-pending" not in bar
    assert f'href="/ai/r/{rid}"' in bar


def test_past_day_dot_follows_selected_day(client, db):
    today = today_local()
    past = today - timedelta(days=2)
    # 过去那天：没有总结 → 没有点（即使今天有饮食）；入口直达那天的生成页
    _add_today_meal(db)
    bar = _top_bar(client.get("/", params={"date": past.isoformat()}).text)
    assert "hm-dot" not in bar and f"/ai?kind=daily&amp;start={past.isoformat()}" in bar
    # 过去那天有总结 → 绿点；今天的总结不影响它
    rid = _add_daily_report(db, past)
    bar = _top_bar(client.get("/", params={"date": past.isoformat()}).text)
    assert f'data-ai-dot="{rid}"' in bar and "is-new" in bar
    bar_today = _top_bar(client.get("/").text)
    assert f'data-ai-dot="{rid}"' not in bar_today and "is-pending" in bar_today


def test_seen_logic_still_in_frontend(client):
    """「已看过」仍由 localStorage 的 fitlog_ai_seen_id 判断（app.js），绿点带 data-ai-dot=<id>。"""
    js = client.get("/static/js/app.js").text
    assert "fitlog_ai_seen_id" in js and "[data-ai-dot]" in js


# ---------- 诊断信息行 ----------

def test_settings_general_has_hidden_diagnostics_row(client):
    html = client.get("/settings").text
    assert "data-gen-diag" in html and "诊断信息" in html
    row = re.search(r'<button[^>]*data-gen-diag[^>]*>', html)
    assert row and " hidden" in row.group(0)         # 默认隐藏，APP 里有桥才显示
    js = client.get("/static/js/plans-notify.js").text
    assert "copyDiagnostics" in js and "已复制，可以粘贴给开发者" in js
