"""动作库：内置动作（含用户的常用动作）、搜索筛选、新建 / 编辑 / 停用 / 删除、AI 新建、迁移 0011。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import new_session
from app.llm import tasks as llm_tasks
from app.llm.client import LLMError, strict_json_schema
from app.llm.schemas import MovementSuggestion
from app.models import Movement
from app.services import movements as mv
from app.settings_store import LLMSettings

ROOT = Path(__file__).resolve().parent.parent
SEED = json.loads((ROOT / "app" / "seed" / "movements.json").read_text(encoding="utf-8"))
# 用户在 openGym 里录过的动作（2026-10 至 11 月的训练历史）；「（每手）」是当时写在名字里的说明
USER_MOVEMENTS = ["器械哈克深蹲", "俯卧腿弯举", "坐姿腿屈伸", "坐姿髋外展", "坐姿髋内收", "高位下拉", "坐姿绳索划船",
                  "器械胸托划船", "坐姿器械反向飞鸟", "绳索面拉", "哑铃二头弯举", "EZ杆牧师椅弯举", "坐姿器械推胸",
                  "哑铃平板卧推", "坐姿器械夹胸", "坐姿哑铃推举", "哑铃侧平举", "绳索三头下压", "绳索过顶臂屈伸",
                  "坐姿器械卷腹", "悬垂屈膝举腿", "仰卧卷腹", "单臂哑铃划船"]
# 用户原来的叫法（openGym 导入用的 CSV 里的名称）→ 现在的正式名称；原来的叫法都在别名里
USER_OLD_NAMES = {"45°哈克深蹲": "器械哈克深蹲", "腿弯举": "俯卧腿弯举", "腿屈伸": "坐姿腿屈伸", "髋外展": "坐姿髋外展",
                  "髋内收": "坐姿髋内收", "坐姿划船": "坐姿绳索划船", "胸托划船": "器械胸托划船",
                  "蝴蝶机反向飞鸟": "坐姿器械反向飞鸟", "哑铃弯举": "哑铃二头弯举", "牧师椅弯举": "EZ杆牧师椅弯举",
                  "器械推胸": "坐姿器械推胸", "哑铃推胸": "哑铃平板卧推", "蝴蝶机夹胸": "坐姿器械夹胸",
                  "哑铃肩推": "坐姿哑铃推举", "坐姿腹肌机": "坐姿器械卷腹", "躺姿卷腹": "仰卧卷腹"}
PREFIX = "测试动作"


def _by_name(name: str) -> Movement | None:
    with new_session() as db:
        return db.scalars(select(Movement).where(Movement.name == name)).first()


@pytest.fixture(autouse=True)
def _cleanup(client):
    yield
    with new_session() as db:
        for m in db.scalars(select(Movement).where(Movement.name.like(PREFIX + "%"))):
            db.delete(m)
        db.commit()


# ---------- 内置清单 ----------

def test_seed_file_is_consistent():
    fields = SEED["fields"]
    rows = [dict(zip(fields, r)) for r in SEED["movements"]]
    assert len(rows) >= 200
    assert len({r["key"] for r in rows}) == len(rows)
    names = [r["name"] for r in rows]
    assert len(set(names)) == len(names)
    aliases = [a for r in rows for a in r["aliases"].split("|") if a]
    assert len(set(aliases)) == len(aliases) and not set(aliases) & set(names)
    for r in rows:
        data = mv.MovementData(name=r["name"], body_part=r["body_part"], equipment=r["equipment"],
                               log_type=r["log_type"], intensity=r["intensity"], met=r["met"])
        data.validate()                                   # 每一条都符合表单的规则
        assert (r["log_type"] == "cardio") == (r["intensity"] == "cardio") == (r["met"] is not None), r["name"]


def test_user_movements_are_builtin_and_favorite(client):
    with new_session() as db:
        for name in USER_MOVEMENTS:
            m = db.scalars(select(Movement).where(Movement.name == name)).one()
            assert m.source == "builtin" and m.favorite and m.active, name
        assert db.scalars(select(Movement).where(Movement.name == "哑铃平板卧推")).one().per_side is True
        assert db.scalars(select(Movement).where(Movement.name == "坐姿器械推胸")).one().per_side is False
        # 当时的写法都能搜到
        found = {q: [m.name for m in mv.search_movements(db, q)] for q in ("髋外展", "哑铃推胸（每手）", "胸托划船（额外挂片）")}
    assert found["髋外展"][0] == "坐姿髋外展"
    # 用户在 openGym 动作库里对应的叫法（2026-11-17 用户确认）
    with new_session() as db:
        pairs = {**USER_OLD_NAMES, "哑铃卧推": "哑铃平板卧推", "滑车哈克深蹲": "器械哈克深蹲",
                 "杠杆俯卧腿弯举": "俯卧腿弯举", "杠杆坐姿腿屈伸V.2": "坐姿腿屈伸", "杠杆坐姿卷腹": "坐姿器械卷腹",
                 "坐姿卷腹": "坐姿器械卷腹"}
        for query, name in pairs.items():
            assert name in [m.name for m in mv.search_movements(db, query)], query
    assert "哑铃平板卧推" in found["哑铃推胸（每手）"] and "器械胸托划船" in found["胸托划船（额外挂片）"]


def test_page_lists_favorites_first_and_filters(client):
    html = client.get("/movements").text
    assert "动作库" in html and "AI 新建" in html
    first_rows = html.split("<tbody>")[1].split("</tr>")[:23]
    assert all("★" in row for row in first_rows)               # 收藏的（常用动作）排在最前
    assert "Sled Hack Squat" in html                           # 英文名显示在名称下面

    legs = client.get("/movements/table", params={"body_part": "腿", "equipment": "器械"}).text
    assert "45°腿举" in legs and "杠铃颈后深蹲" not in legs and "哑铃平板卧推" not in legs
    english = client.get("/movements/table", params={"q": "bench press"}).text
    assert "杠铃平板卧推" in english and "哑铃平板卧推" in english
    alias = client.get("/movements/table", params={"q": "深蹲"}).text
    assert "杠铃颈后深蹲" in alias and "哑铃高脚杯深蹲" in alias
    missing = client.get("/movements/table", params={"q": "不存在的动作xyz"}).text
    assert "让 AI 新建「不存在的动作xyz」" in missing
    cardio = client.get("/movements/table", params={"log_type": "cardio"}).text
    assert "跑步机快走" in cardio and "MET 4.3" in cardio
    home = client.get("/").text                                   # 动作库不在侧边栏，在运动的文件夹标签里
    assert 'href="/movements"' not in home.split('class="sidenav"')[1].split("</nav>")[0]
    assert 'class="folder-tab" href="/movements"' in client.get("/exercise").text


# ---------- 新建、编辑、停用、删除 ----------

def _form(name, **kw):
    return {"name": name, "body_part": "腿", "equipment": "器械", "log_type": "weight_reps",
            "intensity": "compound", **kw}


def test_create_numbering_edit_and_delete(client):
    resp = client.post("/movements", follow_redirects=True, data=_form(PREFIX + "腿举", aliases="倒蹬测试", name_en="Test Press"))
    assert resp.status_code == 200 and "已添加到动作库" in resp.text
    m = _by_name(PREFIX + "腿举")
    assert m.source == "custom" and m.alias_text == "倒蹬测试" and m.name_en == "Test Press"

    again = client.post("/movements", follow_redirects=True, data=_form(PREFIX + " 腿举"))
    assert f"这个存为「{PREFIX}腿举 2」" in again.text
    second = _by_name(PREFIX + "腿举 2")

    clash = client.post(f"/movements/{second.id}", follow_redirects=True, data=_form(PREFIX + "腿举"))
    assert "动作库里已有" in clash.text
    saved = client.post(f"/movements/{second.id}", follow_redirects=True, data=_form(PREFIX + "腿举B", per_side="1"))
    assert "已保存" in saved.text and _by_name(PREFIX + "腿举B").per_side is True

    off = client.post(f"/movements/{m.id}/active", follow_redirects=True, data={"active": "0"})
    assert "已停用" in off.text and _by_name(PREFIX + "腿举").active is False
    assert PREFIX + "腿举<" not in client.get("/movements/table", params={"q": PREFIX}).text
    # 新建和停用的同名：新的用这个名字，旧的改名为"（旧）"
    client.post("/movements", follow_redirects=True, data=_form(PREFIX + "腿举"))
    assert _by_name(PREFIX + "腿举（旧）") is not None and _by_name(PREFIX + "腿举").active

    deleted = client.post(f"/movements/{second.id}/delete", follow_redirects=True)
    assert "已删除" in deleted.text and _by_name(PREFIX + "腿举B") is None


def test_builtin_movement_can_only_be_deactivated(client):
    m = _by_name("哑铃平板卧推")
    page = client.get(f"/movements/{m.id}").text
    assert "删除这个动作" not in page and "停用这个动作" in page
    resp = client.post(f"/movements/{m.id}/delete", follow_redirects=True)
    assert "内置动作不能删除" in resp.text and _by_name("哑铃平板卧推") is not None


def test_used_movement_cannot_be_deleted(client):
    from datetime import date as _date
    from app.models import Exercise, WorkoutEntry

    client.post("/movements", follow_redirects=True, data=_form(PREFIX + "用过的"))
    ex_id = None
    with new_session() as db:
        m = db.scalars(select(Movement).where(Movement.name == PREFIX + "用过的")).one()
        ex = Exercise(local_date=_date(2025, 4, 1), source="workout", name="测试训练", kcal=100.0)
        ex.entries.append(WorkoutEntry(movement_id=m.id, sort=0, movement_name=m.name, log_type=m.log_type,
                                       intensity=m.intensity, per_side=m.per_side))
        db.add(ex)
        db.commit()
        movement_id, ex_id = m.id, ex.id
    try:
        page = client.get(f"/movements/{movement_id}").text
        assert "删除这个动作" not in page and "停用这个动作" in page
        resp = client.post(f"/movements/{movement_id}/delete", follow_redirects=True)
        assert "不能删除" in resp.text and _by_name(PREFIX + "用过的") is not None
    finally:
        if ex_id is not None:
            with new_session() as db:
                row = db.get(Exercise, ex_id)
                if row:
                    db.delete(row)
                    db.commit()


def test_validation(client):
    assert "请选择部位" in client.post("/movements", follow_redirects=True, data=_form(PREFIX + "x", body_part="")).text
    assert "有氧动作请填写 MET" in client.post("/movements", follow_redirects=True, data=_form(
        PREFIX + "x", log_type="cardio", intensity="cardio")).text
    assert "记录方式也要选「有氧」" in client.post("/movements", follow_redirects=True, data=_form(PREFIX + "x", intensity="cardio", met="5")).text
    assert "MET不能大于" in client.post("/movements", follow_redirects=True, data=_form(PREFIX + "x", met="30")).text
    resp = client.post("/movements", follow_redirects=True, data=_form(PREFIX + "x", body_part=""))
    assert f'value="{PREFIX}x"' in resp.text                   # 出错时保留输入
    assert _by_name(PREFIX + "x") is None


def test_bulk_and_favorite(client):
    for i in (1, 2):
        client.post("/movements", follow_redirects=True, data=_form(f"{PREFIX}批量{i}"))
    ids = [_by_name(f"{PREFIX}批量{i}").id for i in (1, 2)]
    resp = client.post("/movements/bulk", follow_redirects=True, data={"ids": ids, "action": "body_part", "body_part": "臀", "back": "/movements"})
    assert "已设部位 2 个动作" in resp.text and _by_name(PREFIX + "批量1").body_part == "臀"
    star = client.post(f"/movements/{ids[0]}/favorite")
    assert "★" in star.text and _by_name(PREFIX + "批量1").favorite


# ---------- AI 新建 ----------

@pytest.fixture
def llm_on(client):
    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="m"))
    yield
    with new_session() as db:
        settings_store.save(db, LLMSettings())


def test_suggestion_schema_is_strict_compatible():
    schema = strict_json_schema(MovementSuggestion)
    assert set(schema["required"]) == set(schema["properties"]) and schema["additionalProperties"] is False


def test_ai_new_prefills_form_without_saving(client, llm_on, monkeypatch):
    calls = []

    def fake(settings, *, purpose, system, user, schema, client=None, on_mode_resolved=None):
        calls.append((purpose, user))
        return MovementSuggestion(
            name=PREFIX + "史密斯臀推", name_en="Smith Machine Hip Thrust", aliases=["史密斯臀桥"], body_part="臀",
            equipment="史密斯", log_type="weight_reps", intensity="compound", per_side=False, met=None,
            basis="臀推的史密斯版本，多关节动作。", confidence="high")

    monkeypatch.setattr(llm_tasks, "complete_json", fake)
    resp = client.post("/movements/ai", data={"name": PREFIX + "史密斯臀推"})
    assert calls == [("suggest_movement", PREFIX + "史密斯臀推")]
    html = resp.text
    assert "AI 已填好下面的表单，尚未保存" in html and 'value="Smith Machine Hip Thrust"' in html
    assert '<option value="臀" selected>' in html and '<option value="史密斯" selected>' in html
    assert 'name="ai_suggested" value="1"' in html
    assert _by_name(PREFIX + "史密斯臀推") is None               # 还没保存

    saved = client.post("/movements", follow_redirects=True, data=_form(PREFIX + "史密斯臀推", body_part="臀", equipment="史密斯",
                                                 aliases="史密斯臀桥", ai_suggested="1"))
    assert "已添加到动作库" in saved.text
    m = _by_name(PREFIX + "史密斯臀推")
    assert m.source == "ai" and m.alias_text == "史密斯臀桥"
    assert "AI 建议" in client.get("/movements/table", params={"q": PREFIX}).text


def test_ai_new_keeps_original_name_as_alias_and_handles_failure(client, llm_on, monkeypatch):
    def renamed(settings, **kw):
        return MovementSuggestion(
            name=PREFIX + "杠铃硬拉", name_en="Deadlift", aliases=[], body_part="背", equipment="杠铃",
            log_type="weight_reps", intensity="major", per_side=False, met=3.0, basis="b", confidence="low")

    monkeypatch.setattr(llm_tasks, "complete_json", renamed)
    html = client.post("/movements/ai", data={"name": PREFIX + "拉"}).text
    assert f'name="aliases" value="{PREFIX}拉"' in html and "AI 不太确定" in html
    assert 'name="met" value=""' in html                       # 不是有氧时忽略 AI 给的 MET

    def broken(settings, **kw):
        raise LLMError("连接超时")

    monkeypatch.setattr(llm_tasks, "complete_json", broken)
    failed = client.post("/movements/ai", data={"name": PREFIX + "拉"}).text
    assert "AI 填写失败：连接超时" in failed and f'value="{PREFIX}拉"' in failed


def test_ai_new_requires_llm(client):
    with new_session() as db:
        settings_store.save(db, LLMSettings())
    html = client.post("/movements/ai", data={"name": PREFIX + "某动作"}).text
    assert "AI 填写失败" in html and "尚未配置 AI 模型" in html


# ---------- 迁移 ----------

MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0010")
with get_engine().begin() as c:
    c.execute(text("INSERT INTO exercises (local_date, source, origin, name, kcal, method, is_estimate, breakdown_json, "
                   "prs_json) VALUES ('2026-10-26', 'manual', '', '快走', 200, 'met', 1, '{}', '[]')"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    print(c.execute(text("SELECT count(*) FROM movements WHERE source = 'builtin'")).scalar())
    print(c.execute(text("SELECT count(*) FROM movements WHERE favorite = 1")).scalar())
    print(c.execute(text("SELECT m.name FROM movement_aliases a JOIN movements m ON m.id = a.movement_id "
                         "WHERE a.alias = '髋外展'")).scalar())
    print(c.execute(text("SELECT count(*) FROM exercises")).scalar())
"""


