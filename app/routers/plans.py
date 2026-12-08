"""计划与浏览器提醒路由：/plans 及表单、操作、轮询接口。"""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import parse_qs, urlparse

from app.web import APIRouter, Depends, HTTPException, JSONResponse, RedirectResponse, Request, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.db import get_db
from app.forms import FormError, form_data, parse_int, text_field
from app.models import Plan
from app.services import dashboard as dash
from app.services import plans as plan_service
from app.services import water as water_service
from app.settings_store import Goals
from app.services.plans import (
    DEFAULT_EMOJI,
    PLAN_EMOJIS,
    WEEKDAY_NAMES,
    PlanError,
)
from app.templating import render
from app.timeutil import logical_day, now_local, parse_month, today_local

router = APIRouter()


def _short_cal_name(name: str) -> str:
    """月历切换胶囊的简短显示名（鼠标悬停看全名）。"""
    s = (name or "").strip()
    if len(s) <= 5:
        return s
    if s.endswith("训练") and len(s) - 2 <= 5:
        return s[:-2]
    return s[:4] + "…"


def _resolve_cal_params(request: Request, plans: list[Plan], plan_param: str = "", month_param: str = ""):
    """从显式查询参数或 HX-Current-URL 里解析月历当前选中的计划与月份。"""
    if not plan_param and not month_param:
        cur_url = request.headers.get("hx-current-url") or ""
        if cur_url:
            qs = parse_qs(urlparse(cur_url).query)
            plan_param = (qs.get("plan") or [""])[0]
            month_param = (qs.get("month") or [""])[0]

    selected_plan: Plan | None = None
    if plan_param.isdigit():
        pid = int(plan_param)
        selected_plan = next((p for p in plans if p.id == pid), None)
    if selected_plan is None and plans:
        selected_plan = plans[0]

    month_date = parse_month(month_param)
    return selected_plan, month_date


def _page_context(db: Session, request: Request, plan_param: str = "", month_param: str = "") -> dict:
    now = now_local()
    today = logical_day(now)
    plans = plan_service.list_plans(db)
    today_view = plan_service.build_today_view(db, now=now)
    plan_items = plan_service.build_plans_list(db, today=today)
    sel_plan, sel_month = _resolve_cal_params(request, plans, plan_param, month_param)
    cal = plan_service.build_calendar(db, sel_plan, month=sel_month, today=today) if sel_plan else None
    cal_tabs = [{"id": p.id, "emoji": p.emoji, "name": p.name, "short": _short_cal_name(p.name)} for p in plans]
    return {
        "plans": plans,
        "today_view": today_view,
        "plan_items": plan_items,
        "cal": cal,
        "cal_tabs": cal_tabs,
        "today": today,
    }


def _form_values_from_plan(plan: Plan | None, kind_default: str, water_goal: float) -> dict:
    if plan is not None:
        times = plan.time_list
        start = times[0] if times else "09:00"
        end = times[-1] if len(times) >= 2 else "22:00"
        return {
            "name": plan.name,
            "emoji": plan.emoji or DEFAULT_EMOJI,
            "kind": plan.kind,
            "times": times,
            "water_times": times if plan.kind == "water" else plan_service.generate_water_times(
                "09:00", "22:00", plan_service.default_water_count(water_goal, 300)
            ),
            "daily_count": str(plan.daily_count or 1),
            "amount_ml": str(plan.amount_ml or 300),
            "weekdays": plan.weekdays or "1111111",
            "remind": bool(plan.remind),
            "behind_only": bool(plan.behind_only),
            "link": plan.link or "",
            "gen_start": start,
            "gen_end": end,
            "gen_count": str(len(times) if times else plan_service.default_water_count(water_goal, plan.amount_ml or 300)),
        }
    default_n = plan_service.default_water_count(water_goal, 300)
    kind = "water" if kind_default == "water" else "count"
    return {
        "name": "饮水" if kind == "water" else "",
        "emoji": "💧" if kind == "water" else DEFAULT_EMOJI,
        "kind": kind,
        "times": [],
        "water_times": plan_service.generate_water_times("09:00", "22:00", default_n),
        "daily_count": "1",
        "amount_ml": "300",
        "weekdays": "1111111",
        "remind": True,
        "behind_only": True,
        "link": "",
        "gen_start": "09:00",
        "gen_end": "22:00",
        "gen_count": str(default_n),
    }


