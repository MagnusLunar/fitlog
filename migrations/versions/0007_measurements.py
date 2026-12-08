"""身体围度

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "measurements",
        sa.Column("local_date", sa.Date, primary_key=True),
        sa.Column("kind", sa.String(12), primary_key=True),
        sa.Column("value_cm", sa.Float, nullable=False),
        sa.Column("updated_at", sa.DateTime),
    )


def downgrade() -> None:
    op.drop_table("measurements")
