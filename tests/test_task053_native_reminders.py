"""任务 053：安卓原生计划提醒的 Python 入口 app/native_bridge.py。

全部用固定的 now 和测试用的临时数据目录，不依赖 Android / Java。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app import android_entry, native_bridge, settings_store
from app.db import new_session
from app.models import Plan, PlanAlert, PlanCheckin, WaterLog
from app.services import plans as plan_service
from app.services import water as water_service
from app.settings_store import Goals
from app.timeutil import get_tz

# 2026-12-07 是周一
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=get_tz())
CREATED = datetime(2026, 12, 1, 8, 0, tzinfo=get_tz())


def _local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=get_tz())


@pytest.fixture(autouse=True)
def _clean(client):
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


@pytest.fixture
def db():
    session = new_session()
    try:
        yield session
    finally:
        session.close()


def _count_plan(db, name="拉伸", times=("09:00", "20:00"), **kw):
    return plan_service.create_plan(db, name=name, kind="count", times=list(times), now=CREATED, **kw)


def _water_plan(db, times=("09:00", "12:00", "15:00", "18:00"), **kw):
    return plan_service.create_plan(
        db, name="喝水", kind="water", times=list(times), amount_ml=300, now=CREATED, **kw
    )


def _sched(now=NOW, days=7):
    return json.loads(native_bridge.schedule_json(days=days, now=now))


# ---------------- schedule_json ----------------

def test_schedule_range_and_order(db):
    _count_plan(db)
    items = _sched()
    # 今天只剩 20:00；之后每天 2 个，到 7 天后的 10:00 为止（12-14 的 09:00 在范围内，20:00 不在）
    assert len(items) == 1 + 6 * 2 + 1
    assert [i["at_ms"] for i in items] == sorted(i["at_ms"] for i in items)
    first = items[0]
    assert first["slot"] == "20:00" and first["local_date"] == "2026-12-07"
    assert first["at_ms"] == int(_local(7, 20).timestamp() * 1000)
    assert items[-1]["local_date"] == "2026-12-14" and items[-1]["slot"] == "09:00"
    assert all(i["kind"] == "count" for i in items)
    for key in ("plan_id", "slot", "local_date", "title", "body", "action_label", "kind", "at_ms"):
        assert key in first


def test_schedule_excludes_remind_off_and_unscheduled_days(db):
    _count_plan(db, name="关提醒", remind=False)
    assert _sched() == []

    plan_service_plans = db.scalars(select(Plan)).all()
    for p in plan_service_plans:
        db.delete(p)
    db.commit()

    # 只在周一、周二：周一 10:00 起，今天 20:00、周二两个、下周一 09:00
    _count_plan(db, name="周一二", weekdays="1100000")
    items = _sched()
    days = [(i["local_date"], i["slot"]) for i in items]
    assert days == [
        ("2026-12-07", "20:00"),
        ("2026-12-08", "09:00"),
        ("2026-12-08", "20:00"),
        ("2026-12-14", "09:00"),
    ]


def test_schedule_excludes_past_alerted_and_before_created(db):
    plan = _count_plan(db, times=("09:00", "11:00", "20:00"))
    db.add(PlanAlert(plan_id=plan.id, local_date=NOW.date(), slot="20:00", status="fired"))
    db.commit()
    today_items = [i for i in _sched() if i["local_date"] == "2026-12-07"]
    # 09:00 已过；20:00 已有 alert；只剩 11:00
    assert [i["slot"] for i in today_items] == ["11:00"]

    # 创建时间晚于某个时间点：之前的不算
    for p in db.scalars(select(Plan)).all():
        db.delete(p)
    db.commit()
    plan_service.create_plan(db, name="晚创建", kind="count", times=["11:00", "14:00"], now=_local(7, 12))
    today_items = [i for i in _sched() if i["local_date"] == "2026-12-07"]
    assert [i["slot"] for i in today_items] == ["14:00"]


def test_schedule_respects_days_window(db):
    _count_plan(db, times=("09:00",))
    assert len(_sched(days=1)) == 1  # 明天 09:00
    assert len(_sched(days=3)) == 3
    # 不在范围内的第 8 天不出现
    assert max(i["local_date"] for i in _sched(days=7)) == "2026-12-14"


def test_schedule_fallback_body_and_water(db):
    _count_plan(db)
    water = _water_plan(db)
    water_service.add(db, NOW.date(), 600.0)
    items = _sched()
    count_item = next(i for i in items if i["kind"] == "count" and i["slot"] == "20:00")
    assert count_item["body"] == "第 2 / 2 次 · 20:00"
    assert count_item["action_label"] == "完成"
    water_item = next(i for i in items if i["plan_id"] == water.id and i["local_date"] == "2026-12-07" and i["slot"] == "12:00")
    assert water_item["title"] == "该喝水了 💧"
    assert water_item["body"].startswith("已喝 600 / 2000 ml")
    assert water_item["action_label"] == "喝了 300 ml"
    # 明天的兜底按「没有变化」估算：已喝 0
    tomorrow = next(i for i in items if i["plan_id"] == water.id and i["local_date"] == "2026-12-08")
    assert tomorrow["body"].startswith("已喝 0 / 2000 ml")


# ---------------- due_json ----------------

def _strip(items):
    return [{k: v for k, v in it.items() if k in ("tag", "title", "body", "action_label", "action_url")} for it in items]


def test_due_json_matches_claim_due(db):
    count = _count_plan(db, times=("12:00", "20:00"))
    water = _water_plan(db)
    now = _local(7, 12, 5)

    expected = plan_service.claim_due(db, now)
    assert expected  # 至少有一条会弹
    # 清掉 claim_due 写的 alert，让 due_json 面对同样的初始状态
    for row in db.scalars(select(PlanAlert)).all():
        db.delete(row)
    db.commit()

    got = json.loads(native_bridge.due_json(now=now))
    assert _strip(got) == expected
    by_tag = {g["tag"]: g for g in got}
    for g in got:
        assert g["local_date"] == "2026-12-07"
        assert g["kind"] in ("water", "count")
        assert g["tag"] == f"plan-{g['plan_id']}-{g['local_date']}-{g['slot']}"
    assert any(g["plan_id"] == count.id and g["kind"] == "count" for g in by_tag.values())
    assert any(g["plan_id"] == water.id and g["kind"] == "water" for g in by_tag.values())

    # 再调一次：已经认领过，不会重复
    assert json.loads(native_bridge.due_json(now=now)) == []
    # 并写了 PlanAlert
    assert db.scalar(select(PlanAlert).where(PlanAlert.plan_id == count.id)) is not None


def test_due_json_quiet_and_missed_rules(db):
    plan = _count_plan(db, times=("09:00", "20:00"))
    # 已完成的计划不打扰（quiet），迟到超过 15 分钟记 missed、不弹
    plan_service.check(db, plan, now=_local(7, 8, 30))
    plan_service.check(db, plan, now=_local(7, 8, 31))
    assert json.loads(native_bridge.due_json(now=_local(7, 9, 1))) == []
    statuses = {a.slot: a.status for a in db.scalars(select(PlanAlert))}
    assert statuses == {"09:00": "quiet"}

    for row in db.scalars(select(PlanCheckin)).all():
        db.delete(row)
    for row in db.scalars(select(PlanAlert)).all():
        db.delete(row)
    db.commit()
    assert json.loads(native_bridge.due_json(now=_local(7, 9, 30))) == []
    assert {a.slot: a.status for a in db.scalars(select(PlanAlert))} == {"09:00": "missed"}


# ---------------- action_json ----------------

def test_action_water_records_once(db):
    plan = _water_plan(db)
    now = _local(7, 12, 1)
    json.loads(native_bridge.due_json(now=now))  # 认领，产生 alert
    res = json.loads(native_bridge.action_json("water", plan.id, "12:00", "2026-12-07", now=now))
    assert res == {"ok": True, "text": "已记录 · 已喝 300 / 2000 ml"}
    assert water_service.total(db, NOW.date()) == 300.0
    # 连点：只记一次
    again = json.loads(native_bridge.action_json("water", plan.id, "12:00", "2026-12-07", now=now))
    assert again["ok"] is False and again["already"] is True
    db.expire_all()
    assert water_service.total(db, NOW.date()) == 300.0


def test_action_water_without_prior_claim_creates_alert(db):
    """兜底弹出（没写 PlanAlert）后点按钮：照样记一次，并补一条 alert，之后不会再被认领。"""
    plan = _water_plan(db)
    now = _local(7, 12, 1)
    res = json.loads(native_bridge.action_json("water", plan.id, "12:00", now=now))
    assert res["ok"] is True
    alert = db.scalar(select(PlanAlert).where(PlanAlert.plan_id == plan.id, PlanAlert.slot == "12:00"))
    assert alert is not None and alert.drunk_at is not None
    again = json.loads(native_bridge.action_json("water", plan.id, "12:00", now=now))
    assert again["ok"] is False
    db.expire_all()
    assert water_service.total(db, NOW.date()) == 300.0


def test_action_count_records_once_per_slot(db):
    plan = _count_plan(db)
    now = _local(7, 9, 2)
    first = json.loads(native_bridge.action_json("count", plan.id, "09:00", "2026-12-07", now=now))
    assert first == {"ok": True, "text": "已记录 1 / 2 次"}
    # 同一个按钮连点：第 1 个时间点要求「至少 1 次」，已经满足，不再加
    dup = json.loads(native_bridge.action_json("count", plan.id, "09:00", "2026-12-07", now=now))
    assert dup["ok"] is False and dup["already"] is True
    assert len(plan_service.checkins_for_day(db, plan.id, NOW.date())) == 1
    # 第 2 个时间点还能记
    second = json.loads(native_bridge.action_json("count", plan.id, "20:00", "2026-12-07", now=_local(7, 20, 1)))
    assert second == {"ok": True, "text": "已记录 2 / 2 次"}
    assert len(plan_service.checkins_for_day(db, plan.id, NOW.date())) == 2


def test_action_errors(db):
    plan = _count_plan(db)
    now = _local(7, 9, 2)
    missing = json.loads(native_bridge.action_json("count", 99999, "09:00", now=now))
    assert missing["ok"] is False and "删除" in missing["error"]
    bad_slot = json.loads(native_bridge.action_json("count", plan.id, "10:30", now=now))
    assert bad_slot["ok"] is False and "时间点" in bad_slot["error"]
    stale = json.loads(native_bridge.action_json("count", plan.id, "09:00", "2026-12-06", now=now))
    assert stale["ok"] is False and "过期" in stale["error"]
    assert plan_service.checkins_for_day(db, plan.id, NOW.date()) == []

    # 饮水时间点已被判为「不落后，未提醒」（quiet）：不允许补喝
    water = _water_plan(db)
    water_service.add(db, NOW.date(), 2000.0)
    json.loads(native_bridge.due_json(now=_local(7, 12, 1)))
    quiet = json.loads(native_bridge.action_json("water", water.id, "12:00", now=_local(7, 12, 2)))
    assert quiet["ok"] is False


# ---------------- snooze_check_json ----------------

def test_snooze_check_returns_latest_item_or_null(db):
    plan = _count_plan(db, times=("09:00", "20:00"))
    now = _local(7, 9, 40)
    item = json.loads(native_bridge.snooze_check_json(plan.id, "09:00", "2026-12-07", now=now))
    assert item["plan_id"] == plan.id and item["slot"] == "09:00"
    assert item["tag"] == "plan-%d-2026-12-07-09:00" % plan.id
    assert item["body"] == "第 1 / 2 次 · 09:00"
    assert db.scalar(select(PlanAlert)) is None  # 不写 PlanAlert

    # 已经做完这一次：不再提醒
    plan_service.check(db, plan, now=now)
    assert native_bridge.snooze_check_json(plan.id, "09:00", "2026-12-07", now=now) == "null"
    # 第 2 个时间点还没做够
    assert json.loads(native_bridge.snooze_check_json(plan.id, "20:00", "2026-12-07", now=_local(7, 20, 40)))["slot"] == "20:00"
    # 全部完成 / 日期过期 / 计划被删
    plan_service.check(db, plan, now=now)
    assert native_bridge.snooze_check_json(plan.id, "20:00", "2026-12-07", now=_local(7, 20, 40)) == "null"
    assert native_bridge.snooze_check_json(plan.id, "09:00", "2026-12-06", now=now) == "null"
    assert native_bridge.snooze_check_json(99999, "09:00", now=now) == "null"


def test_snooze_check_water_caught_up_returns_null(db):
    plan = _water_plan(db)  # 4 个时间点，落后才提醒
    now = _local(7, 12, 30)
    water_service.add(db, NOW.date(), 100.0)
    item = json.loads(native_bridge.snooze_check_json(plan.id, "12:00", "2026-12-07", now=now))
    assert item["kind"] == "water" and item["body"].startswith("已喝 100 / 2000 ml")
    # 喝到目标线以上（12:00 是第 2/4 个点，线 = 1000 ml）：追上了，不再提醒
    water_service.add(db, NOW.date(), 1000.0)
    assert native_bridge.snooze_check_json(plan.id, "12:00", "2026-12-07", now=now) == "null"
    # 提醒被关掉：也不提醒
    water_service.add(db, NOW.date(), -1100.0)
    plan_service.toggle_remind(db, plan, remind=False)
    assert native_bridge.snooze_check_json(plan.id, "12:00", "2026-12-07", now=now) == "null"


# ---------------- init ----------------

def test_init_idempotent_and_reuses_running_server(monkeypatch, tmp_path):
    calls = {"migrate": 0, "configure": 0}
    monkeypatch.setattr(native_bridge, "run_migrations", lambda: calls.__setitem__("migrate", calls["migrate"] + 1))

    def counting_configure(data_dir, tz_name=""):
        calls["configure"] += 1
        return tmp_path

    monkeypatch.setattr(android_entry, "configure_runtime", counting_configure)
    monkeypatch.setattr(native_bridge, "_inited", None)

    assert native_bridge.init(str(tmp_path), "Asia/Shanghai") == "ready"
    assert native_bridge.init(str(tmp_path), "Asia/Shanghai") == "already"
    assert calls == {"migrate": 1, "configure": 1}
    # 时区变了才重新初始化
    assert native_bridge.init(str(tmp_path), "Asia/Tokyo") == "ready"
    assert calls == {"migrate": 2, "configure": 2}

    # 内嵌服务已在运行：什么都不做
    class _AliveThread:
        def is_alive(self):
            return True

    monkeypatch.setattr(native_bridge, "_inited", None)
    monkeypatch.setattr(android_entry, "_thread", _AliveThread())
    monkeypatch.setattr(android_entry, "_port", 18090)
    assert native_bridge.init(str(tmp_path), "Asia/Shanghai") == "server"
    assert calls == {"migrate": 2, "configure": 2}


def test_init_real_run_makes_database_usable(monkeypatch):
    """真的跑一次（指向测试自己的数据目录）：迁移完成后 schedule_json 能正常查询。"""
    data_dir = os.environ["DATA_DIR"]
    # init 会改这些环境变量，用 monkeypatch 登记，测试结束后自动还原，不影响其他测试
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    monkeypatch.setenv("DATA_DIR", data_dir)
    monkeypatch.setattr(native_bridge, "_inited", None)
    assert native_bridge.init(data_dir, "Asia/Shanghai") == "ready"
    assert native_bridge.init(data_dir, "Asia/Shanghai") == "already"
    assert json.loads(native_bridge.schedule_json(now=NOW)) == []
    assert json.loads(native_bridge.due_json(now=NOW)) == []


# ---------------- 网页与原生工程的静态检查 ----------------

def test_plans_notify_js_no_longer_says_app_unsupported():
    from pathlib import Path

    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "plans-notify.js").read_text(encoding="utf-8")
    assert "APP 暂不支持系统通知" not in js
    for name in ("notifyState", "requestNotify", "openNotifySettings", "openAppSettings", "deviceBrand", "syncReminders"):
        assert name in js


def test_android_manifest_permissions_and_receivers():
    import xml.etree.ElementTree as ET
    from pathlib import Path

    root_dir = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main"
    ns = "{http://schemas.android.com/apk/res/android}"
    root = ET.parse(root_dir / "AndroidManifest.xml").getroot()
    perms = {p.get(ns + "name"): p for p in root.findall("uses-permission")}
    for name in ("POST_NOTIFICATIONS", "USE_EXACT_ALARM", "SCHEDULE_EXACT_ALARM", "RECEIVE_BOOT_COMPLETED"):
        assert f"android.permission.{name}" in perms
    assert perms["android.permission.SCHEDULE_EXACT_ALARM"].get(ns + "maxSdkVersion") == "32"

    receivers = {r.get(ns + "name"): r for r in root.find("application").findall("receiver")}
    assert set(receivers) == {".ReminderReceiver", ".ReminderActionReceiver", ".ReminderBootReceiver"}
    assert receivers[".ReminderReceiver"].get(ns + "exported") == "false"
    assert receivers[".ReminderActionReceiver"].get(ns + "exported") == "false"
    boot_actions = {a.get(ns + "name") for a in receivers[".ReminderBootReceiver"].iter("action")}
    assert boot_actions == {
        "android.intent.action.BOOT_COMPLETED",
        "android.intent.action.TIME_SET",
        "android.intent.action.TIMEZONE_CHANGED",
        "android.intent.action.MY_PACKAGE_REPLACED",
    }


def test_android_pending_intents_immutable_and_goasync_finished():
    import re
    from pathlib import Path

    kt_dir = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "java" / "app" / "fitlog"
    for path in kt_dir.glob("*.kt"):
        text = path.read_text(encoding="utf-8")
        # 每个 PendingIntent.getXxx( ... ) 调用都要带 FLAG_IMMUTABLE
        for m in re.finditer(r"PendingIntent\.get(?:Activity|Broadcast|Service)\(", text):
            call = text[m.start(): m.start() + 400]
            assert "FLAG_IMMUTABLE" in call, f"{path.name}: PendingIntent 缺少 FLAG_IMMUTABLE"
        if "goAsync()" in text:
            assert "pending.finish()" in text and "finally" in text, f"{path.name}: goAsync 没有在 finally 里 finish"
