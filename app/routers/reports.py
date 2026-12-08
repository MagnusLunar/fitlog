"""周期回顾（周 / 月）：本期对上期、达标天数、体重与围度变化，和比首页更细的图。

全部由代码计算，打开即显示，不调用 LLM；AI 总结在单独的页面（routers/ai.py）。
"""

from __future__ import annotations

from datetime import date, timedelta

from app.web import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.nutrition import KCAL_PER_G
from app.db import get_db
from app.services import goal_plan as goal_plan_service
from app.services import dashboard as dash
from app.services import reports as report_service
from app.services import review as review_service
from app.services import summary as summary_service
from app.services import water as water_service
from app.services.summary import DaySummary
from app.settings_store import Goals
from app.templating import render
from app.timeutil import parse_date, today_local, week_range

router = APIRouter()

KINDS = {"weekly": "周回顾", "monthly": "月回顾"}
WEEKDAYS = "一二三四五六日"
# 周期刚开始的头几天，默认先看上一个完整周期：周一、周二看上周；每月 1、2 号看上个月
LOOK_BACK_DAYS = 2


def _round(value: float | None, digits: int = 0) -> float | None:
    return None if value is None else round(value, digits)


def _labels(days: list[DaySummary]) -> list[str]:
    return [d.day.isoformat() for d in days]


def default_anchor(kind: str, today: date) -> tuple[date, bool]:
    """不带日期打开时看哪个周期 → (周期内的某一天, 是否退回了上一个周期)。"""
    start, _ = report_service.period_bounds(kind, today)
    if (today - start).days < LOOK_BACK_DAYS:
        return start - timedelta(days=1), True
    return today, False


def compare_chart(kind: str, days: list[DaySummary], previous: list[DaySummary], goals: Goals) -> dict | None:
    """每日摄入：本期和上期并排。周回顾按周几对齐，月回顾按几号对齐。"""
    if not any(d.intake for d in days + previous):
        return None
    weekly = kind == "weekly"
    labels = ["周" + w for w in WEEKDAYS] if weekly else [f"{n} 日" for n in range(1, 32)]

    def column(rows: list[DaySummary]) -> list[float | None]:
        values: list[float | None] = [None] * len(labels)
        for d in rows:
            values[d.day.weekday() if weekly else d.day.day - 1] = _round(d.intake_kcal)
        return values

    series = [
        {"label": "上期", "type": "bar", "slot": dash.SLOT_INTAKE, "soft": True, "data": column(previous)},
        {"label": "本期", "type": "bar", "slot": dash.SLOT_INTAKE, "data": column(days)},
    ]
    if goals.kcal:
        series.append({"label": f"目标 {goals.kcal:g} kcal", "type": "line", "slot": 0, "dash": True,
                       "points": False, "data": [goals.kcal] * len(labels), "inScale": True})
    return {"labels": labels, "unit": "kcal", "allTicks": weekly, "series": series}


def macro_chart(days: list[DaySummary]) -> dict | None:
    """三大营养素每日堆叠柱：按各自提供的热量堆叠（蛋白质 ×4、脂肪 ×9、碳水 ×4），
    这样柱子的总高就是三大营养素的总热量，各段的比例就是供能占比。"""
    if not any(d.intake for d in days):
        return None

    def column(field: str) -> list[float | None]:
        return [_round(getattr(d.intake, field) * KCAL_PER_G[field]) if d.intake else None for d in days]

    return {"labels": _labels(days), "unit": "kcal", "stacked": True, "series": [
        {"label": "蛋白质", "type": "bar", "slot": dash.SLOT_PROTEIN, "stack": "macro", "data": column("protein")},
        {"label": "脂肪", "type": "bar", "slot": dash.SLOT_FAT, "stack": "macro", "data": column("fat")},
        {"label": "碳水", "type": "bar", "slot": dash.SLOT_CARBS, "stack": "macro", "data": column("carbs")},
    ]}


def exercise_chart(days: list[DaySummary]) -> dict | None:
    """本期每天的运动消耗。"""
    if not any(d.exercise_kcal for d in days):
        return None
    return {"labels": _labels(days), "unit": "kcal", "series": [
        {"label": "运动消耗", "type": "bar", "slot": dash.SLOT_EXERCISE,
         "data": [_round(d.exercise_kcal) or None for d in days]},
    ]}