def test_migration_0011(tmp_path):
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    lines = proc.stdout.strip().splitlines()[-4:]
    assert lines == [str(len(SEED["movements"])), str(len(USER_MOVEMENTS)), "坐姿髋外展", "1"]


MIGRATION_0012_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0011")
with get_engine().begin() as c:
    # 模拟按旧清单部署过 0011：内置动作还是原名称；其中一个被用户自己改过名，另一个被收藏、停用
    c.execute(text("UPDATE movements SET name = '哑铃推胸', name_norm = '哑铃推胸', favorite = 1 WHERE builtin_key = 'u14'"))
    c.execute(text("DELETE FROM movement_aliases WHERE alias = '哑铃推胸'"))
    c.execute(text("UPDATE movements SET name = '我的腿举', name_norm = '我的腿举' WHERE builtin_key = 'l10'"))
    c.execute(text("UPDATE movements SET name = '杠铃深蹲', name_norm = '杠铃深蹲', active = 0 WHERE builtin_key = 'l01'"))
    c.execute(text("DELETE FROM movement_aliases WHERE alias = '杠铃深蹲'"))
    # 最早一版清单：l14 叫"俯卧腿弯举"，u02 叫"腿弯举"且没有后来补的别名、英文名不准
    c.execute(text("UPDATE movements SET name = '俯卧腿弯举', name_norm = '俯卧腿弯举', name_en = 'Lying Leg Curl' WHERE builtin_key = 'l14'"))
    c.execute(text("UPDATE movements SET name = '腿弯举', name_norm = '腿弯举', name_en = 'Seated Leg Curl' WHERE builtin_key = 'u02'"))
    c.execute(text("DELETE FROM movement_aliases WHERE movement_id = (SELECT id FROM movements WHERE builtin_key = 'u02')"))
    c.execute(text("INSERT INTO movement_aliases (movement_id, alias, alias_norm) "
                   "SELECT id, '坐姿腿弯举', '坐姿腿弯举' FROM movements WHERE builtin_key = 'u02'"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    for key in ("u14", "l10", "l01", "l14", "u02"):
        row = c.execute(text("SELECT id, name, favorite, active FROM movements WHERE builtin_key = :k"), {"k": key}).one()
        aliases = sorted(r[0] for r in c.execute(text("SELECT alias FROM movement_aliases WHERE movement_id = :i"), {"i": row.id}))
        en = c.execute(text("SELECT name_en FROM movements WHERE id = :i"), {"i": row.id}).scalar()
        print(row.name, row.favorite, row.active, "|".join(aliases), en)
"""


def test_migration_0012_renames_old_builtin_names(tmp_path):
    script = tmp_path / "mig12.py"
    script.write_text(MIGRATION_0012_SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    lines = proc.stdout.strip().splitlines()[-5:]
    assert lines[0] == "哑铃平板卧推 1 1 哑铃卧推|哑铃推胸|哑铃推胸（每手） Dumbbell Bench Press"   # 原名进别名，收藏不变
    assert lines[1].startswith("我的腿举 0 1")                                  # 用户改过名的不动
    assert lines[2] == "杠铃颈后深蹲 0 0 后蹲|杠铃深蹲|深蹲|颈后深蹲 Barbell Back Squat"   # 停用的也改名，仍停用
    assert lines[3] == "坐姿腿弯举 0 1  Seated Leg Curl"                        # 不把另一个动作的名称留作别名
    assert lines[4] == "俯卧腿弯举 1 1 杠杆俯卧腿弯举|腿弯举 Lever Lying Leg Curl"       # 补上了别名和英文名

