"""体重页面。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.web import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.core import undo as undo_store
from app.db import get_db
from app.models import Measurement, Weight
from app.forms import FormError, form_data, parse_float, text_field
from app.services import body_comp, metabolism
from app.services import dashboard as dash
from app.services import goal_plan as goal_plan_service
from app.services import measurement as measurement_service
from app.services import weight as weight_service
from app.services.measurement import MeasurementError
from app.services.weight import MAX_KG, MIN_KG, SOURCE_LABELS, WeightError
from app.settings_store import Goals, Profile
from app.templating import fmt_num, render
from app.timeutil import md_text, month_nav, parse_date, parse_month, today_local

router = APIRouter()

# 时间范围：键 → (显示名, 天数；None = 全部)
RANGES: dict[str, tuple[str, int | None]] = {
    "30": ("30 天", 30),
    "90": ("90 天", 90),
    "180": ("半年", 180),
    "365": ("一年", 365),
    "all": ("全部", None),
}
DEFAULT_RANGE = "90"
# 「所选范围内变化」卡片上写的范围名（任务 057：直接写「近 90 天变化」，不让人猜「所选」指什么）
RANGE_CHANGE_LABELS = {"30": "近 30 天", "90": "近 90 天", "180": "近半年", "365": "近一年", "all": "全部"}
MIN_SPAN_DAYS = 14


def _range(db: Session, key: str, today: date) -> tuple[date, date]:
    days = RANGES[key][1]
    if days is not None:
        return today - timedelta(days=days - 1), today
    values = weight_service.all_weights(db)
    first = min(values) if values else today
    return min(first, today - timedelta(days=MIN_SPAN_DAYS - 1)), today


@dataclass
class DayCell:
    """月历里一天的内容：体重（及较上一次称重的变化）和当天量的围度。"""

    weight: Weight | None = None
    delta: float | None = None
    fat_pct: float | None = None
    girths: dict[str, float] = field(default_factory=dict)


def _cells(db: Session) -> dict[date, DayCell]:
    cells: dict[date, DayCell] = {}
    previous: float | None = None
    for row in reversed(weight_service.records(db)):          # 从早到晚
        cells[row.local_date] = DayCell(row, None if previous is None else row.weight_kg - previous)
        previous = row.weight_kg
    for m in measurement_service.records(db):
        cells.setdefault(m.local_date, DayCell()).girths[m.kind] = m.value_cm
    return cells


SPARK_POINTS = 20          # 主卡片里的迷你折线：最近 20 次称重


@dataclass
class Spark:
    points: str            # SVG polyline 的坐标（viewBox 0 0 100 40）
    last_x: float
    last_y: float
    low: float
    high: float


def _spark(cells: dict[date, DayCell]) -> Spark | None:
    rows = sorted((d, c.weight.weight_kg) for d, c in cells.items() if c.weight)[-SPARK_POINTS:]
    if len(rows) < 2:
        return None
    values = [v for _, v in rows]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    coords = [(i / (len(values) - 1) * 100, 4 + (high - v) / span * 32) for i, v in enumerate(values)]
    return Spark(" ".join(f"{x:.1f},{y:.1f}" for x, y in coords), coords[-1][0], coords[-1][1], low, high)


@dataclass
class GoalProgress:
    start_kg: float        # 第一次称重
    start_date: date
    done_kg: float         # 已经减掉（或增加）的
    percent: float


def _goal_progress(db: Session, goal_kg: float | None) -> GoalProgress | None:
    rows = weight_service.records(db)
    if not goal_kg or len(rows) < 2:
        return None
    first, last = rows[-1], rows[0]
    total = first.weight_kg - goal_kg
    if abs(total) < 0.05:
        return None
    done = first.weight_kg - last.weight_kg
    return GoalProgress(first.weight_kg, first.local_date, done, max(0.0, min(100.0, done / total * 100)))


def _context(db: Session, range_key: str, month_raw: str = "", day_raw: str = "", **extra) -> dict:
    """range_key：趋势图的时间范围；month_raw / day_raw：月历显示的月份和选中的日期。"""
    if range_key not in RANGES:
        range_key = DEFAULT_RANGE
    today = today_local()
    goals = settings_store.load(db, Goals)
    start, end = _range(db, range_key, today)
    trend = dash.weight_trend(db, start, end, goals.target_weight_kg)
    selected = parse_date(day_raw)
    if selected and selected > today:
        selected = None
    nav = month_nav(parse_month(month_raw) or selected or today, today)
    cells = _cells(db)
    fat_rows = body_comp.manual_points(db, end=today)
    for row in fat_rows:
        cells.setdefault(row.local_date, DayCell()).fat_pct = row.pct
    if selected is None or not (nav.start <= selected <= nav.end):
        in_month = [d for d in cells if nav.start <= d <= nav.end]
        selected = today if nav.start <= today <= nav.end else (max(in_month) if in_month else None)
    in_month = [c for d, c in cells.items() if nav.start <= d <= nav.end and c.weight]
    form_day = (selected or today).isoformat()
    return {
        "today": today,
        "range_key": range_key,
        "range_change_label": RANGE_CHANGE_LABELS.get(range_key, ""),
        "ranges": [(key, label) for key, (label, _) in RANGES.items()],
        "stats": weight_service.stats(db, goals.target_weight_kg),
        "goal_kg": goals.target_weight_kg,
        "deadline": goal_plan_service.deadline(db, goals, today),
        "projection": goal_plan_service.projection(db, goals, today),
        "trend_28d": goal_plan_service.weekly_trend_28d(db, today),
        "trend": trend,
        "chart": trend.chart,
        "nav": nav, "cells": cells, "selected": selected,
        "selected_cell": cells.get(selected) if selected else None,
        "spark": _spark(cells),
        "goal_progress": _goal_progress(db, goals.target_weight_kg),
        "month_weigh_ins": len(in_month),
        "source_labels": SOURCE_LABELS,
        "min_kg": MIN_KG, "max_kg": MAX_KG,
        "form_date": form_day, "form_weight": "",
        "manual_fat": body_comp.manual_overview(fat_rows, {d: c.weight.weight_kg for d, c in cells.items() if c.weight}),
        "bmr_setting": metabolism.current(db, today) if fat_rows else None,
        "body_comp": body_comp.overview(db, settings_store.load(db, Profile)),
        "measure_kinds": measurement_service.KINDS,
        "kind_labels": measurement_service.KIND_LABELS,
        "measure_overview": measurement_service.overview(db),
        "measure_date": form_day, "measure_values": {},
        "min_cm": measurement_service.MIN_CM, "max_cm": measurement_service.MAX_CM,
        **extra,
    }


def _posted(db: Session, form: FormData, day: date | None = None, **extra) -> dict:
    """表单提交后的页面内容：沿用表单里带的范围、月份和选中的日期；给了 day 就跳到那一天。"""
    month, picked = text_field(form, "month"), text_field(form, "day")
    if day is not None:
        month, picked = "", day.isoformat()
    return _context(db, text_field(form, "range"), month, picked, **extra)


@router.get("/weight")
def weight_page(request: Request, range: str = DEFAULT_RANGE, month: str = "", day: str = "",
                db: Session = Depends(get_db)):
    return render(request, "weight.html", **_context(db, range, month, day))


@router.get("/weight/body")
def weight_body(request: Request, range: str = DEFAULT_RANGE, month: str = "", day: str = "",
                db: Session = Depends(get_db)):
    """点月历里的某一天、翻月：只重新渲染页面主体。"""
    return render(request, "partials/weight_body.html", **_context(db, range, month, day))


@router.post("/weight")
def weight_save(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    raw_date, raw_weight = text_field(form, "date"), text_field(form, "weight_kg")
    try:
        day = parse_date(raw_date)
        if day is None:
            raise FormError("请选择日期")
        if day > today_local():
            raise FormError("不能记录未来的日期")
        kg = parse_float(raw_weight, "体重", min_value=MIN_KG, max_value=MAX_KG, required=True)
        existed = weight_service.latest(db, day)
        replaced = existed is not None and existed.local_date == day
        before = None
        if replaced:
            before = {"local_date": day.isoformat(), "weight_kg": existed.weight_kg, "source": existed.source,
                      "updated_at": existed.updated_at.isoformat() if existed.updated_at else None}
        weight_service.set_weight(db, day, kg, "manual")
    except (FormError, WeightError) as exc:
        db.rollback()
        ctx = _posted(db, form, error=str(exc), form_date=raw_date, form_weight=raw_weight)
        return render(request, "partials/weight_body.html", **ctx)
    if replaced and abs(before["weight_kg"] - kg) >= 1e-9:
        # 覆盖了这天原来的值：不再用页内提示，改成底部撤销条（撤销就恢复旧值）
        resp = render(request, "partials/weight_body.html", **_posted(db, form, day))
        token = undo_store.put("weight", before)
        resp.headers["HX-Trigger"] = undo_store.trigger_header(
            f"已把 {md_text(day)} 的体重从 {fmt_num(before['weight_kg'])} 改为 {fmt_num(kg)}", token)
        return resp
    notice = f"已{'更新' if replaced else '记录'} {md_text(day)} 的体重：{kg:g} kg"
    return render(request, "partials/weight_body.html", **_posted(db, form, day, notice=notice))


@router.post("/weight/delete")
def weight_delete(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = parse_date(text_field(form, "date"))
    row = db.get(Weight, day) if day is not None else None
    if day is None or row is None:
        return render(request, "partials/weight_body.html", **_posted(db, form, error="这条记录不存在"))
    snapshot = {
        "local_date": day.isoformat(),
        "weight_kg": row.weight_kg,
        "source": row.source,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
    weight_service.delete_weight(db, day)
    token = undo_store.put("weight", snapshot)
    resp = render(request, "partials/weight_body.html",
                  **_posted(db, form, notice=f"已删除 {day.isoformat()} 的体重记录"))
    resp.headers["HX-Trigger"] = undo_store.trigger_header(
        f"已删除 {day.month}/{day.day} 体重 {fmt_num(snapshot['weight_kg'])} kg",
        token,
    )
    return resp


@router.post("/weight/body-fat")
def body_fat_save(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = parse_date(text_field(form, "date"))
    delete = text_field(form, "action") == "delete"
    try:
        if day is None:
            raise FormError("请选择日期")
        pct = None if delete else metabolism.parse_fat(text_field(form, "body_fat_pct"))
        metabolism.record_fat(db, today_local(), day, pct)
        db.commit()
    except FormError as exc:
        db.rollback()
        return render(request, "partials/weight_body.html", **_posted(db, form, fat_error=str(exc)))
    message = "已删除手动体脂记录" if delete else f"已记录 {md_text(day)} 体脂率 {pct:.1f}%"
    return render(request, "partials/weight_body.html", **_posted(db, form, day, fat_notice=message))


@router.post("/measurements")
def measurements_save(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """记录围度：一次可以填多个部位，留空的不动。"""
    raw_date = text_field(form, "date")
    raw = {key: text_field(form, key) for key, _ in measurement_service.KINDS}
    try:
        day = parse_date(raw_date)
        if day is None:
            raise FormError("请选择日期")
        if day > today_local():
            raise FormError("不能记录未来的日期")
        values = {}
        for key, label in measurement_service.KINDS:
            value = parse_float(raw[key], label, min_value=measurement_service.MIN_CM,
                                max_value=measurement_service.MAX_CM)
            if value is not None:
                values[key] = value
        if not values:
            raise FormError("请至少填写一个部位")
        for key, value in values.items():
            measurement_service.set_value(db, day, key, value, commit=False)
        db.commit()
    except (FormError, MeasurementError) as exc:
        db.rollback()
        ctx = _posted(db, form, measure_error=str(exc), measure_date=raw_date, measure_values=raw)
        return render(request, "partials/weight_body.html", **ctx)
    parts = "，".join(f"{measurement_service.KIND_LABELS[k]} {v:g} cm" for k, v in values.items())
    return render(request, "partials/weight_body.html",
                  **_posted(db, form, day, measure_notice=f"已记录 {day.isoformat()} 的围度：{parts}"))


@router.post("/measurements/delete")
def measurements_delete(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = parse_date(text_field(form, "date"))
    rows = list(db.scalars(select(Measurement).where(Measurement.local_date == day))) if day is not None else []
    if day is None or not rows:
        return render(request, "partials/weight_body.html",
                      **_posted(db, form, measure_error="这条记录不存在"))
    snapshot = {
        "local_date": day.isoformat(),
        "items": [
            {
                "kind": r.kind,
                "value_cm": r.value_cm,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ],
    }
    measurement_service.delete_day(db, day)
    token = undo_store.put("measurements", snapshot)
    resp = render(request, "partials/weight_body.html",
                  **_posted(db, form, measure_notice=f"已删除 {day.isoformat()} 的围度记录"))
    resp.headers["HX-Trigger"] = undo_store.trigger_header(
        f"已删除 {day.month}/{day.day} 围度（{len(rows)} 项）",
        token,
    )
    return resp
