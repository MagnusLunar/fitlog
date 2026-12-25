"""可选的体脂记录与按日期生效的基础代谢设置。"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "body_fat",
        sa.Column("local_date", sa.Date, primary_key=True),
        sa.Column("pct", sa.Float, nullable=False),
    )
    op.create_table(
        "bmr_settings",
        sa.Column("start", sa.Date, primary_key=True),
        sa.Column("previous_formula", sa.String(16), nullable=False),
        sa.Column("formula", sa.String(16), nullable=False),
        sa.Column("manual_kcal", sa.Float),
        sa.Column("link_fat", sa.Boolean, nullable=False),
        sa.Column("fat_day", sa.Date),
        sa.Column("fat_pct", sa.Float),
    )


def downgrade():
    op.drop_table("bmr_settings")
    op.drop_table("body_fat")
