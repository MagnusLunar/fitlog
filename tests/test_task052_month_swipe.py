"""任务 052 第 2 轮：三个月历（运动 / 体重 / 计划）左右滑动换月所需的地址属性。"""

from __future__ import annotations

import re
from pathlib import Path

from app.db import new_session
from app.models import Plan
from app.services import plans as plan_service
from app.timeutil import today_local

ROOT = Path(__file__).resolve().parent.parent


def _month_key(d):
    return d.strftime("%Y-%m")


def _prev_key(d):
    y, m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def test_exercise_month_swipe_attrs(client):
    today = today_local()
    html = client.get("/exercise").text
    assert "data-swipe-month" in html and 'data-swipe-target="#exercise-body"' in html
    assert f'data-swipe-prev="/exercise/body?month={_prev_key(today)}"' in html
    assert "data-swipe-next" not in html  # 本月：没有下月地址
    past = client.get(f"/exercise?month={_prev_key(today)}").text
    assert f'data-swipe-next="/exercise/body?month={_month_key(today)}"' in past


def test_weight_month_swipe_attrs(client):
    today = today_local()
    html = client.get("/weight").text
    assert 'id="weight-month"' in html and "data-swipe-month" in html
    assert 'data-swipe-target="#weight-body"' in html
    assert re.search(rf'data-swipe-prev="/weight/body\?range=\w+&amp;month={_prev_key(today)}"', html)
    assert "data-swipe-next" not in html
    past = client.get(f"/weight?month={_prev_key(today)}").text
    assert re.search(rf'data-swipe-next="/weight/body\?range=\w+&amp;month={_month_key(today)}"', past)


def test_plans_month_swipe_attrs(client):
    today = today_local()
    db = new_session()
    try:
        plan = plan_service.create_plan(db, name="滑动换月测试", kind="count", times=["20:00"], weekdays="1111111")
        pid = plan.id
    finally:
        db.close()
    try:
        html = client.get(f"/plans/calendar?plan={pid}&month={_month_key(today)}").text
        assert 'id="plans-cal"' in html and "data-swipe-month" in html
        assert 'data-swipe-target="#plans-cal"' in html
        assert f'data-swipe-prev="/plans/calendar?plan={pid}&amp;month={_prev_key(today)}"' in html
        assert "data-swipe-next" not in html
        past = client.get(f"/plans/calendar?plan={pid}&month={_prev_key(today)}").text
        assert f'data-swipe-next="/plans/calendar?plan={pid}&amp;month={_month_key(today)}"' in past
    finally:
        db = new_session()
        try:
            row = db.get(Plan, pid)
            if row is not None:
                db.delete(row)
                db.commit()
        finally:
            db.close()


def test_month_swipe_wired_into_week_swipe_handler():
    js = (ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    start = js.index("function initWeekSwipe()")
    block = js[start:start + 9000]
    assert "data-swipe-prev" in block and "data-swipe-next" in block
    assert "[data-swipe-month] .month-grid" in block and "isMobileWidth()" in block
    assert "scrollBy" in block  # 换月后恢复月历位置
