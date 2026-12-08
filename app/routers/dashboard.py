"""首页仪表盘、能量平衡页、饮水记录。"""

from __future__ import annotations

from datetime import timedelta

from app.web import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.core.energy import activity_factor
from app.core.nutrition import Nutrition
from app.db import get_db
from app.forms import FormError, form_data, parse_float, text_field
from app.services import dashboard as dash
from app.services.dashboard import WEEK_OVER_MARGIN, ring_metrics as _ring, week_nav_dates, week_strip as _week_strip
from app.services import diary as diary_service
from app.services import goal_plan as goal_plan_service
from app.services import plans as plan_service
from app.services import reports as report_service
from app.services import summary as summary_service
from app.services import water as water_service
from app.services import weight as weight_service
from app.services.water import WaterError
from app.settings_store import ACTIVITY_LABELS, Goals, LLMSettings
from app.templating import render
from app.timeutil import parse_date, today_local, week_range

router = APIRouter()

BALANCE_RANGES: dict[str, tuple[str, int]] = {"14": ("14 天", 14), "30": ("30 天", 30), "90": ("90 天", 90)}
DEFAULT_BALANCE_RANGE = "14"


def _ai_entry_state(db: Session, selected, is_today: bool) -> dict:
    """首页手机顶栏 AI 按钮的小圆点（任务 055）。

    - new：所选那天已有每日总结（是否看过由前端按 localStorage 决定，看过就隐藏）；
    - pending：看的是今天、今天还没有总结、并且今天至少记过一条饮食；
    - 其余：没有点。
    """
    versions = report_service.history(db, "daily", selected, selected)
    summary = versions[0] if versions else None
    if summary is not None:
        dot = "new"
    elif is_today and diary_service.entries_for(db, selected):
        dot = "pending"
    else:
        dot = ""
    return {"daily_summary": summary, "ai_dot": dot}


def _meal_kcal(db: Session, day) -> list[tuple[str, float]]:
    """首页「今日摄入」卡片里的一行：有记录的餐次各多少 kcal，如 [("早餐", 457), ("午餐", 793)]。"""
    entries = diary_service.entries_for(db, day)
    rows = []
    for key, label in diary_service.MEALS:
        mine = [e for e in entries if e.meal == key]
        if mine:
            rows.append((label, sum(e.nutrition.kcal for e in mine)))
    return rows


def _week_exercise(db: Session, selected, today, basis) -> dict:
    """首页「运动」卡片：所选日期所在这一周（周一到所选日）的运动天数、次数、消耗及每天是否运动。"""
    monday = week_range(selected)[0]
    days = summary_service.daily_summaries(db, monday, min(selected, today), basis)
    active_dots = [bool(days[i].exercises) if i < len(days) else False for i in range(7)]
    return {"days": sum(1 for d in days if d.exercises), "count": sum(len(d.exercises) for d in days),
            "kcal": sum(d.exercise_kcal for d in days), "active_dots": active_dots}


def _balance_card(day, progress, goals: Goals, basis, is_today: bool) -> dict:  # noqa: ARG001
    """首页热量主卡片第三行：缺口 = 估算总消耗 − 已吃（任务 060）。

    不再用「按目标吃完」这种假设值：今天和过去都是同一个算法，今天越吃越小，一天结束时就是这天的实际缺口。
    「缺口」本身就是少吃的意思，所以不带正负号；吃得比总消耗多时写「盈余」，用警示色。
    """
    tip = "估算总消耗 − 已吃"
    if not day.tdee:
        return {"title": "缺口", "word": "缺口", "tip": tip, "value": None,
                "foot": f"需要{'、'.join(basis.missing)}才能估算", "sub": ""}
    eaten = progress.kcal or 0.0
    gap = day.tdee - eaten
    word = "盈余" if gap < 0 else "缺口"
    return {"title": word, "word": word, "tip": tip, "value": gap, "amount": abs(gap), "surplus": gap < 0,
            "sub": f"总消耗 {day.tdee:.0f}", "foot": f"总消耗 {day.tdee:.0f} − 已吃 {eaten:.0f}"}


