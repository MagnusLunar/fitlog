"""内置常见食物（app/seed/foods.csv，约 380 种）写进食物库

Revision ID: 0021
Revises: 0020

- 只插入新行，不改表结构，不动已有的食物。
- 名称或别名和食物库里已有的食物（名称或别名）相同的跳过，不出现同名食物；
  别名和已有名字冲突的只去掉那个别名。
- source = "builtin"，和用户自己录的食物一样可以改、停用、收藏。
"""
import csv
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

SEED = Path(__file__).resolve().parents[2] / "app" / "seed" / "foods.csv"
_SPACES = re.compile(r"\s+")
_STATE = {"生": "raw", "熟": "cooked", "": "na"}


def _norm(text: str) -> str:
    """与 app/core/matching.py 的 norm_name 相同（这里复制一份，迁移不依赖应用代码的变化）。"""
    return _SPACES.sub("", unicodedata.normalize("NFKC", text or "")).lower()


def _num(text: str):
    text = (text or "").strip()
    return float(text) if text else None


def load_seed() -> list[dict]:
    with SEED.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def upgrade() -> None:
    conn = op.get_bind()
    taken = {r[0] for r in conn.execute(sa.text("SELECT name_norm FROM foods"))}
    taken |= {r[0] for r in conn.execute(sa.text("SELECT alias_norm FROM food_aliases"))}
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    foods_t = sa.table(
        "foods",
        sa.column("id", sa.Integer), sa.column("name", sa.String), sa.column("name_norm", sa.String),
        sa.column("state", sa.String), sa.column("source", sa.String), sa.column("note", sa.Text),
        sa.column("category", sa.String), sa.column("drink_water_pct", sa.Float),
        sa.column("favorite", sa.Boolean), sa.column("active", sa.Boolean), sa.column("use_count", sa.Integer),
        sa.column("kcal", sa.Float), sa.column("protein", sa.Float), sa.column("fat", sa.Float),
        sa.column("carbs", sa.Float), sa.column("fiber", sa.Float), sa.column("sugar", sa.Float),
        sa.column("sodium_mg", sa.Float),
        sa.column("created_at", sa.DateTime), sa.column("updated_at", sa.DateTime),
    )
    aliases_t = sa.table(
        "food_aliases", sa.column("food_id", sa.Integer), sa.column("alias", sa.String),
        sa.column("alias_norm", sa.String),
    )
    portions_t = sa.table(
        "food_portions", sa.column("food_id", sa.Integer), sa.column("label", sa.String),
        sa.column("grams", sa.Float), sa.column("sort", sa.Integer),
    )

    for r in load_seed():
        name = r["名称"].strip()
        key = _norm(name)
        aliases = [a.strip() for a in r["别名"].split("|") if a.strip()]
        # 名称或任一别名已经有了：整条跳过（用户已有的那条优先）
        if key in taken or any(_norm(a) in taken for a in aliases):
            continue
        res = conn.execute(foods_t.insert().values(
            name=name, name_norm=key, state=_STATE.get(r["生熟"].strip(), "na"), source="builtin",
            note=r["备注"].strip(), category=r["分类"].strip() or None,
            drink_water_pct=_num(r["饮水比例"]), favorite=False, active=True, use_count=0,
            kcal=_num(r["热量"]) or 0.0, protein=_num(r["蛋白质"]) or 0.0, fat=_num(r["脂肪"]) or 0.0,
            carbs=_num(r["碳水"]) or 0.0, fiber=_num(r["膳食纤维"]), sugar=_num(r["糖"]),
            sodium_mg=_num(r["钠"]), created_at=now, updated_at=now,
        ))
        food_id = res.lastrowid
        taken.add(key)
        for alias in aliases:
            a_norm = _norm(alias)
            if a_norm in taken:
                continue
            conn.execute(aliases_t.insert().values(food_id=food_id, alias=alias, alias_norm=a_norm))
            taken.add(a_norm)
        for i, part in enumerate(p for p in r["常用份量"].split("|") if p.strip()):
            label, _, grams = part.rpartition("=")
            conn.execute(portions_t.insert().values(food_id=food_id, label=label.strip(),
                                                    grams=float(grams), sort=i))


def downgrade() -> None:
    # 只删没被任何饮食记录、菜谱用到的内置食物；用过的保留（改成手动录入）
    conn = op.get_bind()
    conn.execute(sa.text(
        "UPDATE foods SET source = 'manual' WHERE source = 'builtin' AND ("
        " id IN (SELECT food_id FROM meal_entries WHERE food_id IS NOT NULL)"
        " OR id IN (SELECT food_id FROM recipe_items WHERE food_id IS NOT NULL))"
    ))
    conn.execute(sa.text("DELETE FROM food_aliases WHERE food_id IN (SELECT id FROM foods WHERE source = 'builtin')"))
    conn.execute(sa.text("DELETE FROM food_portions WHERE food_id IN (SELECT id FROM foods WHERE source = 'builtin')"))
    conn.execute(sa.text("DELETE FROM foods WHERE source = 'builtin'"))
