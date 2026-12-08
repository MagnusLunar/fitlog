"""运动页面：汇总、每周消耗、月历（每天一格）、手动添加、删除。"""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlencode

from app.web import APIRouter, Depends, HTTPException, RedirectResponse, Request, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core import met
from app.core import undo as undo_store
from app.db import get_db
from app.forms import FormError, form_data, parse_float, text_field
from app.models import Exercise, TrainingDay
from app.services import exercise as exercise_service
from app.services import progress as progress_service
from app.services import summary as summary_service
from app.services import training_days as training_day_service
from app.services import workouts as workout_service
from app.services.exercise import ExerciseError
from app.templating import fmt_duration, render
from app.timeutil import md_text, month_nav, parse_date, parse_month, today_local, week_range

router = APIRouter()

CHART_DAYS = 14          # 每日运动消耗图：最近两周（每周合计的图在周期回顾里）


def _quick_days(db: Session) -> list[dict]:
    """快速添加里可选的训练日：名称、动作数、对应的训练名称和上次填的总时长（一键填入用）。"""
    days = []
    for d in training_day_service.all_days(db):
        workout_name = workout_service.workout_name_for_day(d.name)
        last = workout_service.last_duration(db, workout_name)
        days.append({"id": d.id, "name": d.name, "count": len(d.items), "workout_name": workout_name,
                     "last_minutes": round(last.duration_min) if last else None,
                     "last_date": md_text(last.local_date) if last else ""})
    return days


def _week_bars(by_day: dict, monday: date, today: date) -> list[dict]:
    """运动概览主卡片里的迷你柱状图：本周一到周日每天的消耗（未来的日子画成空点）。"""
    days = [monday + timedelta(days=i) for i in range(7)]
    kcal = [by_day[d].kcal if d in by_day else 0.0 for d in days]
    top = max(kcal) or 1.0
    return [{"label": "今天" if d == today else "周" + "一二三四五六日"[i], "kcal": k, "height": round(k / top * 100, 1),
             "today": d == today, "future": d > today} for i, (d, k) in enumerate(zip(days, kcal))]


def _resolve_week_monday(start_raw: str, today: date) -> date:
    """把查询参数 start 归到周一，且不超过本周一。"""
    this_monday = week_range(today)[0]
    parsed = parse_date(start_raw)
    if parsed is None:
        return this_monday
    return min(week_range(parsed)[0], this_monday)


def _week_card(loaded: list[Exercise], by_day: dict, monday: date, today: date) -> dict:
    """手机运动概览周卡数据（汇总、7 天柱子、标题、日期范围、前后周切换地址）。"""
    this_monday = week_range(today)[0]
    sunday = monday + timedelta(days=6)
    is_current = monday == this_monday
    if is_current:
        title = "本周"
        empty_text = "本周还没有运动记录"
    elif monday == this_monday - timedelta(days=7):
        title = "上周"
        empty_text = "这周没有运动记录"
    else:
        title = f"{monday.month}/{monday.day} 那周"
        empty_text = "这周没有运动记录"
    prev_monday = monday - timedelta(days=7)
    next_monday = monday + timedelta(days=7)
    totals_end = min(sunday, today)
    return {
        "monday": monday,
        "sunday": sunday,
        "title": title,
        "range_label": f"{monday.month}/{monday.day} – {sunday.month}/{sunday.day}",
        "is_current": is_current,
        "empty_text": empty_text,
        "prev_url": f"/exercise/week?start={prev_monday.isoformat()}",
        "next_url": None if is_current else f"/exercise/week?start={next_monday.isoformat()}",
        "totals": exercise_service.totals(loaded, monday, totals_end),
        "bars": _week_bars(by_day, monday, today),
    }


