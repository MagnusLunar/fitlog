"""SQLite 连接与会话。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import BASE_DIR, get_config


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    cfg = get_config()
    engine = create_engine(
        f"sqlite:///{cfg.db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        # 不用 WAL：data 目录是从 Windows 挂载进容器的，WAL 依赖的共享内存文件
        # 在这类挂载上不可靠。单用户应用用默认的回滚日志足够，备份也只有一个文件。
        cur.execute("PRAGMA journal_mode=DELETE")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def new_session() -> Session:
    return _session_factory()()


def get_db() -> Iterator[Session]:
    """路由依赖：每个请求一个会话。"""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


def run_migrations() -> None:
    """启动时把数据库升级到最新版本（Alembic）。"""
    from alembic import command
    from alembic.config import Config as AlembicConfig

    # 不读取 alembic.ini（那个文件只给命令行用），避免受系统默认编码和工作目录影响
    cfg = AlembicConfig()
    migrations_dir = os.environ.get("FITLOG_MIGRATIONS_DIR") or (BASE_DIR / "migrations").as_posix()
    cfg.set_main_option("script_location", migrations_dir)
    command.upgrade(cfg, "head")
