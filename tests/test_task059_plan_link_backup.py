"""任务 059：计划自动完成（link）、运动设置默认值、手机 APP 每周自动备份。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import new_session
from app.models import Exercise, Plan, PlanAlert, PlanCheckin, Setting, WaterLog, Weight
from app.security import is_app_mode
from app.services import backup as backup_service
from app.services import plans as plan_service
from app.services.plans import PlanError
from app.settings_store import ExerciseSettings, Goals
from app.timeutil import get_tz

# 2026-12-07 是周一；中午，避开「一天从几点开始」的边界
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=get_tz())
TODAY = NOW.date()
YESTERDAY = TODAY - timedelta(days=1)
CREATED = datetime(2026, 12, 1, 8, 0, tzinfo=get_tz())


@pytest.fixture(autouse=True)
def _clean(client):
    db = new_session()
    try:
        for model in (PlanAlert, PlanCheckin, Plan, WaterLog, Weight, Exercise):
            for row in db.scalars(select(model)).all():
                db.delete(row)
        goals = settings_store.load(db, Goals)
        goals.water_ml = 2000.0
        settings_store.save(db, goals)
        db.commit()
    finally:
        db.close()
    meta = backup_service.last_backup_meta_path()
    if meta.exists():
        meta.unlink()
    yield
    if meta.exists():
        meta.unlink()


@pytest.fixture
def db():
    s = new_session()
    try:
        yield s
    finally:
        s.close()


def _plan(db, name="称重", link="weight", times=(), **kw):
    return plan_service.create_plan(
        db, name=name, kind="count", times=list(times), link=link, now=CREATED, **kw
    )


def _add_weight(db, day):
    db.add(Weight(local_date=day, weight_kg=70.0))
    db.commit()


def _add_exercise(db, day):
    db.add(Exercise(local_date=day, source="manual", name="跑步", kcal=100.0))
    db.commit()


def _plan_link_in_db(name):
    s = new_session()
    try:
        return s.scalar(select(Plan).where(Plan.name == name)).link
    finally:
        s.close()


# ---------------- 1. 表单保存 / 编辑 link ----------------

def test_form_create_and_edit_link(client):
    r = client.post("/plans", data={"name": "每日称重", "kind": "count", "all_days": "1",
                                    "daily_count": "1", "link": "weight"})
    assert r.status_code == 303
    assert _plan_link_in_db("每日称重") == "weight"

    s = new_session()
    pid = s.scalar(select(Plan).where(Plan.name == "每日称重")).id
    s.close()

    page = client.get(f"/plans/{pid}/edit")
    assert page.status_code == 200
    assert "data-plan-link" in page.text and 'name="link"' in page.text
    # 编辑页预选已保存的值
    assert 'value="weight" selected' in page.text.replace("\n", " ").replace("  ", " ") or \
        'selected' in page.text.split('value="weight"', 1)[1][:40]

    r = client.post(f"/plans/{pid}", data={"name": "每日称重", "kind": "count", "all_days": "1",
                                           "daily_count": "1", "link": "exercise"})
    assert r.status_code == 303
    assert _plan_link_in_db("每日称重") == "exercise"

    r = client.post(f"/plans/{pid}", data={"name": "每日称重", "kind": "count", "all_days": "1",
                                           "daily_count": "1", "link": ""})
    assert r.status_code == 303
    assert _plan_link_in_db("每日称重") is None


def test_new_plan_form_has_link_select(client):
    page = client.get("/plans/new")
    assert page.status_code == 200
    assert "data-plan-link" in page.text
    for label in plan_service.LINK_LABELS.values():
        assert label in page.text


def test_form_invalid_link_is_error(client):
    r = client.post("/plans", data={"name": "坏关联", "kind": "count", "all_days": "1",
                                    "daily_count": "1", "link": "bogus"})
    assert r.status_code == 422
    assert "无效" in r.text
    assert _plan_link_in_db_or_none("坏关联") is None


def _plan_link_in_db_or_none(name):
    s = new_session()
    try:
        p = s.scalar(select(Plan).where(Plan.name == name))
        return None if p is None else p.link
    finally:
        s.close()


def test_water_plan_ignores_link(client, db):
    r = client.post("/plans", data={"name": "喝水", "kind": "water", "all_days": "1",
                                    "amount_ml": "300", "times": ["09:00"], "link": "weight"})
    assert r.status_code == 303
    assert _plan_link_in_db("喝水") is None
    # 服务层：非打卡计划连无效值也不报错，直接当不关联
    assert plan_service._clean_link("water", "bogus") is None
    assert plan_service._clean_link("count", "") is None
    assert plan_service._clean_link("count", " exercise ") == "exercise"
    with pytest.raises(PlanError):
        plan_service._clean_link("count", "bogus")


def test_link_default_for_name():
    f = plan_service.link_default_for_name
    assert f("每天称体重") == "weight"
    assert f("早晨称重") == "weight"
    assert f("练背训练") == "exercise"
    assert f("健身") == "exercise"
    assert f("跑步 5 公里") == "exercise"
    assert f("吃维生素") == ""
    assert f("") == ""


# ---------------- 2. 自动完成判定 ----------------

def test_effective_count():
    p = Plan(kind="count", daily_count=3, link="weight")
    assert plan_service.effective_count(p, 1, False) == 1
    assert plan_service.effective_count(p, 1, True) == 3
    assert plan_service.effective_count(p, 5, True) == 5


def test_auto_done_via_weight_same_day_only(db):
    p = _plan(db, link="weight")
    assert not plan_service.is_auto_done(db, p, TODAY)
    _add_weight(db, TODAY)
    assert plan_service.is_auto_done(db, p, TODAY)
    assert not plan_service.is_auto_done(db, p, YESTERDAY)
    assert plan_service.auto_done_days(db, p, YESTERDAY, TODAY) == {TODAY}
    # 体重记录不能触发「运动」关联的计划
    p2 = _plan(db, name="练", link="exercise")
    assert not plan_service.is_auto_done(db, p2, TODAY)


def test_auto_done_via_exercise_same_day_only(db):
    p = _plan(db, name="练", link="exercise")
    _add_exercise(db, YESTERDAY)
    _add_exercise(db, YESTERDAY)
    assert plan_service.is_auto_done(db, p, YESTERDAY)
    assert not plan_service.is_auto_done(db, p, TODAY)
    assert plan_service.auto_done_days(db, p, YESTERDAY, TODAY) == {YESTERDAY}


def test_no_link_never_auto_done(db):
    p = _plan(db, link="")
    _add_weight(db, TODAY)
    _add_exercise(db, TODAY)
    assert not plan_service.is_auto_done(db, p, TODAY)
    assert plan_service.auto_done_days(db, p, TODAY, TODAY) == set()


def test_day_card_and_calendar_use_auto_done(db):
    p = _plan(db, link="weight")
    _add_weight(db, TODAY)
    card = plan_service.build_day_card(db, p, TODAY)
    assert card["done_count"] == plan_service.target_count(p)
    assert card["auto_text"] == "已记体重"
    card_y = plan_service.build_day_card(db, p, YESTERDAY)
    assert card_y["done_count"] == 0 and card_y["auto_text"] == ""
    counts = plan_service._plan_counts_by_day(db, p, YESTERDAY, TODAY)
    assert counts.get(TODAY) == plan_service.target_count(p)
    assert counts.get(YESTERDAY, 0) == 0


# ---------------- 3. 今日视图 / 首页 ----------------

def _allday_row(view, plan_id):
    rows = [r for r in view["timeline_rows"] if r.plan is not None and r.plan.id == plan_id]
    rows += [r for r in view.get("allday_rows", []) if r.plan is not None and r.plan.id == plan_id]
    assert rows
    return rows[0]


def test_today_view_shows_done_text_and_hides_undo(db):
    p = _plan(db, name="称重", link="weight")
    row = _allday_row(plan_service.build_today_view(db, now=NOW), p.id)
    assert not row.done and row.done_time == ""

    _add_weight(db, TODAY)
    row = _allday_row(plan_service.build_today_view(db, now=NOW), p.id)
    assert row.done is True
    assert row.done_time == "已记体重"
    assert row.show_undo_btn is False
    assert row.show_check_btn is False

    # 另一个用运动关联的计划，今天没有运动记录 -> 不受影响
    p2 = _plan(db, name="训练", link="exercise")
    row2 = _allday_row(plan_service.build_today_view(db, now=NOW), p2.id)
    assert not row2.done
    _add_exercise(db, TODAY)
    row2 = _allday_row(plan_service.build_today_view(db, now=NOW), p2.id)
    assert row2.done and row2.done_time == "已运动"


def test_today_view_timed_slots_auto_done(db):
    p = _plan(db, name="称重", link="weight", times=["09:00", "20:00"])
    _add_weight(db, TODAY)
    view = plan_service.build_today_view(db, now=NOW)
    slots = [r for r in view["timeline_rows"] if r.row_type == "slot_count" and r.plan.id == p.id]
    assert len(slots) == 2
    assert all(r.done for r in slots)
    assert all(r.done_time == "已记体重" for r in slots)
    assert not any(r.show_undo_btn for r in slots)


def test_home_strip_auto_done(db):
    p = _plan(db, name="称重", link="weight")
    strip = plan_service.build_home_strip(db, TODAY, is_today=True, now=NOW)
    assert strip["pills"][0]["state"] == "active"
    _add_weight(db, TODAY)
    strip = plan_service.build_home_strip(db, TODAY, is_today=True, now=NOW)
    pill = strip["pills"][0]
    assert pill["state"] == "done"
    assert pill["done_time"] == "已记体重"
    assert pill["plan"].id == p.id
    # 昨天没有记录：仍未完成
    strip_y = plan_service.build_home_strip(db, YESTERDAY, is_today=False, now=NOW)
    assert strip_y["pills"][0]["state"] == "active"


def test_streak_counts_auto_done_days(db):
    p = _plan(db, link="weight")
    _add_weight(db, TODAY)
    _add_weight(db, YESTERDAY)
    assert plan_service.streak_days(db, p, today=TODAY) >= 2


# ---------------- 4. 提醒 ----------------

def test_claim_due_skips_auto_done(db):
    _plan(db, name="称重", link="weight", times=["09:00"], remind=True)
    # 对照：没记体重时 09:00 的点到点会提醒
    now = datetime(2026, 12, 7, 9, 5, tzinfo=get_tz())
    assert len(plan_service.claim_due(db, now=now)) == 1

    # 清掉提醒记录，换一天；这次当天已记体重 -> 不提醒
    for row in db.scalars(select(PlanAlert)).all():
        db.delete(row)
    db.commit()
    _add_weight(db, TODAY)
    assert plan_service.claim_due(db, now=now) == []


# ---------------- 5. 运动设置默认值 ----------------

def test_net_in_balance_retired_defaults_false_and_old_values_load(client, db):
    # 任务 060：开关已停用，字段只为读旧设置不报错，默认 False
    assert ExerciseSettings().net_in_balance is False
    assert ExerciseSettings.default().net_in_balance is False
    assert ExerciseSettings.model_validate_json('{"net_in_balance": false}').net_in_balance is False
    assert ExerciseSettings.model_validate_json('{"net_in_balance": true}').net_in_balance is True   # 旧值照常读出，但不起作用
    assert ExerciseSettings.model_validate_json('{"adjust_strength": true}').net_in_balance is False

    old = settings_store.load(db, ExerciseSettings)
    try:
        row = db.get(Setting, ExerciseSettings.KEY)
        payload = json.dumps({"net_in_balance": False})
        if row is None:
            db.add(Setting(key=ExerciseSettings.KEY, value=payload))
        else:
            row.value = payload
        db.commit()
        assert settings_store.load(db, ExerciseSettings).net_in_balance is False
        row = db.get(Setting, ExerciseSettings.KEY)
        row.value = "{}"
        db.commit()
        assert settings_store.load(db, ExerciseSettings).net_in_balance is False
    finally:
        settings_store.save(db, old)


# ---------------- 6. 备份：到期 / 过期逻辑 ----------------

def _at(days_ago: float, now=NOW):
    return now - timedelta(days=days_ago)


def test_record_and_read_last_backup_info():
    assert backup_service.read_last_backup_info() == (None, False)
    assert backup_service.last_backup_label() == ""
    at = backup_service.record_last_backup(NOW)
    dt, auto = backup_service.read_last_backup_info()
    assert dt == at and auto is False
    assert "（自动）" not in backup_service.last_backup_label()

    backup_service.record_last_backup(NOW, auto=True)
    dt, auto = backup_service.read_last_backup_info()
    assert dt == NOW and auto is True
    label = backup_service.last_backup_label()
    assert label.endswith("（自动）") and "12:00" in label
    assert backup_service.read_last_backup() == NOW

    data = json.loads(backup_service.last_backup_meta_path().read_text(encoding="utf-8"))
    assert data["auto"] is True and "at" in data


def test_old_meta_without_auto_key_is_manual():
    path = backup_service.last_backup_meta_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": NOW.isoformat()}), encoding="utf-8")
    dt, auto = backup_service.read_last_backup_info()
    assert dt == NOW and auto is False


def test_auto_backup_due_never_backed_up(db, monkeypatch):
    monkeypatch.setattr(backup_service, "has_any_data", lambda _db: False)
    assert backup_service.auto_backup_due(db, NOW) is False
    monkeypatch.setattr(backup_service, "has_any_data", lambda _db: True)
    assert backup_service.auto_backup_due(db, NOW) is True


def test_has_any_data_sees_weight(db):
    _add_weight(db, TODAY)
    assert backup_service.has_any_data(db) is True


def test_auto_backup_due_after_seven_days(db):
    backup_service.record_last_backup(_at(6.9))
    assert backup_service.auto_backup_due(db, NOW) is False
    backup_service.record_last_backup(_at(7))
    assert backup_service.auto_backup_due(db, NOW) is True
    backup_service.record_last_backup(_at(30), auto=True)
    assert backup_service.auto_backup_due(db, NOW) is True
    backup_service.record_last_backup(_at(0))
    assert backup_service.auto_backup_due(db, NOW) is False


def test_backup_overdue_days(db, monkeypatch):
    monkeypatch.setattr(backup_service, "has_any_data", lambda _db: False)
    assert backup_service.backup_overdue_days(db, NOW) is None
    monkeypatch.setattr(backup_service, "has_any_data", lambda _db: True)
    assert backup_service.backup_overdue_days(db, NOW) == 0

    backup_service.record_last_backup(NOW - timedelta(days=7))
    assert backup_service.backup_overdue_days(db, NOW) is None
    backup_service.record_last_backup(NOW - timedelta(days=8))
    assert backup_service.backup_overdue_days(db, NOW) == 8
    backup_service.record_last_backup(NOW - timedelta(days=20))
    assert backup_service.backup_overdue_days(db, NOW) == 20
    backup_service.record_last_backup(NOW)
    assert backup_service.backup_overdue_days(db, NOW) is None


def test_auto_backup_filename():
    assert backup_service.auto_backup_filename(NOW) == "热量账本-自动备份-2026-12-07.db"


# ---------------- 7. 备份路由 ----------------

def _app_mode(monkeypatch):
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)
    assert is_app_mode()


def _not_app_mode(monkeypatch):
    monkeypatch.delenv("FITLOG_APP_MODE", raising=False)
    assert not is_app_mode()


def test_status_route_outside_app_mode_never_due(client, monkeypatch):
    _not_app_mode(monkeypatch)
    r = client.get("/settings/backup/status")
    assert r.status_code == 200
    body = r.json()
    assert body["due"] is False
    assert body["keep"] == backup_service.AUTO_BACKUP_KEEP
    # 即使很久没备份
    backup_service.record_last_backup(datetime.now(get_tz()) - timedelta(days=30))
    assert client.get("/settings/backup/status").json()["due"] is False


def test_status_route_in_app_mode(app, monkeypatch):
    from app.web import TestClient

    _app_mode(monkeypatch)
    with TestClient(app, follow_redirects=False) as c:
        backup_service.record_last_backup(datetime.now(get_tz()) - timedelta(days=30))
        r = c.get("/settings/backup/status")
        assert r.status_code == 200 and r.json()["due"] is True
        assert r.headers["cache-control"] == "no-store"
        backup_service.record_last_backup(datetime.now(get_tz()))
        assert c.get("/settings/backup/status").json()["due"] is False


def test_backup_auto_download_does_not_record(client, monkeypatch):
    _not_app_mode(monkeypatch)
    r = client.get("/settings/backup?auto=1")
    assert r.status_code == 200
    assert "热量账本-自动备份-" in r.headers["content-disposition"] or \
        "%E8%87%AA%E5%8A%A8%E5%A4%87%E4%BB%BD" in r.headers["content-disposition"]
    assert backup_service.read_last_backup() is None

    # 普通下载仍记录时间，且不带「自动」
    r2 = client.get("/settings/backup")
    assert r2.status_code == 200
    dt, auto = backup_service.read_last_backup_info()
    assert dt is not None and auto is False
    assert "自动备份" not in r2.headers["content-disposition"]


def test_auto_done_route_404_outside_app_mode(client, monkeypatch):
    _not_app_mode(monkeypatch)
    assert client.post("/settings/backup/auto-done").status_code == 404
    assert backup_service.read_last_backup() is None


def test_auto_done_route_records_in_app_mode(app, monkeypatch):
    from app.web import TestClient

    _app_mode(monkeypatch)
    with TestClient(app, follow_redirects=False) as c:
        r = c.post("/settings/backup/auto-done")
        assert r.status_code == 200
        assert r.json()["ok"] is True
        dt, auto = backup_service.read_last_backup_info()
        assert dt is not None and auto is True
        assert backup_service.last_backup_label().endswith("（自动）")
        assert c.get("/settings/backup/status").json()["due"] is False


# ---------------- 8. 红点 ----------------

def test_red_dot_on_settings_and_more_in_app_mode(app, monkeypatch):
    from app.web import TestClient

    _app_mode(monkeypatch)
    with TestClient(app, follow_redirects=False) as c:
        # 过期 20 天：两处都有红点
        backup_service.record_last_backup(datetime.now(get_tz()) - timedelta(days=20))
        settings_html = c.get("/settings").text
        more_html = c.get("/more").text
        assert "sd-dot" in settings_html and "20 天前" in settings_html
        assert "sd-dot" in more_html

        # 刚备份：没有红点
        backup_service.record_last_backup(datetime.now(get_tz()), auto=True)
        settings_html = c.get("/settings").text
        more_html = c.get("/more").text
        assert 'class="sd-dot"' not in settings_html
        assert 'class="sd-dot"' not in more_html
        assert "（自动）" in settings_html


def test_no_red_dot_outside_app_mode(client, monkeypatch):
    _not_app_mode(monkeypatch)
    backup_service.record_last_backup(datetime.now(get_tz()) - timedelta(days=20))
    assert 'class="sd-dot"' not in client.get("/settings").text
    assert 'class="sd-dot"' not in client.get("/more").text
