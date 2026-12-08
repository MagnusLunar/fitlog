"""训练日模板：列表、新建、编辑（动作、顺序和计划组）、删除、调整顺序、由某次训练"存为训练日"。"""

from __future__ import annotations

from itertools import zip_longest
from urllib.parse import quote

from app.web import APIRouter, Depends, HTTPException, RedirectResponse, Request, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import settings_store
from app.db import get_db
from app.forms import form_data, text_field
from app.models import Exercise, Movement, TrainingDay
from app.services import movements as mv
from app.services import training_days as td
from app.services import workouts as ws
from app.services.training_days import DayData, TrainingDayError
from app.settings_store import ExerciseSettings
from app.templating import render

router = APIRouter()


def _get(db: Session, day_id: int) -> TrainingDay:
    day = db.get(TrainingDay, day_id)
    if day is None:
        raise HTTPException(status_code=404, detail="训练日不存在")
    return day


def _to_list(notice: str = "") -> RedirectResponse:
    return RedirectResponse("/exercise/days" + ("?notice=" + quote(notice) if notice else ""), status_code=303)


@router.get("/exercise/days")
def days_page(request: Request, notice: str = "", db: Session = Depends(get_db)):
    days = td.all_days(db)
    return render(request, "training_days.html", days=days, notice=notice, set_count=td.set_count,
                  last_used={d.id: td.last_used(db, d) for d in days})


def _item(db: Session, m: Movement, rows: list[dict]) -> dict:
    """编辑页的一个动作：计划的各组（没有时给一组空行）+ 上次的记录（「按上次填入」用）。"""
    last_text, last_rows = ws.last_summary(db, m.id)
    return {"m": m, "key": f"k{m.id}", "rows": rows or [ws._set_dict(None)], "last_text": last_text,
            "last_rows": last_rows, "prev": ws.prev_cells(m.log_type, last_rows)}


def _show_set_details(db: Session) -> bool:
    return settings_store.load(db, ExerciseSettings).show_set_details


def _form_ctx(db: Session, day: TrainingDay | None, data: DayData, movements: list[Movement], **extra) -> dict:
    items = [_item(db, m, data.sets.get(m.id, [])) for m in movements]
    return {"day": day, "v": data, "items": items, "log_types": mv.LOG_TYPES, "intensities": mv.INTENSITIES,
            "show_set_details": _show_set_details(db), **extra}


@router.get("/exercise/days/new")
def day_new(request: Request, db: Session = Depends(get_db)):
    return render(request, "training_day_form.html", **_form_ctx(db, None, DayData(name=""), []))


@router.get("/exercise/days/item")
def day_item(request: Request, movement_id: int, db: Session = Depends(get_db)):
    """加一个动作：计划先按上次的记录填好（从没练过的给一组空行）。"""
    movement = db.get(Movement, movement_id)
    if movement is None or not movement.active:
        raise HTTPException(status_code=404, detail="动作不存在")
    item = _item(db, movement, [])
    if item["last_rows"]:
        item["rows"] = item["last_rows"]
    return render(request, "partials/training_day_item.html", it=item, log_types=mv.LOG_TYPES,
                  intensities=mv.INTENSITIES, show_set_details=_show_set_details(db))


def _data(form: FormData) -> tuple[DayData, list[int]]:
    ids = list(dict.fromkeys(int(v) for v in form.getlist("movement") if str(v).isdigit()))
    sets = {}
    for m in ids:
        columns = [form.getlist(f"k{m}_{f}") for f in ws.SET_FIELDS]
        sets[m] = [dict(zip(ws.SET_FIELDS, (str(v or "").strip() for v in row))) for row in zip_longest(*columns)]
    return DayData(name=text_field(form, "name")[:td.MAX_NAME], note=text_field(form, "note"), movement_ids=ids,
                   sets=sets), ids


def _movements(db: Session, ids: list[int]) -> list[Movement]:
    found = {m.id: m for m in db.query(Movement).filter(Movement.id.in_(ids))} if ids else {}
    return [found[i] for i in dict.fromkeys(ids) if i in found]


@router.post("/exercise/days")
def day_create(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    data, ids = _data(form)
    try:
        day = td.create_day(db, data)
    except TrainingDayError as exc:
        db.rollback()
        return render(request, "training_day_form.html", **_form_ctx(db, None, data, _movements(db, ids), error=str(exc)))
    return _to_list(f"已新建训练日「{day.name}」")


@router.post("/exercise/days/from-workout/{exercise_id}")
def day_from_workout(exercise_id: int, db: Session = Depends(get_db)):
    exercise = db.get(Exercise, exercise_id)
    if exercise is None or exercise.source != "workout":
        raise HTTPException(status_code=404, detail="训练记录不存在")
    try:
        day = td.create_from_workout(db, exercise)
    except TrainingDayError as exc:
        db.rollback()
        return _to_list(str(exc))
    return RedirectResponse(f"/exercise/days/{day.id}?notice=" + quote(f"已存为训练日「{day.name}」，可以在这里改名或调整动作。"),
                            status_code=303)


@router.post("/exercise/days/reorder")
def days_reorder(request: Request, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    raw_ids = form.getlist("ids")
    ids = []
    for v in raw_ids:
        s = str(v or "").strip()
        if not s.isdigit():
            raise HTTPException(status_code=400, detail="无效的训练日顺序")
        ids.append(int(s))
    try:
        td.reorder_days(db, ids)
    except TrainingDayError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if request.headers.get("HX-Request") or request.headers.get("X-Requested-With") == "fetch":
        return Response(status_code=204)
    return _to_list()


@router.get("/exercise/days/{day_id}")
def day_edit(request: Request, day_id: int, notice: str = "", db: Session = Depends(get_db)):
    day = _get(db, day_id)
    data = DayData(name=day.name, note=day.note, movement_ids=[i.movement_id for i in day.items],
                   sets={i.movement_id: i.planned for i in day.items})
    return render(request, "training_day_form.html",
                  **_form_ctx(db, day, data, [i.movement for i in day.items if i.movement], notice=notice))


@router.post("/exercise/days/{day_id}")
def day_update(request: Request, day_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    day = _get(db, day_id)
    data, ids = _data(form)
    try:
        td.update_day(db, day, data)
    except TrainingDayError as exc:
        db.rollback()
        return render(request, "training_day_form.html", **_form_ctx(db, day, data, _movements(db, ids), error=str(exc)))
    return _to_list(f"已保存训练日「{day.name}」")


@router.post("/exercise/days/{day_id}/delete")
def day_delete(day_id: int, db: Session = Depends(get_db)):
    day = _get(db, day_id)
    name = day.name
    td.delete_day(db, day)
    return _to_list(f"已删除训练日「{name}」（已记录的训练不受影响）")


@router.post("/exercise/days/{day_id}/copy")
def day_copy(day_id: int, db: Session = Depends(get_db)):
    day = _get(db, day_id)
    origin_name = day.name
    cloned = td.copy_day(db, day)
    return RedirectResponse(
        f"/exercise/days/{cloned.id}?notice=" + quote(f"已复制「{origin_name}」，可以改名和调整动作"),
        status_code=303,
    )


@router.post("/exercise/days/{day_id}/move")
def day_move(day_id: int, form: FormData = Depends(form_data), db: Session = Depends(get_db)):
    td.move_day(db, _get(db, day_id), -1 if text_field(form, "dir") == "up" else 1)
    return _to_list()
