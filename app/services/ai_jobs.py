"""AI 总结生成任务的取消登记。

单进程内存字典即可；「停止」请求可能比「生成」更早到达，所以允许先登记取消再开始检查。
"""

from __future__ import annotations

import re
import threading
import time

TTL_SECONDS = 600.0
_JOB_RE = re.compile(r"[A-Za-z0-9-]{8,64}")
_lock = threading.Lock()
_cancelled: dict[str, float] = {}


def valid_job_id(job_id: str) -> bool:
    """只接受 8–64 位字母、数字和连字符。"""
    return bool(job_id) and _JOB_RE.fullmatch(job_id) is not None


def _prune(now: float) -> None:
    cutoff = now - TTL_SECONDS
    expired = [k for k, ts in _cancelled.items() if ts <= cutoff]
    for k in expired:
        del _cancelled[k]


def cancel(job_id: str) -> bool:
    """记下这个 job 已取消，同时清理 10 分钟以前的记录。job_id 不合法时返回 False。"""
    if not valid_job_id(job_id):
        return False
    now = time.monotonic()
    with _lock:
        _prune(now)
        _cancelled[job_id] = now
    return True


def is_cancelled(job_id: str) -> bool:
    if not valid_job_id(job_id):
        return False
    with _lock:
        return job_id in _cancelled


def clear(job_id: str) -> None:
    if not valid_job_id(job_id):
        return
    with _lock:
        _cancelled.pop(job_id, None)
