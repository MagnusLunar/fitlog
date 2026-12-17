"""登录、会话与密钥显示相关的工具。"""

from __future__ import annotations

import os
import secrets
import time
from urllib.parse import quote, urlparse

from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from app.web import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app import settings_store
from app.config import _truthy, get_config
from app.db import get_db
from app.services import onboarding
from app.settings_store import AuthSettings

_hasher = None

MIN_PASSWORD_LENGTH = 6
SESSION_COOKIE = "fitlog_session"
SESSION_MAX_AGE = 30 * 24 * 3600
APP_TOKEN_COOKIE = "fitlog_app"
APP_AUTH_PATH = "/__app_auth"
APP_TOKEN_EXEMPT_PATHS = frozenset({"/healthz"})


def is_app_mode() -> bool:
    """是否为安卓本地 APP 模式（FITLOG_APP_MODE=1）：单机免登录，不依赖 argon2。"""
    return _truthy(os.environ.get("FITLOG_APP_MODE"))


def get_app_token() -> str:
    """安卓本地 APP 模式的启动口令（由原生壳每次启动随机生成）。"""
    return os.environ.get("FITLOG_APP_TOKEN", "").strip()


def _token_matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class AppTokenMiddleware:
    """APP 模式口令校验中间件：仅在 FITLOG_APP_MODE=1 且配置了 FITLOG_APP_TOKEN 时生效。

    阻止手机上其他 APP 访问本机 127.0.0.1 端口：
    - /healthz 例外（供启动探活）
    - GET /__app_auth?t=<口令>&next=<站内路径> 验证口令后写入会话 cookie 并 303 跳转
    - 其他所有请求必须携带与启动口令一致的 fitlog_app cookie，否则 403
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        token = get_app_token()
        if not is_app_mode() or not token:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in APP_TOKEN_EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        if path == APP_AUTH_PATH and request.method == "GET":
            provided = request.query_params.get("t", "")
            if not _token_matches(provided, token):
                resp = PlainTextResponse("拒绝访问", status_code=403)
                await resp(scope, receive, send)
                return
            target = safe_next(request.query_params.get("next"))
            resp = RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})
            resp.set_cookie(
                key=APP_TOKEN_COOKIE,
                value=token,
                path="/",
                httponly=True,
                samesite="strict",
            )
            await resp(scope, receive, send)
            return

        cookie_val = request.cookies.get(APP_TOKEN_COOKIE, "")
        if not _token_matches(cookie_val, token):
            resp = PlainTextResponse("拒绝访问", status_code=403)
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _get_hasher():
    global _hasher
    if _hasher is None:
        from argon2 import PasswordHasher

        _hasher = PasswordHasher()
    return _hasher


def hash_password(password: str) -> str:
    return _get_hasher().hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash:
        return False
    from argon2.exceptions import Argon2Error, InvalidHashError

    try:
        return _get_hasher().verify(password_hash, password)
    except (Argon2Error, InvalidHashError):
        return False


def mask_secret(secret: str | None) -> str:
    """密钥只显示头尾，如 sk-...abcd；太短的整体打码。"""
    if not secret:
        return ""
    if len(secret) <= 8:
        return "****"
    return f"{secret[:3]}...{secret[-4:]}"


def load_session_secret() -> str:
    """会话签名密钥：首次启动生成，保存在 data 目录。"""
    path = get_config().data_dir / "session_secret"
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = secrets.token_urlsafe(48)
    path.write_text(value, encoding="utf-8")
    return value


class NotAuthenticated(Exception):
    def __init__(self, redirect_to: str):
        self.redirect_to = redirect_to


def is_logged_in(request: Request, auth: AuthSettings) -> bool:
    session = request.session
    return session.get("uid") == 1 and session.get("v") == auth.session_version


def log_in(request: Request, auth: AuthSettings) -> None:
    request.session.clear()
    request.session["uid"] = 1
    request.session["v"] = auth.session_version


def safe_next(target: str | None) -> str:
    """登录后的跳转地址只允许站内路径。"""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"


def require_session(request: Request, db: Session = Depends(get_db)) -> None:
    """路由依赖：未设置密码 → 去 /setup；未登录 → 去 /login。APP 模式直接放行。"""
    if is_app_mode():
        return
    auth = settings_store.load(db, AuthSettings)
    if not auth.password_hash:
        raise NotAuthenticated("/setup")
    if not is_logged_in(request, auth):
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        if request.method != "GET" or request.headers.get("hx-request"):
            # 表单提交或局部请求：登录后回到所在页面，而不是回到这个接口
            referer = urlparse(request.headers.get("referer") or "")
            target = referer.path or "/"
        raise NotAuthenticated("/login?next=" + quote(safe_next(target), safe="/"))


def require_login(request: Request, db: Session = Depends(get_db)) -> None:
    require_session(request, db)
    pending = onboarding.pending_page(db)
    if pending:
        raise NotAuthenticated(pending)


def check_origin(request: Request) -> None:
    """路由依赖：拒绝来自其他站点的写请求（配合 SameSite=Lax 的会话 Cookie）。"""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return
    if urlparse(source).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="跨站请求被拒绝")


class LoginLimiter:
    """登录失败限速：同一来源连续失败 5 次后锁定 60 秒（进程内存，重启清零）。"""

    MAX_FAILURES = 5
    LOCK_SECONDS = 60

    def __init__(self) -> None:
        self._state: dict[str, tuple[int, float]] = {}

    def locked_for(self, key: str) -> int:
        failures, locked_until = self._state.get(key, (0, 0.0))
        remaining = int(locked_until - time.monotonic())
        return remaining if failures >= self.MAX_FAILURES and remaining > 0 else 0

    def record_failure(self, key: str) -> None:
        failures, locked_until = self._state.get(key, (0, 0.0))
        if failures >= self.MAX_FAILURES and locked_until <= time.monotonic():
            failures = 0  # 上一轮锁定已过期，重新计数
        failures += 1
        locked_until = time.monotonic() + self.LOCK_SECONDS if failures >= self.MAX_FAILURES else 0.0
        self._state[key] = (failures, locked_until)

    def reset(self, key: str) -> None:
        self._state.pop(key, None)


login_limiter = LoginLimiter()
