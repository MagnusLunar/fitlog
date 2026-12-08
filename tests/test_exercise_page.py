"""运动页：按类别拆消耗、周期汇总、按天分组、每周消耗、加载更早。"""

import json
from datetime import date, timedelta

import pytest

from app.models import Exercise
from app.services import exercise as svc
from app.timeutil import today_local

def _undo_msg(resp):
    return json.loads(resp.headers["HX-Trigger"])["fitlog:undo"]["message"]


MONDAY = date(2026, 11, 9)   # 周一


def _manual(day, key, kcal, minutes=None):
    return Exercise(local_date=day, source="manual", activity_key=key, name=key or "手表", kcal=kcal,
                    duration_min=minutes, breakdown_json="{}")


def _opengym(day, kcal, strength, cardio, minutes=60):
    breakdown = {"strength": {"kcal": strength} if strength else None, "cardio": [{"kcal": c} for c in cardio]}
    return Exercise(local_date=day, source="opengym", name="训练", kcal=kcal, duration_min=minutes,
                    breakdown_json=json.dumps(breakdown))


def test_category_split():
    assert svc.kcal_by_category(_manual(MONDAY, "strength", 300)) == {"strength": 300}
    assert svc.kcal_by_category(_manual(MONDAY, "core", 80)) == {"core": 80}
    assert svc.kcal_by_category(_manual(MONDAY, "run_8", 500)) == {"cardio": 500}
    assert svc.kcal_by_category(_manual(MONDAY, "", 412)) == {"other": 412}        # 只填了手表的 kcal
    # openGym 训练按计算明细拆成力量和有氧，两者之和等于这条记录的总消耗
    split = svc.kcal_by_category(_opengym(MONDAY, 400, 300, [60, 40]))
    assert split == {"strength": pytest.approx(300), "cardio": pytest.approx(100)}
    assert svc.kcal_by_category(_opengym(MONDAY, 250, 0, [])) == {"strength": 250}  # 没有明细时都算力量


def test_totals_and_shares_by_kcal():
    rows = [
        _manual(MONDAY, "strength", 300, 60),
        _manual(MONDAY, "core", 100, 20),
        _opengym(MONDAY + timedelta(days=2), 400, 300, [100], 70),
        _manual(MONDAY + timedelta(days=3), "run_8", 200, None),      # 没填时长：计入消耗，不计入时长
        _manual(MONDAY - timedelta(days=1), "run_8", 999, 30),        # 范围之外
    ]
    t = svc.totals(rows, MONDAY, MONDAY + timedelta(days=6))
    assert (t.active_days, t.count, t.minutes, t.kcal) == (3, 4, 150, 1000)
    assert [(s.label, round(s.kcal), round(s.percent)) for s in t.shares] == [
        ("力量", 600, 60), ("有氧", 300, 30), ("核心", 100, 10)]             # 没有"其他"时不显示这一行
    assert sum(s.percent for s in t.shares) == pytest.approx(100)
    empty = svc.totals([], MONDAY, MONDAY)
    assert empty.count == 0 and empty.kcal == 0 and all(s.percent == 0 for s in empty.shares)
    with_other = svc.totals([_manual(MONDAY, "", 100)], MONDAY, MONDAY)
    assert [s.label for s in with_other.shares][-1] == "其他"


def test_group_by_day():
    rows = [_manual(MONDAY + timedelta(days=2), "run_8", 200, 30), _manual(MONDAY + timedelta(days=2), "core", 50, 10),
            _manual(MONDAY, "strength", 300, 60), _manual(MONDAY - timedelta(days=3), "walk", 120, 40)]
    groups = svc.group_by_day(rows)
    assert [(g.day, len(g.exercises), g.kcal, g.minutes) for g in groups] == [
        (MONDAY + timedelta(days=2), 2, 250, 40), (MONDAY, 1, 300, 60), (MONDAY - timedelta(days=3), 1, 120, 40)]


def test_daily_sums_last_two_weeks():
    rows = [_manual(MONDAY, "walk", 300), _manual(MONDAY, "walk", 50), _manual(MONDAY - timedelta(days=13), "walk", 80),
            _manual(MONDAY - timedelta(days=14), "walk", 999)]
    days = svc.recent_daily_kcal(rows, MONDAY, 14)
    assert len(days) == 14 and days[0] == (MONDAY - timedelta(days=13), 80) and days[-1] == (MONDAY, 350)
    assert sum(k for _, k in days) == 430                                  # 第 15 天前的不算
    chart = svc.daily_chart(days)
    assert chart["labels"][-1] == MONDAY.isoformat() and chart["series"][0]["data"][-1] == 350
    assert chart["series"][0]["data"][1] is None
    assert svc.daily_chart([(MONDAY, 0.0)]) is None


