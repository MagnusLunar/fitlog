"""计划与提醒：plans、plan_checkins、plan_alerts

Revision ID: 0018
Revises: 0017
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

# 只新建表，不使用 batch_alter_table。


def upgrade() -> None:
    op.create_table(
        "plans",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(30), nullable=False),
        sa.Column("emoji", sa.String(16), nullable=False, server_default="📋"),
        sa.Column("kind", sa.String(10), nullable=False, server_default="count"),
        sa.Column("times", sa.Text, nullable=False, server_default="[]"),
        sa.Column("daily_count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("amount_ml", sa.Integer, nullable=False, server_default="300"),
        sa.Column("weekdays", sa.String(7), nullable=False, server_default="1111111"),
        sa.Column("remind", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("behind_only", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )

    op.create_table(
        "plan_checkins",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("plan_id", sa.Integer, sa.ForeignKey("plans.id", ondelete="CASCADE"), nullable=False),
        sa.Column("local_date", sa.Date, nullable=False),
        sa.Column("done_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_plan_checkins_plan_id", "plan_checkins", ["plan_id"])
    op.create_index("ix_plan_checkins_local_date", "plan_checkins", ["local_date"])

    op.create_table(
        "plan_alerts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("plan_id", sa.Integer, sa.ForeignKey("plans.id", ondelete="CASCADE"), nullable=False),
        sa.Column("local_date", sa.Date, nullable=False),
        sa.Column("slot", sa.String(5), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("plan_id", "local_date", "slot", name="uq_plan_alerts_slot"),
    )
    op.create_index("ix_plan_alerts_plan_id", "plan_alerts", ["plan_id"])


def downgrade() -> None:
    op.drop_index("ix_plan_alerts_plan_id", table_name="plan_alerts")
    op.drop_table("plan_alerts")
    op.drop_index("ix_plan_checkins_local_date", table_name="plan_checkins")
    op.drop_index("ix_plan_checkins_plan_id", table_name="plan_checkins")
    op.drop_table("plan_checkins")
    op.drop_table("plans")
