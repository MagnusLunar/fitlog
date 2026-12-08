"""首页仪表盘（趋势图、时间范围）、饮水记录、钠摄入。"""

from datetime import date, timedelta

import pytest

from app.timeutil import today_local


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_dashboard_sections_and_ranges(client):
    html = client.get("/").text
    for text in ("热量账本", "已摄入", "运动消耗", "缺口", "三大营养素", "饮水", "钠", "趋势", "围度"):
        assert text in html, text
    assert 'aria-current="true">30 天' in html                      # 默认范围
    for key in ("7", "90", "all", "bogus"):
        assert client.get("/", params={"range": key}).status_code == 200
    assert 'aria-current="true">7 天' in client.get("/", params={"range": "7"}).text


def test_water_is_logged_on_diary_and_shown_on_home(client, db):
    from app.models import WaterLog

    today = today_local()
    past = today - timedelta(days=3)
    try:
        client.post("/water", data={"total": "0"})
        home = client.get("/").text
        assert 'hx-post="/water"' not in home and "去记录" in home     # 首页只显示，不提供按钮
        assert 'hx-post="/water"' in client.get("/diary").text         # 在饮食页记录

        added = client.post("/water", data={"add": "300"})
        assert added.status_code == 200 and "<strong>300</strong> / 2000 ml" in added.text and "还差 1700 ml" in added.text
        client.post("/water", data={"add": "500"})
        db.expire_all()
        assert db.get(WaterLog, today).ml == 800
        home = client.get("/").text
        assert "800 <small>/ 2000 ml</small>" in home and 'href="/diary#diary-water"' in home and "还没有饮水记录" in home   # 首页同步；趋势摘要卡的日均不含进行中的今天（任务 056 A2），所以只记了今天时是「—」

        client.post("/water", data={"add": "200", "date": past.isoformat()})  # 补记过去某天，不影响今天
        db.expire_all()
        assert db.get(WaterLog, past).ml == 200 and db.get(WaterLog, today).ml == 800
        assert "<strong>200</strong>" in client.get("/diary", params={"date": past.isoformat()}).text

        client.post("/water", data={"add": "-2000"})                          # 减到 0 为止，不会变负
        db.expire_all()
        assert db.get(WaterLog, today) is None

        assert "饮水量" in client.post("/water", data={"total": "99999"}).text
        future = (today + timedelta(days=1)).isoformat()
        assert "不能记录未来的日期" in client.post("/water", data={"add": "200", "date": future}).text
        assert "已达到目标" in client.post("/water", data={"total": "2100"}).text
    finally:
        client.post("/water", data={"total": "0"})
        client.post("/water", data={"total": "0", "date": past.isoformat()})


def test_water_and_sodium_goals_saved(client, db):
    from app import settings_store
    from app.settings_store import Goals

    before = settings_store.load(db, Goals)
    try:
        resp = client.post("/settings/goals", data={"kcal": "2000", "water_ml": "2500", "sodium_mg": "1800"})
        assert resp.status_code == 200 and "已保存" in resp.text
        db.expire_all()
        goals = settings_store.load(db, Goals)
        assert goals.water_ml == 2500 and goals.sodium_mg == 1800
        assert "上限 1800 mg" in client.get("/").text
        assert "每日饮水目标" in client.post("/settings/goals", data={"water_ml": "5"}).text   # 低于下限：报错
    finally:
        settings_store.save(db, before)


def test_sodium_today_counts_only_known(db):
    from app.core.nutrition import Nutrition
    from app.models import Food
    from app.services import dashboard as dash
    from app.services import diary as diary_service
    from app.settings_store import Goals

    day = date(1991, 3, 3)
    salty = Food(name="钠测试-咸菜", name_norm="钠测试-咸菜", state="na", source="manual")
    salty.set_per100(Nutrition(kcal=30, protein=1, fat=0, carbs=5, sodium_mg=4000))
    unknown = Food(name="钠测试-未知", name_norm="钠测试-未知", state="na", source="manual")
    unknown.set_per100(Nutrition(kcal=100, protein=1, fat=1, carbs=20))
    db.add_all([salty, unknown])
    db.commit()
    try:
        diary_service.add_entry(db, day, "lunch", salty, 60)
        diary_service.add_entry(db, day, "lunch", unknown, 200)
        result = dash.sodium_today(db, day, Goals(sodium_mg=2000))
        assert result.mg == pytest.approx(2400) and (result.known, result.total) == (1, 2)
        assert result.over and result.percent == pytest.approx(120)
        assert dash.sodium_by_day(db, day, day) == {day: pytest.approx(2400)}
        empty = dash.sodium_today(db, day - timedelta(days=1), Goals())
        assert empty.mg is None and empty.total == 0 and not empty.over
    finally:
        for entry in diary_service.entries_for(db, day):
            db.delete(entry)
        db.delete(salty)
        db.delete(unknown)
        db.commit()


def test_weight_trend_and_exercise_grouping(db):
    from app.services import dashboard as dash
    from app.services import weight as weight_service
    from app.services.summary import DaySummary

    start = date(1992, 6, 1)
    try:
        for offset, kg in ((0, 90.0), (7, 89.3), (14, 88.6), (21, 87.9)):
            weight_service.set_weight(db, start + timedelta(days=offset), kg)
        trend = dash.weight_trend(db, start, start + timedelta(days=27), goal_kg=75)
        assert trend.count == 4 and trend.change == pytest.approx(-2.1)
        assert trend.per_week == pytest.approx(-0.7, abs=0.01)
        labels = [s["label"] for s in trend.chart["series"]]
        assert labels == ["体重", "趋势", "目标 75 kg"]
        assert trend.chart["series"][2]["inScale"] is False          # 目标离得远，不压扁纵轴
        near = dash.weight_trend(db, start, start + timedelta(days=27), goal_kg=87)
        assert near.chart["series"][2]["inScale"] is True
        assert dash.weight_trend(db, date(1980, 1, 1), date(1980, 1, 7), None).chart is None
    finally:
        for offset in (0, 7, 14, 21):
            weight_service.delete_weight(db, start + timedelta(days=offset))

    monday = date(2026, 11, 2)
    days = [DaySummary(day=monday + timedelta(days=i), intake=None, complete=False,
                       exercise_kcal=100.0 if i in (0, 1, 8) else 0.0, exercise_for_balance=0.0) for i in range(21)]
    title, chart = dash.exercise_chart(days)
    assert title == "每周运动消耗" and chart["series"][0]["data"] == [200, 100, None]
    assert chart["labels"][0] == "11/2 周"
    assert dash.exercise_chart(days[:7])[0] == "每日运动消耗"
    assert dash.exercise_chart(days[2:7]) == ("运动消耗", None)
