"""计划与提醒功能的单元测试与路由测试。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import new_session
from app.models import Plan, PlanAlert, PlanCheckin, WaterLog
from app.services import plans as plan_service
from app.services import water as water_service
from app.services.plans import PlanError
from app.settings_store import Goals
from app.timeutil import get_tz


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


def _local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=get_tz())


# ---------------- 1. 饮水时间点生成 ----------------

def test_generate_water_times_9_to_22_seven():
    slots = plan_service.generate_water_times("09:00", "22:00", 7)
    assert slots == ["09:00", "11:10", "13:20", "15:30", "17:40", "19:50", "22:00"]


def test_generate_water_times_single_and_validation():
    assert plan_service.generate_water_times("10:00", "20:00", 1) == ["10:00"]
    with pytest.raises(PlanError):
        plan_service.generate_water_times("22:00", "09:00", 3)
    with pytest.raises(PlanError):
        plan_service.generate_water_times("09:00", "22:00", 0)
    with pytest.raises(PlanError):
        plan_service.generate_water_times("09:00", "22:00", 25)


# ---------------- 2. 「落后才提醒」判断 ----------------

def test_should_fire_count_plan():
    db = new_session()
    try:
        p = plan_service.create_plan(db, name="肩部康复", kind="count", times=["12:30", "20:00"])
        # 第 1 个点（k=1）：做了 0 次要弹，提前做了 1 次不弹
        assert plan_service.should_fire(p, 1, 2, done_count=0) is True
        assert plan_service.should_fire(p, 1, 2, done_count=1) is False
        # 第 2 个点（k=2）：做了 1 次要弹，做了 2 次（已完成）不弹
        assert plan_service.should_fire(p, 2, 2, done_count=1) is True
        assert plan_service.should_fire(p, 2, 2, done_count=2) is False
    finally:
        db.close()


def test_should_fire_water_behind_only_on_and_off():
    db = new_session()
    try:
        p = plan_service.create_plan(
            db, name="饮水", kind="water",
            times=["09:00", "13:00", "17:00", "21:00"],
            behind_only=True,
        )
        # 目标 2000，共 4 个检查点：k=2 时应喝 1000
        assert plan_service.should_fire(p, 2, 4, water_ml=999, water_goal=2000) is True
        assert plan_service.should_fire(p, 2, 4, water_ml=1000, water_goal=2000) is False
        # 已达标一律不弹
        assert plan_service.should_fire(p, 4, 4, water_ml=2000, water_goal=2000) is False

        # behind_only 关：只要没喝够总目标就弹
        p.behind_only = False
        assert plan_service.should_fire(p, 2, 4, water_ml=1500, water_goal=2000) is True
        assert plan_service.should_fire(p, 2, 4, water_ml=2000, water_goal=2000) is False
    finally:
        db.close()


# ---------------- 3. claim_due 认领规则 ----------------

def test_claim_due_rules():
    db = new_session()
    try:
        # 2026-11-22 是周日 (weekday() == 6)
        created_at = _local(2026, 11, 22, 10, 0)
        p_rehab = plan_service.create_plan(
            db, name="肩部康复", kind="count", times=["09:00", "11:00", "12:30", "20:00"],
            weekdays="1111111", remind=True, now=created_at,
        )
        p_muted = plan_service.create_plan(
            db, name="静音计划", kind="count", times=["12:30"],
            weekdays="1111111", remind=False, now=created_at,
        )
        # 仅周一三五（周日不做）
        p_mwf = plan_service.create_plan(
            db, name="拉伸", kind="count", times=["12:30"],
            weekdays="1010100", remind=True, now=created_at,
        )
        # 饮水计划：在 12:30 时检查点 1/2，应喝 1000
        p_water = plan_service.create_plan(
            db, name="饮水", kind="water", times=["12:30", "20:00"],
            amount_ml=300, weekdays="1111111", remind=True, behind_only=True, now=created_at,
        )

        # 12:40 轮询：
        # - 09:00 早于 created_at (10:00) → 跳过，不写 alert
        # - 11:00 已过 100 分钟 (>15 分钟) → 记 missed，不弹
        # - 12:30 在 15 分钟窗口内 → 触发 fired（rehab 和 water）
        # - 20:00 还没到 → 跳过
        # - p_muted（remind=False）和 p_mwf（周日不做）→ 跳过
        now = _local(2026, 11, 22, 12, 40)
        items = plan_service.claim_due(db, now=now)
        tags = {it["tag"] for it in items}
        assert tags == {
            f"plan-{p_rehab.id}-2026-11-22-12:30",
            f"plan-{p_water.id}-2026-11-22-12:30",
        }

        alerts = {
            (a.plan_id, a.slot): a.status
            for a in db.scalars(select(PlanAlert)).all()
        }
        assert (p_rehab.id, "09:00") not in alerts
        assert alerts[(p_rehab.id, "11:00")] == "missed"
        assert alerts[(p_rehab.id, "12:30")] == "fired"
        assert (p_rehab.id, "20:00") not in alerts
        assert (p_muted.id, "12:30") not in alerts
        assert (p_mwf.id, "12:30") not in alerts
        assert alerts[(p_water.id, "12:30")] == "fired"

        # 重复认领：同一个时间点不会再弹
        assert plan_service.claim_due(db, now=now) == []

        # 20:05 之前如果把饮水喝满 2000，20:00 记 quiet 不弹
        water_service.set_total(db, date(2026, 11, 22), 2000.0)
        items2 = plan_service.claim_due(db, now=_local(2026, 11, 22, 20, 5))
        assert len(items2) == 1
        assert items2[0]["title"] == "肩部康复"
        alerts2 = {
            (a.plan_id, a.slot): a.status
            for a in db.scalars(select(PlanAlert)).all()
        }
        assert alerts2[(p_water.id, "20:00")] == "quiet"
    finally:
        db.close()


def test_late_slot_quiet_vs_missed_and_readonly_status():
    """晚于 15 分钟的 slot 与页面只读状态：不落后/已完成算 quiet，真正落后才算 missed。"""
    db = new_session()
    try:
        day = date(2026, 11, 22)
        created_at = _local(2026, 11, 22, 8, 0)
        # 饮水：4 个点 09:00 / 12:00 / 15:00 / 18:00，目标 2000 -> 第 1 点应喝 500，第 2 点应喝 1000
        p_water = plan_service.create_plan(
            db, name="饮水", kind="water",
            times=["09:00", "12:00", "15:00", "18:00"],
            weekdays="1111111", remind=True, behind_only=True, now=created_at,
        )
        # 打卡 A：10:00、11:00 共 2 次，已经提前做满 2 次
        p_done = plan_service.create_plan(
            db, name="已做够打卡", kind="count",
            times=["10:00", "11:00"],
            weekdays="1111111", remind=True, now=created_at,
        )
        plan_service.check(db, p_done, now=_local(2026, 11, 22, 9, 10))
        plan_service.check(db, p_done, now=_local(2026, 11, 22, 9, 20))

        # 打卡 B：09:30、10:30、11:30 共 3 次，尚未做（用于测真正落后 + 页面只读状态）
        p_behind = plan_service.create_plan(
            db, name="落后打卡", kind="count",
            times=["09:30", "10:30", "11:30"],
            weekdays="1111111", remind=True, now=created_at,
        )
        # 打卡 C：提醒关闭（已过无记录不应显示状态）
        p_muted = plan_service.create_plan(
            db, name="静音打卡", kind="count",
            times=["09:30", "10:30"],
            weekdays="1111111", remind=False, now=created_at,
        )

        # 场景 1：页面只读状态（尚未调用 claim_due，无 alert 记录）
        # 当前喝了 600 ml：13:00 时，09:00(应喝500) 不落后 -> quiet；12:00(应喝1000) 落后 -> missed
        water_service.set_total(db, day, 600.0)
        view = plan_service.build_today_view(db, now=_local(2026, 11, 22, 13, 0))
        water_rows = {
            r.slot: (r.alert_status, r.alert_label)
            for r in view["timeline_rows"]
            if r.row_type == "slot_water"
        }
        assert water_rows["09:00"] == ("quiet", "不落后，未提醒")
        assert water_rows["12:00"] == ("missed", "错过")
        assert water_rows["15:00"] == ("wait", "待检查")

        # 落后打卡的第 2、3 个 slot（第 1 个带完成按钮）已过且无记录 -> missed
        behind_rows = {
            r.slot: (r.alert_status, r.alert_label)
            for r in view["timeline_rows"]
            if r.row_type == "slot_count" and r.plan.id == p_behind.id
        }
        assert behind_rows["10:30"] == ("missed", "错过")
        assert behind_rows["11:30"] == ("missed", "错过")

        # 提醒关着的计划：第 2 个 slot 已过但不显示 missed，而是默认待完成（alert_status 为空）
        muted_rows = {
            r.slot: (r.alert_status, r.alert_label)
            for r in view["timeline_rows"]
            if r.row_type == "slot_count" and r.plan.id == p_muted.id
        }
        assert muted_rows["10:30"] == ("", "待完成")

        # 饮水喝满 2000 ml 后，只读状态下 09:00 和 12:00 都是 quiet
        water_service.set_total(db, day, 2000.0)
        view_full = plan_service.build_today_view(db, now=_local(2026, 11, 22, 13, 0))
        water_rows_full = {
            r.slot: r.alert_status
            for r in view_full["timeline_rows"]
            if r.row_type == "slot_water"
        }
        assert water_rows_full["09:00"] == "quiet"
        assert water_rows_full["12:00"] == "quiet"

        # 场景 2：claim_due 在 13:00 认领（全部早于 13:00 超过 15 分钟）
        # 饮水已喝够 2000 ml -> 09:00 和 12:00 均记 quiet（不弹）
        # 打卡已做够 -> 10:00 和 11:00 均记 quiet（不弹）
        # 落后打卡未做 -> 09:30 / 10:30 / 11:30 均记 missed（不弹）
        fired = plan_service.claim_due(db, now=_local(2026, 11, 22, 13, 0))
        assert fired == []
        alerts = {
            (a.plan_id, a.slot): a.status
            for a in db.scalars(select(PlanAlert)).all()
        }
        assert alerts[(p_water.id, "09:00")] == "quiet"
        assert alerts[(p_water.id, "12:00")] == "quiet"
        assert alerts[(p_done.id, "10:00")] == "quiet"
        assert alerts[(p_done.id, "11:00")] == "quiet"
        assert alerts[(p_behind.id, "09:30")] == "missed"
        assert alerts[(p_behind.id, "10:30")] == "missed"
        assert alerts[(p_behind.id, "11:30")] == "missed"

        # 场景 3：饮水未喝够时（清空后只有 600 ml），15:30 认领 15:00(应喝 1500，晚到 30 分钟且落后) -> missed
        water_service.set_total(db, day, 600.0)
        fired2 = plan_service.claim_due(db, now=_local(2026, 11, 22, 15, 30))
        assert fired2 == []
        alerts2 = {
            (a.plan_id, a.slot): a.status
            for a in db.scalars(select(PlanAlert)).all()
        }
        assert alerts2[(p_water.id, "15:00")] == "missed"
    finally:
        db.close()


# ---------------- 4. 打卡 / 撤销 & 饮水 tap / undo ----------------

def test_count_check_and_undo():
    db = new_session()
    try:
        p = plan_service.create_plan(db, name="康复", kind="count", times=["12:30", "20:00"])
        t1 = _local(2026, 11, 22, 12, 46)
        t2 = _local(2026, 11, 22, 20, 10)
        t3 = _local(2026, 11, 22, 21, 0)

        assert plan_service.check(db, p, now=t1) is not None
        assert plan_service.check(db, p, now=t2) is not None
        # 做够 2 次不再增加
        assert plan_service.check(db, p, now=t3) is None
        assert len(plan_service.checkins_for_day(db, p.id, date(2026, 11, 22))) == 2

        assert plan_service.undo(db, p, day=date(2026, 11, 22)) is True
        assert len(plan_service.checkins_for_day(db, p.id, date(2026, 11, 22))) == 1
        assert plan_service.undo(db, p, day=date(2026, 11, 22)) is True
        assert plan_service.undo(db, p, day=date(2026, 11, 22)) is False
    finally:
        db.close()


def test_water_tap_and_undo_share_water_log():
    db = new_session()
    try:
        p = plan_service.create_plan(db, name="饮水", kind="water", amount_ml=300, times=["09:00"])
        day = date(2026, 11, 22)
        plan_service.water_tap(db, p, day=day)
        plan_service.water_tap(db, p, day=day)
        assert water_service.total(db, day) == 600.0
        assert water_service.get(db, day) == 600.0

        plan_service.water_undo(db, p, day=day)
        assert water_service.total(db, day) == 300.0
        plan_service.water_undo(db, p, day=day)
        plan_service.water_undo(db, p, day=day)  # 不低于 0
        assert water_service.total(db, day) == 0.0
    finally:
        db.close()


# ---------------- 5. 月历、近 7 天与统计 ----------------

def test_calendar_and_recent_7_days_and_stats():
    db = new_session()
    try:
        today = date(2026, 11, 22)  # 周日
        # 打卡计划：11-18（周三）创建，每周一三五日（1010101）2 次
        p_cnt = plan_service.create_plan(
            db, name="康复", kind="count", times=["12:30", "20:00"],
            weekdays="1010101", now=_local(2026, 11, 18, 8, 0),
        )
        # 11-18(三): 做 1 次 → part
        plan_service.check(db, p_cnt, now=_local(2026, 11, 18, 13, 0))
        # 11-19(四): 休息 → rest
        # 11-20(五): 没做 → miss
        # 11-21(六): 休息 → rest
        # 11-22(日, 今天): 没做 → pending（不算 miss！）

        cal = plan_service.build_calendar(db, p_cnt, month=date(2026, 11, 1), today=today)
        by_day = {c["day"]: c for c in cal["cells"] if not c["blank"]}
        assert by_day[date(2026, 11, 17)]["status"] == "none"   # 创建日前无状态
        assert by_day[date(2026, 11, 18)]["status"] == "part"
        assert by_day[date(2026, 11, 18)]["value"] == "1/2"
        assert by_day[date(2026, 11, 19)]["status"] == "rest"
        assert by_day[date(2026, 11, 20)]["status"] == "miss"
        assert by_day[date(2026, 11, 22)]["status"] == "pending"  # 今天不算 miss
        assert by_day[date(2026, 11, 23)]["status"] == "future"
        assert cal["stat_ok"] == 0 and cal["stat_due"] == 2 and cal["streak"] == 0

        # 补上 11-20 做满 2 次、今天 11-22 做满 2 次 → 连续 2 天（跳过周六休息日），且今天算进统计
        plan_service.check(db, p_cnt, now=_local(2026, 11, 20, 12, 30))
        plan_service.check(db, p_cnt, now=_local(2026, 11, 20, 20, 0))
        plan_service.check(db, p_cnt, now=_local(2026, 11, 22, 12, 30))
        plan_service.check(db, p_cnt, now=_local(2026, 11, 22, 20, 0))

        cal2 = plan_service.build_calendar(db, p_cnt, month=date(2026, 11, 1), today=today)
        assert cal2["stat_ok"] == 2 and cal2["stat_due"] == 3 and cal2["streak"] == 2

        r7 = plan_service.recent_7_days(db, p_cnt, today=today)
        assert len(r7["dots"]) == 7
        assert r7["dots"][-1]["is_today"] is True
        assert r7["dots"][-1]["status"] == "ok"
        assert r7["streak"] == 2

        # 饮水：用历史饮水数据（创建前也显示），按当前目标 2000 判断
        p_w = plan_service.create_plan(
            db, name="饮水", kind="water", times=["09:00"], now=_local(2026, 11, 22, 8, 0),
        )
        water_service.set_total(db, date(2026, 11, 19), 1500.0)  # part
        water_service.set_total(db, date(2026, 11, 20), 2100.0)  # ok
        water_service.set_total(db, date(2026, 11, 21), 2400.0)  # ok
        water_service.set_total(db, date(2026, 11, 22), 1000.0)  # 今天进行中 part

        wcal = plan_service.build_calendar(db, p_w, month=date(2026, 11, 1), today=today)
        w_by_day = {c["day"]: c for c in wcal["cells"] if not c["blank"]}
        assert w_by_day[date(2026, 11, 19)]["status"] == "part"
        assert w_by_day[date(2026, 11, 20)]["status"] == "ok"
        assert w_by_day[date(2026, 11, 21)]["status"] == "ok"
        assert w_by_day[date(2026, 11, 22)]["status"] == "part"
        assert wcal["stat_ok"] == 2 and wcal["stat_due"] == 21
        assert wcal["streak"] == 2
        # 日均只算有记录的日子（19/20/21：1500+2100+2400 = 6000 / 3 = 2000 ml；今天未完成不算）
        assert wcal["avg_water_ml"] == pytest.approx(2000.0)
    finally:
        db.close()


# ---------------- 6. 路由、校验、页面渲染与通知接口 ----------------

def test_routes_empty_and_sidebar_and_home_strip(client):
    # 没有计划时：/plans 显示空状态，侧边栏有「计划」，首页不出现胶囊条
    r = client.get("/plans")
    assert r.status_code == 200
    assert "还没有计划" in r.text
    assert "一键添加常用计划" in r.text
    assert 'href="/plans"' in r.text

    home = client.get("/")
    assert home.status_code == 200
    assert "hp-strip" not in home.text

    # 一键创建饮水和康复
    assert client.post("/plans/quick/water").status_code == 303
    assert client.post("/plans/quick/rehab").status_code == 303

    r2 = client.get("/plans")
    assert r2.status_code == 200
    assert "肩部康复训练" in r2.text
    assert "饮水检查" not in r2.text  # 绝不叫饮水检查

    # 首页胶囊条出现；切换到昨天不显示「下次」
    home2 = client.get("/")
    assert home2.status_code == 200
    assert "hp-strip" in home2.text
    assert "今日计划" in home2.text
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    home_y = client.get(f"/?date={yesterday}")
    assert home_y.status_code == 200
    assert "hp-strip" in home_y.text
    assert "下次 " not in home_y.text


def test_routes_crud_validation_and_cascade(client):
    # 新建饮水计划
    resp = client.post("/plans", data={
        "name": "喝水", "emoji": "💧", "kind": "water",
        "amount_ml": "300", "all_days": "1", "remind": "1", "behind_only": "1",
        "water_times": ["09:00", "15:00", "21:00"],
    })
    assert resp.status_code == 303

    # 建第二个饮水计划报错
    resp2 = client.post("/plans", data={
        "name": "第二个饮水", "emoji": "💧", "kind": "water",
        "amount_ml": "300", "all_days": "1", "water_times": ["10:00"],
    })
    assert resp2.status_code == 422
    assert "饮水计划最多只能建一个" in resp2.text

    # 各种校验报错
    assert client.post("/plans", data={"name": "", "kind": "count", "all_days": "1", "daily_count": "1"}).status_code == 422
    assert client.post("/plans", data={"name": "a" * 31, "kind": "count", "all_days": "1", "daily_count": "1"}).status_code == 422
    assert client.post("/plans", data={"name": "坏时间", "kind": "count", "all_days": "1", "times": ["99:00"]}).status_code == 422
    assert client.post("/plans", data={"name": "次数超限", "kind": "count", "all_days": "1", "daily_count": "25"}).status_code == 422
    assert client.post("/plans", data={"name": "不选天", "kind": "count", "daily_count": "1"}).status_code == 422

    # 新建打卡计划并编辑、切换提醒、打一次卡、删除（级联删 checkin 和 alert）
    assert client.post("/plans", data={
        "name": "康复", "emoji": "🩹", "kind": "count",
        "all_days": "1", "remind": "1", "times": ["12:30", "20:00"],
    }).status_code == 303

    db = new_session()
    try:
        rehab = db.scalar(select(Plan).where(Plan.name == "康复"))
        assert rehab is not None
        pid = rehab.id
        # 金额越界校验（编辑饮水）
        water_plan = db.scalar(select(Plan).where(Plan.kind == "water"))
        wid = water_plan.id
    finally:
        db.close()

    bad_amt = client.post(f"/plans/{wid}", data={
        "name": "喝水", "emoji": "💧", "kind": "water",
        "amount_ml": "30", "all_days": "1", "water_times": ["09:00"],
    })
    assert bad_amt.status_code == 422

    # 编辑打卡计划
    edit_page = client.get(f"/plans/{pid}/edit")
    assert edit_page.status_code == 200
    assert "康复" in edit_page.text

    assert client.post(f"/plans/{pid}", data={
        "name": "肩部康复", "emoji": "🩹", "kind": "count",
        "all_days": "1", "remind": "1", "times": ["12:30", "20:00"],
    }).status_code == 303

    # 切换提醒开关
    sw = client.post(f"/plans/{pid}/remind", data={"_switch": "1"}, headers={"HX-Request": "true"})
    assert sw.status_code == 200
    db = new_session()
    try:
        assert db.get(Plan, pid).remind is False
    finally:
        db.close()

    # 打卡一次 + 写一条 alert，然后删除计划验证级联删除
    assert client.post(f"/plans/{pid}/tap").status_code == 204
    db = new_session()
    try:
        db.add(PlanAlert(
            plan_id=pid, local_date=date.today(), slot="12:30", status="fired",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        db.commit()
    finally:
        db.close()

    assert client.post(f"/plans/{pid}/delete").status_code == 303
    db = new_session()
    try:
        assert db.get(Plan, pid) is None
        assert db.scalars(select(PlanCheckin).where(PlanCheckin.plan_id == pid)).all() == []
        assert db.scalars(select(PlanAlert).where(PlanAlert.plan_id == pid)).all() == []
    finally:
        db.close()


def test_due_endpoint_and_same_origin_post(client):
    # 创建一个 2 分钟前就到点的计划，测试 /plans/due 返回结构和带同源 Origin 的 POST
    db = new_session()
    try:
        now = plan_service._as_local()
        slot_dt = now - timedelta(minutes=2)
        # 避免跨午夜（00:00–00:01 时改为当前分钟）
        if slot_dt.date() != now.date():
            slot_dt = now
        slot_str = slot_dt.strftime("%H:%M")
        created_dt = slot_dt - timedelta(minutes=10)
        p = plan_service.create_plan(
            db, name="测试提醒", kind="count", times=[slot_str],
            weekdays="1111111", remind=True, now=created_dt,
        )
        pid = p.id
    finally:
        db.close()

    resp = client.post("/plans/due", headers={"Origin": "http://testserver"})
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 1
    item = data[0]
    for key in ("tag", "title", "body", "action_label", "action_url"):
        assert key in item and item[key]
    assert item["action_url"] == f"/plans/{pid}/tap"

    # 模拟 Service Worker 带同源 Origin 发 POST tap，不被 check_origin 拦
    tap_ok = client.post(item["action_url"], headers={"Origin": "http://testserver"})
    assert tap_ok.status_code == 204

    # 跨站 Origin 仍然被拒
    tap_bad = client.post(item["action_url"], headers={"Origin": "https://evil.example"})
    assert tap_bad.status_code == 403


def test_htmx_interactions_and_water_sync_with_diary(client):
    # 建饮水和一天两次的康复计划
    assert client.post("/plans", data={
        "name": "饮水", "emoji": "💧", "kind": "water",
        "amount_ml": "300", "all_days": "1", "remind": "1", "behind_only": "1",
        "water_times": ["09:00", "15:00"],
    }).status_code == 303
    assert client.post("/plans", data={
        "name": "肩部康复", "emoji": "🩹", "kind": "count",
        "all_days": "1", "remind": "1", "times": ["12:30", "20:00"],
    }).status_code == 303

    db = new_session()
    try:
        water_plan = db.scalar(select(Plan).where(Plan.kind == "water"))
        rehab = db.scalar(select(Plan).where(Plan.kind == "count"))
        wid, rid = water_plan.id, rehab.id
    finally:
        db.close()

    # 计划页里一天两次的打卡计划，初始只有第一个未完成 slot 有「完成」按钮，第二个显示「待完成」
    page = client.get("/plans")
    assert page.status_code == 200
    assert page.text.count(">完成</button>") == 1
    assert "待完成" in page.text
    assert "plans-row-water" in page.text

    # HTMX 点击饮水 +300 ml，返回片段并且饮食页饮水总量同步变成 300
    htmx_tap = client.post(f"/plans/{wid}/tap", headers={"HX-Request": "true"})
    assert htmx_tap.status_code == 200
    assert "300 / 2000 ml" in htmx_tap.text
    diary = client.get("/diary")
    assert diary.status_code == 200
    assert "300" in diary.text

    # HTMX 打卡一次、再撤销一次
    r_tap = client.post(f"/plans/{rid}/tap", headers={"HX-Request": "true"})
    assert r_tap.status_code == 200
    assert "撤销" in r_tap.text
    r_undo = client.post(f"/plans/{rid}/undo", headers={"HX-Request": "true"})
    assert r_undo.status_code == 200

    # 关闭饮水提醒后，时间线不再出现饮水 slot 行，但保留全天饮水行
    r_off = client.post(f"/plans/{wid}/remind", data={"_switch": "1"}, headers={"HX-Request": "true"})
    assert r_off.status_code == 200
    assert "plans-row-water" not in r_off.text
    assert "＋ 300 ml" in r_off.text

    # 月历局部刷新接口 + HX-Replace-Url
    cal = client.get(f"/plans/calendar?plan={rid}&month=2026-11", headers={"HX-Request": "true"})
    assert cal.status_code == 200
    assert cal.headers.get("HX-Replace-Url") == f"/plans?plan={rid}&month=2026-11"
    assert "2026 年 11 月" in cal.text

