"""时间与日期工具。

约定：数据库里的时间一律存「不带时区的 UTC」；"哪一天"按环境变量 TZ 指定的时区
换算成自然日（local_date）后单独存一列，查询时不再做时区换算。
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from zoneinfo import ZoneInfo

from app.config import get_config


def get_tz() -> ZoneInfo:
    return get_config().tz


def utcnow() -> datetime:
    """当前 UTC 时间（不带 tzinfo，用于写库）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# 只在测试里用：固定「现在」。生产代码不要调用。
_now_override: datetime | None = None


def set_now_override(value: datetime | None) -> None:
    """测试用的时间注入点：之后 now_local() 返回这个时刻（换算到本地时区）；传 None 恢复真实时间。"""
    global _now_override
    _now_override = value


def now_local(tz: ZoneInfo | None = None) -> datetime:
    """真实的本地当前时间（不受「一天的分界时间」影响）。"""
    if _now_override is not None:
        base = _now_override
        if base.tzinfo is None:
            base = base.replace(tzinfo=tz or get_tz())
        return base.astimezone(tz or get_tz())
    return datetime.now(tz or get_tz())


# ---------- 一天的分界时间（设置 → 通用 → 日期） ----------
#
# 「一天从几点开始」：用户凌晨补记前一天的饮食，所以 0 ~ day_start_hour 点之前算前一天。
# 设为 0 时和自然日完全一样。读取走进程内缓存，设置保存 / 恢复备份时清掉，不要每次查库。

_day_start_cache: int | None = None


def day_start_hour() -> int:
    """当前设置的分界小时（0–6，默认 0）。读不到时按 0 处理，且不缓存（可能是库还没建好）。"""
    global _day_start_cache
    cached = _day_start_cache
    if cached is not None:
        return cached
    try:
        from app import settings_store  # 延迟导入，避免循环导入
        from app.db import new_session

        with new_session() as db:
            hour = settings_store.load(db, settings_store.DaySettings).day_start_hour
    except Exception:  # noqa: BLE001
        return 0
    _day_start_cache = hour
    return hour


def reset_day_start_cache() -> None:
    """设置保存、恢复备份、重置数据库连接之后调用。"""
    global _day_start_cache
    _day_start_cache = None


def today_local(tz: ZoneInfo | None = None) -> date:
    """「今天」：本地当前时间减去分界小时之后的日期。"""
    return logical_day(now_local(tz), tz)


def logical_day(dt: datetime, tz: ZoneInfo | None = None) -> date:
    """某个本地时刻属于哪一个逻辑日（减去分界小时）。不带 tzinfo 的按本地时间。"""
    if dt.tzinfo is not None:
        dt = dt.astimezone(tz or get_tz())
    return (dt - timedelta(hours=day_start_hour())).date()


def local_date_of(dt: datetime, tz: ZoneInfo | None = None) -> date:
    """某个时刻属于哪一个逻辑日（本地时区、减去分界小时）。不带 tzinfo 的时间按 UTC 处理。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return logical_day(dt, tz)


def logical_minutes(hour: int, minute: int = 0) -> int:
    """「逻辑时钟」：一天内的时刻换成分钟数，早于分界小时的算作这一天的末尾（加 24 小时）。

    分界 4 点时：现在 01:30 是 1530，计划时刻 00:30 是 1470，20:00 是 1200。
    所有「时刻是否已过」「下一个时刻」的比较都用它。分界为 0 时就是普通的 小时×60+分钟。
    """
    total = hour * 60 + minute
    return total + 1440 if hour < day_start_hour() else total


def logical_minutes_of(dt: datetime) -> int:
    return logical_minutes(dt.hour, dt.minute)


def hhmm_logical_minutes(hhmm: str) -> int:
    """'HH:MM' 的逻辑分钟数；格式不对时按 0:00 处理（排序用，不抛错）。"""
    try:
        hh, mm = hhmm.strip().split(":")
        return logical_minutes(int(hh), int(mm))
    except ValueError:
        return logical_minutes(0, 0)


def logical_day_end(day: date, tz: ZoneInfo | None = None) -> datetime:
    """这一逻辑日结束的时刻（= 下一逻辑日开始）：次日自然日的分界小时整点。"""
    return datetime.combine(day + timedelta(days=1), dt_time(day_start_hour(), 0), tzinfo=tz or get_tz())


def to_local(dt: datetime, tz: ZoneInfo | None = None) -> datetime:
    """数据库里的时间（不带时区的 UTC）换成本地时间，用于显示。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz or get_tz())


def parse_iso_datetime(value: str) -> datetime:
    """解析 ISO-8601 时间（支持结尾的 Z），返回带时区的 datetime。"""
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_date(value: str | None, default: date | None = None) -> date | None:
    """解析 YYYY-MM-DD；为空或格式不对时返回 default。"""
    if not value:
        return default
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return default


def week_range(d: date) -> tuple[date, date]:
    """d 所在的周：周一到周日。"""
    monday = d - timedelta(days=d.weekday())
    return monday, monday + timedelta(days=6)


def month_range(d: date) -> tuple[date, date]:
    """d 所在的月：1 号到月末。"""
    last = calendar.monthrange(d.year, d.month)[1]
    return d.replace(day=1), d.replace(day=last)


def date_span(start: date, end: date) -> list[date]:
    """包含两端的日期列表。"""
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def parse_month(value: str | None) -> date | None:
    """解析 YYYY-MM，返回当月 1 号；为空或格式不对时返回 None。"""
    try:
        year, month = (value or "").strip().split("-")
        return date(int(year), int(month), 1)
    except ValueError:
        return None


def month_weeks(month: date) -> list[list[date]]:
    """月历用：这个月按周排开（周一开头），首尾用相邻月份的日期补齐成整周。"""
    return calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)


@dataclass
class MonthNav:
    """月历的翻页信息。不看未来的月份。"""

    month: date                 # 当月 1 号
    weeks: list[list[date]]
    start: date
    end: date
    prev: str                   # 上个月 "YYYY-MM"
    next: str | None            # 下个月；已经是本月时为 None

    @property
    def key(self) -> str:
        return self.month.strftime("%Y-%m")


def month_nav(month: date, today: date) -> MonthNav:
    month = min(month.replace(day=1), today.replace(day=1))
    start, end = month_range(month)
    following = end + timedelta(days=1)
    return MonthNav(month, month_weeks(month), start, end,
                    (start - timedelta(days=1)).strftime("%Y-%m"),
                    following.strftime("%Y-%m") if following <= today else None)


# ---------- 显示用的日期写法（手机和电脑统一，任务 057） ----------

def md_text(value, today: date | None = None, short_year: bool = False) -> str:
    """月日的显示写法：今年写「12/8」，不是今年写「2025/12/8」（short_year=True 时写「25/12/8」，给放不下的窄位置）。
    接受 date、datetime 或 YYYY-MM-DD 文本；空值或认不出来的原样返回（不要拿它去生成给机器用的日期，表单的值、地址、data- 属性仍用 isoformat）。"""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        value = value.date()
    elif isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    elif not isinstance(value, date):
        return str(value)
    year = (today or today_local()).year
    if value.year == year:
        return f"{value.month}/{value.day}"
    shown_year = f"{value.year % 100:02d}" if short_year else str(value.year)
    return f"{shown_year}/{value.month}/{value.day}"


def md_time_text(value: datetime | None, today: date | None = None) -> str:
    """数据库里的 UTC 时间 → 本地时间的「12/8 19:56」（跨年带年份）。"""
    if value is None or value == "":
        return ""
    local = to_local(value)
    return f"{md_text(local.date(), today)} {local:%H:%M}"
