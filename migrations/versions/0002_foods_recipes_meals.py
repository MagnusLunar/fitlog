"""食物库、菜谱、饮食记录

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _per100_columns() -> list[sa.Column]:
    return [
        sa.Column("kcal", sa.Float, nullable=False, server_default="0"),
        sa.Column("protein", sa.Float, nullable=False, server_default="0"),
        sa.Column("fat", sa.Float, nullable=False, server_default="0"),
        sa.Column("carbs", sa.Float, nullable=False, server_default="0"),
        sa.Column("fiber", sa.Float, nullable=True),
        sa.Column("sugar", sa.Float, nullable=True),
        sa.Column("sodium_mg", sa.Float, nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "foods",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("name_norm", sa.String(100), nullable=False),
        sa.Column("state", sa.String(10), nullable=False, server_default="na"),
        sa.Column("source", sa.String(10), nullable=False, server_default="manual"),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("use_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_used_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime),
        *_per100_columns(),
    )
    op.create_index("ix_foods_name_norm", "foods", ["name_norm"])

    op.create_table(
        "food_aliases",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("food_id", sa.Integer, sa.ForeignKey("foods.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alias", sa.String(100), nullable=False),
        sa.Column("alias_norm", sa.String(100), nullable=False),
    )
    op.create_index("ix_food_aliases_food_id", "food_aliases", ["food_id"])
    op.create_index("ix_food_aliases_alias_norm", "food_aliases", ["alias_norm"])

    op.create_table(
        "recipes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("food_id", sa.Integer, sa.ForeignKey("foods.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("cooked_weight_g", sa.Float, nullable=False),
        sa.Column("created_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime),
    )

    op.create_table(
        "recipe_items",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("recipe_id", sa.Integer, sa.ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("food_id", sa.Integer, sa.ForeignKey("foods.id", ondelete="SET NULL"), nullable=True),
        sa.Column("food_name", sa.String(120), nullable=False),
        sa.Column("grams", sa.Float, nullable=False),
        *_per100_columns(),
    )
    op.create_index("ix_recipe_items_recipe_id", "recipe_items", ["recipe_id"])

    op.create_table(
        "meal_entries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("local_date", sa.Date, nullable=False),
        sa.Column("meal", sa.String(10), nullable=False),
        sa.Column("food_id", sa.Integer, sa.ForeignKey("foods.id", ondelete="SET NULL"), nullable=True),
        sa.Column("food_name", sa.String(120), nullable=False),
        sa.Column("grams", sa.Float, nullable=False),
        sa.Column("created_at", sa.DateTime),
        *_per100_columns(),
    )
    op.create_index("ix_meal_entries_local_date", "meal_entries", ["local_date"])


def downgrade() -> None:
    op.drop_table("meal_entries")
    op.drop_table("recipe_items")
    op.drop_table("recipes")
    op.drop_table("food_aliases")
    op.drop_table("foods")
