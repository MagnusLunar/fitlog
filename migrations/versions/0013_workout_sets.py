"""按动作和组记录训练：workout_entries、workout_sets

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

# 只新建表。一次训练仍存在 exercises 里（source = 'workout'），这里存它的动作和每一组。


def upgrade() -> None:
    op.create_table(
        "workout_entries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("exercise_id", sa.Integer, sa.ForeignKey("exercises.id", ondelete="CASCADE"), nullable=False),
        sa.Column("movement_id", sa.Integer, sa.ForeignKey("movements.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sort", sa.Integer, nullable=False, server_default="0"),
        sa.Column("movement_name", sa.String(60), nullable=False),
        sa.Column("log_type", sa.String(20), nullable=False),
        sa.Column("intensity", sa.String(20), nullable=False),
        sa.Column("per_side", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("met", sa.Float, nullable=True),
        sa.Column("minutes", sa.Float, nullable=True),
        sa.Column("kcal", sa.Float, nullable=True),
        sa.Column("volume_kg", sa.Float, nullable=True),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_workout_entries_exercise_id", "workout_entries", ["exercise_id"])
    op.create_index("ix_workout_entries_movement_id", "workout_entries", ["movement_id"])
    op.create_table(
        "workout_sets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entry_id", sa.Integer, sa.ForeignKey("workout_entries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sort", sa.Integer, nullable=False, server_default="0"),
        sa.Column("weight_kg", sa.Float, nullable=True),
        sa.Column("reps", sa.Integer, nullable=True),
        sa.Column("seconds", sa.Float, nullable=True),
        sa.Column("minutes", sa.Float, nullable=True),
        sa.Column("distance_km", sa.Float, nullable=True),
        sa.Column("speed_kmh", sa.Float, nullable=True),
        sa.Column("incline", sa.Float, nullable=True),
        sa.Column("rpe", sa.Float, nullable=True),
        sa.Column("warmup", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_workout_sets_entry_id", "workout_sets", ["entry_id"])


def downgrade() -> None:
    op.drop_index("ix_workout_sets_entry_id", table_name="workout_sets")
    op.drop_table("workout_sets")
    op.drop_index("ix_workout_entries_movement_id", table_name="workout_entries")
    op.drop_index("ix_workout_entries_exercise_id", table_name="workout_entries")
    op.drop_table("workout_entries")