def test_page_shows_month_calendar_and_selected_day(client):
    today = today_local()
    old = (today.replace(day=1) - timedelta(days=1)).replace(day=10)      # 上个月 10 号
    for day, activity, minutes in ((today, "strength", "60"), (today, "run_8", "30"), (old, "core", "20")):
        added = client.post("/exercise", data={"date": day.isoformat(), "activity": activity, "minutes": minutes})
        assert f'day={day.isoformat()}' in added.text and "已添加" in _undo_msg(added)     # 添加后月历跳到那一天
    html = client.get("/exercise").text
    assert "本周" in html and "近 4 周" in html and "每日运动消耗" in html and "每周运动消耗" not in html
    assert 'id="exercise-daily-data"' in html and "最近 14 天" in html and "运动天数" in html and "总消耗" in html
    # 月历：本月每天一格，今天默认选中，下方是今天的记录
    assert f"{today.year} 年 {today.month} 月" in html and html.count('role="gridcell"') in (28, 35, 42)
    assert 'aria-current="date"' in html and f"{today.month} 月 {today.day} 日" in html and "· 今天" in html
    assert "力量训练" in html and "计算明细" in html
    assert f"/exercise/body?month={old.strftime('%Y-%m')}" in html                  # 翻到上个月
    # 上个月：自动选中当月最后一个有记录的日子
    previous = client.get("/exercise/body", params={"month": old.strftime("%Y-%m")}).text
    assert 'id="exercise-body"' in previous[:600] and "<html" not in previous
    assert f"{old.year} 年 {old.month} 月" in previous and "回到本月" in previous
    assert f'name="date" value="' in previous and "核心训练" in previous
    # 点没有记录的日子
    empty_day = old.replace(day=11)
    picked = client.get("/exercise/body", params={"month": old.strftime("%Y-%m"), "day": empty_day.isoformat()}).text
    assert "这天没有运动记录" in picked and f'name="date" value="{empty_day.isoformat()}"' in picked
    # 无效参数、未来的月份都退回本月
    for params in ({"month": "bogus"}, {"month": "2999-01"}, {"day": "2999-01-01"}):
        assert f"{today.year} 年 {today.month} 月" in client.get("/exercise", params=params).text


def test_month_helpers():
    from app.timeutil import month_nav, parse_month

    assert parse_month("2026-11") == date(2026, 11, 1) and parse_month("x") is None and parse_month("2026-13") is None
    nav = month_nav(date(2026, 11, 20), date(2026, 11, 16))
    assert (nav.key, nav.prev, nav.next) == ("2026-11", "2026-10", None)
    assert nav.weeks[0][0] == date(2026, 10, 26) and nav.weeks[-1][-1] == date(2026, 12, 6)   # 整周，周一开头
    earlier = month_nav(date(2026, 9, 1), date(2026, 11, 16))
    assert (earlier.prev, earlier.next, earlier.start, earlier.end) == ("2026-08", "2026-10", date(2026, 9, 1), date(2026, 9, 30))
    assert month_nav(date(2027, 5, 1), date(2026, 11, 16)).key == "2026-11"                    # 不看未来的月份


def test_quick_add_modal_and_today_empty_card(client):
    from app.db import new_session
    today = today_local()
    # 先清掉今天的运动记录，验证「今天」空卡片
    with new_session() as db:
        db.query(Exercise).filter(Exercise.local_date == today).delete()
        db.commit()

    html = client.get("/exercise").text
    assert 'id="quick-add"' not in html
    assert '<dialog id="quick-add-dialog"' in html
    assert 'data-quick-panel="single"' in html and 'data-quick-panel="day"' in html
    assert 'data-open="true"' not in html
    assert "今天还没有运动记录" in html and "记录训练" in html and 'data-open-quick-modal' in html
    assert "这天没有运动记录" in html and "可以在下面添加" not in html

    # 单项运动校验失败：弹窗自动保持打开、停在 single 标签、保留输入
    bad = client.post("/exercise", data={
        "date": today.isoformat(), "activity": "yoga", "minutes": "5000", "name": "拉伸", "month": "",
    }).text
    assert 'id="quick-add-dialog"' in bad and 'data-open="true"' in bad
    assert 'data-quick-tab="single" aria-selected="true"' in bad
    assert "时长不能大于" in bad and 'value="5000"' in bad and 'value="拉伸"' in bad

    # 训练日校验失败：弹窗自动保持打开、停在 day 标签、保留输入
    bad_day = client.post("/exercise/quick-day", data={
        "date": today.isoformat(), "training_day": "", "duration": "45", "name": "临时名", "month": "",
    }).text
    assert 'id="quick-add-dialog"' in bad_day and 'data-open="true"' in bad_day
    assert 'data-quick-tab="day" aria-selected="true"' in bad_day
    assert "请选择训练日" in bad_day

    # 正常添加成功后：弹窗不带 data-open（关闭）
    ok_resp = client.post("/exercise", data={
        "date": today.isoformat(), "activity": "yoga", "minutes": "30", "month": "",
    })
    ok = ok_resp.text
    assert "已添加 瑜伽" in _undo_msg(ok_resp) and 'data-open="true"' not in ok
    with new_session() as db:
        db.query(Exercise).filter(Exercise.local_date == today, Exercise.activity_key == "yoga").delete()
        db.commit()


def test_quick_open_flag_is_server_side_and_consumed_by_js(client):
    """任务 052：/exercise?quick=1 仍输出 data-open；前端自动打开后必须摘掉标记，局部刷新不再重复弹出。"""
    from pathlib import Path

    html = client.get("/exercise", params={"quick": "1"}).text
    assert 'id="quick-add-dialog"' in html and 'data-open="true"' in html
    assert 'data-open="true"' not in client.get("/exercise").text

    js = Path("app/static/js/app.js").read_text(encoding="utf-8")
    start = js.index("function openAutoDialogs()")
    body = js[start:start + 900]
    assert 'removeAttribute("data-open")' in body
    assert "autoOpenedDialogs" in body