def exercise_weeks_chart(period_days: list[date], days: list[DaySummary]) -> dict | None:
    """月回顾：本月每一周（周一到周日）的运动消耗合计。月初、月末跨月的周只算本月里的那几天，
    所以各周加起来等于本月合计；标签是这一周落在本月里的日期范围，如"10/1–10/4"。"""
    if not any(d.exercise_kcal for d in days):
        return None
    kcal = {d.day: d.exercise_kcal for d in days}
    weeks: dict[date, list[date]] = {}
    for day in period_days:
        weeks.setdefault(week_range(day)[0], []).append(day)
    labels, data = [], []
    for members in weeks.values():
        first, last = members[0], members[-1]
        labels.append(f"{first.month}/{first.day}" + (f"–{last.month}/{last.day}" if last != first else ""))
        total = sum(kcal.get(day, 0.0) for day in members)
        data.append(_round(total) or None)
    return {"labels": labels, "unit": "kcal", "allTicks": True, "series": [
        {"label": "运动消耗", "type": "bar", "slot": dash.SLOT_EXERCISE, "data": data}]}


def weight_chart(db: Session, prev_start: date, start: date, end: date, goal_kg: float | None) -> dict | None:
    """体重：上期 + 本期的实际称重和趋势线，中间标出本期从哪里开始。"""
    chart = dash.weight_trend(db, prev_start, end, goal_kg).chart
    # 横轴从第一次称重开始，所以按日期找本期从第几格开始；上期没有称重时不画分隔线
    if chart is not None and start.isoformat() in chart["labels"][1:]:
        chart["divider"] = {"index": chart["labels"].index(start.isoformat()), "label": "本期"}
    return chart


def _minutes(days: list[DaySummary]) -> float:
    return sum(e.duration_min or 0.0 for d in days for e in d.exercises)


@router.get("/reports")
def reports_page(request: Request, kind: str = "weekly", date: str = "", db: Session = Depends(get_db)):
    if kind not in KINDS:
        kind = "weekly"
    today = today_local()
    picked = parse_date(date)
    looked_back = False
    if picked is None:
        picked, looked_back = default_anchor(kind, today)
    anchor = min(picked, today)                             # 不看未来的周期
    start, end = report_service.period_bounds(kind, anchor)
    basis = summary_service.energy_basis(db)
    goals = basis.goals
    days = summary_service.daily_summaries(db, start, end, basis)
    shown = [d for d in days if d.day <= today]             # 周期还没结束时，只统计到今天
    last = shown[-1].day
    prev_start, prev_end = report_service.previous_bounds(kind, start)
    previous = summary_service.daily_summaries(db, prev_start, prev_end, basis)
    # 对比表：本期没结束时上期取到与今天对应的那一天，并把那一天标为进行中（饮食不计、运动计入）；按日对齐的图仍画上期整期
    _, cmp_end, same_days = report_service.comparison_bounds(kind, start, end, today)
    compared = report_service.mark_comparison_in_progress(
        [d for d in previous if d.day <= cmp_end], start, end, today
    )
    next_start = end + timedelta(days=1)

    return render(
        request, "reports.html",
        kinds=KINDS, kind=kind, start=start, end=end, today=today, basis=basis, goals=goals,
        days=shown, in_progress=end >= today, looked_back=looked_back,
        is_current=start == report_service.period_bounds(kind, today)[0],
        period_name="周" if kind == "weekly" else "月",
        period=summary_service.period_summary(shown),
        previous=summary_service.period_summary(compared),
        minutes=_minutes(shown), previous_minutes=_minutes(compared),
        prev_start=prev_start, prev_end=prev_end, cmp_end=cmp_end, same_days=same_days,
        next_start=next_start if next_start <= today else None,
        adherence=review_service.adherence(shown, goals, water_service.totals_between(db, start, last),
                                           dash.sodium_by_day(db, start, last)),
        weight_change=review_service.weight_change(db, start, last),
        girth_changes=review_service.girth_changes(db, start, last),
        adaptive=summary_service.adaptive(db, min(end, today - timedelta(days=1))),
        progress=goal_plan_service.progress(db, goals, last, today),
        # 月回顾的运动消耗可以切换成「每周合计」
        exercise_weeks=exercise_weeks_chart([start + timedelta(days=i) for i in range((end - start).days + 1)], shown)
        if kind == "monthly" else None,
        charts=[
            ("weight", "体重", "上期和本期的实际称重与趋势线" + ("，虚线为目标体重" if goals.target_weight_kg else ""),
             weight_chart(db, prev_start, start, last, goals.target_weight_kg), False),
            ("compare", "每日摄入：本期对上期",
             ("按周几对齐" if kind == "weekly" else "按几号对齐") + "，淡色是上期" + ("，虚线为每日目标" if goals.kcal else ""),
             compare_chart(kind, shown, previous, goals), False),
            ("macros", "三大营养素", "按提供的热量堆叠：蛋白质 ×4、脂肪 ×9、碳水 ×4 kcal/g", macro_chart(shown), False),
            ("balance", "每日能量差", "摄入 − 估算总消耗，向下是缺口；只画完整记录日", dash.balance_chart(shown), False),
            ("exercise", "运动消耗" if kind == "monthly" else "每日运动消耗", "按 MET 法估算（手表实测值除外）",
             exercise_chart(shown), True),
        ],
    )
