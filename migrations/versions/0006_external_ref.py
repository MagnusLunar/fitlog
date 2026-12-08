"""饮食记录、运动记录的外部来源标识（用于从其他 App 导入时去重）

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("meal_entries", "exercises"):
        op.add_column(table, sa.Column("external_ref", sa.String(60), nullable=True))
        op.create_index(f"ix_{table}_external_ref", table, ["external_ref"], unique=True)


def downgrade() -> None:
    for table in ("meal_entries", "exercises"):
        op.drop_index(f"ix_{table}_external_ref", table_name=table)
        op.drop_column(table, "external_ref")
