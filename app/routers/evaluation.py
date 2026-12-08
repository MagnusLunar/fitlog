"""训练评估页：程序算的进步和风险指标（打开即显示），点「生成 AI 评估」才调用 LLM；
AI 的修改建议显示成卡片，点「采用」才生效。"""

from __future__ import annotations

from urllib.parse import quote

from app.web import APIRouter, Depends, HTTPException, RedirectResponse, Request
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.core import progress as pg
from app.db import get_db
from app.forms import form_data, text_field
from app.llm.client import LLMError
from app.models import AIReport
from app.services import dashboard as dash
from app.services import progress as progress_service
from app.services import reports as report_service
from app.services import training_ai
from app.services.training_ai import ProposalError
from app.settings_store import LLMSettings
from app.templating import render

router = APIRouter()

WINDOWS = (4, 8, 12, 26)


def _weeks(value: str | int | None) -> int | None:
    try:
        weeks = int(value or 0)
    except ValueError:
        return None
    return weeks if weeks in WINDOWS else None


def sparkline(series: list[tuple], width: int = 120, height: int = 28) -> str:
    """表格里的小趋势线：SVG polyline 的 points。"""
    values = [v for _, v in series]
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    step = width / (len(values) - 1)
    return " ".join(f"{i * step:.1f},{height - 3 - (v - lo) / span * (height - 6):.1f}" for i, v in enumerate(values))


def volume_chart(ev: progress_service.Evaluation) -> dict | None:
    if not any(ev.weekly_volume):
        return None
    labels = [f"{w.month}/{w.day} 周" for w in ev.weeks]
    if ev.weeks[-1].toordinal() + 6 >= ev.end.toordinal():
        labels[-1] = "本周" if (ev.end - ev.weeks[-1]).days < 7 else labels[-1]
    return {"labels": labels, "unit": "kg", "allTicks": True, "series": [
        {"label": "训练量", "type": "bar", "slot": dash.SLOT_EXERCISE, "data": [v or None for v in ev.weekly_volume]}]}


def e1rm_chart(row: pg.MovementProgress | None) -> dict | None:
    if row is None or len(row.series) < 2:
        return None
    what = "估算 1RM" if row.unit == "kg" else "单组最多次数"
    return {"labels": [d.isoformat() for d, _ in row.series], "unit": row.unit, "series": [
        {"label": f"{row.name} {what}", "type": "line", "slot": dash.SLOT_EXERCISE, "data": [v for _, v in row.series],
         "points": True, "endLabel": True}]}


def pr_summary(prs: list[pg.PR]) -> list[dict]:
    """个人纪录按动作汇总：每项取最近一次刷新的纪录。"""
    by: dict[str, dict] = {}
    for r in prs:
        s = by.setdefault(r.movement, {"movement": r.movement, "count": 0, "best": {}, "last_day": r.day})
        s["count"] += 1
        s["last_day"] = max(s["last_day"], r.day)
        kind = "main" if r.kind in ("e1rm", "reps") else r.kind
        if kind not in s["best"] or r.day >= s["best"][kind].day:
            s["best"][kind] = r
    return sorted(by.values(), key=lambda s: (s["last_day"], s["count"]), reverse=True)


