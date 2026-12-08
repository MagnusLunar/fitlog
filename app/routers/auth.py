"""首次设置密码、登录、退出。"""

from __future__ import annotations

import logging

from app.web import APIRouter, Depends, Form, RedirectResponse, Request
from sqlalchemy.orm import Session

from app import settings_store
from app.db import get_db
from app.security import (
    MIN_PASSWORD_LENGTH,
    check_origin,
    hash_password,
    is_app_mode,
    is_logged_in,
    log_in,
    login_limiter,
    safe_next,
    verify_password,
)
from app.settings_store import AuthSettings
from app.templating import render

router = APIRouter(dependencies=[Depends(check_origin)])
log = logging.getLogger(__name__)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/setup")
def setup_page(request: Request, db: Session = Depends(get_db)):
    if is_app_mode():
        return RedirectResponse("/", status_code=303)
    if settings_store.load(db, AuthSettings).password_hash:
        return RedirectResponse("/login", status_code=303)
    return render(request, "setup.html", min_length=MIN_PASSWORD_LENGTH)


@router.post("/setup")
def setup_submit(
    request: Request,
    password: str = Form(""),
    password2: str = Form(""),
    db: Session = Depends(get_db),
):
    if is_app_mode():
        return RedirectResponse("/", status_code=303)
    auth = settings_store.load(db, AuthSettings)
    if auth.password_hash:
        # 已经设置过密码：这个入口不能用来重置
        return RedirectResponse("/login", status_code=303)
    error = None
    if len(password) < MIN_PASSWORD_LENGTH:
        error = f"密码至少 {MIN_PASSWORD_LENGTH} 位"
    elif password != password2:
        error = "两次输入的密码不一致"
    if error:
        return render(request, "setup.html", min_length=MIN_PASSWORD_LENGTH, error=error)
    auth.password_hash = hash_password(password)
    settings_store.save(db, auth)
    log_in(request, auth)
    log.info("已完成首次密码设置")
    return RedirectResponse("/", status_code=303)


@router.get("/login")
def login_page(request: Request, next: str = "/", db: Session = Depends(get_db)):
    if is_app_mode():
        return RedirectResponse("/", status_code=303)
    auth = settings_store.load(db, AuthSettings)
    if not auth.password_hash:
        return RedirectResponse("/setup", status_code=303)
    if is_logged_in(request, auth):
        return RedirectResponse(safe_next(next), status_code=303)
    return render(request, "login.html", next=safe_next(next))


@router.post("/login")
def login_submit(
    request: Request,
    password: str = Form(""),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    if is_app_mode():
        return RedirectResponse("/", status_code=303)
    auth = settings_store.load(db, AuthSettings)
    if not auth.password_hash:
        return RedirectResponse("/setup", status_code=303)
    key = _client_key(request)
    locked = login_limiter.locked_for(key)
    if locked:
        return render(
            request, "login.html", next=safe_next(next),
            error=f"失败次数过多，请 {locked} 秒后再试", status_code=429,
        )
    if not verify_password(auth.password_hash, password):
        login_limiter.record_failure(key)
        log.warning("登录失败 来源=%s", key)
        return render(request, "login.html", next=safe_next(next), error="密码不正确", status_code=401)
    login_limiter.reset(key)
    log_in(request, auth)
    return RedirectResponse(safe_next(next), status_code=303)


@router.post("/logout")
def logout(request: Request):
    if is_app_mode():
        return RedirectResponse("/", status_code=303)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
