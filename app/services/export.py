"""数据导出：CSV（饮食明细、体重、运动）和完整 JSON。

导出的内容不包含任何密钥：登录密码哈希、LLM 的 API Key 都不导出。
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__, settings_store
from app.models import AIReport, BmrSetting, BodyFat, Exercise, Food, MealEntry, Measurement, Recipe, WaterLog, Weight
from app.services.measurement import KIND_LABELS as MEASUREMENT_LABELS
from app.services.diary import MEAL_LABELS
from app.services import foods as food_service
from app.services.foods import SOURCE_LABELS, STATE_LABELS
from app.services import water as water_service
from app.services.weight import SOURCE_LABELS as WEIGHT_SOURCE_LABELS
from app.settings_store import ExerciseSettings, Goals, LLMSettings, Profile
from app.timeutil import now_local, to_local

# Excel 打开 UTF-8 的 CSV 需要 BOM 才能正确显示中文
CSV_BOM = "﻿"


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _csv(header: list[str], rows: Iterable[list]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_fmt(v) for v in row])
    return CSV_BOM + buffer.getvalue()


def meals_csv(db: Session) -> str:
    """饮食明细：每条记录一行，含每 100g 数值和按克数算出的实际摄入。"""
    entries = db.scalars(select(MealEntry).order_by(MealEntry.local_date, MealEntry.id))
    header = ["日期", "餐次", "食物", "克数", "热量(kcal)", "蛋白质(g)", "脂肪(g)", "碳水(g)", "膳食纤维(g)", "糖(g)", "钠(mg)",
              "每100g热量(kcal)", "每100g蛋白质(g)", "每100g脂肪(g)", "每100g碳水(g)"]

    def rows():
        for e in entries:
            n = e.nutrition
            yield [e.local_date.isoformat(), MEAL_LABELS.get(e.meal, e.meal), e.food_name, e.grams,
                   n.kcal, n.protein, n.fat, n.carbs, n.fiber, n.sugar, n.sodium_mg,
                   e.kcal, e.protein, e.fat, e.carbs]

    return _csv(header, rows())


def weights_csv(db: Session) -> str:
    rows = db.scalars(select(Weight).order_by(Weight.local_date))
    return _csv(["日期", "体重(kg)", "来源"],
                ([w.local_date.isoformat(), w.weight_kg, WEIGHT_SOURCE_LABELS.get(w.source, w.source)] for w in rows))


def measurements_csv(db: Session) -> str:
    rows = db.scalars(select(Measurement).order_by(Measurement.local_date, Measurement.kind))
    return _csv(["日期", "部位", "围度(cm)"],
                ([m.local_date.isoformat(), MEASUREMENT_LABELS.get(m.kind, m.kind), m.value_cm] for m in rows))


def exercises_csv(db: Session) -> str:
    rows = db.scalars(select(Exercise).order_by(Exercise.local_date, Exercise.id))
    header = ["日期", "名称", "来源", "开始时间", "时长(分钟)", "消耗(kcal)", "是否估算", "净消耗(kcal)",
              "计算用体重(kg)", "正式组数", "训练量(kg)", "个人纪录数", "历史导入ID"]

    def lines():
        for e in rows:
            yield [e.local_date.isoformat(), e.name, {"opengym": "历史导入", "workout": "训练"}.get(e.source, "手动"),
                   to_local(e.started_at).strftime("%Y-%m-%d %H:%M") if e.started_at else None,
                   e.duration_min, e.kcal, e.is_estimate, e.kcal_net, e.weight_kg_used,
                   e.sets, e.volume, len(e.prs), e.opengym_workout_id]

    return _csv(header, lines())


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds") + "Z"   # 数据库里的时间是 UTC
    return value.isoformat()


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds") if value.tzinfo else _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _per100(row) -> dict:
    return {"kcal": row.kcal, "protein": row.protein, "fat": row.fat, "carbs": row.carbs,
            "fiber": row.fiber, "sugar": row.sugar, "sodium_mg": row.sodium_mg}


def full_json(db: Session) -> str:
    """全部数据的 JSON（不含密钥）。字段名与数据库一致，时间为 UTC，日期为本地自然日。"""
    llm = settings_store.load(db, LLMSettings)
    food_usage = food_service.usage_stats(db)
    data = {
        "app": "fitlog",
        "version": __version__,
        "exported_at": now_local().isoformat(timespec="seconds"),
        "note": "不包含登录密码和 API Key。",
        "settings": {
            "profile": settings_store.load(db, Profile).model_dump(),
            "goals": settings_store.load(db, Goals).model_dump(),
            "exercise": settings_store.load(db, ExerciseSettings).model_dump(),
            "llm": {"base_url": llm.base_url, "model": llm.model},
        },
        "foods": [{
            "id": f.id, "name": f.name, "state": f.state, "state_label": STATE_LABELS.get(f.state),
            "source": f.source, "source_label": SOURCE_LABELS.get(f.source),
            "aliases": [a.alias for a in f.aliases], "note": f.note, "use_count": food_usage.get(f.id, (0, None))[0],
            "category": f.category, "drink_water_pct": f.drink_water_pct, "favorite": f.favorite, "active": f.active,
            "portions": [{"label": p.label, "grams": p.grams} for p in f.portions],
            "per_100g": _per100(f), "created_at": _iso(f.created_at), "updated_at": _iso(f.updated_at),
        } for f in db.scalars(select(Food).order_by(Food.id))],
        "recipes": [{
            "id": r.id, "food_id": r.food_id, "cooked_weight_g": r.cooked_weight_g,
            "items": [{"food_id": i.food_id, "food_name": i.food_name, "raw_grams": i.grams, "per_100g": _per100(i)}
                      for i in r.items],
        } for r in db.scalars(select(Recipe).order_by(Recipe.id))],
        "meal_entries": [{
            "id": e.id, "date": _iso(e.local_date), "meal": e.meal, "food_id": e.food_id, "food_name": e.food_name,
            "grams": e.grams, "per_100g": _per100(e), "created_at": _iso(e.created_at),
        } for e in db.scalars(select(MealEntry).order_by(MealEntry.local_date, MealEntry.id))],
        "weights": [{
            "date": _iso(w.local_date), "weight_kg": w.weight_kg, "source": w.source, "updated_at": _iso(w.updated_at),
        } for w in db.scalars(select(Weight).order_by(Weight.local_date))],
        "measurements": [{
            "date": _iso(m.local_date), "kind": m.kind, "label": MEASUREMENT_LABELS.get(m.kind),
            "value_cm": m.value_cm, "updated_at": _iso(m.updated_at),
        } for m in db.scalars(select(Measurement).order_by(Measurement.local_date, Measurement.kind))],
        "water": [{"date": _iso(w.local_date), "ml": w.ml, "updated_at": _iso(w.updated_at)}
                  for w in db.scalars(select(WaterLog).order_by(WaterLog.local_date))],
        "water_from_drinks": [{"date": _iso(d), "ml": round(ml, 1)}
                              for d, ml in sorted(water_service.drink_between(db).items())],
        "exercises": [{
            "id": e.id, "date": _iso(e.local_date), "name": e.name, "source": e.source, "origin": e.origin,
            "opengym_workout_id": e.opengym_workout_id, "activity_key": e.activity_key,
            "started_at": _iso(e.started_at), "ended_at": _iso(e.ended_at), "duration_min": e.duration_min,
            "kcal": e.kcal, "kcal_net": e.kcal_net, "method": e.method, "is_estimate": e.is_estimate,
            "weight_kg_used": e.weight_kg_used, "volume_kg": e.volume, "sets": e.sets, "reps": e.reps,
            "personal_records": e.prs, "breakdown": e.breakdown, "opengym_workout": e.workout,
            "movements": [{
                "movement_id": w.movement_id, "name": w.movement_name, "log_type": w.log_type, "per_side": w.per_side,
                "minutes": w.minutes, "kcal": w.kcal, "volume_kg": w.volume_kg, "note": w.note,
                "sets": [{"weight_kg": s.weight_kg, "reps": s.reps, "seconds": s.seconds, "minutes": s.minutes,
                          "distance_km": s.distance_km, "speed_kmh": s.speed_kmh, "incline": s.incline, "rpe": s.rpe,
                          "warmup": s.warmup} for s in w.sets],
            } for w in e.entries],
        } for e in db.scalars(select(Exercise).order_by(Exercise.local_date, Exercise.id))],
        "ai_reports": [{
            "id": r.id, "kind": r.kind, "period_start": _iso(r.period_start), "period_end": _iso(r.period_end),
            "model": r.model, "created_at": _iso(r.created_at), "output_markdown": r.output_md,
            "input": json.loads(r.input_json or "{}"),
        } for r in db.scalars(select(AIReport).order_by(AIReport.id))],
    }
    fat = [{"date": _iso(r.local_date), "pct": r.pct}
           for r in db.scalars(select(BodyFat).order_by(BodyFat.local_date))]
    if fat:
        data["body_fat"] = fat
    settings = [{
        "start": _iso(r.start), "previous_formula": r.previous_formula, "formula": r.formula,
        "manual_kcal": r.manual_kcal, "link_fat": r.link_fat,
        "fat_day": _iso(r.fat_day), "fat_pct": r.fat_pct,
    } for r in db.scalars(select(BmrSetting).order_by(BmrSetting.start))]
    if settings:
        data["bmr_settings"] = settings
    return json.dumps(data, ensure_ascii=False, indent=2, default=_json_default)
