"""内置食物库（app/seed/foods.csv + 迁移 0021）。迁移在独立的数据目录里跑，不碰共享测试库。"""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "app" / "seed" / "foods.csv"
CATEGORIES = {"主食", "菜肴", "肉蛋", "蔬果", "奶豆", "油脂", "零食饮料", "调味", "其他"}


def _rows() -> list[dict]:
    with SEED.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "")).lower()


# ---------- 名单本身 ----------

def test_seed_list_is_well_formed():
    rows = _rows()
    assert 500 <= len(rows) <= 700
    names: dict[str, str] = {}
    for r in rows:
        assert r["分类"] in CATEGORIES, r["名称"]
        assert r["生熟"] in ("", "生", "熟"), r["名称"]
        for n in [r["名称"]] + [a for a in r["别名"].split("|") if a]:
            key = _norm(n)
            assert key not in names or names[key] == r["名称"], f"重名：{n}（{names.get(key)} / {r['名称']}）"
            names[key] = r["名称"]
        for part in filter(None, r["常用份量"].split("|")):
            assert re.fullmatch(r".+=\d+(\.\d+)?", part), (r["名称"], part)
        if r["饮水比例"]:
            assert 1 <= float(r["饮水比例"]) <= 100, r["名称"]


def test_seed_energy_matches_macros():
    """热量和三大营养素对得上（4/9/4，膳食纤维按 2）；酒精饮料的热量主要来自酒精，不比较。"""
    for r in _rows():
        kcal = float(r["热量"])
        est = 4 * float(r["蛋白质"]) + 9 * float(r["脂肪"]) + 4 * float(r["碳水"]) - 2 * float(r["膳食纤维"] or 0)
        if "酒" not in r["名称"]:
            assert abs(est - kcal) <= max(12, 0.12 * kcal), f"{r['名称']}：写 {kcal}，按营养素算 {est:.0f}"
        if r["糖"]:
            assert float(r["糖"]) <= float(r["碳水"]) + 0.01, r["名称"]


# ---------- 迁移 ----------

SCRIPT = r"""
import json, sys
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
mode = sys.argv[1]
if mode == "existing":
    command.upgrade(cfg, "0020")
    with get_engine().begin() as c:
        c.execute(text("INSERT INTO foods (id, name, name_norm, state, source, note, kcal, protein, fat, carbs, "
                       "use_count, active, favorite) VALUES (1, '米饭', '米饭', 'cooked', 'manual', '', 120, 2.5, 0.3, 26, 0, 1, 1)"))
        c.execute(text("INSERT INTO foods (id, name, name_norm, state, source, note, kcal, protein, fat, carbs, "
                       "use_count, active, favorite) VALUES (2, '我的西红柿', '我的西红柿', 'na', 'manual', '', 18, 0.9, 0.2, 4, 0, 1, 0)"))
        c.execute(text("INSERT INTO food_aliases (food_id, alias, alias_norm) VALUES (2, '番茄', '番茄')"))
        c.execute(text("INSERT INTO foods (id, name, name_norm, state, source, note, kcal, protein, fat, carbs, "
                       "use_count, active, favorite) VALUES (3, '我的饼', '我的饼', 'na', 'manual', '', 300, 8, 8, 48, 0, 1, 0)"))
        c.execute(text("INSERT INTO food_aliases (food_id, alias, alias_norm) VALUES (3, '芝麻烧饼', '芝麻烧饼')"))
command.upgrade(cfg, "head")
out = {}
with get_engine().connect() as c:
    out["builtin"] = c.execute(text("SELECT count(*) FROM foods WHERE source = 'builtin'")).scalar()
    out["rice"] = [list(r) for r in c.execute(text("SELECT id, source, kcal, favorite FROM foods WHERE name = '米饭'"))]
    out["tomato"] = c.execute(text("SELECT count(*) FROM foods WHERE name = '西红柿'")).scalar()
    out["shaobing"] = c.execute(text("SELECT count(*) FROM foods WHERE name = '烧饼'")).scalar()
    out["cola"] = list(c.execute(text(
        "SELECT kcal, carbs, sugar, sodium_mg, drink_water_pct, category, state FROM foods WHERE name = '可乐'")).one())
    cola_id = c.execute(text("SELECT id FROM foods WHERE name = '可乐'")).scalar()
    out["cola_aliases"] = sorted(r[0] for r in c.execute(text("SELECT alias FROM food_aliases WHERE food_id = :i"), {"i": cola_id}))
    out["cola_portions"] = [list(r) for r in c.execute(text(
        "SELECT label, grams, sort FROM food_portions WHERE food_id = :i ORDER BY sort"), {"i": cola_id})]
    out["rice_raw_state"] = c.execute(text("SELECT state FROM foods WHERE name = '大米'")).scalar()
    out["egg"] = list(c.execute(text("SELECT fiber, sugar, active, favorite FROM foods WHERE name = '鸡蛋'")).one())
    out["dup_names"] = c.execute(text(
        "SELECT count(*) FROM (SELECT name_norm FROM foods GROUP BY name_norm HAVING count(*) > 1)")).scalar()
command.downgrade(cfg, "0020")
with get_engine().connect() as c:
    out["after_down"] = c.execute(text("SELECT count(*) FROM foods WHERE source = 'builtin'")).scalar()
    out["after_down_total"] = c.execute(text("SELECT count(*) FROM foods")).scalar()
print(json.dumps(out, ensure_ascii=False))
"""


