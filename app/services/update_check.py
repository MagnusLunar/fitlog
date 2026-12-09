"""检查更新（任务 062）：问 GitHub 最新正式版，和当前版本比较。

- 只认 GitHub 的「最新正式版」（releases/latest 本身就跳过草稿和预发布版），测试版不会推给用户。
- 结果缓存在 DATA_DIR/update-check.json：自动检查 24 小时最多联网一次，失败也算一次（不反复重试）；
  手动点「检查更新」总是联网。
- 页面上的小红点只读缓存，不联网。
- 只发一个不带任何个人数据的 GET 请求到 api.github.com。
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from app import __version__
from app.config import get_config
from app.timeutil import now_local, parse_iso_datetime

log = logging.getLogger(__name__)

REPO = "MagnusLunar/fitlog"
REPO_URL = f"https://github.com/{REPO}"
RELEASES_URL = f"{REPO_URL}/releases"
LATEST_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
# 安装包下载地址必须在本仓库的 Release 下面（安卓壳也会再查一遍）
APK_URL_PREFIX = f"{REPO_URL}/releases/download/"

CACHE_NAME = "update-check.json"
AUTO_INTERVAL = timedelta(hours=24)
REQUEST_TIMEOUT_SECONDS = 10.0
NOTES_MAX_CHARS = 1200

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UpdateCheckError(RuntimeError):
    """检查失败，消息可直接展示给用户。"""


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    """「v0.3.3」/「0.3.3」→ (0, 3, 3)；其它格式（含 -beta 之类）返回 None。"""
    m = _VERSION_RE.match((text or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer(latest: str | None, current: str | None = None) -> bool:
    lv = parse_version(latest)
    cv = parse_version(current if current is not None else __version__)
    return bool(lv and cv and lv > cv)


def release_notes(body: str | None) -> str:
    """从 Release 说明里取「## 更新内容」那一节（没有就取全文），去掉 Markdown 标记，限制长度。"""
    text = (body or "").replace("\r\n", "\n").strip()
    section = re.search(r"^##\s*更新内容\s*$(.*?)(?=^##\s|\Z)", text, flags=re.M | re.S)
    if section:
        text = section.group(1)
    lines = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        line = re.sub(r"^#+\s*", "", line)
        line = re.sub(r"^[-*]\s+", "· ", line)
        line = line.replace("**", "").replace("`", "")
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        lines.append(line)
    out = "\n".join(lines)
    if len(out) > NOTES_MAX_CHARS:
        out = out[: NOTES_MAX_CHARS - 1].rstrip() + "…"
    return out


def parse_release(data: dict) -> dict:
    """把 GitHub API 的 release JSON 整理成页面和安卓壳要用的字段。"""
    if not isinstance(data, dict):
        raise UpdateCheckError("GitHub 返回的内容看不懂")
    tag = str(data.get("tag_name") or "")
    version = tag[1:] if tag.startswith("v") else tag
    if not parse_version(version):
        raise UpdateCheckError(f"最新版本号格式不对：{tag or '（空）'}")
    apk = None
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name.lower().endswith(".apk") or not url.startswith(APK_URL_PREFIX):
            continue
        digest = str(asset.get("digest") or "")
        sha256 = digest[7:].lower() if digest.lower().startswith("sha256:") else ""
        if not _SHA256_RE.match(sha256):
            # 没有哈希就不让 APP 里直接安装，只给下载页链接
            continue
        size = asset.get("size")
        apk = {
            "name": name,
            "url": url,
            "size": int(size) if isinstance(size, int) and size > 0 else 0,
            "sha256": sha256,
        }
        break
    html_url = str(data.get("html_url") or "")
    if not html_url.startswith(REPO_URL + "/"):
        html_url = f"{RELEASES_URL}/tag/{tag}"
    return {
        "version": version,
        "tag": tag,
        "release_url": html_url,
        "published_at": str(data.get("published_at") or ""),
        "notes": release_notes(data.get("body")),
        "apk": apk,
    }


def fetch_latest(transport: httpx.BaseTransport | None = None) -> dict:
    """联网取最新正式版；失败抛 UpdateCheckError。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"fitlog/{__version__} update-check",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, transport=transport, follow_redirects=True) as http:
            resp = http.get(LATEST_API_URL, headers=headers)
    except httpx.TimeoutException as exc:
        raise UpdateCheckError("连接 GitHub 超时，请稍后再试") from exc
    except httpx.RequestError as exc:
        raise UpdateCheckError("连不上 GitHub，请检查网络") from exc
    if resp.status_code == 404:
        raise UpdateCheckError("GitHub 上还没有正式版")
    if resp.status_code == 403 or resp.status_code == 429:
        raise UpdateCheckError("GitHub 暂时拒绝了请求（访问太频繁），请过一会再试")
    if resp.status_code != 200:
        raise UpdateCheckError(f"GitHub 返回错误（HTTP {resp.status_code}）")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpdateCheckError("GitHub 返回的内容看不懂") from exc
    return parse_release(data)


# ---------- 缓存 ----------

def cache_path() -> Path:
    return get_config().data_dir / CACHE_NAME


def read_cache() -> dict:
    """{checked_at: datetime|None, latest: dict|None, error: str}；文件不存在或损坏时返回空记录。"""
    empty = {"checked_at": None, "latest": None, "error": ""}
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    checked_at = None
    raw_at = data.get("checked_at")
    if isinstance(raw_at, str) and raw_at:
        try:
            checked_at = parse_iso_datetime(raw_at)
        except (TypeError, ValueError):
            checked_at = None
    latest = data.get("latest")
    if not isinstance(latest, dict) or not parse_version(str(latest.get("version") or "")):
        latest = None
    return {"checked_at": checked_at, "latest": latest, "error": str(data.get("error") or "")}


def write_cache(checked_at: datetime, latest: dict | None, error: str = "") -> None:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{CACHE_NAME}.{uuid.uuid4().hex}.tmp"
    payload = json.dumps(
        {"checked_at": checked_at.replace(microsecond=0).isoformat(), "latest": latest, "error": error},
        ensure_ascii=False,
    )
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        log.warning("写入检查更新缓存失败 path=%s err=%s", path, exc)


def update_available() -> bool:
    """红点用：缓存里记着比当前版本新的正式版。只读文件，不联网。"""
    latest = read_cache()["latest"]
    return bool(latest and is_newer(latest.get("version")))


def check(*, force: bool = False, now: datetime | None = None,
          transport: httpx.BaseTransport | None = None) -> dict:
    """检查更新，返回给页面的 JSON。

    force=False（自动检查）：距上次检查不到 24 小时就直接用缓存。
    force=True（用户点按钮）：总是联网；失败时带上 error，但保留上次查到的结果。
    """
    now = now or now_local()
    cache = read_cache()
    latest = cache["latest"]
    error = ""
    checked_at = cache["checked_at"]
    stale = checked_at is None or abs(now - checked_at) >= AUTO_INTERVAL
    if force or stale:
        try:
            latest = fetch_latest(transport=transport)
        except UpdateCheckError as exc:
            error = str(exc)
        checked_at = now
        write_cache(now, latest, error)
    elif cache["error"]:
        error = cache["error"]
    available = bool(latest and is_newer(latest.get("version")))
    return {
        "current": __version__,
        "available": available,
        "latest": latest,
        "checked_at": checked_at.isoformat() if checked_at else "",
        "error": error,
        "repo_url": REPO_URL,
        "releases_url": RELEASES_URL,
    }