def _trend_range(loaded: list[Exercise], by_day: dict, start: date, today: date) -> dict:
    """手机端趋势卡的一档数据（2 周或 4 周）：汇总统计 + 从 start 到 today 的逐日柱。"""
    total = exercise_service.totals(loaded, start, today)
    n_days = (today - start).days + 1
    days = [start + timedelta(days=i) for i in range(n_days)]
    kcals = [by_day[d].kcal if d in by_day else 0.0 for d in days]
    top = max(kcals) or 1.0
    bars = [
        {"date": d.isoformat(), "kcal": k, "pct": round(k / top * 100, 1) if k else 0.0, "today": d == today}
        for d, k in zip(days, kcals)
    ]
    mid_day = days[len(days) // 2]
    return {
        "totals": total,
        "bars": bars,
        "start_label": md_text(start),
        "mid_label": md_text(mid_day),
    }


def _today_energy(db: Session, today: date) -> dict:
    """运动概览「今日能量平衡」：摄入（饮食 = 橙）对总消耗（运动 = 薄荷）；缺口 = 总消耗 − 已吃（任务 060，和首页一致）。"""
    basis = summary_service.energy_basis(db)
    s = summary_service.daily_summaries(db, today, today, basis)[0]
    intake = s.intake_kcal if s.intake else 0.0
    target = basis.goals.kcal
    gap = (s.tdee - intake) if s.tdee else None
    return {"intake": intake, "tdee": s.tdee, "exercise": s.exercise_kcal,
            "target": target, "gap": gap,
            "balance": (intake - s.tdee) if s.tdee else None, "missing": basis.missing}


def _context(db: Session, month_raw: str = "", day_raw: str = "", **extra) -> dict:
    """month_raw：月历显示哪个月（YYYY-MM）；day_raw：选中的那一天，下方显示当天的记录。"""
    today = today_local()
    selected = parse_date(day_raw)
    if selected and selected > today:
        selected = None
    nav = month_nav(parse_month(month_raw) or selected or today, today)
    monday = week_range(today)[0]
    chart_start = today - timedelta(days=CHART_DAYS - 1)
    loaded = exercise_service.list_between(db, min(chart_start, monday - timedelta(days=21), nav.weeks[0][0]), today)
    by_day = {g.day: g for g in exercise_service.group_by_day(loaded)}
    if selected is None or not (nav.start <= selected <= nav.end):
        # 没指定时：本月选今天，其他月份选当月最后一个有记录的日子
        in_month = [d for d in by_day if nav.start <= d <= nav.end]
        selected = today if nav.start <= today <= nav.end else (max(in_month) if in_month else None)
    group = by_day.get(selected)
    workout_ids = [e.id for e in group.exercises if e.source == "workout"] if group else []
    quick_chips, default_activity = exercise_service.quick_activity_chips(db)
    form_day = selected or today
    form_defaults = {"date": form_day.isoformat(), "activity": default_activity}
    activity_short_labels = {k: exercise_service.activity_short_label(k) for k, _, _ in met.ACTIVITIES}
    week_card = _week_card(loaded, by_day, monday, today)
    ctx = {
        "quick_days": _quick_days(db),
        "workout_prs": progress_service.prs_by_exercise(db, workout_ids),
        "today": today,
        "nav": nav,
        "by_day": by_day,
        "selected": selected,
        "selected_group": by_day.get(selected),
        "month_totals": exercise_service.totals(loaded, nav.start, nav.end),
        "summaries": [
            ("本周", week_card["totals"]),
            ("近 4 周", exercise_service.totals(loaded, monday - timedelta(days=21), today)),
        ],
        "daily_chart": exercise_service.daily_chart(exercise_service.recent_daily_kcal(loaded, today, CHART_DAYS)),
        "chart_days": CHART_DAYS,
        "week_bars": week_card["bars"],
        "week_card": week_card,
        "trend_2w": _trend_range(loaded, by_day, monday - timedelta(days=7), today),
        "trend_4w": _trend_range(loaded, by_day, monday - timedelta(days=21), today),
        "today_group": by_day.get(today),
        "today_energy": _today_energy(db, today),
        "activities": met.ACTIVITIES,
        "quick_activity_chips": quick_chips,
        "activity_short_labels": activity_short_labels,
        "estimate_weight_kg": exercise_service.estimate_weight_kg(db, form_day),
        "form": form_defaults,
        **extra,
    }
    # 回填表单时若所选运动不在默认芯片中，插到首位
    active_key = (ctx.get("form") or {}).get("activity") or ""
    if active_key and active_key in met.ACTIVITY_MET and not any(c["key"] == active_key for c in quick_chips):
        ctx["quick_activity_chips"] = [
            {
                "key": active_key,
                "label": met.ACTIVITY_LABELS[active_key],
                "short": activity_short_labels[active_key],
                "met": met.ACTIVITY_MET[active_key],
            },
            *quick_chips,
        ]
    return ctx


def _body(request: Request, db: Session, posted: FormData, **extra):
    """重新渲染页面主体；提交的表单里带着当前显示的月份和选中的日期。"""
    month, day = text_field(posted, "month"), text_field(posted, "day")
    return render(request, "partials/exercise_body.html", **_context(db, month, day, **extra))


@router.get("/exercise")
def exercise_page(request: Request, month: str = "", day: str = "", notice: str = "", quick: str = "", db: Session = Depends(get_db)):
    extra = {}
    if notice:
        extra["notice"] = notice[:300]
    if quick:
        extra["quick_open"] = True
    return render(request, "exercise.html", **_context(db, month, day, **extra))


@router.get("/exercise/body")
def exercise_body(request: Request, month: str = "", day: str = "", db: Session = Depends(get_db)):
    """点月历里的某一天、翻月：只重新渲染页面主体。"""
    return render(request, "partials/exercise_body.html", **_context(db, month, day))


@router.get("/exercise/week")
def exercise_week(request: Request, start: str = "", db: Session = Depends(get_db)):
    """手机运动概览周卡局部切换（上一周 / 下一周）。只查询该周数据。"""
    today = today_local()
    monday = _resolve_week_monday(start, today)
    sunday = monday + timedelta(days=6)
    loaded = exercise_service.list_between(db, monday, min(sunday, today))
    by_day = {g.day: g for g in exercise_service.group_by_day(loaded)}
    return render(
        request,
        "partials/exercise_week_card.html",
        week_card=_week_card(loaded, by_day, monday, today),
    )


@router.post("/exercise")
def exercise_add(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """手动添加运动：类型 + 时长（按 MET 估算），或直接填写手表测得的 kcal。"""
    raw = {k: text_field(form, k) for k in ("date", "activity", "minutes", "kcal", "name")}
    try:
        day = parse_date(raw["date"])
        if day is None:
            raise FormError("请选择日期")
        minutes = parse_float(raw["minutes"], "时长", min_value=1, max_value=exercise_service.MAX_MANUAL_MINUTES)
        kcal = parse_float(raw["kcal"], "消耗", min_value=1, max_value=exercise_service.MAX_MANUAL_KCAL)
        added = exercise_service.add_manual(db, day, raw["activity"], minutes, kcal, raw["name"])
    except (FormError, ExerciseError) as exc:
        db.rollback()
        return _body(request, db, form, form=raw, quick_mode="single", quick_open=True, quick_error=str(exc))
    # 添加后月历跳到那一天；结果放在底部撤销条里，不再占页顶一行
    resp = render(request, "partials/exercise_body.html", **_context(db, "", added.local_date.isoformat()))
    parts = [f"已添加 {added.name}"]
    if added.duration_min:
        parts.append(fmt_duration(added.duration_min))
    parts.append(f"{added.kcal:.0f} kcal")
    _attach_add_undo(resp, added, " · ".join(parts))
    return resp


def _attach_add_undo(resp, exercise: Exercise, message: str) -> None:
    token = undo_store.put("exercise_add", {"id": exercise.id, "local_date": exercise.local_date.isoformat()})
    resp.headers["HX-Trigger"] = undo_store.trigger_header(message, token)


@router.post("/exercise/quick-day")
def exercise_quick_day(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """快速添加 → 训练日：按训练日（计划）一次填入所有动作，各组优先带入上次的记录，没有的用计划；
    有动作两样都没有时转到「记录训练」表单补填。"""
    raw = {k: text_field(form, k) for k in ("date", "training_day", "duration", "name")}
    template = db.get(TrainingDay, int(raw["training_day"])) if raw["training_day"].isdigit() else None
    try:
        if template is None:
            raise workout_service.WorkoutError("请选择训练日")
        result = workout_service.quick_from_training_day(db, template, raw["date"], raw["duration"], raw["name"])
    except workout_service.NeedsInput:
        # 有动作没有可带入的组：不保存，转到「记录训练」，所有动作都带好，缺数字的标出来让用户补
        db.rollback()
        url = "/exercise/workout/new?" + urlencode({"day": template.id, "date": raw["date"],
                                                     "duration": raw["duration"], "name": raw["name"]})
        if request.headers.get("HX-Request"):
            return Response(status_code=204, headers={"HX-Redirect": url})
        return RedirectResponse(url, status_code=303)
    except workout_service.WorkoutError as exc:
        db.rollback()
        return _body(request, db, form, quick_mode="day", quick_form=raw, quick_open=True, quick_error=str(exc))
    ex = result.exercise
    # 添加成功只给底部撤销条；需要提醒的情况（有动作没加进去、没填总时长）才在页顶留一行
    notice = ""
    if result.skipped:
        notice += "未加入：" + "、".join(result.skipped) + "。"
    if not ex.breakdown.get("duration_given"):
        notice += "没填总时长，用时按估算；可以点「改时长」补上。"
    resp = render(request, "partials/exercise_body.html",
                  **_context(db, "", ex.local_date.isoformat(), notice=notice, quick_mode="day"))
    _attach_add_undo(resp, ex, f"已添加 {ex.name} · {len(ex.entries)} 个动作 {ex.sets} 组 · {ex.kcal:.0f} kcal")
    return resp


@router.post("/exercise/{exercise_id}/duration")
def exercise_duration(request: Request, exercise_id: int, form: FormData = Depends(form_data),
                      db: Session = Depends(get_db)):
    """运动页「改时长」：按组记录的训练填 / 改实际总时长，按新时长重算热量。"""
    exercise = db.get(Exercise, exercise_id)
    if exercise is None or exercise.source != workout_service.SOURCE:
        raise HTTPException(status_code=404, detail="训练记录不存在")
    before = exercise.kcal
    try:
        workout_service.set_duration(db, exercise, text_field(form, "duration"))
    except workout_service.WorkoutError as exc:
        db.rollback()
        return _body(request, db, form, error=f"「{exercise.name}」：{exc}")
    what = f"总时长 {exercise.duration_min:g} 分钟" if exercise.breakdown.get("duration_given") else "不填总时长（按估算）"
    return _body(request, db, form, notice=f"「{exercise.name}」改为{what}：{before:.0f} → {exercise.kcal:.0f} kcal（估算值）")


@router.post("/exercise/{exercise_id}/manual")
def exercise_manual_update(request: Request, exercise_id: int, form: FormData = Depends(form_data),
                           db: Session = Depends(get_db)):
    """运动页「修改」：修改手动添加的运动的日期、时长或消耗（手表实测）。"""
    exercise = db.get(Exercise, exercise_id)
    if exercise is None or exercise.source != "manual":
        raise HTTPException(status_code=404, detail="运动记录不存在")
    before = exercise.kcal
    try:
        day = parse_date(text_field(form, "date"))
        if day is None:
            raise FormError("请选择日期")
        minutes = parse_float(text_field(form, "minutes"), "时长", min_value=1,
                              max_value=exercise_service.MAX_MANUAL_MINUTES)
        kcal = parse_float(text_field(form, "kcal"), "消耗", min_value=1,
                           max_value=exercise_service.MAX_MANUAL_KCAL) if exercise.method == "watch" else None
        exercise_service.update_manual(db, exercise, day, minutes, kcal)
    except (FormError, ExerciseError) as exc:
        db.rollback()
        return _body(request, db, form, error=f"「{exercise.name}」：{exc}")
    tag = "（估算值）" if exercise.is_estimate else ""
    return render(
        request, "partials/exercise_body.html",
        **_context(db, "", exercise.local_date.isoformat(),
                   notice=f"已修改「{exercise.name}」：{before:.0f} → {exercise.kcal:.0f} kcal{tag}"),
    )


@router.post("/exercise/{exercise_id}/delete")
def exercise_delete(request: Request, exercise_id: int, form: FormData = Depends(form_data),
                    db: Session = Depends(get_db)):
    exercise = db.get(Exercise, exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    name = exercise.name
    snapshot = exercise_service.snapshot(exercise)
    exercise_service.delete(db, exercise)
    resp = _body(request, db, form)
    token = undo_store.put("exercise", snapshot)
    resp.headers["HX-Trigger"] = undo_store.trigger_header(f"已删除 {name}", token)
    return resp
