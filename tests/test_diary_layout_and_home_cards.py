"""任务 009：饮食页单列餐次 + 右侧固定面板、首页趋势区摘要小卡测试。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import new_session
from app.models import Exercise, MealEntry, Measurement, WaterLog, Weight
from app.timeutil import today_local


@pytest.fixture()
def db(app):
    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_diary_single_column_meals_and_sticky_side_panel(client):
    html = client.get("/diary").text
    assert 'class="diary-layout"' in html
    assert 'class="diary-meals"' in html
    assert 'class="diary-side"' in html
    assert 'class="diary-macros"' in html
    assert 'class="meal-grid"' not in html

    # 六个餐次按固定时间顺序依次出现
    meal_ids = [
        'id="meal-breakfast"',
        'id="meal-snack_am"',
        'id="meal-lunch"',
        'id="meal-snack"',
        'id="meal-dinner"',
        'id="meal-night"',
    ]
    positions = [html.index(mid) for mid in meal_ids]
    assert positions == sorted(positions)


def test_home_summary_cards_links_ranges_and_no_old_charts(client):
    html = client.get("/").text
    assert 'class="sum-grid"' in html
    assert 'class="chart-grid"' not in html
    assert 'data-chart="' not in html
    assert "charts.js" not in html

    # 7 张摘要卡及其去向链接
    grid = html.split('<div class="sum-grid">')[1].split('<p class="home-ai-line')[0]
    assert grid.count('class="card sum-card') == 7
    for href, label in (
        ('href="/weight"', "体重页 ›"),
        ('href="/reports"', "周期回顾 ›"),
        ('href="/balance"', "能量平衡 ›"),
        ('href="/exercise"', "运动页 ›"),
        ('href="/diary#diary-water"', "饮食页 ›"),
        ('href="/diary"', "饮食页 ›"),
        ('href="/weight#measurements"', "体重页 ›"),
    ):
        assert href in grid and label in grid, (href, label)

    # 范围参数切换「近 N 天」文案
    h7 = client.get("/", params={"range": "7"}).text
    h90 = client.get("/", params={"range": "90"}).text
    hall = client.get("/", params={"range": "all"}).text
    assert "近 7 天" in h7
    assert "近 90 天" in h90
    assert "全部" in hall


def test_home_summary_cards_handle_all_empty_data(client, db):
    """没有任何体重 / 饮食 / 运动 / 饮水 / 钠 / 围度数据时，7 张卡均显示「—」且不报错。"""
    today = today_local()
    cutoff = today - timedelta(days=40)

    # 临时清掉近 40 天数据，结束时完整恢复
    weights = [(w.local_date, w.weight_kg, w.source) for w in db.query(Weight).filter(Weight.local_date >= cutoff)]
    waters = [(w.local_date, w.ml) for w in db.query(WaterLog).filter(WaterLog.local_date >= cutoff)]
    measures = [(m.local_date, m.kind, m.value_cm)
                for m in db.query(Measurement).filter(Measurement.local_date >= cutoff)]
    meals = [(e.local_date, e.meal, e.food_id, e.food_name, e.grams, e.kcal, e.protein, e.fat, e.carbs,
              e.fiber, e.sugar, e.sodium_mg)
             for e in db.query(MealEntry).filter(MealEntry.local_date >= cutoff)]
    exercises = db.query(Exercise).filter(Exercise.local_date >= cutoff).all()
    ex_dates = [(e.id, e.local_date) for e in exercises]

    try:
        db.query(Weight).filter(Weight.local_date >= cutoff).delete()
        db.query(WaterLog).filter(WaterLog.local_date >= cutoff).delete()
        db.query(Measurement).filter(Measurement.local_date >= cutoff).delete()
        db.query(MealEntry).filter(MealEntry.local_date >= cutoff).delete()
        # 把近 40 天的运动临时移到很早的日期，避免删掉关联子表
        for e in exercises:
            e.local_date = today - timedelta(days=3000)
        db.commit()

        resp = client.get("/", params={"range": "30"})
        assert resp.status_code == 200
        grid = resp.text.split('<div class="sum-grid">')[1].split('<p class="home-ai-line')[0]
        assert grid.count('<div class="sum-val">—</div>') == 7
        assert '<svg class="mini-svg"' not in grid
    finally:
        db.rollback()
        for eid, orig_date in ex_dates:
            row = db.get(Exercise, eid)
            if row:
                row.local_date = orig_date
        for d, kg, src in weights:
            if not db.get(Weight, d):
                db.add(Weight(local_date=d, weight_kg=kg, source=src))
        for d, ml in waters:
            if not db.get(WaterLog, d):
                db.add(WaterLog(local_date=d, ml=ml))
        for d, kind, val in measures:
            db.add(Measurement(local_date=d, kind=kind, value_cm=val))
        for row in meals:
            db.add(MealEntry(local_date=row[0], meal=row[1], food_id=row[2], food_name=row[3], grams=row[4],
                             kcal=row[5], protein=row[6], fat=row[7], carbs=row[8],
                             fiber=row[9], sugar=row[10], sodium_mg=row[11]))
        db.commit()