def _parse_plan_form(form: FormData, *, locked_kind: str | None = None):
    kind = locked_kind or text_field(form, "kind") or "count"
    name = text_field(form, "name")
    emoji = text_field(form, "emoji") or DEFAULT_EMOJI
    remind = bool(form.get("remind"))
    behind_only = bool(form.get("behind_only"))

    if form.get("all_days"):
        weekdays = "1111111"
    else:
        picked = set(form.getlist("weekdays"))
        weekdays = "".join("1" if str(i) in picked else "0" for i in range(7))

    if kind == "water":
        raw_times = [str(v).strip() for v in form.getlist("water_times")]
        amount_ml = parse_int(text_field(form, "amount_ml"), "每次饮水量", min_value=50, max_value=2000, required=True)
        daily_count = 1
    else:
        raw_times = [str(v).strip() for v in form.getlist("times")]
        non_empty = [t for t in raw_times if t]
        if non_empty:
            daily_count = len(non_empty)
        else:
            daily_count = parse_int(text_field(form, "daily_count"), "每天次数", min_value=1, max_value=24, required=True)
        amount_ml = 300

    return {
        "name": name,
        "emoji": emoji,
        "kind": kind,
        "times": raw_times,
        "daily_count": daily_count,
        "amount_ml": amount_ml,
        "weekdays": weekdays,
        "remind": remind,
        "behind_only": behind_only,
        "link": text_field(form, "link"),
    }


def _render_plan_form(
    request: Request,
    db: Session,
    *,
    plan: Plan | None,
    v: dict,
    error: str | None = None,
    status_code: int = 200,
):
    water_goal = plan_service.water_goal_ml(db)
    water_exists = plan_service.has_water_plan(db, exclude_id=plan.id if plan else None)
    return render(
        request,
        "plan_form.html",
        status_code=status_code,
        plan=plan,
        v=v,
        error=error,
        emojis=PLAN_EMOJIS,
        weekday_names=WEEKDAY_NAMES,
        water_goal=water_goal,
        water_exists=water_exists,
        link_labels=plan_service.LINK_LABELS,
    )


def _get_plan_or_404(db: Session, plan_id: int) -> Plan:
    plan = plan_service.get_plan(db, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="找不到这个计划，可能已被删除。")
    return plan


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_iso_day(raw: str | None) -> date:
    s = (raw or "").strip()
    if not _ISO_DATE_RE.match(s):
        raise HTTPException(status_code=400, detail="日期格式不对，请使用 YYYY-MM-DD。")
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(status_code=400, detail="日期无效，请检查年月日。") from None


# ---------------- 主页面与局部刷新 ----------------

@router.get("/plans")
def plans_page(request: Request, plan: str = "", month: str = "", db: Session = Depends(get_db)):
    ctx = _page_context(db, request, plan_param=plan, month_param=month)
    return render(request, "plans.html", **ctx)


@router.get("/plans/today")
def plans_today_partial(request: Request, db: Session = Depends(get_db)):
    ctx = _page_context(db, request)
    return render(request, "partials/plans_today_oob.html", **ctx)


@router.get("/plans/calendar")
def plans_calendar_partial(request: Request, plan: str = "", month: str = "", db: Session = Depends(get_db)):
    ctx = _page_context(db, request, plan_param=plan, month_param=month)
    resp = render(request, "partials/plans_calendar.html", **ctx)
    if ctx["cal"]:
        url = f"/plans?plan={ctx['cal']['plan'].id}&month={ctx['cal']['nav'].key}"
        resp.headers["HX-Replace-Url"] = url
    return resp


# ---------------- 新建 / 编辑 / 删除 ----------------

@router.get("/plans/new")
def plan_new_form(request: Request, kind: str = "count", db: Session = Depends(get_db)):
    goal = plan_service.water_goal_ml(db)
    v = _form_values_from_plan(None, kind, goal)
    return _render_plan_form(request, db, plan=None, v=v)


