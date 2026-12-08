"""训练日模板：training_days、training_day_items；按训练历史预建训练日

Revision ID: 0014
Revises: 0013
"""
import re
import unicodedata
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

# 只新建表。预建的规则与 app/services/training_days.py 的 seed_from_history 相同（这里复制一份，
# 迁移不依赖应用代码的变化）：按组记录的训练里，名称形如"胸部训练"、出现至少 2 次的，
# 取最近一次的动作和顺序建成"胸部日"。还没有训练历史时什么都不建（转换历史的脚本之后会补建）。
_SPACES = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _SPACES.sub("", unicodedata.normalize("NFKC", text or "")).lower()


def upgrade() -> None:
    days = op.create_table(
        "training_days",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("name_norm", sa.String(40), nullable=False),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("sort", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime),
    )
    op.create_index("ix_training_days_name_norm", "training_days", ["name_norm"])
    items = op.create_table(
        "training_day_items",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("training_day_id", sa.Integer, sa.ForeignKey("training_days.id", ondelete="CASCADE"), nullable=False),
        sa.Column("movement_id", sa.Integer, sa.ForeignKey("movements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sort", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("ix_training_day_items_training_day_id", "training_day_items", ["training_day_id"])
    op.create_index("ix_training_day_items_movement_id", "training_day_items", ["movement_id"])

    conn = op.get_bind()
    plans = seed_plans(conn)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for i, (name, movement_ids) in enumerate(plans, start=1):
        op.bulk_insert(days, [{"id": i, "name": name, "name_norm": _norm(name), "note": "按训练历史自动建立",
                               "sort": i, "created_at": now, "updated_at": now}])
        op.bulk_insert(items, [{"training_day_id": i, "movement_id": m, "sort": n}
                               for n, m in enumerate(movement_ids)])


def seed_plans(conn) -> list[tuple[str, list[int]]]:
    rows = conn.execute(sa.text(
        "SELECT id, name, local_date FROM exercises WHERE source = 'workout' ORDER BY local_date DESC, id DESC"
    )).fetchall()
    latest: dict[str, int] = {}
    counts: dict[str, int] = {}
    for ex_id, name, _ in rows:
        name = (name or "").strip()
        if not name.endswith("训练") or len(name) <= 2:
            continue
        counts[name] = counts.get(name, 0) + 1
        latest.setdefault(name, ex_id)
    plans = []
    for name, ex_id in latest.items():
        if counts[name] < 2:
            continue
        ids = [r[0] for r in conn.execute(sa.text(
            "SELECT e.movement_id FROM workout_entries e JOIN movements m ON m.id = e.movement_id "
            "WHERE e.exercise_id = :x AND m.active = 1 ORDER BY e.sort, e.id"), {"x": ex_id})]
        ids = list(dict.fromkeys(ids))
        if ids:
            plans.append((name[:-2] + "日", ids))
    order = {"胸部日": 0, "背部日": 1, "腿部日": 2}
    plans.sort(key=lambda p: (order.get(p[0], 9), p[0]))
    return plans


def downgrade() -> None:
    op.drop_index("ix_training_day_items_movement_id", table_name="training_day_items")
    op.drop_index("ix_training_day_items_training_day_id", table_name="training_day_items")
    op.drop_table("training_day_items")
    op.drop_index("ix_training_days_name_norm", table_name="training_days")
    op.drop_table("training_days")
