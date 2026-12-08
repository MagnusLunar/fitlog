"""阶段 4 端到端：体重记录与图表数据。"""

import json
import re
from datetime import timedelta

import pytest

from app.db import new_session
from app.models import Weight
from app.timeutil import md_text, today_local


def _save(client, day, kg, range_key="30"):
    return client.post("/weight", data={"date": day.isoformat(), "weight_kg": str(kg), "range": range_key})


def _chart(html):
    match = re.search(r'<script type="application/json" id="weight-chart-data">(.*?)</script>', html, re.S)
    return json.loads(match.group(1)) if match else None


def _row(day):
    with new_session() as db:
        return db.get(Weight, day)


def test_empty_state(client):
    html = client.get("/weight").text
    assert "还没有体重记录" in html and _chart(html) is None


def test_record_and_overwrite_same_day(client):
    today = today_local()
    first = _save(client, today, 80.4)
    assert f"已记录 {md_text(today)} 的体重：80.4 kg" in first.text
    second = _save(client, today, 80.1)
    # 值变了：不再出页内「已更新」，改成 HX-Trigger 撤销条
    assert "已更新" not in second.text
    trigger = json.loads(second.headers["HX-Trigger"])["fitlog:undo"]
    assert f"已把 {md_text(today)} 的体重从 80.4 改为 80.1" in trigger["message"]
    with new_session() as db:
        assert db.query(Weight).count() == 1
    assert _row(today).weight_kg == 80.1 and _row(today).source == "manual"


def test_validation(client):
    today = today_local()
    assert "不能记录未来的日期" in _save(client, today + timedelta(days=1), 80).text
    assert "体重不能小于" in _save(client, today, 5).text
    assert "体重必须是数字" in _save(client, today, "abc").text
    bad = client.post("/weight", data={"date": "", "weight_kg": "80", "range": "30"})
    assert "请选择日期" in bad.text
    assert 'value="abc"' in _save(client, today, "abc").text  # 保留输入
    assert _row(today).weight_kg == 80.1


def test_chart_shows_weigh_ins_trend_and_goal(client):
    today = today_local()
    client.post("/settings/goals", data={"target_weight_kg": "78", "protein_per_kg": "1.8"})
    # 过去 6 天：81.0, 80.8, （漏称）, 80.6, 80.5, 80.3，今天 80.1
    history = {6: 81.0, 5: 80.8, 3: 80.6, 2: 80.5, 1: 80.3}
    for days_ago, kg in history.items():
        _save(client, today - timedelta(days=days_ago), kg)
    html = client.get("/weight", params={"range": "30"}).text
    chart = _chart(html)
    # 选 30 天但只有 7 天的称重：横轴从第一次称重开始，不留空白
    assert chart["unit"] == "kg" and len(chart["labels"]) == 7
    assert chart["labels"][0] == (today - timedelta(days=6)).isoformat()
    assert chart["labels"][-1] == today.isoformat()
    raw, trend, goal = chart["series"]
    assert raw["label"] == "体重" and raw["points"] is True
    assert raw["data"][-1] == 80.1 and raw["data"][-5] is None      # 漏称的那天是空的
    assert raw["data"][0] == 81.0
    # 趋势线：只给首尾两次称重的位置各一个点，方向向下
    assert trend["label"] == "趋势" and trend["thin"] is True
    ends = [v for v in trend["data"] if v is not None]
    assert len(ends) == 2 and trend["data"][-7] == ends[0] and trend["data"][-1] == ends[1]
    assert ends[0] == pytest.approx(81.0, abs=0.1) and ends[1] == pytest.approx(80.1, abs=0.1)
    assert goal["label"] == "目标 78 kg" and set(goal["data"]) == {78} and goal["dash"] is True
    assert "7 日均值" not in html
    # 数字卡片：区间内变化 81.0 → 80.1、每周趋势、距目标（最近一次 80.1 − 78）
    assert "近 30 天变化" in html and "↓ 0.9 kg" in html and "6 次称重" in html
    assert "趋势（每周）" in html and re.search(r"↓ 0\.9\d kg", html)
    assert "距目标 78 kg" in html and "还差 2.1 kg" in html
    # 月历：今天默认选中，格子里是体重和较上一次称重的变化，下方是当天的记录
    assert f"{today.year} 年 {today.month} 月" in html and 'aria-current="date"' in html
    assert '<span class="cell-main">80.1 <small>kg</small></span>' in html and "较上次 ↓ 0.2 kg" in html
    assert "体重 <strong>80.1</strong> kg" in html and "手动" in html