@router.post("/plans")
def plan_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    goal = plan_service.water_goal_ml(db)
    raw_kind = text_field(form, "kind") or "count"
    fallback_v = {
        "name": text_field(form, "name"),
        "emoji": text_field(form, "emoji") or DEFAULT_EMOJI,
        "kind": raw_kind,
        "times": [str(v).strip() for v in form.getlist("times") if str(v).strip()],
        "water_times": [str(v).strip() for v in form.getlist("water_times") if str(v).strip()],
        "daily_count": text_field(form, "daily_count") or "1",
        "amount_ml": text_field(form, "amount_ml") or "300",
        "weekdays": "1111111" if form.get("all_days") else "".join(
            "1" if str(i) in set(form.getlist("weekdays")) else "0" for i in range(7)
        ),
        "remind": bool(form.get("remind")),
        "behind_only": bool(form.get("behind_only")),
        "link": text_field(form, "link"),
        "gen_start": text_field(form, "gen_start") or "09:00",
        "gen_end": text_field(form, "gen_end") or "22:00",
        "gen_count": text_field(form, "gen_count") or str(plan_service.default_water_count(goal, 300)),
    }
    try:
        parsed = _parse_plan_form(form)
        plan_service.create_plan(db, **parsed)
    except (FormError, PlanError) as exc:
        db.rollback()
        return _render_plan_form(request, db, plan=None, v=fallback_v, error=str(exc), status_code=422)
    return RedirectResponse("/plans", status_code=303)


@router.post("/plans/due")
def plans_due(db: Session = Depends(get_db)):
    """浏览器通知轮询接口：认领到期提醒并返回需要弹出的列表。"""
    items = plan_service.claim_due(db)
    return JSONResponse(items)


@router.post("/plans/quick/{preset}")
def plan_quick_create(preset: str, db: Session = Depends(get_db)):
    try:
        plan_service.create_quick_preset(db, preset)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return RedirectResponse("/plans", status_code=303)


@router.get("/plans/{plan_id}/edit")
def plan_edit_form(request: Request, plan_id: int, db: Session = Depends(get_db)):
    plan = _get_plan_or_404(db, plan_id)
    goal = plan_service.water_goal_ml(db)
    v = _form_values_from_plan(plan, plan.kind, goal)
    return _render_plan_form(request, db, plan=plan, v=v)


