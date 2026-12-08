"""数据库备份下载与从备份恢复。"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select

from app.config import BASE_DIR, get_config
from app.db import get_engine, new_session, run_migrations
from app.models import Exercise, Food, MealEntry, Weight
from app.timeutil import get_tz, md_text, now_local, parse_iso_datetime, reset_day_start_cache

log = logging.getLogger(__name__)

MAX_BACKUP_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_SAFETY_BACKUPS = 5
LAST_BACKUP_META_NAME = "last-backup.json"
SQLITE_HEADER_PREFIX = b"SQLite format 3\x00"
REQUIRED_TABLES = frozenset({"alembic_version", "settings", "foods", "meal_entries"})

_BEFORE_RESTORE_RE = re.compile(r"^before-restore-(\d{8}-\d{6})(?:-(\d+))?\.db$")
_restore_lock = threading.Lock()


class BackupError(ValueError):
    """备份或恢复校验失败，消息可直接展示给用户。"""


def sqlite_backup(src_path: Path, dst_path: Path) -> None:
    """使用 SQLite 在线 backup API 一致地拷贝整个数据库。"""
    src_conn = sqlite3.connect(str(src_path), timeout=15)
    try:
        dst_conn = sqlite3.connect(str(dst_path), timeout=15)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def safe_unlink(path: Path) -> None:
    """尽力删除临时文件，已不存在或被占用时不抛出异常。"""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("清理临时文件失败 path=%s err=%s", path, exc)


def restore_tmp_dir() -> Path:
    path = get_config().data_dir / "restore-tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_download_snapshot() -> tuple[Path, str]:
    """为下载创建一致性临时备份文件，返回 (临时文件路径, 建议下载文件名)。"""
    cfg = get_config()
    tmp_dir = restore_tmp_dir()
    tmp_path = tmp_dir / f"backup-{uuid.uuid4().hex}.db"
    filename = f"fitlog-backup-{now_local().strftime('%Y%m%d-%H%M')}.db"
    try:
        sqlite_backup(cfg.db_path, tmp_path)
    except Exception:
        safe_unlink(tmp_path)
        raise
    return tmp_path, filename


def last_backup_meta_path() -> Path:
    """上次下载备份的时间记录文件（存在文件系统里，避免写库或被恢复覆盖）。"""
    return get_config().data_dir / "backups" / LAST_BACKUP_META_NAME


def record_last_backup(at: datetime | None = None, *, auto: bool = False) -> datetime:
    """将本次备份时间写入 DATA_DIR/backups/last-backup.json；auto = 手机 APP 每周自动备份。"""
    ts = (at or now_local()).replace(microsecond=0)
    meta_path = last_backup_meta_path()
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = meta_path.parent / f".{LAST_BACKUP_META_NAME}.{uuid.uuid4().hex}.tmp"
    payload = json.dumps({"at": ts.isoformat(), "auto": bool(auto)}, ensure_ascii=False)
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, meta_path)
    except OSError as exc:
        safe_unlink(tmp_path)
        log.warning("写入上次备份时间失败 path=%s err=%s", meta_path, exc)
    return ts


def read_last_backup() -> datetime | None:
    """读取上次备份时间并换算到应用当前时区；文件不存在或损坏时返回 None。"""
    return read_last_backup_info()[0]


def read_last_backup_info() -> tuple[datetime | None, bool]:
    """(上次备份时间, 是否自动备份)；文件不存在或损坏时返回 (None, False)。"""
    meta_path = last_backup_meta_path()
    try:
        raw = meta_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, False
        at_str = data.get("at")
        if not isinstance(at_str, str) or not at_str.strip():
            return None, False
        return parse_iso_datetime(at_str).astimezone(get_tz()), bool(data.get("auto"))
    except (OSError, ValueError, TypeError):
        return None, False


def last_backup_label() -> str:
    """格式化上次备份时间（如 12/5 10:52，自动备份加「（自动）」）；从未备份或记录损坏时返回空串。"""
    dt, auto = read_last_backup_info()
    if not dt:
        return ""
    return f"{md_text(dt.date())} {dt:%H:%M}" + ("（自动）" if auto else "")


# ---------- 手机 APP 每周自动备份（任务 059 B5） ----------

AUTO_BACKUP_DAYS = 7  # 距上次备份（手动或自动）满 7 天，APP 启动或回到前台时自动备份一次
AUTO_BACKUP_KEEP = 4  # 手机上最多留 4 份自动备份（由安卓壳删除更早的）


def has_any_data(db) -> bool:
    """库里有没有用户记录：从没备份过的新装 APP 没有数据时不必自动备份。"""
    for model in (MealEntry, Weight, Exercise):
        if db.scalar(select(func.count()).select_from(model)):
            return True
    return False


def auto_backup_due(db, now: datetime | None = None) -> bool:
    """是否该自动备份：上次备份满 7 天；从未备份过则只要有数据就备份。"""
    last = read_last_backup()
    if last is None:
        return has_any_data(db)
    now = now or now_local()
    return (now - last).total_seconds() >= AUTO_BACKUP_DAYS * 86400


def backup_overdue_days(db, now: datetime | None = None) -> int | None:
    """设置页红点用：自动备份过期一天以上还没成功（超过 8 天没备份）时返回天数；从未备份但有数据返回 0；否则 None。"""
    last = read_last_backup()
    if last is None:
        return 0 if has_any_data(db) else None
    now = now or now_local()
    days = (now.date() - last.date()).days
    return days if days > AUTO_BACKUP_DAYS else None


def auto_backup_filename(now: datetime | None = None) -> str:
    return f"热量账本-自动备份-{(now or now_local()):%Y-%m-%d}.db"


def _known_revisions() -> set[str]:
    from alembic.config import Config as AlembicConfig
    from alembic.script import ScriptDirectory

    cfg = AlembicConfig()
    migrations_dir = os.environ.get("FITLOG_MIGRATIONS_DIR") or (BASE_DIR / "migrations").as_posix()
    cfg.set_main_option("script_location", migrations_dir)
    script = ScriptDirectory.from_config(cfg)
    return {rev.revision for rev in script.walk_revisions()}


def validate_backup_file(path: Path) -> str:
    """校验上传的备份文件是否合法且不比当前代码版本新；返回备份中的迁移版本号。"""
    if not path.is_file():
        raise BackupError("未找到上传的备份文件")
    size = path.stat().st_size
    if size <= 0:
        raise BackupError("上传的备份文件为空")
    if size > MAX_BACKUP_BYTES:
        raise BackupError("备份文件过大（最大支持 200 MB）")

    with path.open("rb") as fh:
        header = fh.read(len(SQLITE_HEADER_PREFIX))
    if header != SQLITE_HEADER_PREFIX:
        raise BackupError("上传的文件不是有效的 SQLite 数据库")

    try:
        conn = sqlite3.connect(str(path), timeout=5)
    except sqlite3.DatabaseError as exc:
        raise BackupError("无法打开备份文件，文件可能已损坏") from exc

    try:
        try:
            check_rows = conn.execute("PRAGMA quick_check").fetchall()
        except sqlite3.DatabaseError as exc:
            raise BackupError("备份文件已损坏，校验未通过") from exc
        if check_rows != [("ok",)]:
            raise BackupError("备份文件完整性检查未通过，文件可能已损坏")

        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if not REQUIRED_TABLES.issubset(tables):
            raise BackupError("这不是热量账本的备份文件（缺少必要的数据表）")

        try:
            ver_rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        except sqlite3.DatabaseError as exc:
            raise BackupError("备份文件缺少有效的版本信息") from exc
        if len(ver_rows) != 1 or not isinstance(ver_rows[0][0], str) or not ver_rows[0][0].strip():
            raise BackupError("备份文件缺少有效的版本信息")
        version = ver_rows[0][0].strip()
    finally:
        conn.close()

    if version not in _known_revisions():
        raise BackupError("备份来自更新的版本，请先升级 APP")
    return version


def _next_safety_backup_path(backups_dir: Path) -> Path:
    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    candidate = backups_dir / f"before-restore-{stamp}.db"
    if not candidate.exists():
        return candidate
    seq = 1
    while True:
        candidate = backups_dir / f"before-restore-{stamp}-{seq}.db"
        if not candidate.exists():
            return candidate
        seq += 1


def _safety_sort_key(path: Path) -> tuple[int, str, int]:
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    m = _BEFORE_RESTORE_RE.match(path.name)
    if m:
        stamp = m.group(1)
        seq = int(m.group(2)) if m.group(2) else 0
        return (mtime_ns, stamp, seq)
    return (mtime_ns, path.name, 0)


def _prune_safety_backups(backups_dir: Path, keep: int = MAX_SAFETY_BACKUPS) -> None:
    if not backups_dir.is_dir():
        return
    files = sorted(
        (p for p in backups_dir.glob("before-restore-*.db") if p.is_file()),
        key=_safety_sort_key,
        reverse=True,
    )
    for stale in files[keep:]:
        safe_unlink(stale)


def _count_summary() -> dict[str, int]:
    with new_session() as db:
        return {
            "meal_entries": int(db.scalar(select(func.count()).select_from(MealEntry)) or 0),
            "foods": int(db.scalar(select(func.count()).select_from(Food)) or 0),
            "weights": int(db.scalar(select(func.count()).select_from(Weight)) or 0),
            "exercises": int(db.scalar(select(func.count()).select_from(Exercise)) or 0),
        }


def restore_from_file(
    uploaded_path: Path,
    *,
    before_replace: Callable[[], None] | None = None,
) -> dict[str, int]:
    """校验并从临时备份文件恢复到当前数据库。

    失败时自动用恢复前另存的备份还原，并抛出 BackupError。
    """
    with _restore_lock:
        # 1. 先校验备份文件（不动当前库）
        version = validate_backup_file(uploaded_path)

        cfg = get_config()
        backups_dir = cfg.data_dir / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)

        # 2. 释放当前请求可能持有的会话连接，再另存当前数据库
        if before_replace is not None:
            before_replace()
        safety_path = _next_safety_backup_path(backups_dir)
        sqlite_backup(cfg.db_path, safety_path)

        # 3. 关闭连接池，用 sqlite3 backup API 写入正在用的数据库，再跑迁移升级
        get_engine().dispose()
        try:
            sqlite_backup(uploaded_path, cfg.db_path)
            run_migrations()
            counts = _count_summary()
            log.info(
                "已从备份恢复数据库 backup_version=%s safety=%s counts=%s",
                version,
                safety_path.name,
                counts,
            )
            return counts
        except Exception as exc:
            log.exception("从备份恢复失败，正在还原原数据 safety=%s", safety_path.name)
            try:
                get_engine().dispose()
                sqlite_backup(safety_path, cfg.db_path)
                run_migrations()
            except Exception:
                log.exception("还原恢复前备份也失败了 safety=%s", safety_path.name)
            raise BackupError(f"恢复失败，已还原原数据：{exc}") from exc
        finally:
            reset_day_start_cache()  # 备份里可能带着不同的「一天从几点开始」
            _prune_safety_backups(backups_dir, keep=MAX_SAFETY_BACKUPS)
