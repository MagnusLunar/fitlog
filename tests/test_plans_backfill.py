"""任务 025 测试：小日历翻月修复 + 计划月历单日补填。"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import new_session
from app.models import Plan, PlanAlert, PlanCheckin, WaterLog
from app.services import plans as plan_service
from app.services import water as water_service
from app.settings_store import Goals
from app.timeutil import get_tz, to_local, today_local


@pytest.fixture(autouse=True)
def _clean_plans(client):
    """每条测试前清空计划和饮水数据，互不干扰。"""
    db = new_session()
    try:
        for model in (PlanAlert, PlanCheckin, Plan, WaterLog):
            for row in db.scalars(select(model)).all():
                db.delete(row)
        goals = settings_store.load(db, Goals)
        goals.water_ml = 2000.0
        settings_store.save(db, goals)
        db.commit()
    finally:
        db.close()
    yield


def _local(d: date, hour: int = 9, minute: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=get_tz())


# ---------------- 1. 打卡计划补填过去某天 ----------------

def test_count_plan_backfill_status_streak_cap_and_undo(client):
    """打卡计划补填过去某天：miss -> part -> ok，连续天数变化；做满不再加；− 删最后一条。"""
    today = today_local()
    d_minus2 = today - timedelta(days=2)
    d_minus1 = today - timedelta(days=1)

    db = new_session()
    try:
        plan = plan_service.create_plan(
            db,
            name="肩部康复",
            kind="count",
            times=["09:00", "20:00"],
            weekdays="1111111",
            now=_local(d_minus2, 8, 0),
        )
        plan_id = plan.id
        # 前天已经完成 2 次，昨天漏做（0 次）→ 当前连续天数为 0
        plan_service.check_on_day(db, plan, d_minus2)
        plan_service.check_on_day(db, plan, d_minus2)
        assert plan_service.streak_days(db, plan, today=today) == 0

        cal0 = plan_service.build_calendar(db, plan, month=d_minus1, today=today)
        cell0 = next(c for c in cal0["cells"] if not c["blank"] and c["day"] == d_minus1)
        assert cell0["status"] == "miss"
    finally:
        db.close()

    # 第 1 次 + 一次：miss -> part
    r1 = client.post(
        f"/plans/{plan_id}/day",
        data={"date": d_minus1.isoformat(), "op": "add"},
        headers={"HX-Request": "true"},
    )
    assert r1.status_code == 200
    assert "已完成" in r1.text and "1 / 2" in r1.text
    assert 'id="plans-cal"' in r1.text
    assert 'id="plans-list"' in r1.text
    assert 'id="plans-today"' not in r1.text  # 非今天不 OOB 刷新今天时间线

    db = new_session()
    try:
        p = plan_service.get_plan(db, plan_id)
        cal1 = plan_service.build_calendar(db, p, month=d_minus1, today=today)
        cell1 = next(c for c in cal1["cells"] if not c["blank"] and c["day"] == d_minus1)
        assert cell1["status"] == "part"
        assert cell1["value"] == "1/2"
        assert plan_service.streak_days(db, p, today=today) == 0
    finally:
        db.close()

    # 第 2 次 + 一次：part -> ok，连续天数变为 2（前天 + 昨天）
    r2 = client.post(
        f"/plans/{plan_id}/day",
        data={"date": d_minus1.isoformat(), "op": "add"},
        headers={"HX-Request": "true"},
    )
    assert r2.status_code == 200
    assert "2 / 2" in r2.text

    db = new_session()
    try:
        p = plan_service.get_plan(db, plan_id)
        cal2 = plan_service.build_calendar(db, p, month=d_minus1, today=today)
        cell2 = next(c for c in cal2["cells"] if not c["blank"] and c["day"] == d_minus1)
        assert cell2["status"] == "ok"
        assert plan_service.streak_days(db, p, today=today) == 2
        rows = plan_service.checkins_for_day(db, plan_id, d_minus1)
        assert len(rows) == 2
        second_id = rows[-1].id
    finally:
        db.close()

    # 做满后再 + 一次：不增加记录
    r3 = client.post(
        f"/plans/{plan_id}/day",
        data={"date": d_minus1.isoformat(), "op": "add"},
        headers={"HX-Request": "true"},
    )
    assert r3.status_code == 200
    db = new_session()
    try:
        assert len(plan_service.checkins_for_day(db, plan_id, d_minus1)) == 2
    finally:
        db.close()

    # − 一次：删掉那天最后一条（second_id 被删）
    r4 = client.post(
        f"/plans/{plan_id}/day",
        data={"date": d_minus1.isoformat(), "op": "undo"},
        headers={"HX-Request": "true"},
    )
    assert r4.status_code == 200
    assert "1 / 2" in r4.text
    db = new_session()
    try:
        rows_after = plan_service.checkins_for_day(db, plan_id, d_minus1)
        assert len(rows_after) == 1
        assert rows_after[0].id != second_id
    finally:
        db.close()


# ---------------- 2. 补填记录的 done_at 规则 ----------------

def test_backfill_done_at_with_and_without_times():
    """有时间点时落在第 k 个时间点；无时间点时是当天 12:00 本地。"""
    today = today_local()
    target_day = today - timedelta(days=1)

    db = new_session()
    try:
        p_timed = plan_service.create_plan(
            db,
            name="定时打卡",
            kind="count",
            times=["08:30", "19:45"],
            weekdays="1111111",
            now=_local(today - timedelta(days=5), 8, 0),
        )
        r1 = plan_service.check_on_day(db, p_timed, target_day)
        r2 = plan_service.check_on_day(db, p_timed, target_day)
        assert r1 is not None and r2 is not None
        t1 = to_local(r1.done_at)
        t2 = to_local(r2.done_at)
        assert (t1.date(), t1.hour, t1.minute) == (target_day, 8, 30)
        assert (t2.date(), t2.hour, t2.minute) == (target_day, 19, 45)

        p_anytime = plan_service.create_plan(
            db,
            name="不定时打卡",
            kind="count",
            times=[],
            daily_count=2,
            weekdays="1111111",
            now=_local(today - timedelta(days=5), 8, 0),
        )
        a1 = plan_service.check_on_day(db, p_anytime, target_day)
        assert a1 is not None
        ta1 = to_local(a1.done_at)
        assert (ta1.date(), ta1.hour, ta1.minute) == (target_day, 12, 0)
    finally:
        db.close()


# ---------------- 3. 饮水计划补填过去某天 ----------------

def test_water_plan_backfill_add_and_undo_floor_zero(client):
    """饮水计划补填过去某天：water_logs +amount_ml；− 不低于 0。"""
    today = today_local()
    past = today - timedelta(days=3)

    db = new_session()
    try:
        plan = plan_service.create_plan(
            db,
            name="饮水",
            emoji="💧",
            kind="water",
            times=["09:00", "15:00", "21:00"],
            amount_ml=350,
            weekdays="1111111",
            now=_local(today, 9, 0),  # 饮水计划不看创建日，3 天前也能补
        )
        plan_id = plan.id
    finally:
        db.close()

    # GET 小卡片：初始 0 / 2000 ml，− 禁用
    g = client.get(f"/plans/{plan_id}/day?date={past.isoformat()}")
    assert g.status_code == 200
    assert "0 / 2000 ml" in g.text
    assert "− 350 ml" in g.text
    assert "+ 350 ml" in g.text
    assert "和饮食页的饮水记录是同一份" in g.text

    # 加两次：700 ml
    r1 = client.post(f"/plans/{plan_id}/day", data={"date": past.isoformat(), "op": "add"})
    assert r1.status_code == 200
    r2 = client.post(f"/plans/{plan_id}/day", data={"date": past.isoformat(), "op": "add"})
    assert r2.status_code == 200
    assert "700 / 2000 ml" in r2.text

    db = new_session()
    try:
        assert water_service.get(db, past) == pytest.approx(700.0)
        assert water_service.total(db, past) == pytest.approx(700.0)
    finally:
        db.close()

    # 连减三次：不会低于 0
    for _ in range(3):
        ru = client.post(f"/plans/{plan_id}/day", data={"date": past.isoformat(), "op": "undo"})
        assert ru.status_code == 200
    db = new_session()
    try:
        assert water_service.get(db, past) == 0.0
    finally:
        db.close()


# ---------------- 4. 补填今天会 OOB 刷新今天时间线和页头 ----------------

def test_backfill_today_refreshes_today_timeline_and_header(client):
    today = today_local()
    db = new_session()
    try:
        plan = plan_service.create_plan(
            db,
            name="今日补填测试",
            kind="count",
            times=["10:00"],
            weekdays="1111111",
            now=_local(today, 8, 0),
        )
        plan_id = plan.id
    finally:
        db.close()

    resp = client.post(
        f"/plans/{plan_id}/day",
        data={"date": today.isoformat(), "op": "add"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert 'id="plans-today"' in resp.text
    assert 'id="plans-head-sub"' in resp.text
    assert "今天完成 1 / 1" in resp.text


# ---------------- 5. 非法请求返回 400 / 404 ----------------

def test_backfill_invalid_requests_return_400_or_404(client):
    today = today_local()
    tomorrow = today + timedelta(days=1)
    # 找一个过去 7 天内休息日：设该周几为 '0'，其余全为 '1'
    rest_day = today - timedelta(days=1)
    wd_chars = ["1"] * 7
    wd_chars[rest_day.weekday()] = "0"
    weekdays = "".join(wd_chars)
    created_day = today - timedelta(days=3)
    before_created = created_day - timedelta(days=1)

    db = new_session()
    try:
        plan = plan_service.create_plan(
            db,
            name="校验计划",
            kind="count",
            times=["12:00"],
            weekdays=weekdays,
            now=_local(created_day, 9, 0),
        )
        plan_id = plan.id
    finally:
        db.close()

    # 计划不存在 -> 404
    assert client.get(f"/plans/999999/day?date={today.isoformat()}").status_code == 404
    assert client.post("/plans/999999/day", data={"date": today.isoformat(), "op": "add"}).status_code == 404

    # 未来日期 -> 400
    assert client.get(f"/plans/{plan_id}/day?date={tomorrow.isoformat()}").status_code == 400
    assert client.post(f"/plans/{plan_id}/day", data={"date": tomorrow.isoformat(), "op": "add"}).status_code == 400

    # 打卡计划早于创建日 -> 400
    assert client.get(f"/plans/{plan_id}/day?date={before_created.isoformat()}").status_code == 400
    assert client.post(f"/plans/{plan_id}/day", data={"date": before_created.isoformat(), "op": "add"}).status_code == 400

    # 休息日 -> 400
    assert client.get(f"/plans/{plan_id}/day?date={rest_day.isoformat()}").status_code == 400
    assert client.post(f"/plans/{plan_id}/day", data={"date": rest_day.isoformat(), "op": "add"}).status_code == 400

    # 坏日期 -> 400
    for bad in ("", "not-a-date", "2026-02-30", "2026/12/01"):
        assert client.get(f"/plans/{plan_id}/day?date={bad}").status_code == 400
        assert client.post(f"/plans/{plan_id}/day", data={"date": bad, "op": "add"}).status_code == 400

    # 坏 op -> 400（找一个合法工作日）
    valid_day = created_day if created_day.weekday() != rest_day.weekday() else today - timedelta(days=2)
    assert client.post(f"/plans/{plan_id}/day", data={"date": valid_day.isoformat(), "op": "boom"}).status_code == 400
    assert client.post(f"/plans/{plan_id}/day", data={"date": valid_day.isoformat(), "op": ""}).status_code == 400


# ---------------- 6. 月历 HTML：可点与不可点格子区分 ----------------

def test_calendar_html_editable_buttons_vs_static_divs(client):
    """可点格子是 button 且带 hx-get；未来 / 休息 / 创建日前不是 button。"""
    # 用当月构造：确保至少能测到今天、创建日前、休息日、未来（如果今天不是月末）
    today = today_local()
    # 创建日设在当月第 2 天（如果今天是 1 号就用今天，并额外测上个月全为创建日前）
    if today.day >= 3:
        created_day = today.replace(day=today.day - 1)
        before_day = today.replace(day=today.day - 2)
        rest_day = today  # 让今天休息，前一天（created_day）可点
        wd = ["1"] * 7
        wd[rest_day.weekday()] = "0"
        weekdays = "".join(wd)
        editable_day = created_day
    else:
        created_day = today
        before_day = today - timedelta(days=1)
        rest_day = None
        weekdays = "1111111"
        editable_day = today

    db = new_session()
    try:
        plan = plan_service.create_plan(
            db,
            name="月历格子测试",
            kind="count",
            times=["20:00"],
            weekdays=weekdays,
            now=_local(created_day, 8, 0),
        )
        plan_id = plan.id
    finally:
        db.close()

    resp = client.get(f"/plans/calendar?plan={plan_id}&month={today.strftime('%Y-%m')}")
    assert resp.status_code == 200
    html = resp.text

    # 可点日期：应是 <button 且含 hx-get="/plans/{id}/day?date=..."
    expected_url = f'/plans/{plan_id}/day?date={editable_day.isoformat()}'
    assert expected_url in html
    assert re.search(
        rf'<button[^>]*hx-get="{re.escape(expected_url)}"',
        html,
    )

    # 创建日前：不应出现 hx-get
    if before_day.month == today.month:
        assert f'/plans/{plan_id}/day?date={before_day.isoformat()}' not in html
    else:
        prev_resp = client.get(f"/plans/calendar?plan={plan_id}&month={before_day.strftime('%Y-%m')}")
        assert prev_resp.status_code == 200
        assert f'/plans/{plan_id}/day?date={before_day.isoformat()}' not in prev_resp.text

    # 休息日：不应出现 hx-get
    if rest_day is not None:
        assert f'/plans/{plan_id}/day?date={rest_day.isoformat()}' not in html

    # 未来日期（如果本月还有明天）：不应出现 hx-get
    tomorrow = today + timedelta(days=1)
    if tomorrow.month == today.month:
        assert f'/plans/{plan_id}/day?date={tomorrow.isoformat()}' not in html


# ---------------- 7. datepicker 翻月修复静态检查 ----------------

def test_datepicker_nav_click_prevents_close():
    """datepicker.js 翻月点击分支必须阻止冒泡或忽略已移除目标，防止点 ‹ / › 关闭弹层。"""
    src = Path("app/static/js/datepicker.js").read_text(encoding="utf-8")
    m = re.search(r"function onPopClick\(evt\)\s*\{(?P<body>[^}]+)\}", src)
    assert m is not None
    body = m.group("body")
    has_stop_in_nav = "date-pop-nav" in body and "stopPropagation" in body
    has_is_connected = "isConnected" in src
    assert has_stop_in_nav or has_is_connected
