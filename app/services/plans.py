"""计划与提醒的业务逻辑：打卡、饮水进度、到期提醒认领、月历与统计。

所有涉及当前时间/日期的函数都接受可选的 now / day 参数，便于测试固定时间。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import settings_store
from app.models import Plan, PlanAlert, PlanCheckin
from app.services import water as water_service
from app.settings_store import Goals
from app.timeutil import (
    date_span,
    day_start_hour,
    get_tz,
    hhmm_logical_minutes,
    logical_day,
    logical_minutes_of,
    month_nav,
    now_local,
    to_local,
    today_local,
)

PLAN_EMOJIS: tuple[str, ...] = (
    "💧", "🩹", "🧘", "⚖️", "💊", "🏃", "🛏️", "📖", "🦷", "🍎", "☀️", "📋",
)
DEFAULT_EMOJI = "📋"
VALID_KINDS = ("count", "water")
WEEKDAY_NAMES: tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
CLAIM_WINDOW_MINUTES = 15
MAX_SLOTS = 24
MIN_AMOUNT_ML = 50
MAX_AMOUNT_ML = 2000

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


class PlanError(ValueError):
    """可以直接显示给用户的业务校验错误。"""


# ---------------- 时间与基础工具 ----------------

def _as_local(now: datetime | None = None) -> datetime:
    """把 now 统一成带应用本地时区的 datetime。"""
    tz = get_tz()
    if now is None:
        return now_local(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def _to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def parse_hhmm(raw: str) -> tuple[int, int]:
    """解析 'HH:MM'，返回 (时, 分)；格式不对抛 PlanError。"""
    m = _TIME_RE.match((raw or "").strip())
    if not m:
        raise PlanError("时间格式不对，请填写如 09:00")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise PlanError("时间格式不对，小时应在 00–23、分钟应在 00–59")
    return hh, mm


def format_hhmm(hh: int, mm: int) -> str:
    return f"{hh:02d}:{mm:02d}"


def parse_times(raw_times: list[str] | tuple[str, ...]) -> list[str]:
    """清洗、校验时间列表：转成 'HH:MM'，升序、去重。"""
    cleaned: set[str] = set()
    for raw in raw_times:
        s = (raw or "").strip()
        if not s:
            continue
        hh, mm = parse_hhmm(s)
        cleaned.add(format_hhmm(hh, mm))
    if len(cleaned) > MAX_SLOTS:
        raise PlanError(f"提醒时间最多 {MAX_SLOTS} 个")
    return sorted(cleaned)


def generate_water_times(start: str = "09:00", end: str = "22:00", count: int = 7) -> list[str]:
    """在时间段 [start, end] 内均匀生成 count 个时间点（两端都算，取整到分钟）。"""
    if not isinstance(count, int) or not (1 <= count <= MAX_SLOTS):
        raise PlanError(f"提醒次数应在 1 到 {MAX_SLOTS} 之间")
    sh, sm = parse_hhmm(start)
    eh, em = parse_hhmm(end)
    s_min = sh * 60 + sm
    e_min = eh * 60 + em
    if count == 1:
        return [format_hhmm(sh, sm)]
    if e_min <= s_min:
        raise PlanError("结束时间必须晚于开始时间")
    out: list[str] = []
    for i in range(count):
        m = round(s_min + (e_min - s_min) * i / (count - 1))
        out.append(format_hhmm(m // 60, m % 60))
    return sorted(set(out))


def default_water_count(goal_ml: float, amount_ml: int = 300) -> int:
    if goal_ml <= 0 or amount_ml <= 0:
        return 7
    return max(1, min(MAX_SLOTS, math.ceil(goal_ml / amount_ml)))


def is_scheduled_on(plan: Plan, day: date) -> bool:
    """该计划在这一天是否需要做。"""
    w = plan.weekdays or ""
    return len(w) == 7 and w[day.weekday()] == "1"


def target_count(plan: Plan) -> int:
    """打卡计划当天的目标次数：设了时间用 len(times)，没设时间用 daily_count。"""
    times = plan.time_list
    if times:
        return len(times)
    return max(1, int(plan.daily_count or 1))


def plan_created_local(plan: Plan) -> datetime:
    return to_local(plan.created_at)


def slot_datetime(day: date, slot: str, tz=None) -> datetime:
    """逻辑日 day 的某个计划时刻对应的真实时间。

    早于「一天从几点开始」的时刻（如分界 4 点时的 00:30）算这一天的末尾，也就是次日自然日的 00:30。
    分界为 0 时就是 day 当天的 hh:mm。
    """
    hh, mm = parse_hhmm(slot)
    if hh < day_start_hour():
        day = day + timedelta(days=1)
    return datetime.combine(day, dt_time(hh, mm), tzinfo=tz or get_tz())


def slot_is_after(slot: str, now_dt: datetime) -> bool:
    """计划时刻 slot 在「逻辑时钟」上是否晚于现在（还没到）。分钟精度，和原来的 HH:MM 字符串比较一致。"""
    return hhmm_logical_minutes(slot) > logical_minutes_of(now_dt)


def slot_not_after(slot: str, now_dt: datetime) -> bool:
    """计划时刻 slot 是否已到或已过。"""
    return hhmm_logical_minutes(slot) <= logical_minutes_of(now_dt)


def format_weekdays(weekdays: str) -> str:
    if weekdays == "1111111":
        return "每天"
    if weekdays == "1111100":
        return "工作日"
    if weekdays == "0000011":
        return "周末"
    picked = [WEEKDAY_NAMES[i] for i in range(7) if i < len(weekdays) and weekdays[i] == "1"]
    if not picked:
        return ""
    if len(picked) == 1:
        return picked[0]
    return "周" + " / ".join(name[1:] for name in picked)


def format_slot_short(slot: str) -> str:
    """用于摘要文案展示，如 '09:00' -> '9:00'。"""
    return slot[1:] if slot.startswith("0") and len(slot) == 5 else slot


def plan_summary_text(plan: Plan, water_goal: float) -> str:
    """右栏「我的计划」一行设置摘要。"""
    wd = format_weekdays(plan.weekdays)
    times = plan.time_list
    if plan.kind == "water":
        parts = [f"{wd} {int(round(water_goal))} ml", f"每次 {plan.amount_ml} ml"]
        if times:
            if len(times) >= 2:
                parts.append(f"{format_slot_short(times[0])}–{format_slot_short(times[-1])} 提醒 {len(times)} 次")
            else:
                parts.append(f"{format_slot_short(times[0])} 提醒")
        else:
            parts.append("不设提醒点")
        return " · ".join(parts)

    n = target_count(plan)
    if times:
        t_str = "、".join(times)
        if n > 1:
            return f"{wd} {n} 次 · {t_str}"
        return f"{wd} · {t_str}"
    if n > 1:
        return f"{wd} {n} 次 · 不定时"
    return f"{wd} · 不定时"


def next_scheduled_label(plan: Plan, after_day: date) -> str:
    """休息日提示用：找下次要做的周几和第一个时间点，如 '周一 21:30'。"""
    times = plan.time_list
    first_t = f" {times[0]}" if times else ""
    for offset in range(1, 8):
        cand = after_day + timedelta(days=offset)
        if is_scheduled_on(plan, cand):
            return f"{WEEKDAY_NAMES[cand.weekday()]}{first_t}"
    return ""


def water_goal_ml(db: Session) -> float:
    return float(settings_store.load(db, Goals).water_ml)


# ---------------- 完成度与提醒判定 ----------------

# ---------------- 计划和记录联动自动打卡（任务 059） ----------------

LINK_LABELS = {"": "不关联", "weight": "记了体重就算完成", "exercise": "当天有运动记录就算完成"}
LINK_DONE_TEXT = {"weight": "已记体重", "exercise": "已运动"}
_LINK_WORDS = {"weight": ("体重", "称重"), "exercise": ("运动", "训练", "健身", "跑步")}


def _clean_link(kind: str, link: str | None) -> str | None:
    """只有打卡计划能关联记录（其他类型一律存 None）；不认识的值报错。"""
    if kind != "count":
        return None
    link = (link or "").strip()
    if link and link not in LINK_DONE_TEXT:
        raise PlanError("「自动完成」的选项无效")
    return link or None


def link_default_for_name(name: str) -> str:
    """新建打卡计划时按名称给「自动完成」的默认值（只是默认，用户可以改）。"""
    name = name or ""
    for key, words in _LINK_WORDS.items():
        if any(w in name for w in words):
            return key
    return ""


def plan_link(plan: Plan) -> str:
    return plan.link if plan.kind == "count" and plan.link in LINK_DONE_TEXT else ""


def auto_done_days(db: Session, plan: Plan, start: date, end: date) -> set[date]:
    """关联了记录的打卡计划：start~end 之间哪些（逻辑）日有对应记录。记录的 local_date 本来就是逻辑日。"""
    link = plan_link(plan)
    if not link:
        return set()
    if link == "weight":
        from app.models import Weight
        stmt = select(Weight.local_date).where(Weight.local_date >= start, Weight.local_date <= end)
    else:
        from app.models import Exercise
        stmt = select(Exercise.local_date).where(Exercise.local_date >= start, Exercise.local_date <= end).distinct()
    return set(db.scalars(stmt))


def is_auto_done(db: Session, plan: Plan, day: date) -> bool:
    return day in auto_done_days(db, plan, day, day)


def effective_count(plan: Plan, manual: int, auto: bool) -> int:
    """手动打卡次数和自动完成取大的：自动完成相当于打满 target_count 次。"""
    return max(manual, target_count(plan)) if auto else manual


def is_completed(
    plan: Plan,
    *,
    done_count: int = 0,
    water_ml: float = 0.0,
    water_goal: float = 2000.0,
) -> bool:
    if plan.kind == "water":
        return water_goal > 0 and water_ml >= water_goal
    return done_count >= target_count(plan)


def should_fire(
    plan: Plan,
    slot_index: int,
    total_slots: int,
    *,
    done_count: int = 0,
    water_ml: float = 0.0,
    water_goal: float = 2000.0,
) -> bool:
    """到达第 slot_index（1-based，共 total_slots 个）检查点时是否要弹通知。"""
    if is_completed(plan, done_count=done_count, water_ml=water_ml, water_goal=water_goal):
        return False
    if plan.kind == "count":
        return done_count < slot_index
    # 饮水
    if plan.behind_only and total_slots > 0:
        expected = water_goal * slot_index / total_slots
        return water_ml < expected
    return water_ml < water_goal


# ---------------- CRUD ----------------

def list_plans(db: Session) -> list[Plan]:
    return list(db.scalars(select(Plan).order_by(Plan.sort_order, Plan.id)))


def get_plan(db: Session, plan_id: int) -> Plan | None:
    return db.get(Plan, plan_id)


def has_water_plan(db: Session, exclude_id: int | None = None) -> bool:
    stmt = select(Plan.id).where(Plan.kind == "water")
    if exclude_id is not None:
        stmt = stmt.where(Plan.id != exclude_id)
    return db.scalar(stmt) is not None


def _validate_plan_fields(
    db: Session,
    *,
    name: str,
    emoji: str,
    kind: str,
    times: list[str],
    daily_count: int,
    amount_ml: int,
    weekdays: str,
    exclude_id: int | None = None,
) -> tuple[str, str, str, list[str], int, int, str]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise PlanError("请填写计划名称")
    if len(clean_name) > 30:
        raise PlanError("计划名称不能超过 30 个字")

    clean_emoji = (emoji or "").strip() or DEFAULT_EMOJI
    if len(clean_emoji) > 16:
        raise PlanError("图标无效")

    if kind not in VALID_KINDS:
        raise PlanError("计划类型无效")

    if kind == "water" and has_water_plan(db, exclude_id=exclude_id):
        raise PlanError("饮水计划最多只能建一个，请直接编辑现有饮水计划")

    clean_times = parse_times(times)

    if len(weekdays or "") != 7 or any(ch not in ("0", "1") for ch in weekdays):
        raise PlanError("重复日期格式无效")
    if "1" not in weekdays:
        raise PlanError("至少选择一天")

    if kind == "water":
        if not isinstance(amount_ml, int) or not (MIN_AMOUNT_ML <= amount_ml <= MAX_AMOUNT_ML):
            raise PlanError(f"每次饮水量必须在 {MIN_AMOUNT_ML} 到 {MAX_AMOUNT_ML} ml 之间")
        clean_daily_count = max(1, len(clean_times)) if clean_times else 1
        clean_amount_ml = amount_ml
    else:
        if clean_times:
            clean_daily_count = len(clean_times)
        else:
            if not isinstance(daily_count, int) or not (1 <= daily_count <= MAX_SLOTS):
                raise PlanError(f"每天次数必须在 1 到 {MAX_SLOTS} 之间")
            clean_daily_count = daily_count
        clean_amount_ml = 300

    return clean_name, clean_emoji, kind, clean_times, clean_daily_count, clean_amount_ml, weekdays


def create_plan(
    db: Session,
    *,
    name: str,
    emoji: str = DEFAULT_EMOJI,
    kind: str = "count",
    times: list[str] | None = None,
    daily_count: int = 1,
    amount_ml: int = 300,
    weekdays: str = "1111111",
    remind: bool = True,
    behind_only: bool = True,
    link: str = "",
    now: datetime | None = None,
) -> Plan:
    clean_name, clean_emoji, kind, clean_times, clean_daily_count, clean_amount_ml, weekdays = _validate_plan_fields(
        db,
        name=name,
        emoji=emoji,
        kind=kind,
        times=list(times or []),
        daily_count=daily_count,
        amount_ml=amount_ml,
        weekdays=weekdays,
    )
    max_order = db.scalar(select(func.max(Plan.sort_order)))
    sort_order = (max_order + 1) if max_order is not None else 0
    created_utc = _to_utc_naive(_as_local(now))
    plan = Plan(
        name=clean_name,
        emoji=clean_emoji,
        kind=kind,
        times=json.dumps(clean_times, ensure_ascii=False),
        daily_count=clean_daily_count,
        amount_ml=clean_amount_ml,
        weekdays=weekdays,
        remind=bool(remind),
        behind_only=bool(behind_only) if kind == "water" else True,
        sort_order=sort_order,
        created_at=created_utc,
        link=_clean_link(kind, link),
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return plan


def update_plan(
    db: Session,
    plan: Plan,
    *,
    name: str,
    emoji: str,
    kind: str,
    times: list[str] | None = None,
    daily_count: int = 1,
    amount_ml: int = 300,
    weekdays: str = "1111111",
    remind: bool = True,
    behind_only: bool = True,
    link: str = "",
) -> Plan:
    clean_name, clean_emoji, kind, clean_times, clean_daily_count, clean_amount_ml, weekdays = _validate_plan_fields(
        db,
        name=name,
        emoji=emoji,
        kind=kind,
        times=list(times or []),
        daily_count=daily_count,
        amount_ml=amount_ml,
        weekdays=weekdays,
        exclude_id=plan.id,
    )
    plan.name = clean_name
    plan.emoji = clean_emoji
    plan.kind = kind
    plan.times = json.dumps(clean_times, ensure_ascii=False)
    plan.daily_count = clean_daily_count
    plan.amount_ml = clean_amount_ml
    plan.weekdays = weekdays
    plan.remind = bool(remind)
    plan.behind_only = bool(behind_only) if kind == "water" else True
    plan.link = _clean_link(kind, link)
    db.commit()
    db.refresh(plan)
    return plan


def toggle_remind(db: Session, plan: Plan, remind: bool | None = None) -> Plan:
    plan.remind = (not plan.remind) if remind is None else bool(remind)
    db.commit()
    db.refresh(plan)
    return plan


def delete_plan(db: Session, plan: Plan) -> None:
    db.delete(plan)
    db.commit()


def create_quick_preset(db: Session, preset: str, now: datetime | None = None) -> Plan:
    """空状态一键创建的两个默认计划。"""
    if preset == "water":
        goal = water_goal_ml(db)
        n = default_water_count(goal, 300)
        return create_plan(
            db,
            name="饮水",
            emoji="💧",
            kind="water",
            times=generate_water_times("09:00", "22:00", n),
            amount_ml=300,
            weekdays="1111111",
            remind=True,
            behind_only=True,
            now=now,
        )
    if preset == "rehab":
        return create_plan(
            db,
            name="肩部康复训练",
            emoji="🩹",
            kind="count",
            times=["20:00"],
            daily_count=1,
            weekdays="1111111",
            remind=True,
            now=now,
        )
    raise PlanError("未知的预设模板")


# ---------------- 打卡与饮水操作 ----------------

def checkins_for_day(db: Session, plan_id: int, day: date) -> list[PlanCheckin]:
    return list(
        db.scalars(
            select(PlanCheckin)
            .where(PlanCheckin.plan_id == plan_id, PlanCheckin.local_date == day)
            .order_by(PlanCheckin.done_at, PlanCheckin.id)
        )
    )


def check(db: Session, plan: Plan, now: datetime | None = None) -> PlanCheckin | None:
    """打卡一次。已做够 N 次时不再加。"""
    if plan.kind != "count":
        raise PlanError("饮水计划请记录饮水")
    now_dt = _as_local(now)
    day = logical_day(now_dt)
    existing = checkins_for_day(db, plan.id, day)
    if len(existing) >= target_count(plan):
        return None
    row = PlanCheckin(plan_id=plan.id, local_date=day, done_at=_to_utc_naive(now_dt))
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def undo(db: Session, plan: Plan, day: date | None = None) -> bool:
    """删除当天最后一条打卡记录。"""
    if plan.kind != "count":
        raise PlanError("饮水计划请使用饮水撤销")
    target_day = day or today_local()
    last = db.scalar(
        select(PlanCheckin)
        .where(PlanCheckin.plan_id == plan.id, PlanCheckin.local_date == target_day)
        .order_by(PlanCheckin.done_at.desc(), PlanCheckin.id.desc())
        .limit(1)
    )
    if last is None:
        return False
    db.delete(last)
    db.commit()
    return True


def water_tap(db: Session, plan: Plan, day: date | None = None) -> float:
    """饮水加一次的量，写进现有 water_logs。"""
    if plan.kind != "water":
        raise PlanError("该计划不是饮水计划")
    target_day = day or today_local()
    return water_service.add(db, target_day, float(plan.amount_ml))


def water_undo(db: Session, plan: Plan, day: date | None = None) -> float:
    """白水减一次的量，不低于 0。"""
    if plan.kind != "water":
        raise PlanError("该计划不是饮水计划")
    target_day = day or today_local()
    return water_service.add(db, target_day, -float(plan.amount_ml))


def tap(db: Session, plan: Plan, now: datetime | None = None) -> None:
    now_dt = _as_local(now)
    if plan.kind == "water":
        water_tap(db, plan, day=logical_day(now_dt))
    else:
        check(db, plan, now=now_dt)


def undo_plan(db: Session, plan: Plan, day: date | None = None) -> None:
    target_day = day or today_local()
    if plan.kind == "water":
        water_undo(db, plan, day=target_day)
    else:
        undo(db, plan, day=target_day)


def validate_backfill_day(plan: Plan, day: date, today: date | None = None) -> None:
    """校验某天是否允许补填 / 修改计划记录，不合法抛 PlanError。"""
    today = today or today_local()
    if day > today:
        raise PlanError("不能补填未来的日期")
    if plan.kind == "count" and day < logical_day(plan_created_local(plan)):
        raise PlanError("只能补填计划创建日及之后的日期")
    if not is_scheduled_on(plan, day):
        raise PlanError("这一天是休息日，无需补填")


def check_on_day(db: Session, plan: Plan, day: date) -> PlanCheckin | None:
    """为指定日期补填一次打卡。已做够 N 次时不再加。

    done_at 规则：有时间点时取第 k 个（k = 已有次数 + 1，超出则取最后一个）；
    没有时间点时取当天 12:00（本地时间转 UTC 存）。
    """
    if plan.kind != "count":
        raise PlanError("饮水计划请记录饮水")
    existing = checkins_for_day(db, plan.id, day)
    if len(existing) >= target_count(plan):
        return None
    times = plan.time_list
    if times:
        slot = times[min(len(existing), len(times) - 1)]
        done_local = slot_datetime(day, slot)
    else:
        done_local = datetime.combine(day, dt_time(12, 0), tzinfo=get_tz())
    row = PlanCheckin(plan_id=plan.id, local_date=day, done_at=_to_utc_naive(done_local))
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def backfill_day_op(
    db: Session,
    plan: Plan,
    day: date,
    op: str,
    today: date | None = None,
) -> None:
    """月历小卡片的 + / − 操作（支持过去日期及今天）。"""
    clean_op = (op or "").strip()
    if clean_op not in ("add", "undo"):
        raise PlanError("无效的操作类型")
    validate_backfill_day(plan, day, today=today)
    if plan.kind == "water":
        if clean_op == "add":
            water_tap(db, plan, day=day)
        else:
            water_undo(db, plan, day=day)
    else:
        if clean_op == "add":
            check_on_day(db, plan, day)
        else:
            undo(db, plan, day=day)


def build_day_card(
    db: Session,
    plan: Plan,
    day: date,
    today: date | None = None,
) -> dict:
    """月历单日补填小卡片的展示数据。"""
    validate_backfill_day(plan, day, today=today)
    if plan.kind == "water":
        total_ml = water_service.total(db, day)
        plain_ml = water_service.get(db, day)
        goal = water_goal_ml(db)
        return {
            "plan": plan,
            "day": day,
            "water_ml": total_ml,
            "plain_ml": plain_ml,
            "water_goal": goal,
            "water_text": _fmt_ml_num(total_ml),
            "water_goal_text": _fmt_ml_num(goal),
            "can_add": True,
            "can_undo": plain_ml > 0,
        }
    auto = is_auto_done(db, plan, day)
    done_count = effective_count(plan, len(checkins_for_day(db, plan.id, day)), auto)
    n = target_count(plan)
    return {
        "auto_text": LINK_DONE_TEXT.get(plan_link(plan), "") if auto else "",
        "plan": plan,
        "day": day,
        "done_count": done_count,
        "target_count": n,
        "can_add": done_count < n,
        "can_undo": done_count > 0,
    }


@dataclass
class WaterSlotState:
    slot: str
    slot_index: int
    total_slots: int
    state: str             # "explicit" | "auto" | "pending" | "quiet" | "wait" | ""
    drunk_time: str = ""   # 手动已喝时的本地 "HH:MM"
    alert_status: str = "" # 底层提醒状态："fired" | "missed" | "quiet" | "wait" | ""
    alert_label: str = ""  # 底层标签："已提醒" | "错过" | "不落后，未提醒" | "待检查" | ""


def water_slot_states(
    db: Session,
    plan: Plan,
    day: date,
    now: datetime | None = None,
    total_ml: float | None = None,
    goal: float | None = None,
) -> list[WaterSlotState]:
    """当天饮水计划每个提醒点的状态列表（计划页时间线、claim_due 通知正文、首页胶囊共用）。"""
    if plan.kind != "water":
        return []
    slots = plan.time_list
    if not slots:
        return []

    now_dt = _as_local(now)
    if total_ml is None:
        total_ml = water_service.total(db, day)
    if goal is None:
        goal = water_goal_ml(db)

    alerts = {
        a.slot: a
        for a in db.scalars(
            select(PlanAlert).where(PlanAlert.plan_id == plan.id, PlanAlert.local_date == day)
        )
    }

    total_n = len(slots)
    created_dt = plan_created_local(plan)

    states: list[WaterSlotState] = []
    reminded_indices: list[int] = []
    unmarked_indices: list[int] = []

    for idx, slot in enumerate(slots, start=1):
        s_dt = slot_datetime(day, slot, now_dt.tzinfo)
        if s_dt > now_dt:
            states.append(
                WaterSlotState(
                    slot=slot,
                    slot_index=idx,
                    total_slots=total_n,
                    state="wait",
                    alert_status="wait",
                    alert_label="待检查",
                )
            )
            continue

        alert = alerts.get(slot)
        if alert is not None:
            if alert.status == "quiet":
                states.append(
                    WaterSlotState(
                        slot=slot,
                        slot_index=idx,
                        total_slots=total_n,
                        state="quiet",
                        alert_status="quiet",
                        alert_label="不落后，未提醒",
                    )
                )
            elif alert.status in ("fired", "missed"):
                lbl = "已提醒" if alert.status == "fired" else "错过"
                if alert.drunk_at is not None:
                    states.append(
                        WaterSlotState(
                            slot=slot,
                            slot_index=idx,
                            total_slots=total_n,
                            state="explicit",
                            drunk_time=to_local(alert.drunk_at).strftime("%H:%M"),
                            alert_status=alert.status,
                            alert_label=lbl,
                        )
                    )
                else:
                    states.append(
                        WaterSlotState(
                            slot=slot,
                            slot_index=idx,
                            total_slots=total_n,
                            state="auto",
                            alert_status=alert.status,
                            alert_label=lbl,
                        )
                    )
                    unmarked_indices.append(len(states) - 1)
                reminded_indices.append(len(states) - 1)
            else:
                states.append(
                    WaterSlotState(
                        slot=slot,
                        slot_index=idx,
                        total_slots=total_n,
                        state="",
                        alert_status="",
                        alert_label="",
                    )
                )
        else:
            if not plan.remind or s_dt < created_dt:
                states.append(
                    WaterSlotState(
                        slot=slot,
                        slot_index=idx,
                        total_slots=total_n,
                        state="",
                        alert_status="",
                        alert_label="",
                    )
                )
            else:
                fire = should_fire(
                    plan,
                    idx,
                    total_n,
                    water_ml=total_ml,
                    water_goal=goal,
                )
                if not fire:
                    states.append(
                        WaterSlotState(
                            slot=slot,
                            slot_index=idx,
                            total_slots=total_n,
                            state="quiet",
                            alert_status="quiet",
                            alert_label="不落后，未提醒",
                        )
                    )
                else:
                    states.append(
                        WaterSlotState(
                            slot=slot,
                            slot_index=idx,
                            total_slots=total_n,
                            state="auto",
                            alert_status="missed",
                            alert_label="错过",
                        )
                    )
                    reminded_indices.append(len(states) - 1)
                    unmarked_indices.append(len(states) - 1)

    # D = 提醒过的行里（包括手动已喝的），当前总量 total_ml < line_k 的行数
    d_count = 0
    for i in reminded_indices:
        line_k = goal * states[i].slot_index / total_n
        if total_ml < line_k:
            d_count += 1

    # P = min(len(O), D)，O 里最后 P 行是待补，前面的算自动已喝
    p_count = min(len(unmarked_indices), d_count)
    if p_count > 0:
        for i in unmarked_indices[-p_count:]:
            states[i].state = "pending"

    return states


def water_slot_op(
    db: Session,
    plan: Plan,
    *,
    slot: str,
    op: str,
    now: datetime | None = None,
) -> bool:
    """饮水时间线单行补喝 / 撤销。返回 True 表示本次实际改变了饮水记录。"""
    if plan.kind != "water":
        raise PlanError("该计划不是饮水计划")
    clean_op = (op or "").strip()
    if clean_op not in ("drink", "undo"):
        raise PlanError("无效的操作类型")
    clean_slot = (slot or "").strip()
    if clean_slot not in plan.time_list:
        raise PlanError("该时间点不在饮水计划中")

    now_dt = _as_local(now)
    today = logical_day(now_dt)
    s_dt = slot_datetime(today, clean_slot, now_dt.tzinfo)
    if s_dt > now_dt:
        raise PlanError("该时间点尚未到达")

    alert = db.scalar(
        select(PlanAlert).where(
            PlanAlert.plan_id == plan.id,
            PlanAlert.local_date == today,
            PlanAlert.slot == clean_slot,
        )
    )

    if clean_op == "drink":
        now_utc = _to_utc_naive(now_dt)
        if alert is not None:
            if alert.drunk_at is not None:
                return False
            if alert.status == "quiet":
                raise PlanError("该时间点未触发提醒，无需补喝")
            alert.drunk_at = now_utc
            db.flush()
        else:
            try:
                with db.begin_nested():
                    alert = PlanAlert(
                        plan_id=plan.id,
                        local_date=today,
                        slot=clean_slot,
                        status="missed",
                        created_at=now_utc,
                        drunk_at=now_utc,
                    )
                    db.add(alert)
                    db.flush()
            except IntegrityError:
                alert = db.scalar(
                    select(PlanAlert).where(
                        PlanAlert.plan_id == plan.id,
                        PlanAlert.local_date == today,
                        PlanAlert.slot == clean_slot,
                    )
                )
                if alert is None or alert.drunk_at is not None:
                    return False
                if alert.status == "quiet":
                    raise PlanError("该时间点未触发提醒，无需补喝") from None
                alert.drunk_at = now_utc
                db.flush()
        water_service.add(db, today, float(plan.amount_ml))
        return True

    # undo：只对手动已喝的行有效
    if alert is None or alert.drunk_at is None:
        return False
    alert.drunk_at = None
    db.flush()
    water_service.add(db, today, -float(plan.amount_ml))
    return True


# ---------------- 到期提醒认领 ----------------

def claim_due(db: Session, now: datetime | None = None) -> list[dict]:
    """检查并认领所有到期的提醒。用唯一约束防止多标签页重复弹通知。"""
    now_dt = _as_local(now)
    today = logical_day(now_dt)
    now_utc = _to_utc_naive(now_dt)

    plans = [p for p in list_plans(db) if p.remind and is_scheduled_on(p, today)]
    if not plans:
        return []

    goal = water_goal_ml(db)
    water_ml = water_service.total(db, today) if any(p.kind == "water" for p in plans) else 0.0

    plan_ids = [p.id for p in plans]
    counts: dict[int, int] = dict(
        db.execute(
            select(PlanCheckin.plan_id, func.count(PlanCheckin.id))
            .where(PlanCheckin.plan_id.in_(plan_ids), PlanCheckin.local_date == today)
            .group_by(PlanCheckin.plan_id)
        ).all()
    )
    existing_alerts: set[tuple[int, str]] = {
        (pid, slot)
        for pid, slot in db.execute(
            select(PlanAlert.plan_id, PlanAlert.slot).where(
                PlanAlert.plan_id.in_(plan_ids), PlanAlert.local_date == today
            )
        ).all()
    }

    fired_items: list[dict] = []
    for plan in plans:
        slots = plan.time_list
        if not slots:
            continue
        created_dt = plan_created_local(plan)
        total_n = len(slots)
        done_c = effective_count(plan, counts.get(plan.id, 0), plan.kind == "count" and is_auto_done(db, plan, today))

        for idx, slot in enumerate(slots, start=1):
            if (plan.id, slot) in existing_alerts:
                continue
            s_dt = slot_datetime(today, slot, now_dt.tzinfo)
            if s_dt > now_dt:
                continue
            if s_dt < created_dt:
                continue

            fire = should_fire(
                plan,
                idx,
                total_n,
                done_count=done_c,
                water_ml=water_ml,
                water_goal=goal,
            )
            lag_minutes = (now_dt - s_dt).total_seconds() / 60.0
            if not fire:
                status = "quiet"
            elif lag_minutes > CLAIM_WINDOW_MINUTES:
                status = "missed"
            else:
                status = "fired"

            try:
                with db.begin_nested():
                    db.add(
                        PlanAlert(
                            plan_id=plan.id,
                            local_date=today,
                            slot=slot,
                            status=status,
                            created_at=now_utc,
                        )
                    )
                    db.flush()
            except IntegrityError:
                # 另一个并发请求已先认领
                continue

            existing_alerts.add((plan.id, slot))
            if status == "fired":
                tag = f"plan-{plan.id}-{today.isoformat()}-{slot}"
                if plan.kind == "water":
                    states = water_slot_states(
                        db, plan, today, now=now_dt, total_ml=water_ml, goal=goal
                    )
                    pending_n = sum(1 for st in states if st.state == "pending")
                    fired_items.append(
                        {
                            "tag": tag,
                            "title": "该喝水了 💧",
                            "body": f"已喝 {int(round(water_ml))} / {int(round(goal))} ml · 待补 {pending_n} 次",
                            "action_label": f"喝了 {plan.amount_ml} ml",
                            "action_url": f"/plans/{plan.id}/water-slot?slot={slot}&op=drink",
                        }
                    )
                else:
                    fired_items.append(
                        {
                            "tag": tag,
                            "title": plan.name,
                            "body": f"第 {idx} / {total_n} 次 · {slot}",
                            "action_label": "完成",
                            "action_url": f"/plans/{plan.id}/tap",
                        }
                    )

    db.commit()
    return fired_items


# ---------------- 每日状态、月历与统计 ----------------

def _plan_counts_by_day(db: Session, plan: Plan, start: date, end: date) -> dict[date, int]:
    """每天的完成次数，含自动完成（关联了体重 / 运动记录的计划，有记录的那天算打满）。"""
    counts = _checkins_count_by_day(db, plan.id, start, end)
    for d in auto_done_days(db, plan, start, end):
        counts[d] = effective_count(plan, counts.get(d, 0), True)
    return counts


def _checkins_count_by_day(
    db: Session, plan_id: int, start: date, end: date
) -> dict[date, int]:
    rows = db.execute(
        select(PlanCheckin.local_date, func.count(PlanCheckin.id))
        .where(
            PlanCheckin.plan_id == plan_id,
            PlanCheckin.local_date >= start,
            PlanCheckin.local_date <= end,
        )
        .group_by(PlanCheckin.local_date)
    ).all()
    return {d: int(c) for d, c in rows}


def _day_status(
    plan: Plan,
    day: date,
    today: date,
    *,
    created_day: date,
    done_count: int = 0,
    water_ml: float = 0.0,
    water_goal: float = 2000.0,
) -> str:
    """单日状态：ok / part / miss / rest / future / pending（今天进行中未做）/ none（创建日之前）。"""
    if day > today:
        return "future"
    if plan.kind == "count" and day < created_day:
        return "none"
    if not is_scheduled_on(plan, day):
        return "rest"
    if plan.kind == "water":
        if water_goal > 0 and water_ml >= water_goal:
            return "ok"
        if water_ml > 0:
            return "part"
        return "pending" if day == today else "miss"
    n = target_count(plan)
    if done_count >= n:
        return "ok"
    if done_count > 0:
        return "part"
    return "pending" if day == today else "miss"


def streak_days(
    db: Session,
    plan: Plan,
    today: date | None = None,
    *,
    water_goal: float | None = None,
) -> int:
    """连续完成天数（只算要做的日子；今天完成了就加上今天，否则从昨天往回数）。"""
    today = today or today_local()
    created_day = logical_day(plan_created_local(plan))
    goal = water_goal if water_goal is not None else water_goal_ml(db)

    if plan.kind == "water":
        first_water = db.scalar(select(func.min(water_service.WaterLog.local_date)))
        earliest = min(first_water, today - timedelta(days=365)) if first_water else today - timedelta(days=365)
        start = max(earliest, today - timedelta(days=730))
        waters = water_service.totals_between(db, start, today)
        counts: dict[date, int] = {}
    else:
        start = created_day
        if start > today:
            return 0
        waters = {}
        counts = _plan_counts_by_day(db, plan, start, today)

    today_status = _day_status(
        plan, today, today,
        created_day=created_day,
        done_count=counts.get(today, 0),
        water_ml=waters.get(today, 0.0),
        water_goal=goal,
    )
    cursor = today if today_status == "ok" else today - timedelta(days=1)

    streak = 0
    while cursor >= start:
        if not is_scheduled_on(plan, cursor):
            cursor -= timedelta(days=1)
            continue
        st = _day_status(
            plan, cursor, today,
            created_day=created_day,
            done_count=counts.get(cursor, 0),
            water_ml=waters.get(cursor, 0.0),
            water_goal=goal,
        )
        if st == "ok":
            streak += 1
            cursor -= timedelta(days=1)
        else:
            break
    return streak


def recent_7_days(
    db: Session,
    plan: Plan,
    today: date | None = None,
    *,
    water_goal: float | None = None,
) -> dict:
    """右栏「我的计划」里的近 7 天圆点 + 尾部短文字。"""
    today = today or today_local()
    start = today - timedelta(days=6)
    created_day = logical_day(plan_created_local(plan))
    goal = water_goal if water_goal is not None else water_goal_ml(db)

    waters = water_service.totals_between(db, start, today) if plan.kind == "water" else {}
    counts = _plan_counts_by_day(db, plan, start, today) if plan.kind == "count" else {}

    dots = []
    ok_7 = 0
    for d in date_span(start, today):
        st = _day_status(
            plan, d, today,
            created_day=created_day,
            done_count=counts.get(d, 0),
            water_ml=waters.get(d, 0.0),
            water_goal=goal,
        )
        if st == "ok":
            ok_7 += 1
        dots.append({"day": d, "status": st, "is_today": d == today})

    streak = streak_days(db, plan, today, water_goal=goal)
    if plan.kind == "water":
        note = f"近 7 天达标 {ok_7} 天"
    else:
        n = target_count(plan)
        today_done = counts.get(today, 0)
        if is_scheduled_on(plan, today) and n > 1 and 0 < today_done < n:
            note = f"今天 {today_done} / {n}"
        elif plan.weekdays != "1111111" and not is_scheduled_on(plan, today):
            # 非每天计划且今天休息：显示本周完成进度
            mon = today - timedelta(days=today.weekday())
            week_counts = _plan_counts_by_day(db, plan, mon, today)
            week_due = 0
            week_ok = 0
            for wd in date_span(mon, today):
                if wd < created_day or not is_scheduled_on(plan, wd):
                    continue
                week_due += 1
                if week_counts.get(wd, 0) >= n:
                    week_ok += 1
            note = f"本周 {week_ok} / {week_due}" if week_due else f"连续 {streak} 天"
        elif streak > 0:
            note = f"连续 {streak} 天"
        else:
            note = f"近 7 天完成 {ok_7} 天"

    return {"dots": dots, "note": note, "streak": streak, "ok_7": ok_7}


def _fmt_ml_num(ml: float) -> str:
    """饮水量统一写毫升（任务 057：计划页以前有的地方写 0.22 L，和别处不一致）。"""
    return f"{ml:.0f}"


def _fmt_ml(ml: float) -> str:
    return f"{_fmt_ml_num(ml)} ml"


def build_calendar(
    db: Session,
    plan: Plan,
    month: date | None = None,
    today: date | None = None,
) -> dict:
    """月历卡片数据：格子 + 统计 + 翻月导航。"""
    today = today or today_local()
    nav = month_nav(month or today, today)
    created_day = logical_day(plan_created_local(plan))
    goal = water_goal_ml(db)

    waters = water_service.totals_between(db, nav.start, nav.end) if plan.kind == "water" else {}
    counts = _plan_counts_by_day(db, plan, nav.start, nav.end) if plan.kind == "count" else {}
    n = target_count(plan)

    cells = []
    # 月历首行空白（周一=0）
    first_wd = nav.start.weekday()
    for _ in range(first_wd):
        cells.append({"blank": True})

    stat_ok = 0
    stat_due = 0
    water_logged_vals: list[float] = []

    for d in date_span(nav.start, nav.end):
        ml = waters.get(d, 0.0)
        c = counts.get(d, 0)
        st = _day_status(
            plan, d, today,
            created_day=created_day,
            done_count=c,
            water_ml=ml,
            water_goal=goal,
        )
        editable = st not in ("future", "none", "rest")
        val_text = ""
        aria_label = ""
        if editable:
            if plan.kind == "water":
                if ml > 0:
                    val_text = _fmt_ml_num(ml)
                elif st == "miss":
                    val_text = "0"
                aria_label = f"{d.month} 月 {d.day} 日，已喝 {_fmt_ml_num(ml)} / {_fmt_ml_num(goal)} ml，点击补填"
            else:
                if st == "ok":
                    val_text = "✔"
                elif st == "part":
                    val_text = f"{c}/{n}"
                elif st == "miss":
                    val_text = "✕"
                aria_label = f"{d.month} 月 {d.day} 日，完成 {c} / {n}，点击补填"

        cells.append(
            {
                "blank": False,
                "day": d,
                "num": d.day,
                "status": st,
                "is_today": d == today,
                "value": val_text,
                "editable": editable,
                "aria_label": aria_label,
            }
        )

        # 统计数字：不算今天，今天已完成的除外
        if d > today:
            continue
        if d == today and st != "ok":
            continue
        if st in ("ok", "part", "miss"):
            stat_due += 1
            if st == "ok":
                stat_ok += 1
            if plan.kind == "water" and ml > 0:
                water_logged_vals.append(ml)

    streak = streak_days(db, plan, today, water_goal=goal)
    avg_water_ml = (sum(water_logged_vals) / len(water_logged_vals)) if water_logged_vals else None

    return {
        "plan": plan,
        "nav": nav,
        "title": f"{nav.month.year} 年 {nav.month.month} 月",
        "cells": cells,
        "stat_ok": stat_ok,
        "stat_due": stat_due,
        "streak": streak,
        "avg_water_ml": avg_water_ml,
        "water_goal": goal,
    }


# ---------------- 页面视图组装 ----------------

@dataclass
class TodayRow:
    row_type: str  # "allday_water" | "allday_count" | "slot_count" | "slot_water" | "now_sep"
    plan: Plan | None = None
    slot: str = ""
    slot_index: int = 0
    total_slots: int = 0
    is_past: bool = False
    is_future: bool = False
    # 饮水全天行
    water_ml: float = 0.0
    plain_ml: float = 0.0
    water_goal: float = 2000.0
    water_rem: float = 0.0
    water_pct: float = 0.0
    can_undo_water: bool = False
    water_pending: int = 0
    # 饮水 slot 行
    water_state: str = ""      # "explicit" | "auto" | "pending" | "quiet" | "wait" | ""
    water_drunk_time: str = ""
    # 打卡行
    done: bool = False
    done_time: str = ""
    done_count: int = 0
    show_check_btn: bool = False
    show_undo_btn: bool = False
    # 提醒状态（饮水 slot / 打卡未完成 slot）
    alert_status: str = ""     # "fired" | "quiet" | "missed" | "wait" | ""
    alert_label: str = ""
    # 合并行（row_type="slot_water_group"）：同一个饮水计划连续几个「待检查」的未来时间点
    slots: list[str] = field(default_factory=list)


def group_waiting_water_rows(rows: list[TodayRow]) -> list[TodayRow]:
    """把相邻的、同一个饮水计划的「待检查」未来时间点合成一行（slot_water_group）。

    已经到点的行（可补喝、已喝、错过……）每行都有自己的操作按钮，不合并；
    只有 1 个待检查时间点时保持原样。timeline_rows 本身不改，只给页面用。
    """
    out: list[TodayRow] = []
    i = 0
    while i < len(rows):
        row = rows[i]
        if row.row_type == "slot_water" and row.is_future and row.water_state == "wait":
            j = i
            while (
                j + 1 < len(rows)
                and rows[j + 1].row_type == "slot_water"
                and rows[j + 1].is_future
                and rows[j + 1].water_state == "wait"
                and rows[j + 1].plan is not None
                and row.plan is not None
                and rows[j + 1].plan.id == row.plan.id
            ):
                j += 1
            if j > i:
                out.append(
                    TodayRow(
                        row_type="slot_water_group",
                        plan=row.plan,
                        slot=row.slot,
                        slot_index=row.slot_index,
                        total_slots=row.total_slots,
                        is_future=True,
                        alert_status=row.alert_status,
                        alert_label=row.alert_label,
                        water_state="wait",
                        slots=[r.slot for r in rows[i : j + 1]],
                    )
                )
                i = j + 1
                continue
        out.append(row)
        i += 1
    return out


def _slot_readonly_status(
    plan: Plan,
    slot: str,
    slot_index: int,
    total_slots: int,
    today: date,
    now_dt: datetime,
    alert_map: dict[tuple[int, str], str],
    *,
    is_water: bool,
    done_count: int = 0,
    water_ml: float = 0.0,
    water_goal: float = 2000.0,
) -> tuple[str, str]:
    """每一行时间线的只读状态。"""
    recorded = alert_map.get((plan.id, slot))
    if recorded == "fired":
        return "fired", "已提醒"
    if recorded == "quiet":
        return "quiet", "不落后，未提醒"
    if recorded == "missed":
        return "missed", "错过"

    s_dt = slot_datetime(today, slot, now_dt.tzinfo)
    if s_dt > now_dt:
        return "wait", ("待检查" if is_water else "待完成")

    # slot 已过且无记录：提醒关着或早于计划创建时间，不显示状态
    if not plan.remind or s_dt < plan_created_local(plan):
        return "", ""
    fire = should_fire(
        plan,
        slot_index,
        total_slots,
        done_count=done_count,
        water_ml=water_ml,
        water_goal=water_goal,
    )
    if not fire:
        return "quiet", "不落后，未提醒"
    return "missed", "错过"


def build_today_view(db: Session, now: datetime | None = None) -> dict:
    """计划页左栏「今天」卡片和页头所需的完整数据。"""
    now_dt = _as_local(now)
    today = logical_day(now_dt)
    now_hhmm = now_dt.strftime("%H:%M")

    plans = list_plans(db)
    goal = water_goal_ml(db)
    water_ml = water_service.total(db, today) if any(p.kind == "water" for p in plans) else 0.0
    plain_ml = water_service.get(db, today) if any(p.kind == "water" for p in plans) else 0.0

    plan_ids = [p.id for p in plans]
    checkins_by_plan: dict[int, list[PlanCheckin]] = {pid: [] for pid in plan_ids}
    alert_map: dict[tuple[int, str], str] = {}
    if plan_ids:
        for row in db.scalars(
            select(PlanCheckin)
            .where(PlanCheckin.plan_id.in_(plan_ids), PlanCheckin.local_date == today)
            .order_by(PlanCheckin.done_at, PlanCheckin.id)
        ):
            checkins_by_plan[row.plan_id].append(row)
        for a in db.scalars(
            select(PlanAlert).where(PlanAlert.plan_id.in_(plan_ids), PlanAlert.local_date == today)
        ):
            alert_map[(a.plan_id, a.slot)] = a.status

    scheduled_total = 0
    completed_total = 0
    allday_rows: list[TodayRow] = []
    timed_entries: list[tuple[str, int, int, int, TodayRow]] = []
    rest_items: list[dict] = []

    for plan in plans:
        if not is_scheduled_on(plan, today):
            rest_items.append(
                {
                    "plan": plan,
                    "next_label": next_scheduled_label(plan, today),
                }
            )
            continue

        scheduled_total += 1
        if plan.kind == "water":
            done = is_completed(plan, water_ml=water_ml, water_goal=goal)
            if done:
                completed_total += 1
            rem = max(0.0, goal - water_ml)
            pct = min(100.0, (water_ml / goal * 100.0) if goal > 0 else 100.0)
            slot_states = (
                water_slot_states(db, plan, today, now=now_dt, total_ml=water_ml, goal=goal)
                if plan.remind
                else []
            )
            pending_count = sum(1 for st in slot_states if st.state == "pending")
            allday_rows.append(
                TodayRow(
                    row_type="allday_water",
                    plan=plan,
                    water_ml=water_ml,
                    plain_ml=plain_ml,
                    water_goal=goal,
                    water_rem=rem,
                    water_pct=pct,
                    can_undo_water=plain_ml >= plan.amount_ml,
                    water_pending=pending_count,
                    done=done,
                )
            )
            # 饮水提醒关着时，不显示饮水的 slot 行
            for st in slot_states:
                is_fut = slot_is_after(st.slot, now_dt)
                row = TodayRow(
                    row_type="slot_water",
                    plan=plan,
                    slot=st.slot,
                    slot_index=st.slot_index,
                    total_slots=st.total_slots,
                    is_past=not is_fut,
                    is_future=is_fut,
                    alert_status=st.alert_status,
                    alert_label=st.alert_label,
                    water_state=st.state,
                    water_drunk_time=st.drunk_time,
                )
                timed_entries.append((hhmm_logical_minutes(st.slot), 1, plan.sort_order, plan.id, row))
        else:
            cks = checkins_by_plan.get(plan.id, [])
            manual_c = len(cks)
            auto = is_auto_done(db, plan, today)
            auto_text = LINK_DONE_TEXT.get(plan_link(plan), "") if auto else ""
            c = effective_count(plan, manual_c, auto)
            n = target_count(plan)
            done = c >= n
            if done:
                completed_total += 1
            slots = plan.time_list
            if not slots:
                last_time = to_local(cks[-1].done_at).strftime("%H:%M") if cks else ""
                if auto and manual_c < n:
                    last_time = auto_text
                allday_rows.append(
                    TodayRow(
                        row_type="allday_count",
                        plan=plan,
                        done=done,
                        done_count=c,
                        total_slots=n,
                        done_time=last_time,
                        show_check_btn=not done,
                        show_undo_btn=manual_c > 0 and not auto,
                    )
                )
            else:
                for idx, slot in enumerate(slots, start=1):
                    slot_done = idx <= c
                    is_first_todo = idx == c + 1
                    is_last_done = slot_done and idx == c
                    is_fut = slot_is_after(slot, now_dt)
                    done_time = (to_local(cks[idx - 1].done_at).strftime("%H:%M") if idx <= manual_c else auto_text) if slot_done else ""
                    st, lbl = ("", "")
                    if not slot_done and not is_first_todo:
                        st, lbl = _slot_readonly_status(
                            plan, slot, idx, len(slots), today, now_dt, alert_map,
                            is_water=False, done_count=c,
                        )
                        if not lbl:
                            lbl = "待完成"
                    row = TodayRow(
                        row_type="slot_count",
                        plan=plan,
                        slot=slot,
                        slot_index=idx,
                        total_slots=len(slots),
                        is_past=not is_fut,
                        is_future=is_fut,
                        done=slot_done,
                        done_time=done_time,
                        done_count=c,
                        show_check_btn=is_first_todo,
                        show_undo_btn=is_last_done and not auto,
                        alert_status=st,
                        alert_label=lbl,
                    )
                    timed_entries.append((hhmm_logical_minutes(slot), 0, plan.sort_order, plan.id, row))

    timed_entries.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    timeline_rows: list[TodayRow] = []
    sep_inserted = False
    if timed_entries:
        now_logical = logical_minutes_of(now_dt)
        for slot_min, _, _, _, row in timed_entries:
            if not sep_inserted and slot_min > now_logical:
                timeline_rows.append(TodayRow(row_type="now_sep", slot=now_hhmm))
                sep_inserted = True
            timeline_rows.append(row)
        if not sep_inserted:
            timeline_rows.append(TodayRow(row_type="now_sep", slot=now_hhmm))

    return {
        "has_plans": bool(plans),
        "today": today,
        "now_hhmm": now_hhmm,
        "scheduled_total": scheduled_total,
        "completed_total": completed_total,
        "allday_rows": allday_rows,
        "timeline_rows": timeline_rows,
        "display_rows": group_waiting_water_rows(timeline_rows),
        "rest_items": rest_items,
        "default_water_count": default_water_count(goal, 300),
    }


def build_plans_list(db: Session, today: date | None = None) -> list[dict]:
    """右栏「我的计划」卡片数据。"""
    today = today or today_local()
    plans = list_plans(db)
    goal = water_goal_ml(db)
    items = []
    for p in plans:
        r7 = recent_7_days(db, p, today, water_goal=goal)
        items.append(
            {
                "plan": p,
                "summary": plan_summary_text(p, goal),
                "dots": r7["dots"],
                "note": r7["note"],
            }
        )
    return items


def build_home_strip(
    db: Session,
    selected: date,
    is_today: bool,
    now: datetime | None = None,
) -> dict | None:
    """首页顶部胶囊条。没有任何计划时返回 None。"""
    plans = list_plans(db)
    if not plans:
        return None

    now_dt = _as_local(now)
    goal = water_goal_ml(db)
    water_ml = water_service.total(db, selected) if any(p.kind == "water" for p in plans) else 0.0

    plan_ids = [p.id for p in plans]
    checkin_rows = db.execute(
        select(PlanCheckin.plan_id, func.count(PlanCheckin.id), func.max(PlanCheckin.done_at))
        .where(PlanCheckin.plan_id.in_(plan_ids), PlanCheckin.local_date == selected)
        .group_by(PlanCheckin.plan_id)
    ).all()
    counts: dict[int, int] = {pid: cnt for pid, cnt, _ in checkin_rows}
    last_done_at: dict[int, datetime] = {pid: dt for pid, _, dt in checkin_rows if dt is not None}

    ring_c = 144.5  # 2 * pi * 23（手机首页 52px 圆环周长）
    scheduled = 0
    completed = 0
    pills = []
    for p in plans:
        if not is_scheduled_on(p, selected):
            pills.append(
                {
                    "plan": p,
                    "state": "rest",
                    "rest_label": "今天休息" if is_today else "休息",
                    "ring_frac": 0.0,
                    "ring_dash": f"0.0 {ring_c:.1f}",
                    "ring_color": "var(--ink2)",
                    "mobile_badge": "rest",
                    "mobile_status": "休息",
                    "mobile_status_cls": "",
                }
            )
            continue

        scheduled += 1
        if p.kind == "water":
            done = is_completed(p, water_ml=water_ml, water_goal=goal)
            if done:
                completed += 1
            pct = min(100.0, (water_ml / goal * 100.0) if goal > 0 else 100.0)
            frac = pct / 100.0
            next_slot = ""
            water_pending = 0
            if is_today and not done and p.remind:
                states = water_slot_states(
                    db, p, selected, now=now_dt, total_ml=water_ml, goal=goal
                )
                water_pending = sum(1 for st in states if st.state == "pending")
                for slot in p.time_list:
                    if slot_is_after(slot, now_dt):
                        next_slot = slot
                        break
            m_badge = "done" if done else ("due" if water_pending else "")
            m_cls = "sk" if done else ("sd" if water_pending else "sw")
            pills.append(
                {
                    "plan": p,
                    "state": "done" if done else "active",
                    "water_ml": int(round(water_ml)),
                    "water_goal": int(round(goal)),
                    "water_pct": round(pct, 1),
                    "next_slot": next_slot,
                    "water_pending": water_pending,
                    "ring_frac": frac,
                    "ring_dash": f"{frac * ring_c:.1f} {ring_c:.1f}",
                    "ring_color": "var(--move)" if done else "var(--water)",
                    "mobile_badge": m_badge,
                    "mobile_status": f"{int(round(water_ml))} ml",
                    "mobile_status_cls": m_cls,
                }
            )
        else:
            auto = is_auto_done(db, p, selected)
            c = effective_count(p, counts.get(p.id, 0), auto)
            n = target_count(p)
            done = c >= n
            if done:
                completed += 1
            times = p.time_list
            status_text = ""
            if not done:
                if n > 1 and c > 0:
                    status_text = f"· {c}/{n}"
                elif times and c < len(times):
                    status_text = f"· {times[c]} 未完成"
                elif n > 1:
                    status_text = f"· 0/{n}"
                else:
                    status_text = "· 未完成"
            frac = min(1.0, c / n) if n > 0 else 0.0
            done_time = to_local(last_done_at[p.id]).strftime("%H:%M") if p.id in last_done_at else ""
            if auto and counts.get(p.id, 0) < n:
                done_time = LINK_DONE_TEXT.get(plan_link(p), "")
            if done:
                m_badge = "done"
                m_status = done_time or "已完成"
                m_cls = "sk"
                m_color = "var(--move)"
            else:
                m_color = "var(--food)"
                if times and c < len(times):
                    next_t = times[c]
                    is_due = (not is_today) or slot_not_after(next_t, now_dt)
                    m_badge = "due" if is_due else ""
                    m_status = next_t
                    m_cls = "sd" if is_due else ""
                else:
                    is_due = not is_today
                    m_badge = "due" if is_due else ""
                    m_status = f"{c}/{n}" if n > 1 else "待完成"
                    m_cls = "sd" if is_due else ""
            pills.append(
                {
                    "plan": p,
                    "state": "done" if done else "active",
                    "status_text": status_text,
                    "done_count": c,
                    "target_count": n,
                    "done_time": done_time,
                    "ring_frac": frac,
                    "ring_dash": f"{frac * ring_c:.1f} {ring_c:.1f}",
                    "ring_color": m_color,
                    "mobile_badge": m_badge,
                    "mobile_status": m_status,
                    "mobile_status_cls": m_cls,
                }
            )

    return {
        "label": "今日计划" if is_today else "当日计划",
        "completed": completed,
        "scheduled": scheduled,
        "pills": pills,
    }
