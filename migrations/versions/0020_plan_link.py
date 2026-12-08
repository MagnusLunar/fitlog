"""plans 新增 link：计划和记录联动自动打卡（空 / weight / exercise）

Revision ID: 0020
Revises: 0019
"""
import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

# 只用 op.add_column（ALTER TABLE ADD COLUMN），不要用 batch_alter_table，避免 SQLite 重建表触发外键动作。


def upgrade() -> None:
    op.add_column("plans", sa.Column("link", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("plans", "link")
