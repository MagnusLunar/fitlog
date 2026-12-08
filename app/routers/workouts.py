"""记录训练页面：选动作、按组填写、实时估算热量、保存 / 编辑。"""

from __future__ import annotations

from urllib.parse import quote

from app.web import APIRouter, Depends, HTTPException, RedirectResponse, Request
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.db import get_db
from app.forms import form_data
from app.models import Exercise, Movement, TrainingDay
from app.services import movements as mv
from app.services import training_days as td
from app.services import workouts as ws
from app.services.workouts import WorkoutError, WorkoutForm
from app.settings_store import ExerciseSettings
from app.templating import render, templates
from app.timeutil import today_local

router = APIRouter()
# 运动页的当天详情里也要用（显示各组）
templates.env.globals["set_summary"] = ws.set_summary


def _get_workout(db: Session, exercise_id: int) -> Exercise:
    exercise = db.get(Exercise, exercise_id)
    if exercise is None or exercise.source != ws.SOURCE:
        raise HTTPException(status_code=404, detail="训练记录不存在")
    return exercise


def _show_set_details(db: Session) -> bool:
    return settings_store.load(db, ExerciseSettings).show_set_details


def _ctx(db: Session, wf: WorkoutForm, exercise: Exercise | None = None, **extra) -> dict:
    return {"wf": wf, "workout": exercise, "today": today_local(), "log_types": mv.LOG_TYPES,
            "intensities": mv.INTENSITIES, "result": ws.preview(db, wf) if wf.entries else None,
            "body_weight": ws.body_weight(db, today_local()), "training_days": td.all_days(db),
            "show_set_details": _show_set_details(db), "ticks": wf.ticks,
            # 新建时按名称提示「上次用时」（编辑旧训练时不提示）
            "last_duration": ws.last_duration(db, wf.name) if exercise is None and wf.name else None, **extra}


@router.get("/exercise/workout/new")
def workout_new(request: Request, date: str = "", day: str = "", duration: str = "", name: str = "",
                db: Session = Depends(get_db)):
    """新建训练；带 day=训练日 id 时直接导入那个训练日的动作（快速添加缺数字时也转到这里，带上已填的时长和名称）。"""
    wf = WorkoutForm(day=date or today_local().isoformat(), duration=duration.strip()[:10], name=name.strip()[:120],
                     ticks=True)
    extra = {}
    template = db.get(TrainingDay, int(day)) if day.isdigit() else None
    if template is not None:
        wf.entries, skipped = ws.drafts_for_training_day(db, template)
        ws.as_placeholders(wf.entries)
        wf.name = wf.name or ws.workout_name_for_day(template.name)
        extra["template_notice"] = _template_notice(template, wf.entries, skipped)
    return render(request, "workout_form.html", **_ctx(db, wf, **extra))


def _template_notice(day: TrainingDay, drafts: list, skipped: list[str]) -> str:
    text = f"已导入「{day.name}」的 {len(drafts)} 个动作，各组优先带入上次的记录，从没练过的用训练日的计划。"
    missing = [d.name for d in drafts if d.missing]
    if missing:
        text += "「" + "」「".join(missing) + "」还没有记录过，训练日里也没设计划，请先填好再保存。"
    if skipped:
        text += "跳过：" + "、".join(skipped) + "。"
    return text


@router.get("/exercise/workout/template")
def workout_template(request: Request, id: int, db: Session = Depends(get_db)):
    """在记录训练页选训练日：返回要追加的动作块（已在表单里的跳过），并更新提示。"""
    template = db.get(TrainingDay, id)
    if template is None:
        raise HTTPException(status_code=404, detail="训练日不存在")
    params = request.query_params
    existing = {int(v) for key in params.getlist("entry") for v in [params.get(f"{key}_movement", "")] if v.isdigit()}
    drafts, skipped = ws.drafts_for_training_day(db, template, existing)
    ws.as_placeholders(drafts)
    return render(request, "partials/workout_template_entries.html", drafts=drafts, log_types=mv.LOG_TYPES,
                  intensities=mv.INTENSITIES, show_set_details=_show_set_details(db), ticks=True,
                  workout_name=ws.workout_name_for_day(template.name),
                  template_notice=_template_notice(template, drafts, skipped),
                  last_duration=ws.last_duration(db, ws.workout_name_for_day(template.name)))


