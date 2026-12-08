"""Alembic 环境。数据库连接直接复用应用的 engine；不改动应用的日志配置。"""

from alembic import context

import app.models  # noqa: F401  （让所有表注册到 Base.metadata）
from app.db import Base, get_engine

target_metadata = Base.metadata


def run_migrations() -> None:
    with get_engine().connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # SQLite 不支持大部分 ALTER TABLE，批处理模式用"建新表 + 拷数据"实现
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
