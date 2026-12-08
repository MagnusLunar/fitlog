"""任务 048：易用性 / 交互修复批自动化测试。"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

from app.core.nutrition import Nutrition
from app.models import Exercise, Food, MealEntry, Plan, PlanCheckin, WaterLog, Weight
from app.services import exercise as exercise_service
from app.services import plans as plan_service
from app.timeutil import today_local


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_exercise_quick_chips_order_and_submit(client, db):
    """运动快速添加：无记录时默认不选并补齐 5 个常用芯片；有记录时按最近使用排序并仍提交 activity 字段。"""
    db.query(Exercise).delete()
    db.commit()

    # 无运动记录：默认补齐 5 个常用芯片，且 select 默认值为空（不选）
    r_empty = client.get("/exercise")
    assert r_empty.status_code == 200
    html_empty = r_empty.text
    chips_empty = re.findall(r'data-exq-act="([^"]+)"', html_empty)
    assert chips_empty == ["walk_brisk", "run_8", "cycle_leisure", "swim_leisure", "badminton"]
    assert 'data-short-date="today"' in html_empty
    assert 'name="activity"' in html_empty
    assert 'data-exq-all' in html_empty
    # 没有选中任何运动芯片
    assert 'class="exq-chip is-on"' not in html_empty

    # 添加两条不同日期的运动记录：游泳（更早）与瑜伽（最近）
    today = today_local()
    exercise_service.add_manual(db, today - timedelta(days=2), "swim_laps", 30, None)
    exercise_service.add_manual(db, today - timedelta(days=1), "yoga", 45, None)

    r_recent = client.get("/exercise")
    assert r_recent.status_code == 200
    html_recent = r_recent.text
    chips_recent = re.findall(r'data-exq-act="([^"]+)"', html_recent)
    assert chips_recent[:2] == ["yoga", "swim_laps"]
    assert len(chips_recent) == 5
    # 最近一次的运动（yoga）默认高亮选中
    assert re.search(r'class="exq-chip is-on"[^>]*data-exq-act="yoga"', html_recent)

    # 通过 POST /exercise 提交 activity + minutes，确认后端接口不变且正常入库
    r_post = client.post(
        "/exercise",
        data={
            "month": today.strftime("%Y-%m"),
            "day": today.isoformat(),
            "date": today.isoformat(),
            "activity": "walk_brisk",
            "minutes": "30",
            "kcal": "",
            "name": "",
        },
    )
    assert r_post.status_code == 200
    # 任务 057：添加成功不再有页顶提示，结果在 HX-Trigger 撤销条里
    assert "已添加 " in json.loads(r_post.headers["HX-Trigger"])["fitlog:undo"]["message"]
    latest = db.query(Exercise).order_by(Exercise.id.desc()).first()
    assert latest is not None and latest.activity_key == "walk_brisk" and latest.duration_min == 30.0


def test_home_plan_tap_and_undo_from_home(client, db):
    """首页计划按钮带 tap 地址与无障碍标签；打卡后返回片段计数 +1，撤销后恢复；看过去日期用 /day。"""
    db.query(PlanCheckin).delete()
    db.query(Plan).delete()
    db.query(WaterLog).delete()
    db.commit()

    p_count = plan_service.create_plan(
        db,
        name="吃维生素",
        emoji="💊",
        kind="count",
        times=[],
        daily_count=1,
        amount_ml=300,
        weekdays="1111111",
        remind=False,
        behind_only=False,
    )
    p_water = plan_service.create_plan(
        db,
        name="喝水",
        emoji="💧",
        kind="water",
        times=[],
        daily_count=1,
        amount_ml=250,
        weekdays="1111111",
        remind=False,
        behind_only=False,
    )

    home = client.get("/")
    assert home.status_code == 200
    html = home.text
    assert f'data-tap-url="/plans/{p_count.id}/tap?from=home"' in html
    assert f'data-tap-url="/plans/{p_water.id}/tap?from=home"' in html
    assert 'aria-label="为「吃维生素」打卡"' in html
    assert 'aria-label="为「喝水」打卡"' in html
    assert '<span class="hm-cnt">0/2</span>' in html

    # 点打卡类：计数 0/2 -> 1/2
    r_tap = client.post(f"/plans/{p_count.id}/tap?from=home")
    assert r_tap.status_code == 200
    assert '<span class="hm-cnt">1/2</span>' in r_tap.text
    assert 'id="home-plans-mobile"' in r_tap.text
    assert 'id="home-plans-desktop"' in r_tap.text

    # 撤销：计数 1/2 -> 0/2
    r_undo = client.post(f"/plans/{p_count.id}/undo?from=home")
    assert r_undo.status_code == 200
    assert '<span class="hm-cnt">0/2</span>' in r_undo.text

    # 饮水类打卡：+250 ml
    r_w = client.post(f"/plans/{p_water.id}/tap?from=home")
    assert r_w.status_code == 200
    assert "250 ml" in r_w.text

    # 首页看昨天：按钮应指向 /plans/{id}/day?from=home
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    home_y = client.get(f"/?date={yesterday}")
    assert home_y.status_code == 200
    assert f'data-tap-url="/plans/{p_water.id}/day?from=home"' in home_y.text
    r_y_add = client.post(
        f"/plans/{p_water.id}/day?from=home",
        data={"date": yesterday, "op": "add"},
    )
    assert r_y_add.status_code == 200
    assert "250 ml" in r_y_add.text


def test_data_sheet_select_present_on_target_pages(client, db):
    """data-sheet-select 出现在任务单列出的所有下拉框上。"""
    # 1. 食物库筛选（分类、来源）
    foods_html = client.get("/foods").text
    assert re.search(r'<select[^>]*name="category"[^>]*data-sheet-select', foods_html)
    assert re.search(r'<select[^>]*name="source"[^>]*data-sheet-select', foods_html)

    # 2. 动作库筛选（4 个）
    mov_html = client.get("/movements").text
    for field in ("body_part", "equipment", "log_type", "source"):
        assert re.search(rf'<select[^>]*name="{field}"[^>]*data-sheet-select', mov_html), field

    # 3. 食物表单（状态、分类）
    ff_html = client.get("/foods/new").text
    for field in ("state", "category"):
        assert re.search(rf'<select[^>]*name="{field}"[^>]*data-sheet-select', ff_html), field

    # 4. 动作表单（4 个）
    mf_html = client.get("/movements/new").text
    for field in ("body_part", "equipment", "log_type", "intensity"):
        assert re.search(rf'<select[^>]*name="{field}"[^>]*data-sheet-select', mf_html), field

    # 5. 设置（性别、活动水平）
    set_html = client.get("/settings").text
    for field in ("sex", "activity"):
        assert re.search(rf'<select[^>]*name="{field}"[^>]*data-sheet-select', set_html), field

    # 6. 饮食添加抽屉的餐次 + 饮食条目「移到」+ 逐条添加 picker 带 data-qty-sheet
    f = Food(name="测试鸡蛋048", name_norm="测试鸡蛋048", state="cooked", kcal=144, protein=13, fat=9, carbs=1)
    db.add(f)
    db.commit()
    db.refresh(f)
    today = today_local()
    entry = MealEntry(
        local_date=today,
        meal="breakfast",
        food_id=f.id,
        food_name=f.name,
        grams=100,
        kcal=144,
        protein=13,
        fat=9,
        carbs=1,
    )
    db.add(entry)
    db.commit()

    diary_html = client.get(f"/diary?date={today.isoformat()}").text
    assert diary_html.count("data-sheet-select") >= 1  # 条目「移到」（添加抽屉的餐次下拉没了，改成标题芯片）
    assert "data-sheet-meal-pick" in diary_html
    assert 'data-qty-sheet="1"' in diary_html

    # /diary/quick-sheet 尊重传入的 meal 参数
    qs_resp = client.get(f"/diary/quick-sheet?food_id={f.id}&date={today.isoformat()}&meal=dinner")
    assert qs_resp.status_code == 200
    assert 'data-meal="dinner"' in qs_resp.text


def test_weight_empty_text_reports_single_link_and_app_copy(client, db):
    """A8 体重空状态不写方位；A7 周回顾只有一个「查看本周」；B1 计划页含 APP 说明属性。"""
    db.query(Weight).delete()
    db.commit()
    w_html = client.get("/weight").text
    assert "记下第一次称重吧" in w_html
    assert "在右边" not in w_html

    # A7：周一打开 /reports 不带日期时 looked_back=True，整页「查看本周」只出现一次
    # 直接通过非本周日期验证提示行不含重复链接，并用 monkeypatch 验证 looked_back 分支
    import app.routers.reports as reports_mod

    orig_today = reports_mod.today_local
    try:
        reports_mod.today_local = lambda: date(2026, 12, 7)  # 周一
        rep_html = client.get("/reports").text
        assert "本周才刚开始" in rep_html
        assert rep_html.count("查看本周") == 1
    finally:
        reports_mod.today_local = orig_today

    # B1：计划空状态与表单包含 data-app-text
    db.query(PlanCheckin).delete()
    db.query(Plan).delete()
    db.commit()
    p_html = client.get("/plans").text
    assert "data-app-text=" in p_html
    pf_html = client.get("/plans/new").text
    assert "手机弹出通知提醒" in pf_html


def test_home_water_card_sync_on_tap_and_undo(client, db):
    """首页饮水计划打卡/撤销（含过去日期）返回的 OOB 片段同步更新双端饮水小卡 ml。"""
    db.query(PlanCheckin).delete()
    db.query(Plan).delete()
    db.query(WaterLog).delete()
    db.commit()

    p_water = plan_service.create_plan(
        db,
        name="饮水",
        emoji="💧",
        kind="water",
        times=[],
        daily_count=1,
        amount_ml=300,
        weekdays="1111111",
        remind=False,
        behind_only=False,
    )

    # 今天打卡：返回双端饮水卡，ml 更新为 300
    r_tap = client.post(f"/plans/{p_water.id}/tap?from=home")
    assert r_tap.status_code == 200
    assert 'id="home-water-mobile"' in r_tap.text
    assert 'id="water-card"' in r_tap.text
    assert '<span class="v num">300</span>' in r_tap.text
    assert "白水 300 ml" in r_tap.text

    # 撤销：恢复 0 ml
    r_undo = client.post(f"/plans/{p_water.id}/undo?from=home")
    assert r_undo.status_code == 200
    assert '<span class="v num">0</span>' in r_undo.text
    assert "白水 0 ml" in r_undo.text

    # 过去日期补填饮水：返回该日期的饮水卡与更新后的 ml
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    r_y = client.post(
        f"/plans/{p_water.id}/day?from=home",
        data={"date": yesterday, "op": "add"},
    )
    assert r_y.status_code == 200
    assert 'id="home-water-mobile"' in r_y.text
    assert 'id="water-card"' in r_y.text
    assert f'/diary?date={yesterday}#diary-water' in r_y.text
    assert '<span class="v num">300</span>' in r_y.text
    assert "白水 300 ml" in r_y.text

