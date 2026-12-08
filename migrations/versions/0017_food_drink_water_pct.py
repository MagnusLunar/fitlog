"""食物表新增 drink_water_pct：标记饮品及每 100g 计入饮水的毫升数

Revision ID: 0017
Revises: 0016
"""
import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

# 只用 op.add_column（ALTER TABLE ADD COLUMN），不要用 batch_alter_table，避免 SQLite 重建表触发外键动作。


def upgrade() -> None:
    op.add_column("foods", sa.Column("drink_water_pct", sa.Float(), nullable=True))


def downgrade() -> None:
    op.execute("ALTER TABLE foods DROP COLUMN drink_water_pct")
