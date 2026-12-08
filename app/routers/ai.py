"""AI 总结页：每日、每周、每月总结放在一起。左边是历史列表（带预览），右边是全文。

点击"生成"才调用 LLM；数据由代码汇总后发给它。总结可以重新生成（新增一条，旧的保留），也可以删除。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.web import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.db import get_db
from app.forms import form_data, text_field
from app.llm.client import LLMCancelled, LLMError
from app.models import AIReport
from app.services import ai_jobs
from app.services import reports as report_service
from app.settings_store import LLMSettings
from app.templating import render
from app.timeutil import md_text, parse_date, today_local

router = APIRouter()

KINDS = report_service.KIND_LABELS                       # daily / weekly / monthly → 显示名
FILTERS = {"all": "全部", "daily": "每日", "weekly": "每周", "monthly": "每月", "training": "训练评估"}
PICKER_KINDS = (("daily", "日"), ("weekly", "周"), ("monthly", "月"))


@dataclass
class TargetState:
    """生成卡片里当前选中的周期：类型、锚点日期、范围边界、翻页目标与已有条数。"""

    kind: str
    anchor: date
    start: date
    end: date
    range_text: str
    in_progress: bool
    prev_date: date
    next_date: date | None
    existing: int
    latest_id: int | None


def _bounds(kind: str, anchor: date) -> tuple[date, date]:
    return (anchor, anchor) if kind == "daily" else report_service.period_bounds(kind, anchor)


def _target_range_text(kind: str, start: date, end: date) -> str:
    if kind == "weekly":
        return f"{md_text(start)} ~ {md_text(end)}"
    return report_service.period_label(kind, start, end)


def _target_state(db: Session, kind: str, anchor: date, today: date) -> TargetState:
    if kind not in ("daily", "weekly", "monthly"):
        kind = "daily"
    anchor = min(anchor, today)
    start, end = _bounds(kind, anchor)
    prev_date = (start - timedelta(days=1)) if kind == "daily" else report_service.previous_bounds(kind, start)[0]
    next_start = end + timedelta(days=1)
    next_date = next_start if next_start <= today else None
    versions = report_service.history(db, kind, start, end)
    return TargetState(
        kind=kind,
        anchor=anchor,
        start=start,
        end=end,
        range_text=_target_range_text(kind, start, end),
        in_progress=(kind != "daily" and end > today),
        prev_date=prev_date,
        next_date=next_date,
        existing=len(versions),
        latest_id=versions[0].id if versions else None,
    )


def _context(db: Session, filter_key: str = "all", selected_id: int | None = None,
             asked: tuple[str, date] | None = None, picker: tuple[str, date] | None = None, **extra) -> dict:
    if filter_key not in FILTERS:
        filter_key = "all"
    today = today_local()
    reports = report_service.all_reports(db, None if filter_key == "all" else filter_key)
    selected = db.get(AIReport, selected_id) if selected_id else None
    if selected is None and asked is not None:
        # 从周期回顾页或饮食页过来：优先显示那个周期最新的一条
        start, end = _bounds(asked[0], min(asked[1], today))
        versions = report_service.history(db, asked[0], start, end)
        selected = versions[0] if versions else None
    if selected is None and reports and asked is None:
        selected = reports[0]
    target_src = picker or asked or ("daily", today)
    target = _target_state(db, target_src[0], target_src[1], today)
    return {
        "today": today,
        "filter_key": filter_key, "filters": FILTERS, "kind_labels": KINDS,
        "picker_kinds": PICKER_KINDS,
        "items": [{
            "report": r,
            "period": report_service.period_label(r.kind, r.period_start, r.period_end),
            "preview": report_service.preview(r.output_md),
        } for r in reports],
        "selected": selected,
        "selected_period": report_service.period_label(selected.kind, selected.period_start, selected.period_end) if selected else "",
        "selected_html": report_service.render_markdown(selected.output_md) if selected else None,
        "selected_input": report_service.pretty_input(selected.input_json) if selected else "",
        "selected_note": report_service.report_note(selected),
        "can_regenerate": selected is not None and selected.kind != "training",
        "target": target,
        "asked": asked,
        "llm_ready": settings_store.load(db, LLMSettings).configured,
        **extra,
    }


def _asked(kind: str, start: str) -> tuple[str, date] | None:
    day = parse_date(start)
    return (kind, day) if (kind in ("daily", "weekly", "monthly") and day is not None) else None


def _id(value: str) -> int | None:
    return int(value) if value.isdigit() else None


@router.get("/ai")
def ai_page(request: Request, filter: str = "all", id: str = "", kind: str = "", start: str = "",
            deleted: str = "", db: Session = Depends(get_db)):
    extra = {"notice": "已删除总结"} if deleted == "1" else {}
    return render(request, "ai.html", **_context(db, filter, _id(id), _asked(kind, start), view_mode="list", **extra))


@router.get("/ai/r/{report_id}")
def ai_detail_page(request: Request, report_id: int, filter: str = "all", db: Session = Depends(get_db)):
    """AI 总结全文页：手机端只显示这一条的全文，电脑端显示完整双栏并选中这一条。"""
    report = db.get(AIReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="总结不存在")
    return render(request, "ai_detail.html", **_context(db, filter, report.id, view_mode="detail"))


@router.get("/ai/target")
def ai_target(request: Request, kind: str = "daily", date: str = "", filter: str = "all",
              db: Session = Depends(get_db)):
    """切换日 / 周 / 月、改日期或点 ‹ ›：只替换生成卡片里的周期选择行，保留备注框与右侧详情。"""
    if filter not in FILTERS:
        filter = "all"
    today = today_local()
    anchor = parse_date(date, default=today)
    target = _target_state(db, kind, anchor, today)
    return render(request, "partials/ai_target.html",
                  today=today, filter_key=filter, picker_kinds=PICKER_KINDS, target=target)


@router.get("/ai/body")
def ai_body(request: Request, filter: str = "all", id: str = "", kind: str = "", start: str = "",
            stopped: str = "", view: str = "list", db: Session = Depends(get_db)):
    """点列表里的某一条、切换筛选、停止生成后刷新：只重新渲染页面主体。"""
    view_mode = "detail" if view == "detail" else "list"
    extra = {"notice": "已停止，这次没有保存"} if stopped == "1" else {}
    return render(request, "partials/ai_body.html",
                  **_context(db, filter, _id(id), picker=_asked(kind, start), view_mode=view_mode, **extra))


@router.post("/ai/cancel")
def ai_cancel(form: FormData = Depends(form_data)):
    """停止正在进行的 AI 总结生成。"""
    job = text_field(form, "job")
    if not ai_jobs.cancel(job):
        raise HTTPException(status_code=400, detail="无效的任务编号")
    return Response(status_code=204)


@router.post("/ai/generate")
def ai_generate(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """生成（或重新生成）一个周期的总结。每次生成都新增一条。"""
    kind = text_field(form, "kind")
    start_raw = text_field(form, "start")
    anchor = parse_date(start_raw)
    today = today_local()
    if kind not in KINDS or kind == "training" or anchor is None or anchor > today:
        raise HTTPException(status_code=400, detail="参数无效")
    start, end = _bounds(kind, anchor)
    filter_key = text_field(form, "filter")
    keep = _id(text_field(form, "id"))
    view_mode = "detail" if text_field(form, "view") == "detail" else "list"
    picker = (kind, anchor)
    if kind == "daily" and anchor < today and not report_service.day_has_records(db, start):
        return render(request, "partials/ai_body.html",
                      **_context(db, filter_key, keep, picker=picker, view_mode=view_mode,
                                 error="这一天没有饮食和运动记录，无法总结"))
    job = text_field(form, "job")
    note = text_field(form, "note")
    try:
        report = report_service.generate(
            db, kind, start, end,
            note=note,
            cancel=lambda: ai_jobs.is_cancelled(job),
        )
    except LLMCancelled as exc:
        db.rollback()
        return render(request, "partials/ai_body.html",
                      **_context(db, filter_key, keep, picker=picker, view_mode=view_mode, notice=str(exc)))
    except LLMError as exc:
        db.rollback()
        return render(request, "partials/ai_body.html",
                      **_context(db, filter_key, keep, picker=picker, view_mode=view_mode, error=f"生成失败：{exc}"))
    finally:
        ai_jobs.clear(job)
    label = report_service.period_label(kind, start, end)
    resp = render(request, "partials/ai_body.html",
                  **_context(db, filter_key, report.id, picker=picker, view_mode=view_mode,
                             notice=f"已生成 {label} 的{KINDS[kind]}"))
    resp.headers["X-AI-Created-Id"] = str(report.id)
    if view_mode == "detail":
        flt = filter_key if filter_key in FILTERS else "all"
        resp.headers["HX-Replace-Url"] = f"/ai/r/{report.id}" + (f"?filter={flt}" if flt != "all" else "")
    return resp


@router.post("/ai/{report_id}/delete")
def ai_delete(request: Request, report_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    report = db.get(AIReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="总结不存在")
    label = f"{report_service.period_label(report.kind, report.period_start, report.period_end)} 的{KINDS.get(report.kind, '总结')}"
    report_service.delete(db, report)
    filter_key = text_field(form, "filter")
    if filter_key not in FILTERS:
        filter_key = "all"
    if text_field(form, "view") == "detail":
        target_url = f"/ai?filter={filter_key}&deleted=1" if filter_key != "all" else "/ai?deleted=1"
        return Response(status_code=200, headers={"X-AI-Deleted-Redirect": target_url, "HX-Reswap": "none"})
    picker = _asked(text_field(form, "kind"), text_field(form, "start"))
    return render(request, "partials/ai_body.html",
                  **_context(db, filter_key, picker=picker, view_mode="list", notice=f"已删除 {label}"))
