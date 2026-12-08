"""任务 007：第 4 轮评估的五个小改动测试。"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Exercise, Food, Movement, Weight
from app.services import diary as diary_service
from app.services import summary as summary_service
from app.services import workouts as workout_service
from app.settings_store import ExerciseSettings, Goals, Profile
from app.templating import day_title, fmt_num, weekday_cn
from app.timeutil import today_local


@pytest.fixture()
def db(app):
    session = new_session()
    yield session
    session.rollback()
    session.close()


# ---------- 1. 蛋白质达标不标红，脂肪超出仍标红 ----------

def test_protein_met_is_positive_while_fat_over_stays_warning(client, db):
    today = today_local()
    day = today - timedelta(days=2)
    old_goals = settings_store.load(db, Goals)
    food = Food(name="007测试高蛋白高脂", name_norm="007测试高蛋白高脂", state="na", source="manual")
    food.set_per100(Nutrition(kcal=200, protein=54.9, fat=30.0, carbs=10.0))
    db.add(food)
    db.commit()
    try:
        settings_store.save(db, old_goals.model_copy(update={
            "kcal": 2000, "protein_g": 100, "fat_g": 50, "carbs_g": 200,
        }))
        # 200 g → 蛋白 109.8 g（目标 100，多 9.8 g），脂肪 60 g（目标 50，超 10 g）
        entry = diary_service.add_entry(db, day, "lunch", food, 200)

        for url in (f"/diary?date={day.isoformat()}", f"/?date={day.isoformat()}"):
            html = client.get(url).text
            # 截取蛋白和脂肪两个块
            prot_match = re.search(r'<div class="[^"]*m-protein">.*?</div>\s*</div>', html, re.S)
            fat_match = re.search(r'<div class="[^"]*m-fat">.*?</div>\s*</div>', html, re.S)
            assert prot_match and fat_match, url
            prot_html, fat_html = prot_match.group(0), fat_match.group(0)
            assert "✓ 已达标 · 多 9.8 g" in prot_html
            assert 'class="over"' not in prot_html and " over" not in prot_html
            assert "met" in prot_html
            assert "超出 10 g" in fat_html and "over" in fat_html

        # 刚好等于目标：显示「✓ 已达标」，不出现「多 0 g」
        settings_store.save(db, old_goals.model_copy(update={
            "kcal": 2000, "protein_g": 109.8, "fat_g": 50, "carbs_g": 200,
        }))
        exact_html = client.get(f"/diary?date={day.isoformat()}").text
        assert "✓ 已达标" in exact_html and "多 0 g" not in exact_html
    finally:
        db.rollback()
        for e in diary_service.entries_for(db, day):
            if e.food_id == food.id:
                db.delete(e)
        row = db.get(Food, food.id)
        if row:
            db.delete(row)
        db.commit()
        settings_store.save(db, old_goals)


# ---------- 2. 首页第三行：缺口 = 总消耗 − 已吃（今天和过去同一个写法，任务 060），以及运动页 ----------

def test_today_planned_balance_vs_past_net_balance(client, db):
    today = today_local()
    yesterday = today - timedelta(days=1)
    old_goals = settings_store.load(db, Goals)
    old_profile = settings_store.load(db, Profile)
    old_weight = db.get(Weight, today)
    old_w_val = (old_weight.weight_kg, old_weight.source) if old_weight else None
    try:
        settings_store.save(db, Profile(sex="male", birth_year=1990, height_cm=175, activity="sedentary"))
        settings_store.save(db, old_goals.model_copy(update={"kcal": 1800}))
        if old_weight:
            old_weight.weight_kg = 80.0
        else:
            db.add(Weight(local_date=today, weight_kg=80.0, source="manual"))
        db.commit()

        basis = summary_service.energy_basis(db)
        today_s = summary_service.daily_summaries(db, today, today, basis)[0]
        assert today_s.tdee is not None
        today_intake = today_s.intake_kcal if today_s.intake else 0.0
        expected_gap = today_s.tdee - today_intake
        word = "盈余" if expected_gap < 0 else "缺口"
        amount = fmt_num(abs(expected_gap), 0)   # 页面用四舍五入（正好一半进位），和 Python 的 :.0f 不同

        # 当天首页：和热量目标无关，不再有「按目标吃完」
        home = client.get("/").text
        assert "按目标吃完" not in home and "净热量" not in home
        assert f'<div class="b-mid num{" warn-text" if expected_gap < 0 else ""}">{amount}<small>kcal</small>' in home
        assert f"−{amount}<small>kcal</small>" not in home and f"+{amount}<small>kcal</small>" not in home
        assert f"总消耗 {today_s.tdee:.0f}" in home
        assert "截至目前" not in home

        # 过去日期首页：同一个写法
        past_s = summary_service.daily_summaries(db, yesterday, yesterday, basis)[0]
        past_intake = past_s.intake_kcal if past_s.intake else 0.0
        past_gap = past_s.tdee - past_intake
        past_word = "盈余" if past_gap < 0 else "缺口"
        past_home = client.get("/", params={"date": yesterday.isoformat()}).text
        assert "净热量" not in past_home and "按目标吃完" not in past_home
        assert f"{fmt_num(abs(past_gap), 0)}<small>kcal</small>" in past_home
        assert past_word in past_home and f"总消耗 {past_s.tdee:.0f}" in past_home

        # 运动页今日能量平衡：缺口 / 盈余，不再有「按目标吃完」
        ex_html = client.get("/exercise").text
        assert "按目标吃完" not in ex_html and f"<span>{word}</span>" in ex_html
        assert f">{amount}</b>" in ex_html

        # 没设热量目标时也照常显示（缺口只看总消耗和已吃）
        settings_store.save(db, old_goals.model_copy(update={"kcal": None}))
        home_no_goal = client.get("/")
        ex_no_goal = client.get("/exercise")
        assert home_no_goal.status_code == 200 and "设了每日热量目标才能估算" not in home_no_goal.text
        assert f"{amount}<small>kcal</small>" in home_no_goal.text
        assert ex_no_goal.status_code == 200 and f"<span>{word}</span>" in ex_no_goal.text
    finally:
        db.rollback()
        w = db.get(Weight, today)
        if old_w_val is None:
            if w:
                db.delete(w)
        else:
            if w:
                w.weight_kg, w.source = old_w_val
            else:
                db.add(Weight(local_date=today, weight_kg=old_w_val[0], source=old_w_val[1]))
        db.commit()
        settings_store.save(db, old_goals)
        settings_store.save(db, old_profile)


# ---------- 3. 饮食页 / 首页相对日期标题 ----------

def test_relative_day_titles_on_diary_and_home(client):
    today = today_local()
    yesterday = today - timedelta(days=1)
    earlier = today - timedelta(days=3)

    assert day_title(today, today) == (f"{today.month} 月 {today.day} 日 · {weekday_cn(today)}", "今天")
    assert day_title(yesterday, today) == (f"{yesterday.month} 月 {yesterday.day} 日 · {weekday_cn(yesterday)}", "昨天")
    assert day_title(earlier, today) == (f"{earlier.year} 年 · {weekday_cn(earlier)}", f"{earlier.month} 月 {earlier.day} 日")

    for url_tpl in ("/diary?date={d}", "/?date={d}"):
        h_today = client.get(url_tpl.format(d=today.isoformat())).text
        assert f"{today.month} 月 {today.day} 日 · {weekday_cn(today)}" in h_today and "今天" in h_today

        h_yest = client.get(url_tpl.format(d=yesterday.isoformat())).text
        assert f"{yesterday.month} 月 {yesterday.day} 日 · {weekday_cn(yesterday)}" in h_yest
        assert re.search(r"<h1[^>]*>\s*昨天", h_yest)

        h_old = client.get(url_tpl.format(d=earlier.isoformat())).text
        assert f"{earlier.year} 年 · {weekday_cn(earlier)}" in h_old
        assert re.search(rf"<h1[^>]*>\s*{earlier.month} 月 {earlier.day} 日", h_old)


# ---------- 4. 体重 28 天每周趋势统一 & 「还差 / 已低于目标」 ----------

def test_weight_28d_weekly_trend_unified_and_goal_wording(client, db):
    today = today_local()
    old_goals = settings_store.load(db, Goals)
    saved_weights = [(w.local_date, w.weight_kg, w.source) for w in db.query(Weight).all()]
    try:
        db.query(Weight).delete()
        # 60 天前体重 95（故意拉大 90 天拟合斜率）；近 28 天内精确每周降 0.7 kg（每天 −0.1 kg）
        db.add(Weight(local_date=today - timedelta(days=60), weight_kg=95.0, source="manual"))
        for d, kg in ((21, 82.1), (14, 81.4), (7, 80.7), (0, 80.0)):
            db.add(Weight(local_date=today - timedelta(days=d), weight_kg=kg, source="manual"))
        db.commit()

        # 有减重目标（80.0 vs 目标 75.7 → 还差 4.3 kg）
        settings_store.save(db, old_goals.model_copy(update={"target_weight_kg": 75.7}))
        home = client.get("/", params={"range": "90"}).text
        weight_html = client.get("/weight", params={"range": "90"}).text
        assert "每周 −0.7 kg" in home
        assert "趋势每周" not in home
        assert "↓ 0.7 kg" in weight_html and "按近 28 天称重" in weight_html
        assert "还差 4.3 kg" in weight_html and "高 4.3 kg" not in weight_html

        # 体重低于目标（80.0 vs 目标 82.5 → 已低于目标 2.5 kg）
        settings_store.save(db, old_goals.model_copy(update={"target_weight_kg": 82.5}))
        below_html = client.get("/weight", params={"range": "90"}).text
        assert "已低于目标 2.5 kg" in below_html

        # 没有减重目标时：首页体重图副标题和体重页依然显示 28 天速度 −0.7 kg
        settings_store.save(db, old_goals.model_copy(update={
            "target_weight_kg": None, "target_date": None, "weekly_loss_kg": None,
        }))
        home_no_goal = client.get("/", params={"range": "90"}).text
        weight_no_goal = client.get("/weight", params={"range": "90"}).text
        assert "每周 −0.7 kg" in home_no_goal
        assert "↓ 0.7 kg" in weight_no_goal and "按近 28 天称重" in weight_no_goal
    finally:
        db.rollback()
        db.query(Weight).delete()
        for day_d, kg, src in saved_weights:
            db.add(Weight(local_date=day_d, weight_kg=kg, source=src))
        db.commit()
        settings_store.save(db, old_goals)


# ---------- 5. show_set_details 默认隐藏 RPE 与类型列，保留已有数据 ----------

def test_show_set_details_hides_columns_and_preserves_rpe_and_warmup(client, db):
    # 旧 JSON 缺 show_set_details 键时默认 False
    assert ExerciseSettings.model_validate_json('{"rep_seconds": 3.0}').show_set_details is False

    old_ex_settings = settings_store.load(db, ExerciseSettings)
    mv_bench = db.scalar(select(Movement).where(Movement.name == "哑铃平板卧推"))
    assert mv_bench is not None
    day = date(2024, 5, 10)
    created_id = None
    try:
        # 确认默认关闭
        settings_store.save(db, old_ex_settings.model_copy(update={"show_set_details": False}))
        entry_html = client.get("/exercise/workout/entry", params={"movement_id": mv_bench.id}).text
        assert "<th>RPE</th>" not in entry_html and "<th>类型</th>" not in entry_html

        day_item_html = client.get("/exercise/days/item", params={"movement_id": mv_bench.id}).text
        assert "<th>RPE</th>" not in day_item_html and "<th>类型</th>" not in day_item_html

        # 创建一次带 RPE=8 和热身组的训练
        resp = client.post("/exercise/workout", data={
            "date": day.isoformat(), "name": "007测试隐藏列保留", "duration": "30",
            "entry": ["e1"], "e1_movement": str(mv_bench.id), "e1_note": "",
            "e1_w": ["10", "20"], "e1_r": ["10", "8"],
            "e1_rpe": ["", "8"], "e1_kind": ["warmup", "work"],
        })
        assert resp.status_code == 303
        ex = db.scalars(select(Exercise).where(Exercise.name == "007测试隐藏列保留")).one()
        created_id = ex.id

        # 关闭状态下打开编辑页：没有 RPE / 类型表头，但隐藏 input 带着原值
        edit_html = client.get(f"/exercise/workout/{created_id}").text
        assert "<th>RPE</th>" not in edit_html and "<th>类型</th>" not in edit_html
        ek = re.search(r'<input type="hidden" name="entry" value="([^"]+)"', edit_html).group(1)
        assert f'type="hidden" name="{ek}_rpe" value="8"' in edit_html
        assert f'type="hidden" name="{ek}_kind" value="warmup"' in edit_html

        # 模拟用户在隐藏状态下原样提交表单（比如把第二组重量改成 22.5）
        rpe_vals = re.findall(rf'type="hidden" name="{re.escape(ek)}_rpe" value="([^"]*)"', edit_html)
        kind_vals = re.findall(rf'type="hidden" name="{re.escape(ek)}_kind" value="([^"]*)"', edit_html)
        assert rpe_vals == ["", "8"] and kind_vals == ["warmup", "work"]
        upd = client.post(f"/exercise/workout/{created_id}", data={
            "date": day.isoformat(), "name": "007测试隐藏列保留", "duration": "30",
            "entry": [ek], f"{ek}_movement": str(mv_bench.id), f"{ek}_note": "",
            f"{ek}_w": ["10", "22.5"], f"{ek}_r": ["10", "8"],
            f"{ek}_rpe": rpe_vals, f"{ek}_kind": kind_vals,
        })
        assert upd.status_code == 303
        db.expire_all()
        reloaded = db.get(Exercise, created_id)
        sets = reloaded.entries[0].sets
        assert [s.warmup for s in sets] == [True, False]
        assert [s.rpe for s in sets] == [None, 8.0]
        assert sets[1].weight_kg == 22.5

        # 通过设置页勾选打开 show_set_details
        settings_page = client.get("/settings").text
        assert "训练记录里显示 RPE 和组类型（热身 / 正式）" in settings_page
        saved_settings = client.post("/settings/exercise", data={
            "rep_seconds": str(old_ex_settings.rep_seconds),
            "rest_major": str(old_ex_settings.rest_major),
            "rest_compound": str(old_ex_settings.rest_compound),
            "rest_other": str(old_ex_settings.rest_other),
            "adjust_strength": "1" if old_ex_settings.adjust_strength else "",
            "show_set_details": "1",
        })
        assert saved_settings.status_code == 200 and "已保存" in saved_settings.text
        edit_shown = client.get(f"/exercise/workout/{created_id}").text
        assert "<th>RPE</th>" in edit_shown and "<th>类型</th>" in edit_shown
        day_item_shown = client.get("/exercise/days/item", params={"movement_id": mv_bench.id}).text
        assert "<th>RPE</th>" in day_item_shown and "<th>类型</th>" in day_item_shown
    finally:
        db.rollback()
        if created_id is not None:
            ex = db.get(Exercise, created_id)
            if ex:
                db.delete(ex)
                db.commit()
        settings_store.save(db, old_ex_settings)
