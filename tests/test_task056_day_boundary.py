"""任务 056：一天的分界时间、过夜后自动刷新、统计口径和若干 bug 修复。

用 timeutil.set_now_override 固定「现在」模拟凌晨；每条测试结束后把分界小时恢复成 0、清掉固定时间。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import settings_store, timeutil
from app.db import new_session
from app.models import AIReport, Food, MealEntry, Plan, PlanAlert, PlanCheckin, WaterLog
from app.services import dashboard as dash
from app.services import diary as diary_service
from app.services import plans as plan_service
from app.services import reports as report_service
from app.services import review as review_service
from app.services import summary as summary_service
from app.settings_store import DaySettings, Goals
from app.templating import fmt_num
from app.timeutil import get_tz


def _local(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=get_tz())


def _set_hour(hour: int) -> None:
    with new_session() as db:
        settings_store.save(db, DaySettings(day_start_hour=hour))


def _freeze(dt: datetime | None) -> None:
    timeutil.set_now_override(dt)


@pytest.fixture(autouse=True)
def _reset(client):
    """每条测试前后：分界小时 0、真实时间、清掉计划 / 饮水 / 饮食 / AI 总结。"""

    def wipe():
        timeutil.set_now_override(None)
        with new_session() as s:
            for model in (PlanAlert, PlanCheckin, Plan, WaterLog, AIReport, MealEntry):
                for row in s.scalars(select(model)).all():
                    s.delete(row)
            s.commit()
            settings_store.save(s, DaySettings(day_start_hour=0))

    wipe()
    yield
    wipe()


@pytest.fixture()
def db(app):
    session = new_session()
    yield session
    session.rollback()
    session.close()


def _food(db, name="056食物", kcal=61.0, sodium=None) -> Food:
    food = Food(name=name, name_norm=name, state="na", source="manual", kcal=kcal, protein=1.0, fat=1.0,
                carbs=1.0, sodium_mg=sodium)
    db.add(food)
    db.commit()
    return food


# ---------------- 1. 分界小时为 0：和原来完全一样 ----------------

def test_hour_zero_matches_natural_day(client):
    _freeze(_local(2026, 12, 8, 1, 30))
    assert timeutil.day_start_hour() == 0
    assert timeutil.today_local() == date(2026, 12, 8)
    assert timeutil.now_local().hour == 1                      # now_local 始终是真实时间
    # 06:00 UTC = 14:00 上海；17:00 UTC（12-07）= 01:00 上海（12-08）
    assert timeutil.local_date_of(datetime(2026, 12, 7, 17, 0)) == date(2026, 12, 8)
    assert timeutil.logical_minutes(0, 30) == 30 and timeutil.logical_minutes(23, 59) == 23 * 60 + 59
    assert timeutil.hhmm_logical_minutes("00:30") < timeutil.hhmm_logical_minutes("20:00")
    assert plan_service.slot_datetime(date(2026, 12, 8), "00:30") == _local(2026, 12, 8, 0, 30)
    assert client.get("/today").json() == {"today": "2026-12-08"}
    assert timeutil.day_start_hour() == 0 and timeutil.logical_day_end(date(2026, 12, 8)) == _local(2026, 12, 9)
    assert "data-day-hint" not in client.get("/").text


# ---------------- 2. 分界 4 点：凌晨算前一天 ----------------

def test_today_is_previous_day_before_boundary(client):
    _set_hour(4)
    _freeze(_local(2026, 12, 8, 1, 30))
    assert timeutil.today_local() == date(2026, 12, 7)
    assert timeutil.now_local().date() == date(2026, 12, 8)    # 真实时间不变
    assert client.get("/today").json() == {"today": "2026-12-07"}
    # 打卡时间在 03:59 属于前一天，04:00 起算新的一天
    assert timeutil.local_date_of(datetime(2026, 12, 7, 19, 59)) == date(2026, 12, 7)   # 03:59 上海
    assert timeutil.local_date_of(datetime(2026, 12, 7, 20, 0)) == date(2026, 12, 8)    # 04:00 上海
    _freeze(_local(2026, 12, 8, 4, 0))
    assert timeutil.today_local() == date(2026, 12, 8)
    assert client.get("/today").json() == {"today": "2026-12-08"}


def test_setting_saved_takes_effect_immediately_and_validates(client):
    _freeze(_local(2026, 12, 8, 2, 0))
    assert timeutil.today_local() == date(2026, 12, 8)
    assert client.post("/settings/day-start", data={"hour": "5"}).json()["today"] == "2026-12-07"
    assert timeutil.today_local() == date(2026, 12, 7)
    assert client.post("/settings/day-start", data={"hour": "7"}).status_code == 400
    assert client.post("/settings/day-start", data={"hour": "-1"}).status_code == 400
    assert client.post("/settings/day-start", data={"hour": "x"}).status_code == 400
    html = client.get("/settings").text
    assert "data-day-start" in html and "一天从几点开始" in html and "凌晨在这个时间之前记的，都算前一天" in html
    assert re.search(r'<option value="5" selected>5:00</option>', html) and "0:00（默认）" in html
    with new_session() as s:
        assert settings_store.load(s, DaySettings).day_start_hour == 5
    with pytest.raises(settings_store.ValidationError):
        DaySettings(day_start_hour=9)


def test_records_land_on_previous_day_before_boundary(client, db):
    _set_hour(4)
    _freeze(_local(2026, 12, 8, 1, 30))
    prev = date(2026, 12, 7)
    food = _food(db)
    resp = client.post("/diary/recent-add", data={"food_id": str(food.id), "grams": "100"})
    assert resp.json()["date"] == prev.isoformat()
    assert db.scalars(select(MealEntry)).one().local_date == prev
    client.post("/water", data={"add": "250"})
    assert db.get(WaterLog, prev).ml == 250 and db.get(WaterLog, date(2026, 12, 8)) is None
    # 凌晨看首页 / 饮食页：当天是前一天，并有「凌晨 · 算 12/7」小标签
    for path in ("/", "/diary"):
        html = client.get(path).text
        assert f'data-ctx-date="{prev.isoformat()}"' in html
        assert "凌晨 · 算 12/7" in html and 'data-today="2026-12-07"' in html
    # 过了分界时间就没有标签了
    _freeze(_local(2026, 12, 8, 4, 30))
    assert "data-day-hint" not in client.get("/").text
    # 分界为 0 时即使在凌晨也没有标签
    _set_hour(0)
    _freeze(_local(2026, 12, 8, 1, 30))
    assert "data-day-hint" not in client.get("/diary").text


def test_plan_checkin_and_tap_land_on_previous_day(client, db):
    _set_hour(4)
    now = _local(2026, 12, 8, 1, 30)
    plan = plan_service.create_plan(db, name="拉伸", kind="count", times=["21:00"], now=_local(2026, 12, 1, 9, 0))
    row = plan_service.check(db, plan, now=now)
    assert row.local_date == date(2026, 12, 7)
    _freeze(now)
    wp = plan_service.create_plan(db, name="喝水", kind="water", times=["09:00"], amount_ml=300,
                                  now=_local(2026, 12, 1, 9, 0))
    assert client.post(f"/plans/{wp.id}/tap").status_code == 204
    assert db.get(WaterLog, date(2026, 12, 7)).ml == 300


# ---------------- 3. 计划时刻的「逻辑时钟」比较 ----------------

def test_logical_clock_comparisons():
    _set_hour(4)
    at_0130 = _local(2026, 12, 8, 1, 30)
    assert timeutil.logical_minutes_of(at_0130) == 25 * 60 + 30
    assert plan_service.slot_not_after("20:00", at_0130)        # 前一天 20:00 已过
    assert plan_service.slot_not_after("00:30", at_0130)        # 00:30 算这一天的 24:30，也已过
    assert plan_service.slot_is_after("02:00", at_0130)         # 02:00 = 26:00，还没到
    assert plan_service.slot_is_after("04:00", at_0130) is False   # 04:00 是新一天的开头，逻辑上早于 25:30
    assert timeutil.hhmm_logical_minutes("00:30") > timeutil.hhmm_logical_minutes("20:00")
    assert timeutil.hhmm_logical_minutes("04:00") < timeutil.hhmm_logical_minutes("20:00")
    # 逻辑日 12-07 的 00:30 是真实时间 12-08 00:30
    assert plan_service.slot_datetime(date(2026, 12, 7), "00:30") == _local(2026, 12, 8, 0, 30)
    assert plan_service.slot_datetime(date(2026, 12, 7), "04:00") == _local(2026, 12, 7, 4, 0)


def test_plan_time_list_sorted_by_logical_clock(db):
    plan = plan_service.create_plan(db, name="睡前", kind="count", times=["00:30", "08:00", "20:00"],
                                    now=_local(2026, 12, 1, 9, 0))
    assert plan.time_list == ["00:30", "08:00", "20:00"]        # 分界 0：保持存的顺序
    _set_hour(4)
    assert plan.time_list == ["08:00", "20:00", "00:30"]        # 00:30 排到这一天末尾


def test_today_view_orders_and_marks_now_line(db):
    _set_hour(4)
    now = _local(2026, 12, 8, 1, 30)
    plan_service.create_plan(db, name="拉伸", kind="count", times=["08:00", "20:00", "00:30", "02:00"],
                             now=_local(2026, 12, 1, 9, 0))
    view = plan_service.build_today_view(db, now=now)
    assert view["today"] == date(2026, 12, 7)
    assert view["now_hhmm"] == "01:30"                          # 显示的是真实时刻
    rows = view["timeline_rows"]
    order = [r.slot for r in rows]
    assert order == ["08:00", "20:00", "00:30", "01:30", "02:00"]
    by_slot = {r.slot: r for r in rows if r.row_type == "slot_count"}
    assert by_slot["20:00"].is_past and by_slot["00:30"].is_past
    assert by_slot["02:00"].is_future and by_slot["08:00"].is_past


def test_home_strip_next_slot_and_due(db):
    _set_hour(4)
    now = _local(2026, 12, 8, 1, 30)
    plan_service.create_plan(db, name="睡前拉伸", kind="count", times=["00:30"], now=_local(2026, 12, 1, 9, 0))
    plan_service.create_plan(db, name="喝水", kind="water", times=["20:00", "02:00"], amount_ml=300,
                             now=_local(2026, 12, 1, 9, 0))
    strip = plan_service.build_home_strip(db, date(2026, 12, 7), True, now=now)
    pills = {p["plan"].name: p for p in strip["pills"]}
    assert pills["睡前拉伸"]["mobile_badge"] == "due"           # 00:30 已过且没做
    assert pills["喝水"]["next_slot"] == "02:00"                # 下一个时刻是 02:00（20:00 已过）


def test_water_pending_counts_past_slots(db):
    _set_hour(4)
    now = _local(2026, 12, 8, 1, 30)
    plan = plan_service.create_plan(db, name="喝水", kind="water", times=["09:00", "20:00", "02:00"],
                                    amount_ml=300, now=_local(2026, 12, 1, 9, 0))
    states = plan_service.water_slot_states(db, plan, date(2026, 12, 7), now=now, total_ml=0.0, goal=2000.0)
    by = {s.slot: s.state for s in states}
    assert by["02:00"] == "wait" and by["09:00"] != "wait" and by["20:00"] != "wait"
    assert [s.slot for s in states] == ["09:00", "20:00", "02:00"]


def test_claim_due_uses_logical_day(db):
    _set_hour(4)
    plan = plan_service.create_plan(db, name="睡前拉伸", kind="count", times=["01:25"],
                                    now=_local(2026, 12, 1, 9, 0))
    items = plan_service.claim_due(db, _local(2026, 12, 8, 1, 35))
    assert len(items) == 1 and items[0]["tag"] == f"plan-{plan.id}-2026-12-07-01:25"
    assert db.scalars(select(PlanAlert)).one().local_date == date(2026, 12, 7)
    # 同一时刻再认领不会重复（唯一约束按逻辑日）
    assert plan_service.claim_due(db, _local(2026, 12, 8, 1, 36)) == []


def test_native_bridge_schedule_and_snooze_end(db):
    from app import native_bridge

    _set_hour(4)
    plan = plan_service.create_plan(db, name="睡前拉伸", kind="count", times=["08:00", "02:00"],
                                    now=_local(2026, 12, 1, 9, 0))
    entries = json.loads(native_bridge.schedule_json(days=2, now=_local(2026, 12, 8, 1, 30)))
    by = [(e["local_date"], e["slot"]) for e in entries if e["plan_id"] == plan.id]
    # 按时间先后：逻辑日 12-07 的 02:00（真实 12-08 02:00）、逻辑日 12-08 的 08:00、
    # 逻辑日 12-08 的 02:00（真实 12-09 02:00）、逻辑日 12-09 的 08:00（都在 2 天范围内，各一次）
    assert by == [("2026-12-07", "02:00"), ("2026-12-08", "08:00"), ("2026-12-08", "02:00"), ("2026-12-09", "08:00")]
    assert len(by) == len(set(by))                              # 不重复排
    first = entries[0]
    assert first["at_ms"] == int(_local(2026, 12, 8, 2, 0).timestamp() * 1000)
    assert first["day_end_ms"] == int(_local(2026, 12, 8, 4, 0).timestamp() * 1000)
    # 到点认领 / 按钮：日期按逻辑日
    due = json.loads(native_bridge.due_json(now=_local(2026, 12, 8, 2, 5)))
    assert [d["local_date"] for d in due] == ["2026-12-07"] and due[0]["day_end_ms"] == first["day_end_ms"]
    res = json.loads(native_bridge.action_json("count", plan.id, "02:00", "2026-12-07", now=_local(2026, 12, 8, 2, 6)))
    assert res["ok"] is True
    with new_session() as s:
        assert s.scalars(select(PlanCheckin)).one().local_date == date(2026, 12, 7)
    expired = json.loads(native_bridge.action_json("count", plan.id, "02:00", "2026-12-06", now=_local(2026, 12, 8, 2, 6)))
    assert expired["ok"] is False and "过期" in expired["error"]
    assert native_bridge.snooze_check_json(plan.id, "02:00", "2026-12-06", now=_local(2026, 12, 8, 2, 40)) == "null"


def test_native_day_end_midnight_when_hour_zero(db):
    from app import native_bridge

    plan_service.create_plan(db, name="拉伸", kind="count", times=["08:00"], now=_local(2026, 12, 1, 9, 0))
    entries = json.loads(native_bridge.schedule_json(days=1, now=_local(2026, 12, 8, 1, 30)))
    assert entries[0]["local_date"] == "2026-12-08"
    assert entries[0]["day_end_ms"] == int(_local(2026, 12, 9, 0, 0).timestamp() * 1000)


# ---------------- 4. A1：/today ----------------

def test_today_endpoint_requires_login(anon_client):
    assert anon_client.get("/today").status_code in (303, 401)


def test_page_has_day_check_script_and_dirty_hooks(client):
    js = client.get("/static/js/app.js").text
    assert 'fetch("/today"' in js and "fitlogCheckDay" in js and 'data-dirty' in js
    for evt in ("visibilitychange", "pageshow", '"focus"'):
        assert evt in js
    assert "/exercise/workout/" in js and "已经是新的一天" in js


# ---------------- 5. 统计口径（A2 / A3） ----------------

def _stats_setup(db):
    """2030-01-04 ~ 01-10：01-04 / 01-05 完整记录日，01-06 不完整，01-10 是进行中的今天。"""
    today = date(2030, 1, 10)
    _freeze(_local(2030, 1, 10, 12, 0))
    goals = settings_store.load(db, Goals)
    settings_store.save(db, goals.model_copy(update={"complete_day_min_kcal": 800.0, "sodium_mg": 2000.0}))
    salty = _food(db, "056咸", kcal=1000.0, sodium=3000.0)      # 每 100g 3000 mg
    mild = _food(db, "056淡", kcal=1000.0, sodium=500.0)
    light = _food(db, "056少", kcal=100.0, sodium=100.0)
    diary_service.add_entry(db, date(2030, 1, 4), "lunch", salty, 100.0)    # 完整，钠 3000 超标
    diary_service.add_entry(db, date(2030, 1, 5), "lunch", mild, 100.0)     # 完整，钠 500 达标
    diary_service.add_entry(db, date(2030, 1, 6), "lunch", light, 100.0)    # 不完整（100 kcal），钠 100
    diary_service.add_entry(db, today, "lunch", salty, 100.0)               # 今天：完整但进行中
    for day, ml in ((date(2030, 1, 4), 1000.0), (date(2030, 1, 5), 2000.0), (today, 3000.0)):
        db.add(WaterLog(local_date=day, ml=ml))
    db.commit()
    return today


class _W:
    chart = None


class _P:
    exercise_count = 0


def test_water_and_sodium_avg_exclude_today_and_incomplete_days(db):
    today = _stats_setup(db)
    start = date(2030, 1, 4)
    basis = summary_service.energy_basis(db)
    days = summary_service.daily_summaries(db, start, today, basis)
    assert [d.in_progress for d in days][-1] is True
    t = dash.trend_summary(db, days, start, today, basis.goals, _P(), _W(), {"kcal": 0})
    assert t["water_avg"] == 1500 and t["water_days"] == 2      # (1000 + 2000) / 2，不含今天的 3000
    assert t["sodium_avg"] == 1750 and t["sodium_days"] == 2    # (3000 + 500) / 2：不含不完整的 01-06 和今天


def test_sodium_adherence_only_counts_complete_days(db):
    today = _stats_setup(db)
    start = date(2030, 1, 4)
    basis = summary_service.energy_basis(db)
    days = summary_service.daily_summaries(db, start, today, basis)
    sodium = dash.sodium_by_day(db, start, today)
    rows = {a.key: a for a in review_service.adherence(days, basis.goals, {}, sodium)}
    sod = rows["sodium"]
    assert (sod.met, sod.total) == (1, 2)                       # 01-06 钠 100 虽低但没记全，不算达标；今天不计
    assert sod.note == "完整记录日"


# ---------------- 6. A7：AI 总结历史排序 ----------------

def test_ai_reports_sorted_by_period_then_kind(db):
    def add(kind, start, end, created):
        db.add(AIReport(kind=kind, period_start=start, period_end=end, model="m", output_md="x",
                        created_at=created))

    add("weekly", date(2026, 11, 16), date(2026, 11, 22), datetime(2026, 11, 20, 1, 0))      # 先生成
    add("weekly", date(2026, 11, 9), date(2026, 11, 15), datetime(2026, 11, 25, 1, 0))       # 后生成
    add("daily", date(2026, 11, 20), date(2026, 11, 20), datetime(2026, 11, 26, 1, 0))
    add("daily", date(2026, 11, 21), date(2026, 11, 21), datetime(2026, 11, 21, 1, 0))
    add("daily", date(2026, 11, 16), date(2026, 11, 16), datetime(2026, 11, 27, 1, 0))
    add("monthly", date(2026, 11, 1), date(2026, 11, 30), datetime(2026, 11, 1, 1, 0))
    add("training", date(2026, 11, 16), date(2026, 11, 22), datetime(2026, 11, 28, 1, 0))
    add("daily", date(2026, 11, 16), date(2026, 11, 16), datetime(2026, 11, 29, 1, 0))       # 同日重新生成
    db.commit()
    got = [(r.kind, r.period_start.isoformat(), r.created_at.day) for r in report_service.all_reports(db)]
    assert got == [
        ("daily", "2026-11-21", 21),
        ("daily", "2026-11-20", 26),
        ("weekly", "2026-11-16", 20),    # 同一开始日期：周 > 日 > 训练评估
        ("daily", "2026-11-16", 29),     # 再相同按生成时间倒序
        ("daily", "2026-11-16", 27),
        ("training", "2026-11-16", 28),
        ("weekly", "2026-11-09", 25),
        ("monthly", "2026-11-01", 1),
    ]
    only_weekly = [r.period_start.isoformat() for r in report_service.all_reports(db, "weekly")]
    assert only_weekly == ["2026-11-16", "2026-11-09"]


# ---------------- 7. A8：取整一致 ----------------

def test_rounding_half_up_consistent(client, db):
    assert fmt_num(152.5, 0) == "153" and fmt_num(61 * 2.5, 0) == "153" and fmt_num(0.25, 1) == "0.3"
    assert fmt_num(152.4, 0) == "152" and fmt_num(-0.4, 0) == "0" and fmt_num(None) == "" and fmt_num(100, 1) == "100"
    milk = _food(db, "056牛奶", kcal=61.0)
    diary_service.add_entry(db, timeutil.today_local(), "breakfast", milk, 250.0)
    quick = client.get("/diary/quick-foods?kind=frequent").text
    sheet = client.get(f"/diary/quick-sheet?food_id={milk.id}").text
    page = client.get("/diary").text
    assert re.search(r"250 g · <span class=\"plus-fcard-kc num\">153<", quick)
    assert re.search(r"data-pqty-kcal>153<", sheet)
    assert "<strong>153</strong>" in page                       # 饮食页条目
    js = client.get("/static/js/app.js").text
    assert "Math.round(k100 * factor)" in js                    # 抽屉里实时算的也是四舍五入


# ---------------- 8. A10：未来日期 ----------------

def test_diary_future_date_hides_add_entry_points(client):
    today = timeutil.today_local()
    future = (today + timedelta(days=3)).isoformat()
    html = client.get("/diary", params={"date": future}).text
    assert "未来的日期不能记录" in html
    for marker in ("data-open-diary-add", 'id="diary-add-sheet"', 'hx-post="/water"', "meal-copy"):
        assert marker not in html, marker
    # 今天：「›」变灰，不是链接；昨天：「›」是链接
    now_html = client.get("/diary").text
    assert 'md-chev is-off' in now_html and 'aria-label="下一天"' not in now_html
    assert "未来的日期不能记录" not in now_html and "data-open-diary-add" in now_html
    yesterday = client.get("/diary", params={"date": (today - timedelta(days=1)).isoformat()}).text
    assert 'aria-label="下一天"' in yesterday and "md-chev is-off" not in yesterday
    # 体重页、运动页、首页本来就把未来日期收回到今天
    for path, key in (("/weight", "day"), ("/exercise", "day"), ("/", "date")):
        assert f'data-ctx-date="{today.isoformat()}"' in client.get(path, params={key: future}).text


# ---------------- 9. A5 / A6 / A11 ----------------

def test_sheet_select_dialog_stretches_options(client):
    css = client.get("/static/css/theme.css").text
    block = css[css.index("dialog.ssel-dialog {"):]
    block = block[: block.index("}")]
    assert "align-items: stretch" in block                      # 盖掉 Pico 的 dialog { align-items: center }


def test_quick_forms_do_not_leak_disabled_elt_to_children(client):
    html = client.get("/diary").text
    assert html.count('hx-disabled-elt="find button[type=submit]" hx-disinherit="hx-disabled-elt"') >= 2


def test_quick_error_shown_once_and_connection_text(client, db, monkeypatch):
    from app.llm import client as llm_client
    from app.services import quick_entry

    msg = llm_client.friendly_error(llm_client.LLMConnectionError("refused"))
    assert msg == "连不上 AI：请检查网络，或到『设置 → AI 模型』检查地址" and "Base URL" not in msg

    def boom(db_, text):
        raise llm_client.LLMError(msg)

    monkeypatch.setattr(quick_entry.llm_tasks, "parse_food_text", boom)
    resp = client.post("/diary/quick", data={"date": timeutil.today_local().isoformat(), "meal": "breakfast",
                                             "text": "吃了一个牛油果"})
    assert resp.text.count("无法解析「吃了一个牛油果」") == 1
    assert "也可以改用『逐条添加』" in resp.text and "。）。" not in resp.text and "Base URL" not in resp.text
    assert 'md-sheet-err' in resp.text
    js = client.get("/static/js/app.js").text
    assert '.md-sheet-err").forEach' in js                      # 切标签时清掉旧错误


# ---------------- 10. 第 2 轮：默认餐次跟着分界时间 ----------------

def test_default_meal_follows_day_boundary():
    at5 = _local(2026, 12, 8, 5, 0)
    _set_hour(6)
    assert diary_service.default_meal(at5) == "night"           # 分界 6 点：5:00 还算前一天，猜夜宵
    assert diary_service.default_meal(_local(2026, 12, 8, 6, 0)) == "breakfast"
    _set_hour(0)
    assert diary_service.default_meal(at5) == "breakfast"       # 分界 0：5:00 仍是早餐
    assert diary_service.default_meal(_local(2026, 12, 8, 3, 0)) == "night"
    _set_hour(2)
    assert diary_service.default_meal(_local(2026, 12, 8, 3, 0)) == "night"   # 小于 4 点的老规则不变
