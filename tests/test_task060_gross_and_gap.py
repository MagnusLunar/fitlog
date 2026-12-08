"""任务 060：运动一律用原值（「扣除静息部分」停用）；首页第三行 / 运动页能量平衡改成缺口 = 总消耗 − 已吃。"""

from __future__ import annotations

import pytest

from app import settings_store
from app.db import new_session
from app.models import Exercise, MealEntry, Weight
from app.services import summary as summary_service
from app.settings_store import Profile
from app.templating import fmt_num
from app.timeutil import today_local


@pytest.fixture()
def gap_env(client):
    """固定资料和今天的体重，保证总消耗算得出来；结束后还原。"""
    today = today_local()
    with new_session() as db:
        old_profile = settings_store.load(db, Profile)
        old_weight = db.get(Weight, today)
        old_w_val = (old_weight.weight_kg, old_weight.source) if old_weight else None
        settings_store.save(db, Profile(sex="male", birth_year=1990, height_cm=175, activity="sedentary"))
        if old_weight:
            old_weight.weight_kg = 80.0
        else:
            db.add(Weight(local_date=today, weight_kg=80.0, source="manual"))
        db.commit()
    created: list[int] = []
    yield today, created
    with new_session() as db:
        for entry_id in created:
            row = db.get(MealEntry, entry_id)
            if row:
                db.delete(row)
        w = db.get(Weight, today)
        if old_w_val is None:
            if w:
                db.delete(w)
        elif w:
            w.weight_kg, w.source = old_w_val
        db.commit()
        settings_store.save(db, old_profile)


def _today_numbers(day):
    with new_session() as db:
        s = summary_service.daily_summaries(db, day, day, summary_service.energy_basis(db))[0]
        return s.tdee, (s.intake_kcal if s.intake else 0.0)


def _add_meal(day, kcal):
    with new_session() as db:
        entry = MealEntry(local_date=day, meal="dinner", food_id=None, food_name="任务060测试", grams=100, kcal=kcal)
        db.add(entry)
        db.commit()
        return entry.id


def test_home_today_gap_is_tdee_minus_eaten_without_sign(client, gap_env):
    today, _ = gap_env
    tdee, eaten = _today_numbers(today)
    assert tdee and tdee > eaten
    amount = fmt_num(tdee - eaten, 0)
    home = client.get("/").text
    assert f'<div class="b-mid num">{amount}<small>kcal</small>' in home          # 电脑小卡：没有正负号、没有警示色
    assert f'hm-val-num num">{amount}<span class="u">kcal</span>' in home         # 手机第三行
    assert f"总消耗 {tdee:.0f}" in home and f"总消耗 {tdee:.0f} − 已吃 {eaten:.0f}" in home
    assert "缺口" in home and "盈余" not in home
    assert f"−{amount}<small>kcal</small>" not in home and f"+{amount}<small>kcal</small>" not in home
    assert "按目标吃完" not in home and "净热量" not in home


def test_home_overeating_says_surplus_with_warn_class(client, gap_env):
    today, created = gap_env
    tdee, eaten = _today_numbers(today)
    created.append(_add_meal(today, (tdee - eaten) + 300))
    tdee, eaten = _today_numbers(today)
    over = fmt_num(eaten - tdee, 0)
    assert eaten > tdee
    home = client.get("/").text
    assert f'<div class="b-mid num warn-text">{over}<small>kcal</small>' in home   # 电脑
    assert f'hm-val-num num is-warn">{over}<span class="u">kcal</span>' in home    # 手机
    assert "盈余" in home and "缺口" not in home.replace("缺口 / 盈余", "")
    assert f"+{over}<small>kcal</small>" not in home


def test_home_past_day_uses_same_wording(client, gap_env):
    from datetime import timedelta

    today, _ = gap_env
    yesterday = today - timedelta(days=1)
    tdee, eaten = _today_numbers(yesterday)
    assert tdee
    home = client.get("/", params={"date": yesterday.isoformat()}).text
    word = "盈余" if eaten > tdee else "缺口"
    assert word in home and f"总消耗 {tdee:.0f} − 已吃 {eaten:.0f}" in home
    assert f"{fmt_num(abs(tdee - eaten), 0)}<small>kcal</small>" in home
    assert "净热量" not in home and "全天" not in home and "按目标吃完" not in home


def test_exercise_page_energy_card_shows_gap(client, gap_env):
    today, created = gap_env
    tdee, eaten = _today_numbers(today)
    html = client.get("/exercise").text
    assert "今日能量平衡" in html and "<span>缺口</span>" in html
    assert f">{fmt_num(tdee - eaten, 0)}</b>" in html
    assert "按目标吃完" not in html and "当天摄入还没记完" not in html
    created.append(_add_meal(today, (tdee - eaten) + 300))
    over_html = client.get("/exercise").text
    assert "<span>盈余</span>" in over_html and "warn-text" in over_html


def test_balance_page_notes_exercise_may_be_high(client):
    html = client.get("/balance").text
    assert "可能略高" in html


def test_settings_page_has_no_net_in_balance_checkbox(client):
    html = client.get("/settings").text
    assert "net_in_balance" not in html and "扣除静息部分" not in html
    assert "可能略高" in html                                   # 运动消耗参数 ⓘ 里的小字


def test_exercise_detail_has_no_net_kcal_line(client, gap_env):
    today, _ = gap_env
    resp = client.post("/exercise", data={"date": today.isoformat(), "activity": "badminton", "minutes": "60", "month": ""})
    try:
        assert "MET 5.5 ×" in resp.text                         # 计算明细照常显示
        assert "净消耗" not in resp.text and "扣除静息" not in resp.text
        with new_session() as db:
            row = db.query(Exercise).filter(Exercise.activity_key == "badminton").order_by(Exercise.id.desc()).first()
            assert row.kcal_net is not None                     # 照常计算存着备查
    finally:
        with new_session() as db:
            row = db.query(Exercise).filter(Exercise.activity_key == "badminton").order_by(Exercise.id.desc()).first()
            if row:
                db.delete(row)
                db.commit()
