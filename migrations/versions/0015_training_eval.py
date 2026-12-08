"""训练评估：动作的主要 / 次要肌群；AI 报告的附加内容（修改建议）

Revision ID: 0015
Revises: 0014
"""
import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

# 只用 ALTER TABLE ADD COLUMN（不重建表：movements、ai_reports 被其他表引用，重建会触发外键动作）。
SEED = Path(__file__).resolve().parents[2] / "app" / "seed" / "movement_muscles.json"


def upgrade() -> None:
    op.execute("ALTER TABLE movements ADD COLUMN primary_muscles VARCHAR(80) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE movements ADD COLUMN secondary_muscles VARCHAR(80) NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE ai_reports ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'")
    muscles = json.loads(SEED.read_text(encoding="utf-8"))["muscles"]
    conn = op.get_bind()
    for key, (primary, secondary) in muscles.items():
        conn.execute(sa.text("UPDATE movements SET primary_muscles = :p, secondary_muscles = :s WHERE builtin_key = :k"),
                     {"p": primary, "s": secondary, "k": key})


def downgrade() -> None:
    op.execute("ALTER TABLE ai_reports DROP COLUMN extra_json")
    op.execute("ALTER TABLE movements DROP COLUMN secondary_muscles")
    op.execute("ALTER TABLE movements DROP COLUMN primary_muscles")