@router.post("/plans/{plan_id}")
def plan_update(
    request: Request,
    plan_id: int,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    plan = _get_plan_or_404(db, plan_id)
    goal = plan_service.water_goal_ml(db)
    raw_kind = text_field(form, "kind") or plan.kind
    fallback_v = {
        "name": text_field(form, "name"),
        "emoji": text_field(form, "emoji") or DEFAULT_EMOJI,
        "kind": raw_kind,
        "times": [str(v).strip() for v in form.getlist("times") if str(v).strip()],
        "water_times": [str(v).strip() for v in form.getlist("water_times") if str(v).strip()],
        "daily_count": text_field(form, "daily_count") or "1",
        "amount_ml": text_field(form, "amount_ml") or "300",
        "weekdays": "1111111" if form.get("all_days") else "".join(
            "1" if str(i) in set(form.getlist("weekdays")) else "0" for i in range(7)
        ),
        "remind": bool(form.get("remind")),
        "behind_only": bool(form.get("behind_only")),
        "link": text_field(form, "link"),
        "gen_start": text_field(form, "gen_start") or "09:00",
        "gen_end": text_field(form, "gen_end") or "22:00",
        "gen_count": text_field(form, "gen_count") or str(plan_service.default_water_count(goal, 300)),
    }
    try:
        parsed = _parse_plan_form(form)
        plan_service.update_plan(db, plan, **parsed)
    except (FormError, PlanError) as exc:
        db.rollback()
        return _render_plan_form(request, db, plan=plan, v=fallback_v, error=str(exc), status_code=422)
    return RedirectResponse("/plans", status_code=303)


@router.post("/plans/{plan_id}/delete")
def plan_delete(plan_id: int, db: Session = Depends(get_db)):
    plan = _get_plan_or_404(db, plan_id)
    plan_service.delete_plan(db, plan)
    return RedirectResponse("/plans", status_code=303)


# ---------------- 即时操作 ----------------

@router.post("/plans/{plan_id}/remind")
def plan_toggle_remind(
    request: Request,
    plan_id: int,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    plan = _get_plan_or_404(db, plan_id)
    if "remind" in form:
        plan_service.toggle_remind(db, plan, remind=bool(form.get("remind")))
    else:
        plan_service.toggle_remind(db, plan, remind=False if form.get("_switch") else None)
    if request.headers.get("hx-request"):
        ctx = _page_context(db, request)
        return render(request, "partials/plans_list_oob.html", **ctx)
    return RedirectResponse("/plans", status_code=303)


def _render_home_plans(request: Request, db: Session, day: date):
    today = today_local()
    is_today = day == today
    strip = plan_service.build_home_strip(db, day, is_today)
    goals = settings_store.load(db, Goals)
    water = dash.water_today(db, day, goals)
    return render(
        request,
        "partials/home_plans_oob.html",
        plans_strip=strip,
        water=water,
        selected=day,
        is_today=is_today,
    )


@router.post("/plans/{plan_id}/tap")
def plan_tap(request: Request, plan_id: int, db: Session = Depends(get_db)):
    """打卡一次或饮水加一次量。from=home 返回首页计划条片段；HTMX 返回计划页局部片段；其余返回 204。"""
    plan = _get_plan_or_404(db, plan_id)
    plan_service.tap(db, plan)
    if (request.query_params.get("from") or "").strip() == "home":
        return _render_home_plans(request, db, today_local())
    if request.headers.get("hx-request"):
        ctx = _page_context(db, request)
        return render(request, "partials/plans_today_oob.html", **ctx)
    return Response(status_code=204)


@router.post("/plans/{plan_id}/undo")
def plan_undo(request: Request, plan_id: int, db: Session = Depends(get_db)):
    """撤销一次打卡或饮水。"""
    plan = _get_plan_or_404(db, plan_id)
    plan_service.undo_plan(db, plan, day=today_local())
    if (request.query_params.get("from") or "").strip() == "home":
        return _render_home_plans(request, db, today_local())
    if request.headers.get("hx-request"):
        ctx = _page_context(db, request)
        return render(request, "partials/plans_today_oob.html", **ctx)
    return Response(status_code=204)


@router.post("/plans/{plan_id}/water-slot")
def plan_water_slot(
    request: Request,
    plan_id: int,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    """饮水时间线单行补喝或撤销。表单或查询参数传 slot（HH:MM）和 op（drink / undo）。"""
    plan = _get_plan_or_404(db, plan_id)
    slot = text_field(form, "slot") or (request.query_params.get("slot") or "").strip()
    op = text_field(form, "op") or (request.query_params.get("op") or "").strip()
    try:
        plan_service.water_slot_op(db, plan, slot=slot, op=op)
    except (PlanError, water_service.WaterError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if request.headers.get("hx-request"):
        ctx = _page_context(db, request)
        return render(request, "partials/plans_today_oob.html", **ctx)
    return Response(status_code=204)


# ---------------- 月历单日补填 ----------------

@router.get("/plans/{plan_id}/day")
def plan_day_card(
    request: Request,
    plan_id: int,
    date: str = "",
    db: Session = Depends(get_db),
):
    """月历点开某一天的补填小卡片。"""
    plan = _get_plan_or_404(db, plan_id)
    day = _parse_iso_day(date)
    try:
        card = plan_service.build_day_card(db, plan, day)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return render(request, "partials/plans_day_card.html", card=card)


@router.post("/plans/{plan_id}/day")
def plan_day_op(
    request: Request,
    plan_id: int,
    form: FormData = Depends(form_data),
    db: Session = Depends(get_db),
):
    """月历单日补填或撤销，返回更新后的小卡片 + OOB 刷新月历、计划列表（及今天时间线）。"""
    plan = _get_plan_or_404(db, plan_id)
    raw_date = text_field(form, "date") or (request.query_params.get("date") or "").strip()
    op = text_field(form, "op") or (request.query_params.get("op") or "").strip()
    day = _parse_iso_day(raw_date)
    today = today_local()
    try:
        plan_service.backfill_day_op(db, plan, day, op, today=today)
        if (request.query_params.get("from") or "").strip() == "home":
            return _render_home_plans(request, db, day)
        card = plan_service.build_day_card(db, plan, day, today=today)
    except (PlanError, water_service.WaterError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None

    # 保持当前月历的计划与月份：优先读 HX-Current-URL，读不到时回落到本次操作的计划与月份
    cur_url = request.headers.get("hx-current-url") or ""
    qs = parse_qs(urlparse(cur_url).query) if cur_url else {}
    plan_param = (qs.get("plan") or [""])[0] or str(plan.id)
    month_param = (qs.get("month") or [""])[0] or day.strftime("%Y-%m")
    ctx = _page_context(db, request, plan_param=plan_param, month_param=month_param)
    return render(
        request,
        "partials/plans_day_oob.html",
        card=card,
        is_today=(day == today),
        **ctx,
    )