def test_month_calendar_navigation_and_selected_day(client):
    today = today_local()
    prev_month = today.replace(day=1) - timedelta(days=1)
    old = (prev_month.replace(day=1) - timedelta(days=1)).replace(day=10)  # 两个月前的 10 号，避开近 6 天跨月落入上个月
    month = old.strftime("%Y-%m")
    saved = _save(client, old, 82.4)
    # 记录后月历跳到那一天，表单日期也跟着
    assert f"{old.year} 年 {old.month} 月" in saved.text and "回到本月" in saved.text
    assert "体重 <strong>82.4</strong> kg" in saved.text and f'name="date" value="{old.isoformat()}"' in saved.text
    body = client.get("/weight/body", params={"range": "90", "month": month}).text
    assert "<html" not in body and 'id="weight-body"' in body[:600] and "本月称重 1 次" in body
    empty = old.replace(day=11)
    picked = client.get("/weight/body", params={"month": month, "day": empty.isoformat()}).text
    assert "这天没有记录" in picked and f'name="date" value="{empty.isoformat()}"' in picked
    # 删除后停在原来的月份
    gone = client.post("/weight/delete", data={"date": old.isoformat(), "range": "90", "month": month, "day": old.isoformat()})
    assert f"已删除 {old.isoformat()}" in gone.text and f"{old.year} 年 {old.month} 月" in gone.text
    assert "本月还没有称重" in gone.text
    for params in ({"month": "bogus"}, {"month": "2999-01"}, {"day": "2999-01-01"}):
        assert f"{today.year} 年 {today.month} 月" in client.get("/weight", params=params).text


def test_trend_needs_three_weigh_ins(client):
    with new_session() as db:
        from app.services import dashboard as dash
        today = today_local()
        only_two = dash.weight_trend(db, today - timedelta(days=1), today, None)
        assert only_two.count == 2 and only_two.per_week is None and len(only_two.chart["series"]) == 1


def test_range_all_starts_at_first_record(client):
    today = today_local()
    _save(client, today - timedelta(days=200), 85)
    assert len(_chart(client.get("/weight", params={"range": "all"}).text)["labels"]) == 201
    ninety = _chart(client.get("/weight", params={"range": "90"}).text)
    assert len(ninety["labels"]) <= 90 and ninety["series"][0]["data"][0] is not None  # 从范围内第一次称重开始
    assert _chart(client.get("/weight", params={"range": "bogus"}).text)["labels"] == ninety["labels"]  # 无效值用默认


def test_delete(client):
    today = today_local()
    old = today - timedelta(days=200)
    resp = client.post("/weight/delete", data={"date": old.isoformat(), "range": "30"})
    assert f"已删除 {old.isoformat()}" in resp.text and _row(old) is None
    again = client.post("/weight/delete", data={"date": old.isoformat(), "range": "30"})
    assert "这条记录不存在" in again.text


def test_settings_prefills_latest_weight(client):
    """设置里"当前体重"默认取最新一次称重（任务 056 A9：不再用趋势值），并注明日期。"""
    from app.db import new_session
    from app.services import goal_plan

    with new_session() as db:
        current = goal_plan.latest_weigh_in(db)
    assert current.basis == "latest"
    html = client.get("/settings").text
    assert re.search(rf'name="current_weight_kg"[^>]*value="{current.kg:g}"', html, re.S)
    assert "默认取" in html and "的最新称重" in html
