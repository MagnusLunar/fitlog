"""动作库：movements、movement_aliases，并写入内置动作（app/seed/movements.json）

Revision ID: 0011
Revises: 0010
"""
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# 只新建表，不改动已有的表。
SEED = Path(__file__).resolve().parents[2] / "app" / "seed" / "movements.json"
_SPACES = re.compile(r"\s+")


def _norm(text: str) -> str:
    """与 app/core/matching.py 的 norm_name 相同（这里复制一份，迁移不依赖应用代码的变化）。"""
    return _SPACES.sub("", unicodedata.normalize("NFKC", text or "")).lower()


def upgrade() -> None:
    movements = op.create_table(
        "movements",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("name_norm", sa.String(60), nullable=False),
        sa.Column("name_en", sa.String(100), nullable=False, server_default=""),
        sa.Column("body_part", sa.String(10), nullable=False),
        sa.Column("equipment", sa.String(10), nullable=False),
        sa.Column("log_type", sa.String(20), nullable=False),
        sa.Column("intensity", sa.String(20), nullable=False),
        sa.Column("per_side", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("met", sa.Float, nullable=True),
        sa.Column("source", sa.String(10), nullable=False, server_default="custom"),
        sa.Column("builtin_key", sa.String(10), nullable=True, unique=True),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("favorite", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("use_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_used_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime),
    )
    op.create_index("ix_movements_name_norm", "movements", ["name_norm"])
    aliases = op.create_table(
        "movement_aliases",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("movement_id", sa.Integer, sa.ForeignKey("movements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alias", sa.String(60), nullable=False),
        sa.Column("alias_norm", sa.String(60), nullable=False),
    )
    op.create_index("ix_movement_aliases_movement_id", "movement_aliases", ["movement_id"])
    op.create_index("ix_movement_aliases_alias_norm", "movement_aliases", ["alias_norm"])

    seed = json.loads(SEED.read_text(encoding="utf-8"))
    fields = seed["fields"]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows, alias_rows = [], []
    for i, values in enumerate(seed["movements"], start=1):
        r = dict(zip(fields, values))
        rows.append({
            "id": i, "name": r["name"], "name_norm": _norm(r["name"]), "name_en": r["name_en"],
            "body_part": r["body_part"], "equipment": r["equipment"], "log_type": r["log_type"],
            "intensity": r["intensity"], "per_side": bool(r["per_side"]), "met": r["met"],
            "source": "builtin", "builtin_key": r["key"], "note": "", "favorite": bool(r["favorite"]),
            "active": True, "use_count": 0, "created_at": now, "updated_at": now,
        })
        for alias in filter(None, (a.strip() for a in r["aliases"].split("|"))):
            alias_rows.append({"movement_id": i, "alias": alias, "alias_norm": _norm(alias)})
    op.bulk_insert(movements, rows)
    op.bulk_insert(aliases, alias_rows)


def downgrade() -> None:
    op.drop_index("ix_movement_aliases_alias_norm", table_name="movement_aliases")
    op.drop_index("ix_movement_aliases_movement_id", table_name="movement_aliases")
    op.drop_table("movement_aliases")
    op.drop_index("ix_movements_name_norm", table_name="movements")
    op.drop_table("movements")
