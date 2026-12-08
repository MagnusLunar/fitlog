"""plan_alerts 新增 drunk_at：记录饮水提醒行点「补喝」或通知按钮的时间

Revision ID: 0019
Revises: 0018
"""
import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

# 只用 op.add_column（ALTER TABLE ADD COLUMN），不要用 batch_alter_table，避免 SQLite 重建表触发外键动作。


def upgrade() -> None:
    op.add_column("plan_alerts", sa.Column("drunk_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("plan_alerts", "drunk_at")