def _run(tmp_path, mode: str) -> dict:
    script = tmp_path / "mig.py"
    script.write_text(SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script), mode], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_fresh_install_gets_whole_list(tmp_path):
    out = _run(tmp_path, "fresh")
    assert out["builtin"] == len(_rows())
    assert out["dup_names"] == 0
    assert out["cola"] == [43.0, 10.6, 10.6, 12.0, 90.0, "零食饮料", "na"]
    assert out["cola_aliases"] == ["可口可乐", "百事可乐"]
    assert out["cola_portions"] == [["1 罐", 330.0, 0], ["1 瓶", 500.0, 1]]
    assert out["rice_raw_state"] == "raw"
    assert out["rice"][0][1] == "builtin"
    # 空单元格 = 未知（None），不是 0
    assert out["egg"] == [0.0, 0.2, 1, 0]
    assert out["after_down"] == 0 and out["after_down_total"] == 0


def test_existing_library_wins_on_same_names(tmp_path):
    out = _run(tmp_path, "existing")
    # 用户自己的「米饭」保留，内置的不再加
    assert out["rice"] == [[1, "manual", 120.0, 1]]
    # 内置「西红柿」的别名「番茄」已被用户的食物占用 → 整条跳过
    assert out["tomato"] == 0
    # 内置「烧饼」的别名「芝麻烧饼」已被占用 → 整条跳过
    assert out["shaobing"] == 0
    assert out["builtin"] == len(_rows()) - 3
    assert out["dup_names"] == 0
    # 回退只删内置的，用户自己的 3 条还在
    assert out["after_down"] == 0 and out["after_down_total"] == 3


# ---------- 编辑后来源 ----------

def test_builtin_source_kept_unless_nutrition_changes(client):
    from app.db import new_session
    from app.models import Food
    from app.services import foods as food_service

    assert food_service.SOURCE_LABELS["builtin"] == "内置"
    with new_session() as db:
        food = Food(name="测试内置苹果", name_norm="测试内置苹果", state="na", source="builtin",
                    kcal=53, protein=0.4, fat=0.2, carbs=13.7)
        db.add(food)
        db.commit()
        fid = food.id
    base = {"name": "测试内置苹果", "state": "na", "kcal": "53", "protein": "0.4", "fat": "0.2", "carbs": "13.7",
            "category": "蔬果"}
    try:
        r = client.post(f"/foods/{fid}", data=base)
        assert r.status_code in (200, 303), r.text[:500]
        with new_session() as db:
            assert db.get(Food, fid).source == "builtin"
        r = client.post(f"/foods/{fid}", data={**base, "kcal": "60"})
        assert r.status_code in (200, 303), r.text[:500]
        with new_session() as db:
            assert db.get(Food, fid).source == "manual"
    finally:
        with new_session() as db:
            f = db.get(Food, fid)
            if f:
                db.delete(f)
                db.commit()
