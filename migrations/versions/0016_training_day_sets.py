"""训练日的计划组：training_day_items.sets_json；现有训练日按每个动作最近一次的记录补齐

Revision ID: 0016
Revises: 0015
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

# 只用 ALTER TABLE ADD COLUMN（不重建表，避免触发外键动作）。


def _fmt(value) -> str:
    if value is None:
        return ""
    return f"{value:g}" if isinstance(value, float) else str(value)


def _last_sets(conn, movement_id: int) -> list[dict]:
    """与 services/workouts._last_entry 的排序一致：日期最新、同一天里最后记录的那次。"""
    entry_id = conn.execute(sa.text(
        "SELECT we.id FROM workout_entries we JOIN exercises e ON e.id = we.exercise_id "
        "WHERE we.movement_id = :m ORDER BY e.local_date DESC, e.id DESC, we.sort DESC LIMIT 1"), {"m": movement_id}).scalar()
    if entry_id is None:
        return []
    rows = conn.execute(sa.text(
        "SELECT weight_kg, reps, seconds, minutes, distance_km, speed_kmh, incline, rpe, warmup "
        "FROM workout_sets WHERE entry_id = :e ORDER BY sort, id"), {"e": entry_id}).all()
    return [{"w": _fmt(r[0]), "r": _fmt(r[1]), "s": _fmt(r[2]), "m": _fmt(r[3]), "d": _fmt(r[4]), "v": _fmt(r[5]),
             "i": _fmt(r[6]), "rpe": _fmt(r[7]), "kind": "warmup" if r[8] else "work"} for r in rows]


def upgrade() -> None:
    op.execute("ALTER TABLE training_day_items ADD COLUMN sets_json TEXT NOT NULL DEFAULT '[]'")
    conn = op.get_bind()
    items = conn.execute(sa.text("SELECT id, movement_id FROM training_day_items")).all()
    for item_id, movement_id in items:
        sets = _last_sets(conn, movement_id)
        if sets:
            conn.execute(sa.text("UPDATE training_day_items SET sets_json = :j WHERE id = :i"),
                         {"j": json.dumps(sets, ensure_ascii=False), "i": item_id})


def downgrade() -> None:
    op.execute("ALTER TABLE training_day_items DROP COLUMN sets_json")
