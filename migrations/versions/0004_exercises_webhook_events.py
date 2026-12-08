"""运动记录、webhook 事件

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "exercises",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("local_date", sa.Date, nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("origin", sa.String(10), nullable=False, server_default=""),
        sa.Column("opengym_workout_id", sa.String(80), nullable=True, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("activity_key", sa.String(40), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("ended_at", sa.DateTime, nullable=True),
        sa.Column("duration_min", sa.Float, nullable=True),
        sa.Column("kcal", sa.Float, nullable=False, server_default="0"),
        sa.Column("kcal_net", sa.Float, nullable=True),
        sa.Column("method", sa.String(10), nullable=False, server_default="met"),
        sa.Column("is_estimate", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("weight_kg_used", sa.Float, nullable=True),
        sa.Column("breakdown_json", sa.Text, nullable=False, server_default="{}"),
        sa.Column("workout_json", sa.Text, nullable=True),
        sa.Column("volume", sa.Float, nullable=True),
        sa.Column("sets", sa.Integer, nullable=True),
        sa.Column("reps", sa.Integer, nullable=True),
        sa.Column("prs_json", sa.Text, nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime),
    )
    op.create_index("ix_exercises_local_date", "exercises", ["local_date"])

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


def downgrade() -> None:
    op.drop_table("webhook_events")
    op.drop_table("exercises")
