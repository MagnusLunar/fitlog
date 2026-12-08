"""任务 050：运动快速添加对齐、顶栏图标修复、周卡左右切周测试。"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.models import Exercise
from app.routers import exercise as exercise_router
from app.services import exercise as exercise_service
from app.timeutil import today_local, week_range

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_exercise_week_current_week_and_disabled_next(client, db, monkeypatch):
    """本周周卡：标题「本周」、整周日期标签、› disabled、本周空态、今天与未来柱点。"""
    db.query(Exercise).delete()
    db.commit()

    # 固定到周三（2026-12-09），确保有今天也有未来日
    fake_today = date(2026, 12, 9)
    monkeypatch.setattr(exercise_router, "today_local", lambda: fake_today)

    resp = client.get("/exercise/week")
    assert resp.status_code == 200
    html = resp.text
    assert 'id="mx-week"' in html
    assert "🔥 本周" in html
    assert "12/7 – 12/13" in html
    assert "本周还没有运动记录" in html
    assert 'data-prev-week="/exercise/week?start=2026-11-30"' in html
    assert "data-next-week=" not in html
    # 下一周按钮为 disabled + aria-disabled
    assert re.search(
        r'<button[^>]*class="mx-w-arrow"[^>]*disabled[^>]*aria-disabled="true"[^>]*aria-label="下一周"',
        html,
    )
    # 本周有今天高亮和未来空点（周四~周日 4 个）
    assert '<span class="is-t">今</span>' in html
    assert html.count('class="is-future"') == 4


def test_exercise_week_prev_and_earlier_isolation(client, db, monkeypatch):
    """上一周和更早的周：标题正确、汇总严格只算那一周、无未来点/今天高亮、只查该周范围。"""
    db.query(Exercise).delete()
    db.commit()

    fake_today = date(2026, 12, 9)  # 周三，本周 12/7 - 12/13
    this_monday = date(2026, 12, 7)
    last_monday = date(2026, 11, 30)
    earlier_monday = date(2026, 11, 23)
    monkeypatch.setattr(exercise_router, "today_local", lambda: fake_today)
    monkeypatch.setattr(exercise_service, "today_local", lambda: fake_today)

    # 在三周分别插入可区分热量值的记录
    exercise_service.add_manual(db, this_monday, "walk_brisk", 30, 111, "本周快走")
    exercise_service.add_manual(db, last_monday + timedelta(days=1), "run_8", 40, 222, "上周跑步")
    exercise_service.add_manual(db, last_monday + timedelta(days=4), "strength", 50, 333, "上周力量")
    exercise_service.add_manual(db, earlier_monday + timedelta(days=2), "cycle_leisure", 60, 444, "早周骑行")

    # 监听 list_between 参数，确保只查该周
    captured_ranges: list[tuple[date | None, date | None]] = []
    orig_list_between = exercise_service.list_between

    def spy_list_between(session, start=None, end=None):
        captured_ranges.append((start, end))
        return orig_list_between(session, start, end)

    monkeypatch.setattr(exercise_service, "list_between", spy_list_between)

    # 1. 上一周（直接传周一）
    r_prev = client.get(f"/exercise/week?start={last_monday.isoformat()}")
    assert r_prev.status_code == 200
    html_prev = r_prev.text
    assert "🔥 上周" in html_prev
    assert "11/30 – 12/6" in html_prev
    # 222 + 333 = 555 kcal，2 天 · 2 次
    assert "555" in html_prev
    assert "2 天 · 2 次" in html_prev
    assert "111" not in html_prev
    assert "444" not in html_prev
    assert 'class="mx-mix"' in html_prev
    # 过去的周无未来空点，无今天标记
    assert 'class="is-future"' not in html_prev
    assert '<span class="is-t">今</span>' not in html_prev
    # 下一周可点，指向本周一
    assert f'data-next-week="/exercise/week?start={this_monday.isoformat()}"' in html_prev
    assert re.search(
        rf'hx-get="/exercise/week\?start={this_monday.isoformat()}"[^>]*aria-label="下一周"',
        html_prev,
    )
    assert "disabled" not in html_prev
    assert captured_ranges[-1] == (last_monday, last_monday + timedelta(days=6))

    # 2. 更早的周：传周三（非周一）应归到 11/23 那周
    r_earlier = client.get(f"/exercise/week?start={(earlier_monday + timedelta(days=2)).isoformat()}")
    assert r_earlier.status_code == 200
    html_earlier = r_earlier.text
    assert "🔥 11/23 那周" in html_earlier
    assert "11/23 – 11/29" in html_earlier
    assert "444" in html_earlier
    assert "555" not in html_earlier
    assert captured_ranges[-1] == (earlier_monday, earlier_monday + timedelta(days=6))

    # 3. 无记录的更早周：空状态为「这周没有运动记录」
    empty_monday = earlier_monday - timedelta(days=7)
    r_empty = client.get(f"/exercise/week?start={empty_monday.isoformat()}")
    assert r_empty.status_code == 200
    assert "🔥 11/16 那周" in r_empty.text
    assert "这周没有运动记录" in r_empty.text
    assert "本周还没有运动记录" not in r_empty.text


def test_exercise_week_non_monday_and_future_clamped(client, db, monkeypatch):
    """start 传非周一日期按所在周周一处理；传未来日期按本周处理。"""
    fake_today = date(2026, 12, 9)  # 周三，本周 12/7 - 12/13
    monkeypatch.setattr(exercise_router, "today_local", lambda: fake_today)

    # 传本周五 -> 仍归到本周
    r_fri = client.get("/exercise/week?start=2026-12-11")
    assert r_fri.status_code == 200
    assert "🔥 本周" in r_fri.text
    assert "12/7 – 12/13" in r_fri.text
    assert "aria-disabled=\"true\"" in r_fri.text

    # 传未来两周 -> 按本周处理
    r_future = client.get("/exercise/week?start=2026-12-25")
    assert r_future.status_code == 200
    assert "🔥 本周" in r_future.text
    assert "12/7 – 12/13" in r_future.text
    assert "aria-disabled=\"true\"" in r_future.text

    # 传非法的 start 字符串 -> 兜底按本周处理
    r_bad = client.get("/exercise/week?start=not-a-date")
    assert r_bad.status_code == 200
    assert "🔥 本周" in r_bad.text


def test_exercise_top_icon_not_affected_by_manage_class(client):
    """顶栏训练日图标不带「管理」扩区类，两个「管理 ›」链接带；CSS 不再使用属性选择器误伤。"""
    resp = client.get("/exercise")
    assert resp.status_code == 200
    html = resp.text

    top_block = html.split('<header class="mx-top">')[1].split("</header>")[0]
    days_icon_m = re.search(r'<a[^>]*href="/exercise/days"[^>]*>', top_block)
    assert days_icon_m is not None
    assert "mx-ib" in days_icon_m.group(0)
    assert "mx-days-manage" not in days_icon_m.group(0)

    # 两个「管理 ›」链接都带 mx-days-manage
    manage_links = re.findall(r'<a[^>]*href="/exercise/days"[^>]*>管理 ›</a>', html)
    assert len(manage_links) == 2
    for link in manage_links:
        assert "mx-days-manage" in link

    # 本周卡已带上 #mx-week 与切周箭头
    assert 'id="mx-week"' in html
    assert 'aria-label="上一周"' in html
    assert 'aria-label="下一周"' in html

    # theme.css 不再用 a[href="/exercise/days"]
    css = (ROOT / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert 'a[href="/exercise/days"]' not in css
    assert "body.page-exercise a.mx-days-manage" in css
