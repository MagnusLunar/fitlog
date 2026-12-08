"""任务 024 测试：饮水时间线「补喝」按钮、自动顺延已喝、通知正文与首页胶囊待补。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, event, select

from app import settings_store
from app.config import BASE_DIR
from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Food, MealEntry, Plan, PlanAlert, PlanCheckin, WaterLog
from app.routers import plans as plans_router
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services import plans as plan_service
from app.services import water as water_service
from app.settings_store import Goals
from app.timeutil import get_tz


def _local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=get_tz())


def _utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return _local(year, month, day, hour, minute).astimezone(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _clean_data(client):
    db = new_session()
    try:
        for model in (PlanAlert, PlanCheckin, Plan, WaterLog):
            for row in db.scalars(select(model)).all():
                db.delete(row)
        for row in db.scalars(select(MealEntry).where(MealEntry.food_name.like("任务024%"))).all():
            db.delete(row)
        for row in db.scalars(select(Food).where(Food.name.like("任务024%"))).all():
            db.delete(row)
        goals = settings_store.load(db, Goals)
        goals.water_ml = 2000.0
        settings_store.save(db, goals)
        db.commit()
    finally:
        db.close()
    yield


# ---------------- 1. 迁移 0019：加列且不影响其他表外键 ----------------

def test_migration_0019_adds_drunk_at_and_preserves_data(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "mig0019.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    import app.db as app_db

    monkeypatch.setattr(app_db, "get_engine", lambda: engine)
    alembic_cfg = AlembicConfig()
    alembic_cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())

    command.upgrade(alembic_cfg, "0018")
    with engine.begin() as conn:
        cols_before = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(plan_alerts)")).all()}
        assert "drunk_at" not in cols_before

        conn.execute(sa.text(
            "INSERT INTO foods (id, name, name_norm, state, source, note, favorite, active, use_count, "
            "kcal, protein, fat, carbs, created_at, updated_at) "
            "VALUES (101, '迁移水测', '迁移水测', 'na', 'manual', '', 0, 1, 0, 50, 2, 1, 5, "
            "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
        conn.execute(sa.text(
            "INSERT INTO meal_entries (id, local_date, meal, food_id, food_name, grams, "
            "kcal, protein, fat, carbs, created_at) "
            "VALUES (201, '2026-11-23', 'lunch', 101, '迁移水测', 200, 50, 2, 1, 5, '2026-11-23 04:00:00')"
        ))
        conn.execute(sa.text(
            "INSERT INTO plans (id, name, emoji, kind, times, daily_count, amount_ml, weekdays, "
            "remind, behind_only, sort_order, created_at) "
            "VALUES (1, '饮水', '💧', 'water', '[\"09:00\",\"15:30\"]', 2, 300, '1111111', "
            "1, 1, 0, '2026-11-23 00:00:00')"
        ))
        conn.execute(sa.text(
            "INSERT INTO plan_alerts (id, plan_id, local_date, slot, status, created_at) "
            "VALUES (10, 1, '2026-11-23', '15:30', 'fired', '2026-11-23 07:30:00')"
        ))

    command.upgrade(alembic_cfg, "0019")
    with engine.connect() as conn:
        cols_after = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(plan_alerts)")).all()}
        assert "drunk_at" in cols_after
        assert conn.execute(sa.text("SELECT drunk_at FROM plan_alerts WHERE id = 10")).scalar() is None
        assert conn.execute(sa.text("SELECT status FROM plan_alerts WHERE id = 10")).scalar() == "fired"
        assert conn.execute(sa.text("SELECT food_id FROM meal_entries WHERE id = 201")).scalar() == 101

    engine.dispose()


# ---------------- 2. 第 2 节核心算法三种场景 + 饮品折算 + 达标 ----------------

def _make_seven_slot_water_plan(db, day: date) -> Plan:
    slots = plan_service.generate_water_times("09:00", "22:00", 7)
    assert slots == ["09:00", "11:10", "13:20", "15:30", "17:40", "19:50", "22:00"]
    return plan_service.create_plan(
        db,
        name="饮水",
        emoji="💧",
        kind="water",
        times=slots,
        amount_ml=300,
        weekdays="1111111",
        remind=True,
        behind_only=True,
        now=_local(day.year, day.month, day.day, 8, 0),
    )


def test_water_slot_states_three_scenarios_and_goal_reached():
    day = date(2026, 11, 23)
    now = _local(2026, 11, 23, 20, 5)
    db = new_session()
    try:
        plan = _make_seven_slot_water_plan(db, day)
        # 09:00, 11:10, 13:20, 17:40 是 quiet；15:30(k=4, 1142.86) 和 19:50(k=6, 1714.29) 提醒过
        for slot, st in (
            ("09:00", "quiet"),
            ("11:10", "quiet"),
            ("13:20", "quiet"),
            ("15:30", "fired"),
            ("17:40", "quiet"),
            ("19:50", "fired"),
        ):
            db.add(PlanAlert(plan_id=plan.id, local_date=day, slot=slot, status=st, created_at=_utc(2026, 11, 23, 20, 0)))
        db.commit()
        water_service.set_total(db, day, 1000.0)

        # 场景 A：两行都待补（O=2, D=2）
        by_slot = {s.slot: s for s in plan_service.water_slot_states(db, plan, day, now=now)}
        assert by_slot["09:00"].state == "quiet"
        assert by_slot["15:30"].state == "pending"
        assert by_slot["19:50"].state == "pending"
        assert by_slot["22:00"].state == "wait"

        # 场景 B：点后一行 19:50 的补喝 → 19:50 变手动已喝 20:05，15:30 仍待补，白水 +300
        assert plan_service.water_slot_op(db, plan, slot="19:50", op="drink", now=now) is True
        assert water_service.get(db, day) == pytest.approx(1300.0)
        by_slot_b = {s.slot: s for s in plan_service.water_slot_states(db, plan, day, now=now)}
        assert by_slot_b["19:50"].state == "explicit"
        assert by_slot_b["19:50"].drunk_time == "20:05"
        assert by_slot_b["15:30"].state == "pending"

        # 撤销 19:50 → 白水 -300 回到 1000，19:50 回到 pending
        assert plan_service.water_slot_op(db, plan, slot="19:50", op="undo", now=now) is True
        assert water_service.get(db, day) == pytest.approx(1000.0)
        by_slot_undo = {s.slot: s for s in plan_service.water_slot_states(db, plan, day, now=now)}
        assert by_slot_undo["19:50"].state == "pending"
        assert by_slot_undo["19:50"].drunk_time == ""
        assert by_slot_undo["15:30"].state == "pending"

        # 场景 C：改用 water_service.add +300 → 最早的 15:30 自动已喝，19:50 仍待补
        water_service.add(db, day, 300.0)
        by_slot_c = {s.slot: s for s in plan_service.water_slot_states(db, plan, day, now=now)}
        assert by_slot_c["15:30"].state == "auto"
        assert by_slot_c["15:30"].drunk_time == ""
        assert by_slot_c["19:50"].state == "pending"

        # 饮品折算也计入总量：记一杯 100% 含水饮品 700g → 总量 2000（达标）→ 全部已喝，全天行无待补
        tea = food_service.create_food(
            db,
            food_service.FoodData(
                name="任务024乌龙茶",
                state="na",
                category="饮品",
                drink_water_pct=100.0,
                per100=Nutrition(kcal=0, protein=0, fat=0, carbs=0),
            ),
        )
        diary_service.add_entry(db, day, "snack", tea, 700.0)
        assert water_service.total(db, day) == pytest.approx(2000.0)

        view_full = plan_service.build_today_view(db, now=now)
        allday_w = next(r for r in view_full["allday_rows"] if r.row_type == "allday_water")
        assert allday_w.done is True
        assert allday_w.water_pending == 0
        slot_w = {r.slot: r.water_state for r in view_full["timeline_rows"] if r.row_type == "slot_water"}
        assert slot_w["15:30"] == "auto"
        assert slot_w["19:50"] == "auto"
    finally:
        db.close()


# ---------------- 3. 重复点击防重、无记录错过行补喝、撤销边界 ----------------

def test_duplicate_drink_idempotent_and_missing_alert_creates_missed():
    day = date(2026, 11, 23)
    now = _local(2026, 11, 23, 16, 0)
    db = new_session()
    try:
        plan = _make_seven_slot_water_plan(db, day)
        # 没有任何 PlanAlert 记录，09:00..15:30 都是只读推算「错过」-> 待补
        states = {s.slot: s for s in plan_service.water_slot_states(db, plan, day, now=now)}
        assert states["15:30"].state == "pending"
        assert states["15:30"].alert_status == "missed"

        # 点 15:30 补喝 -> 新建 status="missed" 并设 drunk_at，白水 +300
        assert plan_service.water_slot_op(db, plan, slot="15:30", op="drink", now=now) is True
        assert water_service.get(db, day) == pytest.approx(300.0)
        alert = db.scalar(
            select(PlanAlert).where(
                PlanAlert.plan_id == plan.id,
                PlanAlert.local_date == day,
                PlanAlert.slot == "15:30",
            )
        )
        assert alert is not None
        assert alert.status == "missed"
        assert alert.drunk_at is not None

        # 同一行重复 drink 不会重复加水
        assert plan_service.water_slot_op(db, plan, slot="15:30", op="drink", now=now) is False
        assert water_service.get(db, day) == pytest.approx(300.0)

        # 对没有手动已喝的行执行 undo 不减白水
        assert plan_service.water_slot_op(db, plan, slot="13:20", op="undo", now=now) is False
        assert water_service.get(db, day) == pytest.approx(300.0)

        # 白水被手动改小到 100 后撤销，白水不低于 0
        water_service.set_total(db, day, 100.0)
        assert plan_service.water_slot_op(db, plan, slot="15:30", op="undo", now=now) is True
        assert water_service.get(db, day) == pytest.approx(0.0)
        db.refresh(alert)
        assert alert.drunk_at is None
    finally:
        db.close()


# ---------------- 4. 路由校验（400）与 HTMX 渲染 ----------------

def test_water_slot_route_validation_and_htmx_rendering(client, monkeypatch):
    fixed_now = _local(2026, 11, 23, 20, 5)
    monkeypatch.setattr(plan_service, "now_local", lambda tz=None: fixed_now)
    monkeypatch.setattr(plans_router, "now_local", lambda tz=None: fixed_now)

    db = new_session()
    try:
        day = fixed_now.date()
        w_plan = _make_seven_slot_water_plan(db, day)
        c_plan = plan_service.create_plan(
            db, name="肩部康复", kind="count", times=["12:30", "20:00"], now=_local(2026, 11, 23, 8, 0),
        )
        # 09:00 quiet；15:30 和 19:50 fired；11:10 和 13:20 quiet；17:40 quiet
        for slot, st in (
            ("09:00", "quiet"),
            ("11:10", "quiet"),
            ("13:20", "quiet"),
            ("15:30", "fired"),
            ("17:40", "quiet"),
            ("19:50", "fired"),
        ):
            db.add(PlanAlert(plan_id=w_plan.id, local_date=day, slot=slot, status=st, created_at=_utc(2026, 11, 23, 20, 0)))
        db.commit()
        water_service.set_total(db, day, 1000.0)
        wid, cid = w_plan.id, c_plan.id
    finally:
        db.close()

    # 非法参数全部返回 400
    assert client.post(f"/plans/{cid}/water-slot", data={"slot": "12:30", "op": "drink"}).status_code == 400
    assert client.post(f"/plans/{wid}/water-slot", data={"slot": "10:00", "op": "drink"}).status_code == 400
    assert client.post(f"/plans/{wid}/water-slot", data={"slot": "22:00", "op": "drink"}).status_code == 400
    assert client.post(f"/plans/{wid}/water-slot", data={"slot": "15:30", "op": "bad"}).status_code == 400
    assert client.post(f"/plans/{wid}/water-slot", data={"slot": "09:00", "op": "drink"}).status_code == 400

    # 计划页渲染：全天行有「待补 2 次」，时间线有两个「补喝」按钮
    page = client.get("/plans")
    assert page.status_code == 200
    assert "· 待补 2 次" in page.text
    assert page.text.count(">补喝</button>") == 2

    # HTMX 点 19:50 补喝：返回局部片段，出现「✔ 已喝 20:05」和「待补 1 次」，只剩 1 个补喝按钮
    r1 = client.post(
        f"/plans/{wid}/water-slot",
        data={"slot": "19:50", "op": "drink"},
        headers={"HX-Request": "true"},
    )
    assert r1.status_code == 200
    assert "✔ 已喝 20:05" in r1.text
    assert "· 待补 1 次" in r1.text
    assert r1.text.count(">补喝</button>") == 1

    # 非 HTMX 撤销返回 204
    r2 = client.post(f"/plans/{wid}/water-slot", data={"slot": "19:50", "op": "undo"})
    assert r2.status_code == 204


# ---------------- 5. claim_due 通知正文与 action_url ----------------

def test_claim_due_water_notification_body_and_action_url(client, monkeypatch):
    fixed_now = _local(2026, 11, 23, 19, 55)
    monkeypatch.setattr(plan_service, "now_local", lambda tz=None: fixed_now)
    monkeypatch.setattr(plans_router, "now_local", lambda tz=None: fixed_now)

    db = new_session()
    try:
        day = fixed_now.date()
        plan = _make_seven_slot_water_plan(db, day)
        # 之前 09:00/11:10/13:20/17:40 是 quiet，15:30 是 fired；总量 1000 ml
        for slot, st in (
            ("09:00", "quiet"),
            ("11:10", "quiet"),
            ("13:20", "quiet"),
            ("15:30", "fired"),
            ("17:40", "quiet"),
        ):
            db.add(PlanAlert(plan_id=plan.id, local_date=day, slot=slot, status=st, created_at=_utc(2026, 11, 23, 18, 0)))
        db.commit()
        water_service.set_total(db, day, 1000.0)

        # 19:55 轮询：19:50 在 15 分钟窗口内且 1000 < 1714.29 -> fired
        # 记下 19:50 后，待补有 15:30 和 19:50 共 2 次
        items = plan_service.claim_due(db, now=fixed_now)
        assert len(items) == 1
        it = items[0]
        assert it["title"] == "该喝水了 💧"
        assert it["body"] == "已喝 1000 / 2000 ml · 待补 2 次"
        assert it["action_label"] == "喝了 300 ml"
        assert it["action_url"] == f"/plans/{plan.id}/water-slot?slot=19:50&op=drink"
        pid = plan.id
    finally:
        db.close()

    # 模拟 Service Worker 带同源 Origin POST action_url，标记 19:50 并白水 +300
    resp = client.post(it["action_url"], headers={"Origin": "http://testserver"})
    assert resp.status_code == 204

    db = new_session()
    try:
        assert water_service.get(db, fixed_now.date()) == pytest.approx(1300.0)
        alert_1950 = db.scalar(
            select(PlanAlert).where(
                PlanAlert.plan_id == pid,
                PlanAlert.local_date == fixed_now.date(),
                PlanAlert.slot == "19:50",
            )
        )
        alert_1530 = db.scalar(
            select(PlanAlert).where(
                PlanAlert.plan_id == pid,
                PlanAlert.local_date == fixed_now.date(),
                PlanAlert.slot == "15:30",
            )
        )
        assert alert_1950 is not None and alert_1950.drunk_at is not None
        assert alert_1530 is not None and alert_1530.drunk_at is None
    finally:
        db.close()


# ---------------- 6. 首页胶囊：今天待补 / 不待补 / 过去日期 ----------------

def test_home_strip_water_pending_vs_next_slot_and_past_day(client, monkeypatch):
    from app.routers import dashboard as dash_router

    fixed_now = _local(2026, 11, 23, 20, 5)
    today = fixed_now.date()
    yesterday = today - timedelta(days=1)
    monkeypatch.setattr(plan_service, "now_local", lambda tz=None: fixed_now)
    monkeypatch.setattr(dash_router, "today_local", lambda: today)

    db = new_session()
    try:
        plan = _make_seven_slot_water_plan(db, today)
        for slot, st in (
            ("09:00", "quiet"),
            ("11:10", "quiet"),
            ("13:20", "quiet"),
            ("15:30", "fired"),
            ("17:40", "quiet"),
            ("19:50", "fired"),
        ):
            db.add(PlanAlert(plan_id=plan.id, local_date=today, slot=slot, status=st, created_at=_utc(2026, 11, 23, 20, 0)))
        db.commit()
        water_service.set_total(db, today, 1000.0)

        # 1. 今天且待补 2 次 -> 胶囊数据与页面显示「待补 2 次」而非「下次 22:00」
        strip = plan_service.build_home_strip(db, today, is_today=True, now=fixed_now)
        assert strip is not None
        assert strip["pills"][0]["water_pending"] == 2
        assert strip["pills"][0]["next_slot"] == "22:00"
    finally:
        db.close()

    html_pending = client.get("/").text
    assert "待补 2 次" in html_pending
    assert "下次 22:00" not in html_pending

    # 2. 看过去的日子 -> 不显示待补也不显示下次
    html_past = client.get(f"/?date={yesterday.isoformat()}").text
    assert "待补 " not in html_past
    assert "下次 " not in html_past

    # 3. 今天补喝到不待补（1800 ml > 1714.29，未达 2000 目标）-> 显示「下次 22:00」
    db = new_session()
    try:
        water_service.set_total(db, today, 1800.0)
        strip2 = plan_service.build_home_strip(db, today, is_today=True, now=fixed_now)
        assert strip2["pills"][0]["water_pending"] == 0
        assert strip2["pills"][0]["next_slot"] == "22:00"
    finally:
        db.close()

    html_next = client.get("/").text
    assert "待补 " not in html_next
    assert "下次 22:00" in html_next
