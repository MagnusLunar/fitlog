"""AI 分析报告

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_reports",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("period_start", sa.Date, nullable=False),
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("model", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime),
        sa.Column("input_json", sa.Text, nullable=False, server_default="{}"),
        sa.Column("output_md", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_ai_reports_kind", "ai_reports", ["kind"])
    op.create_index("ix_ai_reports_period_start", "ai_reports", ["period_start"])


def downgrade() -> None:
    op.drop_table("ai_reports")
