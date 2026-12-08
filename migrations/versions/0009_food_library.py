"""食物库：分类、收藏、停用、常用份量；食卡卡导入的食物打上来源标记

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


# 注意：不能用 batch_alter_table。它在 SQLite 上会"建新表 → 复制 → 删旧表"，而应用开着 PRAGMA foreign_keys，
# 删旧 foods 表会触发外键动作：饮食记录的 food_id 被置空、别名和菜谱被级联删除。
# 这里只加列，SQLite 原生的 ALTER TABLE ADD COLUMN 就够了，不会重建表。


def upgrade() -> None:
    op.execute("ALTER TABLE foods ADD COLUMN category VARCHAR(10)")
    op.execute("ALTER TABLE foods ADD COLUMN favorite BOOLEAN NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE foods ADD COLUMN active BOOLEAN NOT NULL DEFAULT 1")
    op.create_table(
        "food_portions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("food_id", sa.Integer, sa.ForeignKey("foods.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label", sa.String(30), nullable=False),
        sa.Column("grams", sa.Float, nullable=False),
        sa.Column("sort", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("ix_food_portions_food_id", "food_portions", ["food_id"])
    # 食卡卡导入时建的食物：备注以"从食卡卡导入"开头（scripts/import_shikaka.py 写入），来源原为 manual
    op.execute("UPDATE foods SET source = 'shikaka' WHERE source = 'manual' AND note LIKE '从食卡卡导入%'")


def downgrade() -> None:
    op.execute("UPDATE foods SET source = 'manual' WHERE source = 'shikaka'")
    op.drop_index("ix_food_portions_food_id", table_name="food_portions")
    op.drop_table("food_portions")
    # SQLite 3.35+ 支持 DROP COLUMN，同样不重建表
    for column in ("active", "favorite", "category"):
        op.execute(f"ALTER TABLE foods DROP COLUMN {column}")
