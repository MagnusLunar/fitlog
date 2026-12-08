"""删除 openGym 对接：webhook 事件表、openGym 配置

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


# 早先从 openGym 导入的训练（exercises.source = 'opengym'）和体重全部保留，exercises 表的列也不动。
# webhook_events 没有被任何表引用，直接 DROP TABLE 不会触发外键动作。


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_webhook_events_received_at")
    op.execute("DROP TABLE IF EXISTS webhook_events")
    # 签名密钥、API Token、openGym 地址
    op.execute("DELETE FROM settings WHERE key = 'opengym'")


def downgrade() -> None:
    # 只恢复表结构；删掉的事件和配置无法恢复（升级前的备份里有）
    op.create_table(
        "webhook_events",
        sa.Column("event_id", sa.String(80), primary_key=True),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("is_test", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("received_at", sa.DateTime),
        sa.Column("raw_body", sa.Text, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("detail", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_webhook_events_received_at", "webhook_events", ["received_at"])
