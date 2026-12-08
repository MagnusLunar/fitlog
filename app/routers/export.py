"""数据导出（需要登录）。"""

from __future__ import annotations

from urllib.parse import quote

from app.web import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import export as export_service
from app.timeutil import today_local

router = APIRouter(prefix="/export")


def _download(content: str, filename: str, media_type: str) -> Response:
    encoded = quote(filename, safe="")
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii").replace('"', "").strip() or "download"
    disposition = f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
    return Response(
        content.encode("utf-8"),
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": disposition, "Cache-Control": "no-store"},
    )


def _name(kind: str, ext: str) -> str:
    return f"fitlog-{kind}-{today_local().strftime('%Y%m%d')}.{ext}"


@router.get("/meals.csv")
def export_meals(db: Session = Depends(get_db)) -> Response:
    return _download(export_service.meals_csv(db), _name("meals", "csv"), "text/csv")


@router.get("/weights.csv")
def export_weights(db: Session = Depends(get_db)) -> Response:
    return _download(export_service.weights_csv(db), _name("weights", "csv"), "text/csv")


@router.get("/measurements.csv")
def export_measurements(db: Session = Depends(get_db)) -> Response:
    return _download(export_service.measurements_csv(db), _name("measurements", "csv"), "text/csv")


@router.get("/exercises.csv")
def export_exercises(db: Session = Depends(get_db)) -> Response:
    return _download(export_service.exercises_csv(db), _name("exercises", "csv"), "text/csv")


@router.get("/all.json")
def export_all(db: Session = Depends(get_db)) -> Response:
    return _download(export_service.full_json(db), _name("all", "json"), "application/json")
