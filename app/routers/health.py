from __future__ import annotations

import logging

from app.web import APIRouter, Depends, FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.config import APP_DIR, get_config
from app.db import get_db
from app.timeutil import now_local

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/healthz")
def healthz(db: Session = Depends(get_db)) -> JSONResponse:
    """健康检查：不需要登录，不返回任何敏感信息。"""
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        log.exception("健康检查：数据库不可用")
        return JSONResponse({"status": "error", "db": False}, status_code=503)
    return JSONResponse(
        {
            "status": "ok",
            "db": True,
            "version": __version__,
            "tz": get_config().tz_name,
            "local_time": now_local().isoformat(timespec="seconds"),
        }
    )


@router.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """浏览器默认会请求 /favicon.ico（不需要登录）；页面里另有 <link rel="icon"> 指向同一个 SVG。"""
    return FileResponse(APP_DIR / "static" / "favicon.svg", media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})