def _context(db: Session, weeks: int | None = None, report_id: int | None = None, chart_key: str = "", **extra) -> dict:
    ev = progress_service.evaluate(db, weeks=weeks)
    reports = training_ai.reports(db)
    report = db.get(AIReport, report_id) if report_id else None
    if report is None or report.kind != training_ai.KIND:
        report = reports[0] if reports else None
    chart_rows = [p for p in ev.progress if len(p.series) >= 2]
    selected = next((p for p in chart_rows if p.key == chart_key), None) or \
        (max(chart_rows, key=lambda p: p.sessions) if chart_rows else None)
    return {
        "ev": ev, "weeks": ev.params.window_weeks, "windows": WINDOWS,
        "counts": ev.counts(), "status_labels": pg.STATUS_LABELS, "pr_summary": pr_summary(ev.prs),
        "sparkline": sparkline, "volume_chart": volume_chart(ev),
        "chart_rows": chart_rows, "chart_selected": selected, "e1rm_chart": e1rm_chart(selected),
        "muscle_rows": [m for m in ev.muscles if m.average or m.recent_weekly or any(m.weeks)],
        "untrained": [m.label for m in ev.muscles if not (m.average or m.recent_weekly or any(m.weeks))],
        "report": report, "reports": reports,
        "report_html": report_service.render_markdown(report.output_md) if report else None,
        "report_input": report_service.pretty_input(report.input_json) if report else "",
        "proposals": training_ai.proposals_view(db, report) if report else [],
        "llm_ready": settings_store.load(db, LLMSettings).configured,
        **extra,
    }


@router.get("/exercise/evaluation")
def evaluation_page(request: Request, weeks: str = "", report: str = "", notice: str = "", error: str = "",
                    db: Session = Depends(get_db)):
    return render(request, "evaluation.html", **_context(db, _weeks(weeks), int(report) if report.isdigit() else None,
                                                         notice=notice, error=error))


@router.get("/exercise/evaluation/chart")
def evaluation_chart(request: Request, key: str = "", weeks: str = "", db: Session = Depends(get_db)):
    ctx = _context(db, _weeks(weeks), chart_key=key)
    return render(request, "partials/evaluation_chart.html", **ctx)


def _back(weeks: int | None, report_id: int | None = None, notice: str = "", error: str = "") -> RedirectResponse:
    parts = []
    if weeks:
        parts.append(f"weeks={weeks}")
    if report_id:
        parts.append(f"report={report_id}")
    if notice:
        parts.append("notice=" + quote(notice))
    if error:
        parts.append("error=" + quote(error))
    return RedirectResponse("/exercise/evaluation" + ("?" + "&".join(parts) if parts else "") + "#ai-eval", status_code=303)


@router.post("/exercise/evaluation/generate")
def evaluation_generate(form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    weeks = _weeks(text_field(form, "weeks"))
    try:
        report = training_ai.generate(db, weeks)
    except LLMError as exc:
        db.rollback()
        return _back(weeks, error=f"生成失败：{exc}")
    count = len(report.extra.get("proposals", []))
    return _back(weeks, report.id, notice="已生成 AI 训练评估" + (f"，有 {count} 条修改建议待你确认" if count else ""))


def _report(db: Session, report_id: int) -> AIReport:
    report = db.get(AIReport, report_id)
    if report is None or report.kind != training_ai.KIND:
        raise HTTPException(status_code=404, detail="评估不存在")
    return report


@router.post("/exercise/evaluation/{report_id}/proposals/{index}/apply")
def proposal_apply(report_id: int, index: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    report = _report(db, report_id)
    weeks = _weeks(text_field(form, "weeks"))
    try:
        message = training_ai.apply_proposal(db, report, index)
    except ProposalError as exc:
        db.rollback()
        return _back(weeks, report.id, error=f"没有采用：{exc}")
    return _back(weeks, report.id, notice=message)


@router.post("/exercise/evaluation/{report_id}/proposals/{index}/dismiss")
def proposal_dismiss(report_id: int, index: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    report = _report(db, report_id)
    try:
        training_ai.set_status(db, report, index, "dismissed")
    except ProposalError as exc:
        return _back(_weeks(text_field(form, "weeks")), report.id, error=str(exc))
    return _back(_weeks(text_field(form, "weeks")), report.id, notice="已忽略这条建议")


@router.post("/exercise/evaluation/{report_id}/delete")
def evaluation_delete(report_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    report_service.delete(db, _report(db, report_id))
    return _back(_weeks(text_field(form, "weeks")), notice="已删除这次 AI 评估")
