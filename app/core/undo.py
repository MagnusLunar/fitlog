"""轻删除 / 快捷复制的进程内可撤销操作存储（不落库，2 分钟过期）。"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_TTL_SECONDS = 120.0
MAX_RECORDS = 200


@dataclass(frozen=True)
class UndoRecord:
    kind: str
    payload: dict[str, Any]
    expires_at: float


_LOCK = threading.Lock()
_STORE: dict[str, UndoRecord] = {}


def _prune_locked(now: float) -> None:
    expired = [k for k, v in _STORE.items() if v.expires_at <= now]
    for k in expired:
        _STORE.pop(k, None)
    if len(_STORE) > MAX_RECORDS:
        overflow = len(_STORE) - MAX_RECORDS
        oldest = sorted(_STORE.items(), key=lambda item: item[1].expires_at)[:overflow]
        for k, _ in oldest:
            _STORE.pop(k, None)


def put(kind: str, payload: dict[str, Any], ttl: float = DEFAULT_TTL_SECONDS) -> str:
    """保存一条可撤销操作快照，返回随机 token。"""
    now = time.monotonic()
    token = secrets.token_urlsafe(16)
    with _LOCK:
        _prune_locked(now)
        _STORE[token] = UndoRecord(kind=kind, payload=payload, expires_at=now + ttl)
    return token


def pop(token: str) -> UndoRecord | None:
    """取出并消耗指定 token；不存在或已过期时返回 None。"""
    if not token:
        return None
    now = time.monotonic()
    with _LOCK:
        _prune_locked(now)
        rec = _STORE.pop(token, None)
    if rec is None or rec.expires_at <= now:
        return None
    return rec


def clear() -> None:
    """清空所有待撤销记录（供测试使用）。"""
    with _LOCK:
        _STORE.clear()


def trigger_header(message: str, token: str) -> str:
    """构造 HTMX HX-Trigger 响应头（ASCII 安全转义）。"""
    return json.dumps({"fitlog:undo": {"message": message, "token": token}}, ensure_ascii=True)
