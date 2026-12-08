"""首页按日期查看上半部分 + 一周日期条（2026-11-18）。"""

from datetime import timedelta

from app.db import new_session
from app.timeutil import today_local


def test_home_today_has_week_strip(client):
    html = client.get("/").text
    assert 'class="week-strip"' in html and html.count('class="wd"') == 7
    assert "查看的是过去的日期" not in html
    assert 'aria-current="date"' in html
    assert '<a class="quick-btn" href="/diary">' in html


def test_home_past_day_shows_that_day(client):
    today = today_local()
    day = today - timedelta(days=1)
    html = client.get("/", params={"date": day.isoformat()}).text
    assert "查看的是过去的日期 · 回到今天" in html and "昨天" in html
    assert f'href="/diary?date={day.isoformat()}"' in html            # 记录饮食直接记到那一天
    assert f'href="/exercise?day={day.isoformat()}"' in html
    assert "截至目前" not in html                                     # 过去的日子是「全天」
    # 未来的日期按今天处理
    future = client.get("/", params={"date": (today + timedelta(days=3)).isoformat()}).text
    assert "查看的是过去的日期" not in future


def test_week_strip_status(client):
    from app.routers.dashboard import _week_strip
    from app.services import summary as summary_service

    today = today_local()
    with new_session() as db:
        basis = summary_service.energy_basis(db)
        strip = _week_strip(db, today, today, basis)
    assert len(strip) == 7 and sum(w["selected"] for w in strip) == 1 and sum(w["today"] for w in strip) == 1
    assert all(w["future"] == (w["day"] > today) for w in strip)
    assert all(w["status"] == "none" for w in strip if w["kcal"] is None)
