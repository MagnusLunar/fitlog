"""撤销接口：恢复 2 分钟内的轻删除或撤回复制操作。"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import Session

from app.core import undo as undo_store
from app.db import get_db
from app.models import Exercise, Food, MealEntry, Measurement, Weight
from app.services import exercise as exercise_service
from app.web import APIRouter, Depends, JSONResponse

router = APIRouter()


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _restore_meal_entry(db: Session, payload: dict) -> str:
    food_id = payload.get("food_id")
    if food_id is not None and db.get(Food, int(food_id)) is None:
        food_id = None
    day = date.fromisoformat(payload["local_date"])
    ext_ref = payload.get("external_ref")
    # 若 external_ref 已被其他记录占用则置空，避免唯一约束报错
    if ext_ref:
        exists = db.query(MealEntry.id).filter(MealEntry.external_ref == ext_ref).first()
        if exists is not None:
            ext_ref = None
    entry = MealEntry(
        local_date=day,
        meal=payload["meal"],
        food_id=food_id,
        food_name=payload["food_name"],
        grams=float(payload["grams"]),
        kcal=float(payload["kcal"]),
        protein=float(payload["protein"]),
        fat=float(payload["fat"]),
        carbs=float(payload["carbs"]),
        fiber=payload.get("fiber"),
        sugar=payload.get("sugar"),
        sodium_mg=payload.get("sodium_mg"),
        external_ref=ext_ref,
    )
    created_at = _parse_dt(payload.get("created_at"))
    if created_at is not None:
        entry.created_at = created_at
    db.add(entry)
    db.commit()
    return day.isoformat()


def _undo_meal_copy(db: Session, payload: dict) -> str:
    ids = [int(i) for i in (payload.get("entry_ids") or [])]
    for entry_id in ids:
        entry = db.get(MealEntry, entry_id)
        if entry is not None:
            db.delete(entry)
    db.commit()
    return str(payload.get("local_date") or "")


def _restore_weight(db: Session, payload: dict) -> str:
    day = date.fromisoformat(payload["local_date"])
    row = db.get(Weight, day)
    updated_at = _parse_dt(payload.get("updated_at"))
    if row is None:
        row = Weight(
            local_date=day,
            weight_kg=float(payload["weight_kg"]),
            source=str(payload.get("source") or "manual"),
        )
        if updated_at is not None:
            row.updated_at = updated_at
        db.add(row)
    else:
        row.weight_kg = float(payload["weight_kg"])
        row.source = str(payload.get("source") or "manual")
        if updated_at is not None:
            row.updated_at = updated_at
    db.commit()
    return day.isoformat()


def _restore_measurements(db: Session, payload: dict) -> str:
    day = date.fromisoformat(payload["local_date"])
    for item in payload.get("items") or []:
        kind = str(item["kind"])
        val = float(item["value_cm"])
        updated_at = _parse_dt(item.get("updated_at"))
        row = db.get(Measurement, (day, kind))
        if row is None:
            row = Measurement(local_date=day, kind=kind, value_cm=val)
            if updated_at is not None:
                row.updated_at = updated_at
            db.add(row)
        else:
            row.value_cm = val
            if updated_at is not None:
                row.updated_at = updated_at
    db.commit()
    return day.isoformat()


def _restore_exercise(db: Session, payload: dict) -> str:
    exercise = exercise_service.restore(db, payload)
    return exercise.local_date.isoformat()


def _undo_exercise_add(db: Session, payload: dict) -> str:
    exercise = db.get(Exercise, int(payload["id"]))
    if exercise is not None:
        db.delete(exercise)
        db.commit()
    return str(payload.get("local_date") or "")


@router.post("/undo/{token}")
def perform_undo(token: str, db: Session = Depends(get_db)):
    record = undo_store.pop(token)
    if record is None:
        return JSONResponse({"ok": False, "message": "已超过撤销时间"})
    kind = record.kind
    payload = record.payload
    if kind == "meal_entry":
        day_str = _restore_meal_entry(db, payload)
    elif kind == "meal_copy":
        day_str = _undo_meal_copy(db, payload)
    elif kind == "weight":
        day_str = _restore_weight(db, payload)
    elif kind == "measurements":
        day_str = _restore_measurements(db, payload)
    elif kind == "exercise":
        day_str = _restore_exercise(db, payload)
    elif kind == "exercise_add":
        day_str = _undo_exercise_add(db, payload)
    else:
        return JSONResponse({"ok": False, "message": "不支持的撤销类型"})
    return JSONResponse({"ok": True, "message": "已恢复", "kind": kind, "date": day_str})
