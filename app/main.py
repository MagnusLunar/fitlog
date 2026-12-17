"""应用入口：uvicorn app.main:app"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from starlette.middleware.sessions import SessionMiddleware

from app import __version__
from app.config import APP_DIR, get_config, setup_logging
from app.db import new_session, run_migrations
from app.services.onboarding import needs_consent
from app.web import (
    App,
    Depends,
    HTTPException,
    RedirectResponse,
    Request,
    Response,
    StaticFiles,
    http_exception_handler,
)
from app.routers import (
    ai,
    auth,
    calendar,
    dashboard,
    diary,
    evaluation,
    exercise,
    export,
    foods,
    health,
    movements,
    onboarding,
    plans,
    reports,
    settings,
    training_days,
    undo,
    weight,
    workouts,
)
from app.security import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    AppTokenMiddleware,
    NotAuthenticated,
    check_origin,
    is_app_mode,
    load_session_secret,
    require_login,
    require_session,
)
from app.templating import render
from app.timeutil import day_start_hour

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: App):
    run_migrations()
    day_start_hour()  # 启动时先读一次「一天从几点开始」放进缓存，之后请求里不再查库
    cfg = get_config()
    log.info("fitlog %s 已启动 data_dir=%s tz=%s", __version__, cfg.data_dir, cfg.tz_name)
    yield


def create_app() -> App:
    setup_logging()
    cfg = get_config()
    app = App(lifespan=lifespan)

    app.add_middleware(
        SessionMiddleware,
        secret_key=load_session_secret(),
        session_cookie=SESSION_COOKIE,
        max_age=SESSION_MAX_AGE,
        same_site="lax",
        https_only=cfg.cookie_secure,
    )
    app.add_middleware(AppTokenMiddleware)
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

    # 不需要登录
    app.include_router(health.router)
    app.include_router(auth.router)

    # 需要登录
    app.include_router(onboarding.router, dependencies=[Depends(require_session), Depends(check_origin)])
    protected = [Depends(require_login), Depends(check_origin)]
    for module in (dashboard, diary, foods, weight, training_days, workouts, evaluation, exercise, movements, plans, reports, ai, settings, export, calendar, undo):
        app.include_router(module.router, dependencies=protected)

    @app.exception_handler(NotAuthenticated)
    async def _not_authenticated(request: Request, exc: NotAuthenticated) -> Response:
        if request.headers.get("hx-request"):
            # HTMX 局部请求：让浏览器整页跳转，而不是把登录页塞进局部区域
            return Response(status_code=401, headers={"HX-Redirect": exc.redirect_to})
        return RedirectResponse(exc.redirect_to, status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_exception(request: Request, exc: HTTPException) -> Response:
        if (
            exc.status_code == 404
            and request.method == "GET"
            and not request.headers.get("hx-request")
            and "text/html" in (request.headers.get("accept") or "").lower()
        ):
            detail = (
                exc.detail
                if isinstance(exc.detail, str) and exc.detail and exc.detail != "Not Found"
                else "你要找的页面或记录不存在，可能已被删除。"
            )
            show_nav = is_app_mode() or (bool(request.session.get("uid")) if "session" in request.scope else False)
            if show_nav:
                # 未匹配路由的 404 不经过 require_login，同意前也不能加载自动更新脚本。
                with new_session() as db:
                    show_nav = not needs_consent(db)
            return render(request, "not_found.html", status_code=404, detail=detail, show_nav=show_nav)
        return await http_exception_handler(request, exc)

    return app


app = create_app()