@router.get("/")
def dashboard(request: Request, range: str = dash.DEFAULT_RANGE, date: str = "", db: Session = Depends(get_db)):
    if range not in dash.RANGES:
        range = dash.DEFAULT_RANGE
    today = today_local()
    # 上半部分（四个数、营养素、饮水、钠）看哪一天；下面的趋势始终到今天
    selected = min(parse_date(date, default=today), today)
    is_today = selected == today
    basis = summary_service.energy_basis(db)
    goals = basis.goals
    start = dash.range_start(db, range, today)
    days = summary_service.daily_summaries(db, start, today, basis)
    day = next((d for d in days if d.day == selected), None)         or summary_service.daily_summaries(db, selected, selected, basis)[0]
    progress = diary_service.build_progress(day.intake or Nutrition(), goals)
    latest_weight = weight_service.latest(db, on_or_before=selected)
    llm = settings_store.load(db, LLMSettings)
    span = [d.day for d in days]

    weight = dash.weight_trend(db, start, today, goals.target_weight_kg)
    period = summary_service.period_summary(days)
    week_exercise_sel = _week_exercise(db, selected, today, basis)
    week_exercise_now = week_exercise_sel if is_today else _week_exercise(db, today, today, basis)
    range_label = dash.RANGES[range][0]
    range_prefix = "全部" if range == "all" else f"近 {range_label}"
    range_chip = "累计" if range == "all" else range_label.replace(" ", "")   # 手机体重卡里的短写法：30天 / 累计
    checklist = [
        ("填写个人资料（性别、出生年份、身高）", basis.profile.complete, "/settings#settings-profile"),
        ("设定每日目标（热量与三大营养素）", goals.kcal is not None, "/settings#settings-goals"),
        ("记录一次体重", latest_weight is not None, "/weight"),
        ("配置 AI 模型（可选，用于快速录入和 AI 分析）", bool(llm.configured), "/settings#settings-llm"),
    ]
    prev_week, next_week = week_nav_dates(selected, today)
    return render(
        request, "dashboard.html",
        today=today, day=day, progress=progress, goals=goals, basis=basis,
        default_range=dash.DEFAULT_RANGE, selected=selected, is_today=is_today, days_ago=(today - selected).days,
        week_strip=_week_strip(db, selected, today, basis),
        meal_kcal=_meal_kcal(db, selected),
        week_exercise=week_exercise_sel,
        prev_week=prev_week,
        next_week=next_week,
        latest_weight=latest_weight,
        checklist=checklist if not all(done for _, done, _ in checklist[:3]) else [],
        range_key=range, ranges=[(key, label) for key, (label, _) in dash.RANGES.items()],
        range_label=range_label, range_prefix=range_prefix, range_chip=range_chip, range_start=start,
        period=period,
        kcal_ring=_ring(progress.kcal_percent if progress.kcal_target else None),
        balance_card=_balance_card(day, progress, goals, basis, is_today),
        weight=weight,
        trend_28d=goal_plan_service.weekly_trend_28d(db, today),
        projection=goal_plan_service.projection(db, goals, today),
        deadline=goal_plan_service.deadline(db, goals, today),
        trends=dash.trend_summary(db, days, start, today, goals, period, weight, week_exercise_now),
        water=dash.water_today(db, selected, goals),
        sodium=dash.sodium_today(db, selected, goals),
        plans_strip=plan_service.build_home_strip(db, selected, is_today),
        **_ai_entry_state(db, selected, is_today),
    )


@router.post("/water")
def water_update(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """饮食页的饮水条：加一杯（add）、撤回一些（add 为负数）、或直接填这一天的总量（total）。"""
    today = today_local()
    day = parse_date(text_field(form, "date"), default=today)
    goals = settings_store.load(db, Goals)
    error = None
    try:
        if day > today:
            raise FormError("不能记录未来的日期")
        if text_field(form, "total"):
            total = parse_float(text_field(form, "total"), "饮水量", min_value=0,
                                max_value=water_service.MAX_ML_PER_DAY, required=True)
            water_service.set_total(db, day, total)
        else:
            delta = parse_float(text_field(form, "add"), "饮水量", min_value=-5000, max_value=5000, required=True)
            water_service.add(db, day, delta)
    except (FormError, WaterError) as exc:
        db.rollback()
        error = str(exc)
    return render(request, "partials/diary_water.html", day=day, water=dash.water_today(db, day, goals),
                  water_error=error)


@router.get("/more")
def more_page(request: Request, db: Session = Depends(get_db)):
    from app.security import is_app_mode
    from app.services import backup as backup_service

    # 任务 059 B5：手机 APP 自动备份过期没成功时，「设置」行亮红点
    overdue = backup_service.backup_overdue_days(db) if is_app_mode() else None
    return render(request, "more.html", backup_overdue=overdue)


@router.get("/balance")
def balance_page(request: Request, range: str = DEFAULT_BALANCE_RANGE, db: Session = Depends(get_db)):
    if range not in BALANCE_RANGES:
        range = DEFAULT_BALANCE_RANGE
    today = today_local()
    basis = summary_service.energy_basis(db)
    days = summary_service.daily_summaries(db, today - timedelta(days=BALANCE_RANGES[range][1] - 1), today, basis)
    current = days[-1]
    factor = activity_factor(basis.profile.activity)
    return render(
        request, "balance.html",
        today=today, basis=basis, range_key=range,
        ranges=[(key, label) for key, (label, _) in BALANCE_RANGES.items()],
        days=list(reversed(days)),
        current=current,
        factor=factor,
        activity_label=ACTIVITY_LABELS.get(basis.profile.activity, ""),
        base_tdee=(current.bmr * factor) if current.bmr else None,
        period=summary_service.period_summary(days),
        adaptive=summary_service.adaptive(db),
        min_complete_kcal=basis.goals.complete_day_min_kcal,
    )