@router.get("/exercise/workout/pick")
def workout_pick(request: Request, q: str = "", mode: str = "", db: Session = Depends(get_db)):
    """动作选择器：启用中的动作，名称最接近的在前，再按收藏、常用。最多列 PICK_LIMIT 个，多出的提示继续输入。
    mode=day 时用于编辑训练日。"""
    movements = mv.search_movements(db, q, limit=PICK_LIMIT)
    more = mv.count_search(db, q) - len(movements) if len(movements) == PICK_LIMIT else 0
    return render(request, "partials/workout_pick_results.html", q=q.strip(), mode=mode,
                  movements=movements, more=more, log_types=mv.LOG_TYPES)


PICK_LIMIT = 50


@router.get("/exercise/workout/entry")
def workout_entry(request: Request, movement_id: int, db: Session = Depends(get_db)):
    """加一个动作：返回它的输入块（带入上次的各组）。"""
    movement = db.get(Movement, movement_id)
    if movement is None or not movement.active:
        raise HTTPException(status_code=404, detail="动作不存在")
    d = ws.as_placeholders([ws.draft_for_movement(db, movement)])[0]
    return render(request, "partials/workout_entry.html", d=d,
                  log_types=mv.LOG_TYPES, intensities=mv.INTENSITIES,
                  show_set_details=_show_set_details(db), ticks=True)


@router.post("/exercise/workout/restore")
def workout_restore(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """恢复训练草稿（任务 058）：浏览器存的整张表单发回来，按它重新画出各个动作块（值、打勾状态、占位值都保留）。"""
    wf = ws.form_from_post(db, form)
    return render(request, "partials/workout_template_entries.html", drafts=wf.entries, log_types=mv.LOG_TYPES,
                  intensities=mv.INTENSITIES, show_set_details=_show_set_details(db), ticks=wf.ticks,
                  workout_name="", template_notice="", last_duration=None, restore=True)


@router.post("/exercise/workout/preview")
def workout_preview(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    """边填边算：返回合计，并用 oob 更新每个动作的用时和热量。"""
    wf = ws.form_from_post(db, form)
    return render(request, "partials/workout_summary.html", wf=wf, result=ws.preview(db, wf) if wf.entries else None,
                  oob=True)


def _saved(exercise: Exercise, notice: str) -> RedirectResponse:
    day = exercise.local_date.isoformat()
    return RedirectResponse(f"/exercise?day={day}&notice=" + quote(notice), status_code=303)


@router.post("/exercise/workout")
def workout_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    wf = ws.form_from_post(db, form)
    try:
        exercise = ws.save_workout(db, wf)
    except WorkoutError as exc:
        db.rollback()
        return render(request, "workout_form.html", **_ctx(db, wf, error=str(exc)))
    return _saved(exercise, f"已保存「{exercise.name}」：{exercise.kcal:.0f} kcal（估算值）")


@router.get("/exercise/workout/{exercise_id}")
def workout_edit(request: Request, exercise_id: int, db: Session = Depends(get_db)):
    exercise = _get_workout(db, exercise_id)
    return render(request, "workout_form.html", **_ctx(db, ws.form_from_exercise(db, exercise), exercise))


@router.post("/exercise/workout/{exercise_id}")
def workout_update(request: Request, exercise_id: int, form: FormData = Depends(form_data),
                   db: Session = Depends(get_db)):
    exercise = _get_workout(db, exercise_id)
    wf = ws.form_from_post(db, form)
    try:
        ws.save_workout(db, wf, exercise)
    except WorkoutError as exc:
        db.rollback()
        return render(request, "workout_form.html", **_ctx(db, wf, exercise, error=str(exc)))
    return _saved(exercise, f"已保存「{exercise.name}」：{exercise.kcal:.0f} kcal（估算值）")
