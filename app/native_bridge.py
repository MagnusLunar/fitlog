"""安卓原生（AlarmManager / 通知）调用 Python 的入口（任务 053）。

闹钟接收器、通知按钮接收器在 Chaquopy 里直接调用本模块，不经过 HTTP、也不需要启动 uvicorn：
- init：设置数据目录 / 时区并升级数据库（不启动服务；服务已在运行时什么都不做）；
- due_json：到点时实时认领到期提醒（等价于电脑版的 POST /plans/due，规则完全一致）；
- schedule_json：未来 7 天内所有需要「醒来检查」的时间点，原生端缓存后只给最近的一个排闹钟；
- action_json：通知上「喝了 X ml / 完成」按钮，后台记一次；
- snooze_check_json：「稍后」到点时按当前数据重新判断还要不要提醒。

所有返回值都是 JSON 字符串。需要当前时间的函数都接受可选的 now，便于测试固定时间。
电脑上也可以直接导入测试，不依赖任何 Android / Java API。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import android_entry, timeutil
from app.db import new_session, run_migrations
from app.models import Plan, PlanAlert, PlanCheckin
from app.services import plans as plan_service
from app.services import water as water_service
from app.services.plans import PlanError, _as_local
from app.timeutil import logical_day, logical_day_end

_TAG_RE = re.compile(r"^plan-(\d+)-(\d{4}-\d{2}-\d{2})-(\d{2}:\d{2})$")

# 已经初始化过的 (数据目录, 时区)；用于让 init 幂等
_inited: tuple[str, str] | None = None


# ---------------- 初始化 ----------------

def init(data_dir: str, tz_name: str = "") -> str:
    """闹钟接收器用：把进程配置成 APP 模式并升级数据库，但不启动 uvicorn。幂等。

    返回 "server"（内嵌服务正在运行，直接复用，什么都不做）、"already"（本进程已初始化过）
    或 "ready"（这次完成了初始化）。迁移会在这里先跑一遍，覆盖「刚升级完 APP、
    还没打开过，闹钟就先触发」的情况。
    """
    global _inited

    if android_entry.is_server_running():
        return "server"
    key = (data_dir, tz_name or "")
    # 和 android_entry.start_server 共用一把锁：两边不会同时改环境变量 / 重置数据库引擎
    with android_entry._lock:
        if android_entry.is_server_running():
            return "server"
        if _inited == key:
            return "already"
        android_entry.configure_runtime(data_dir, tz_name)
        run_migrations()
        timeutil.day_start_hour()  # 先把「一天从几点开始」读进缓存
        _inited = key
        return "ready"


# ---------------- 内容生成（与电脑版 claim_due 的文案一致） ----------------

def _plan_items_context(db: Session, plans: list[Plan], day: date) -> tuple[float, float, dict[int, int]]:
    """返回 (当天总饮水量, 饮水目标, {计划id: 当天已打卡次数})。"""
    goal = plan_service.water_goal_ml(db)
    water_ml = water_service.total(db, day) if any(p.kind == "water" for p in plans) else 0.0
    ids = [p.id for p in plans]
    counts: dict[int, int] = {}
    if ids:
        counts = dict(
            db.execute(
                select(PlanCheckin.plan_id, func.count(PlanCheckin.id))
                .where(PlanCheckin.plan_id.in_(ids), PlanCheckin.local_date == day)
                .group_by(PlanCheckin.plan_id)
            ).all()
        )
    return water_ml, goal, counts


def _build_item(
    db: Session,
    plan: Plan,
    idx: int,
    total_n: int,
    slot: str,
    day: date,
    at: datetime,
    *,
    water_ml: float,
    goal: float,
) -> dict:
    """某个计划某个时间点的通知内容，字段和 claim_due 一致，另加 plan_id / slot / kind / local_date。"""
    tag = f"plan-{plan.id}-{day.isoformat()}-{slot}"
    if plan.kind == "water":
        states = plan_service.water_slot_states(db, plan, day, now=at, total_ml=water_ml, goal=goal)
        pending_n = sum(1 for st in states if st.state == "pending")
        item = {
            "tag": tag,
            "title": "该喝水了 💧",
            "body": f"已喝 {int(round(water_ml))} / {int(round(goal))} ml · 待补 {pending_n} 次",
            "action_label": f"喝了 {plan.amount_ml} ml",
            "action_url": f"/plans/{plan.id}/water-slot?slot={slot}&op=drink",
        }
    else:
        item = {
            "tag": tag,
            "title": plan.name,
            "body": f"第 {idx} / {total_n} 次 · {slot}",
            "action_label": "完成",
            "action_url": f"/plans/{plan.id}/tap",
        }
    item.update(plan_id=plan.id, slot=slot, kind=plan.kind, local_date=day.isoformat(),
                day_end_ms=_day_end_ms(day, at.tzinfo))
    return item


def _day_end_ms(day: date, tz=None) -> int:
    """逻辑日 day 结束的时间戳（毫秒）。原生端「稍后」用它判断 30 分钟后是不是已经不是同一天。"""
    return int(logical_day_end(day, tz).timestamp() * 1000)


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ---------------- 到点认领 ----------------

def due_json(now: datetime | None = None) -> str:
    """到点时调用：认领所有到期的提醒（写 PlanAlert），返回要弹的通知列表。

    规则就是 plans.claim_due：已完成 / 饮水不落后不打扰，迟到超过 15 分钟记 missed 不弹。
    """
    with new_session() as db:
        items = plan_service.claim_due(db, now)
        kinds = {pid: kind for pid, kind in db.execute(select(Plan.id, Plan.kind)).all()}
        out: list[dict] = []
        for item in items:
            m = _TAG_RE.match(item.get("tag", ""))
            if not m:
                continue
            pid = int(m.group(1))
            day = date.fromisoformat(m.group(2))
            out.append({**item, "plan_id": pid, "slot": m.group(3), "kind": kinds.get(pid, "count"),
                        "local_date": m.group(2), "day_end_ms": _day_end_ms(day)})
    return _dumps(out)


# ---------------- 未来 7 天的醒来时间点 ----------------

def schedule_json(days: int = 7, now: datetime | None = None) -> str:
    """从现在起 days 天内所有需要醒来检查的时间点，按时间升序。

    范围：开了提醒、当天在计划内、设了时间点的计划；已过的时间点、已有 PlanAlert 的、
    早于计划创建时间的不算。每项带兜底内容（body 按「之后不再有变化」估算），
    Python 起不来时原生端用它直接弹通知（兜底时不写 PlanAlert）。
    """
    now_dt = _as_local(now)
    today = logical_day(now_dt)
    horizon = now_dt + timedelta(days=days)
    last_day = logical_day(horizon)

    entries: list[dict] = []
    with new_session() as db:
        plans = [p for p in plan_service.list_plans(db) if p.remind and p.time_list]
        if not plans:
            return "[]"
        water_today, goal, counts_today = _plan_items_context(db, plans, today)
        alerts: set[tuple[int, date, str]] = {
            (pid, d, slot)
            for pid, d, slot in db.execute(
                select(PlanAlert.plan_id, PlanAlert.local_date, PlanAlert.slot).where(
                    PlanAlert.plan_id.in_([p.id for p in plans]),
                    PlanAlert.local_date >= today,
                    PlanAlert.local_date <= last_day,
                )
            ).all()
        }

        for offset in range((last_day - today).days + 1):
            day = today + timedelta(days=offset)
            water_ml = water_today if offset == 0 else 0.0
            for plan in plans:
                if not plan_service.is_scheduled_on(plan, day):
                    continue
                slots = plan.time_list
                created = plan_service.plan_created_local(plan)
                for idx, slot in enumerate(slots, start=1):
                    at = plan_service.slot_datetime(day, slot, now_dt.tzinfo)
                    if at <= now_dt or at > horizon or at < created:
                        continue
                    if (plan.id, day, slot) in alerts:
                        continue
                    item = _build_item(db, plan, idx, len(slots), slot, day, at, water_ml=water_ml, goal=goal)
                    item["at_ms"] = int(at.timestamp() * 1000)
                    entries.append(item)

    entries.sort(key=lambda e: (e["at_ms"], e["plan_id"], e["slot"]))
    return _dumps(entries)


# ---------------- 通知按钮：喝了 / 完成 ----------------

def _fail(error: str, *, already: bool = False) -> str:
    out: dict = {"ok": False, "error": error}
    if already:
        out["already"] = True
    return _dumps(out)


def action_json(kind: str, plan_id: int, slot: str, local_date: str = "", now: datetime | None = None) -> str:
    """通知上「喝了 X ml / 完成」按钮：后台记一次。同一个按钮连点两次只记一次。

    local_date 是通知所属的日期（可选）；通知跨过午夜后再点，返回「已过期」而不是记到今天。
    """
    now_dt = _as_local(now)
    today = logical_day(now_dt)
    with new_session() as db:
        try:
            plan = db.get(Plan, int(plan_id))
            if plan is None:
                return _fail("这个计划已被删除")
            if kind and plan.kind != kind:
                return _fail("计划类型已变化")
            if local_date and local_date != today.isoformat():
                return _fail("这条提醒已过期")
            slots = plan.time_list
            if slot not in slots:
                return _fail("该时间点已不在计划中")

            if plan.kind == "water":
                # drunk_at 防重：该时间点已经喝过时返回 False，不会再加一次量
                changed = plan_service.water_slot_op(db, plan, slot=slot, op="drink", now=now_dt)
                db.commit()
                total = int(round(water_service.total(db, today)))
                goal = int(round(plan_service.water_goal_ml(db)))
                if not changed:
                    return _fail(f"这一次已经记过 · 已喝 {total} / {goal} ml", already=True)
                return _dumps({"ok": True, "text": f"已记录 · 已喝 {total} / {goal} ml"})

            # 打卡：第 idx 个时间点对应「至少完成 idx 次」，已经达到就不再加（防连点）
            idx = slots.index(slot) + 1
            target = plan_service.target_count(plan)
            done = len(plan_service.checkins_for_day(db, plan.id, today))
            if done >= idx:
                return _fail(f"这一次已经记过 · 已完成 {done} / {target} 次", already=True)
            plan_service.tap(db, plan, now=now_dt)
            db.commit()
            done = len(plan_service.checkins_for_day(db, plan.id, today))
            return _dumps({"ok": True, "text": f"已记录 {done} / {target} 次"})
        except (PlanError, water_service.WaterError) as exc:
            db.rollback()
            return _fail(str(exc))


# ---------------- 「稍后」到点复查 ----------------

def snooze_check_json(plan_id: int, slot: str, local_date: str = "", now: datetime | None = None) -> str:
    """「稍后」30 分钟到点时调用：按当前数据看这个时间点还该不该提醒。

    该提醒返回和 claim_due 同格式的条目（正文用最新进度），不该返回 null。不写 PlanAlert
    （原来那条提醒已经记过了）。
    """
    now_dt = _as_local(now)
    today = logical_day(now_dt)
    if local_date and local_date != today.isoformat():
        return "null"
    with new_session() as db:
        plan = db.get(Plan, int(plan_id))
        if plan is None or not plan.remind or not plan_service.is_scheduled_on(plan, today):
            return "null"
        slots = plan.time_list
        if slot not in slots:
            return "null"
        idx = slots.index(slot) + 1
        water_ml, goal, counts = _plan_items_context(db, [plan], today)
        fire = plan_service.should_fire(
            plan,
            idx,
            len(slots),
            done_count=counts.get(plan.id, 0),
            water_ml=water_ml,
            water_goal=goal,
        )
        if not fire:
            return "null"
        item = _build_item(db, plan, idx, len(slots), slot, today, now_dt, water_ml=water_ml, goal=goal)
    return _dumps(item)
