"""训练日模板：新建、编辑、重名、导入到记录训练页、存为训练日、按历史预建、迁移 0014。"""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from app.timeutil import md_text
from app.db import new_session
from app.models import Exercise, Movement, TrainingDay, Weight, WorkoutEntry, WorkoutSet
from app.services import training_days as td
from app.services import workouts as ws

ROOT = Path(__file__).resolve().parent.parent


def _mid(name: str) -> int:
    with new_session() as db:
        return db.scalars(select(Movement.id).where(Movement.name == name)).one()


@pytest.fixture(autouse=True)
def _clean(client):
    with new_session() as db:
        db.merge(Weight(local_date=date(2024, 5, 1), weight_kg=80.0, source="manual"))
        db.commit()
    yield
    with new_session() as db:
        for d in db.scalars(select(TrainingDay)):
            db.delete(d)
        for e in db.scalars(select(Exercise).where(Exercise.local_date.between(date(2024, 5, 1), date(2024, 5, 31)))):
            db.delete(e)
        db.query(Weight).filter(Weight.local_date == date(2024, 5, 1)).delete()
        db.commit()


def _workout(day: date, name: str, movements: list[str]) -> int:
    with new_session() as db:
        ex = Exercise(local_date=day, source="workout", origin="", name=name, kcal=100.0)
        for i, m in enumerate(movements):
            mov = db.scalars(select(Movement).where(Movement.name == m)).one()
            ex.entries.append(WorkoutEntry(movement_id=mov.id, sort=i, movement_name=m, log_type=mov.log_type,
                                           intensity=mov.intensity, sets=[WorkoutSet(sort=0, weight_kg=20, reps=10)]))
        db.add(ex)
        db.commit()
        return ex.id


def test_create_edit_and_duplicate_names(client):
    bench, fly = _mid("哑铃平板卧推"), _mid("坐姿器械夹胸")
    resp = client.post("/exercise/days", data={"name": "胸部日", "note": "周一", "movement": [str(fly), str(bench), str(fly)]})
    assert resp.status_code == 303 and "/exercise/days" in resp.headers["location"]
    with new_session() as db:
        day = db.scalars(select(TrainingDay).where(TrainingDay.name == "胸部日")).one()
        assert [i.movement_id for i in day.items] == [fly, bench]          # 顺序保留，重复去掉
        day_id = day.id
    # 重名：新建自动加序号，编辑报错
    client.post("/exercise/days", data={"name": "胸部日", "movement": [str(bench)]})
    with new_session() as db:
        assert db.scalars(select(TrainingDay.name).order_by(TrainingDay.id)).all() == ["胸部日", "胸部日 2"]
        other = db.scalars(select(TrainingDay).where(TrainingDay.name == "胸部日 2")).one().id
    resp = client.post(f"/exercise/days/{other}", data={"name": "胸部日", "movement": [str(bench)]})
    assert resp.status_code == 200 and "已有训练日「胸部日」" in resp.text
    # 没有动作不能保存
    resp = client.post("/exercise/days", data={"name": "空的"})
    assert "请至少添加一个动作" in resp.text
    # 编辑：调换顺序
    client.post(f"/exercise/days/{day_id}", data={"name": "推日", "movement": [str(bench), str(fly)]})
    page = client.get("/exercise/days").text
    assert "推日" in page and "开始训练" in page
    with new_session() as db:
        assert [i.movement_id for i in db.get(TrainingDay, day_id).items] == [bench, fly]
    # 调整顺序、删除
    client.post(f"/exercise/days/{other}/move", data={"dir": "up"})
    with new_session() as db:
        assert [d.id for d in td.all_days(db)] == [other, day_id]
    client.post(f"/exercise/days/{other}/delete")
    with new_session() as db:
        assert db.get(TrainingDay, other) is None


def test_editor_pages(client):
    assert "新建训练日" in client.get("/exercise/days/new").text
    picker = client.get("/exercise/workout/pick", params={"q": "哑铃平板卧推", "mode": "day"}).text
    assert "/exercise/days/item?movement_id=" in picker
    item = client.get("/exercise/days/item", params={"movement_id": _mid("哑铃平板卧推")}).text
    assert 'name="movement"' in item and "哑铃平板卧推" in item
    assert "训练日" in client.get("/exercise").text


def test_import_into_workout(client):
    bench, fly, crunch = _mid("哑铃平板卧推"), _mid("坐姿器械夹胸"), _mid("仰卧卷腹")
    _workout(date(2024, 5, 3), "胸部训练", ["哑铃平板卧推"])
    with new_session() as db:
        day = td.create_day(db, td.DayData(name="胸部日", movement_ids=[bench, fly, crunch]))
        db.get(Movement, crunch).active = False
        db.commit()
        day_id = day.id
    try:
        page = client.get(f"/exercise/workout/new?day={day_id}&date=2024-05-10").text
        assert "已导入「胸部日」的 2 个动作" in page and "「仰卧卷腹」已停用" in page
        assert 'value="胸部训练"' in page                         # 名称按训练日填好
        assert f"上次 {md_text(date(2024, 5, 3))}：20kg×10" in page                         # 各组带入上次
        # 记录训练页上点训练日：已在表单里的动作跳过
        frag = client.get("/exercise/workout/template", params={"id": day_id, "entry": "e1", "e1_movement": str(bench)}).text
        assert frag.count('class="workout-entry') == 1 and "坐姿器械夹胸" in frag
        assert "「哑铃平板卧推」已在本次训练里" in frag and 'data-workout-name="胸部训练"' in frag
        assert "从训练日导入" in client.get("/exercise/workout/new").text
    finally:
        with new_session() as db:
            db.get(Movement, crunch).active = True
            db.commit()


def test_save_workout_as_training_day(client):
    ex_id = _workout(date(2024, 5, 6), "背部训练", ["高位下拉", "坐姿绳索划船"])
    resp = client.post(f"/exercise/days/from-workout/{ex_id}")
    assert resp.status_code == 303 and "/exercise/days/" in resp.headers["location"]
    with new_session() as db:
        day = db.scalars(select(TrainingDay)).one()
        assert day.name == "背部日" and [i.movement.name for i in day.items] == ["高位下拉", "坐姿绳索划船"]
    detail = client.get("/exercise?month=2024-05&day=2024-05-06").text
    assert f"/exercise/days/from-workout/{ex_id}" in detail


def test_seed_from_history(client):
    _workout(date(2024, 5, 2), "腿部训练", ["器械哈克深蹲"])
    _workout(date(2024, 5, 9), "腿部训练", ["器械哈克深蹲", "俯卧腿弯举"])
    _workout(date(2024, 5, 4), "胸部训练", ["哑铃平板卧推"])            # 只有一次，不建
    with new_session() as db:
        created = td.seed_from_history(db)
        assert [(d.name, [i.movement.name for i in d.items]) for d in created] == [("腿部日", ["器械哈克深蹲", "俯卧腿弯举"])]
        assert td.seed_from_history(db) == []                              # 已有训练日时不再建
        assert td.last_used(db, created[0]) == md_text(date(2024, 5, 9))


def test_deleting_movement_removes_it_from_days(client):
    resp = client.post("/movements", data={"name": "临时动作X", "body_part": "胸", "equipment": "哑铃",
                                           "log_type": "weight_reps", "intensity": "isolation"})
    assert resp.status_code == 303
    temp, bench = _mid("临时动作X"), _mid("哑铃平板卧推")
    with new_session() as db:
        day_id = td.create_day(db, td.DayData(name="测试日", movement_ids=[temp, bench])).id
    client.post(f"/movements/{temp}/delete")
    with new_session() as db:
        assert db.get(Movement, temp) is None
        assert [i.movement_id for i in db.get(TrainingDay, day_id).items] == [bench]


def test_workout_name_for_day():
    assert ws.workout_name_for_day("胸部日") == "胸部训练"
    assert ws.workout_name_for_day("上肢 A") == "上肢 A"
    assert td.day_name_for("背部训练") == "背部日"


MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0013")
with get_engine().begin() as c:
    for i, (day, name) in enumerate([("2026-11-01", "腿部训练"), ("2026-11-05", "腿部训练"), ("2026-11-03", "胸部训练"),
                                      ("2026-11-06", "胸部训练"), ("2026-11-04", "胸、肩训练")], start=1):
        c.execute(text("INSERT INTO exercises (id, local_date, source, origin, name, kcal, method, is_estimate, "
                       "breakdown_json, prs_json) VALUES (:i, :d, 'workout', '', :n, 300, 'met', 1, '{}', '[]')"),
                  {"i": i, "d": day, "n": name})
    def entry(ex, key, sort):
        c.execute(text("INSERT INTO workout_entries (exercise_id, movement_id, sort, movement_name, log_type, intensity, "
                       "per_side, note) SELECT :x, id, :s, name, log_type, intensity, 0, '' FROM movements "
                       "WHERE builtin_key = :k"), {"x": ex, "k": key, "s": sort})
    entry(2, "u03", 1); entry(2, "u01", 0); entry(1, "u02", 0)
    entry(4, "u14", 0); entry(4, "u15", 1); entry(5, "u13", 0)
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    for row in c.execute(text("SELECT d.name, group_concat(m.builtin_key, ',') FROM training_days d "
                              "JOIN (SELECT * FROM training_day_items ORDER BY sort) i ON i.training_day_id = d.id "
                              "JOIN movements m ON m.id = i.movement_id GROUP BY d.id ORDER BY d.sort")):
        print(row[0], row[1])
    print(c.execute(text("SELECT count(*) FROM workout_entries")).scalar())
"""


def test_migration_0014(tmp_path):
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().splitlines()[-3:] == ["胸部日 u14,u15", "腿部日 u01,u03", "6"]


# ---------- 计划组（迁移 0016） ----------

def _form(name: str, items: dict[int, list[tuple[str, str]]]) -> dict:
    """训练日表单：动作 id → [(重量, 次数), ...]。"""
    data: dict = {"name": name, "note": "", "movement": [str(m) for m in items]}
    for m, rows in items.items():
        data[f"k{m}_w"] = [w for w, _ in rows]
        data[f"k{m}_r"] = [r for _, r in rows]
        data[f"k{m}_kind"] = ["work"] * len(rows)
    return data


def test_planned_sets_saved_validated_and_shown(client):
    row, pull = _mid("挂片式器械划船"), _mid("高位下拉")
    resp = client.post("/exercise/days", data=_form("背部日（受伤版）", {row: [("40", "12"), ("40", "10"), ("", "")],
                                                                     pull: [("", "")]}))
    assert resp.status_code == 303
    with new_session() as db:
        day = db.scalars(select(TrainingDay)).one()
        assert [(r["w"], r["r"]) for r in day.items[0].planned] == [("40", "12"), ("40", "10")]   # 空行去掉
        assert day.items[1].planned == []                                                     # 可以不设计划
        assert td.plan_summary(day.items[0]) == "2 组 · 40kg×12、40kg×10"
        day_id = day.id
    page = client.get("/exercise/days").text
    assert "2 组" in page and "未设计划" in page and "40kg×" not in page
    assert f'/exercise/days/{day_id}/copy' in page and "data-day-drag" in page
    assert "往前移" not in page and "往后移" not in page
    edit = client.get(f"/exercise/days/{day_id}").text
    assert 'name="k%d_w" value="40"' % row in edit and "导入时用这里的计划" in edit
    bad = client.post(f"/exercise/days/{day_id}", data=_form("背部日（受伤版）", {row: [("40", "")]}))
    assert "「挂片式器械划船」第 1 组的次数" in bad.text
    with new_session() as db:
        assert len(db.get(TrainingDay, day_id).items) == 2                                    # 出错时不改


def test_import_prefers_last_record_then_plan(client):
    row, pull = _mid("挂片式器械划船"), _mid("高位下拉")
    _workout(date(2024, 5, 3), "背部训练", ["高位下拉"])
    with new_session() as db:
        never = db.scalars(select(WorkoutEntry).where(WorkoutEntry.movement_id == row)).first() is None
        day = td.create_day(db, td.DayData(name="背部日", movement_ids=[pull, row], sets={
            pull: [{"w": "50", "r": "8", "kind": "work"}], row: [{"w": "40", "r": "12", "kind": "work"}] * 3}))
        day_id = day.id
    page = client.get(f"/exercise/workout/new?day={day_id}&date=2024-05-10").text
    assert 'name="' in page and f"上次 {md_text(date(2024, 5, 3))}：20kg×10" in page                                  # 有记录：用上次，不用计划
    if never:
        assert "按训练日计划：40kg×12、40kg×12、40kg×12" in page and "entry-missing" not in page


def test_day_item_and_save_as_day_copy_sets(client):
    ex_id = _workout(date(2024, 5, 6), "背部训练", ["高位下拉", "坐姿绳索划船"])
    frag = client.get("/exercise/days/item", params={"movement_id": _mid("高位下拉")}).text
    assert 'value="20"' in frag and "data-fill-last" in frag and "上次" in frag            # 新加的动作按上次填好
    client.post(f"/exercise/days/from-workout/{ex_id}")
    with new_session() as db:
        day = db.scalars(select(TrainingDay)).one()
        assert [[(r["w"], r["r"]) for r in i.planned] for i in day.items] == [[("20", "10")], [("20", "10")]]


def test_pick_search_order_and_more(client):
    page = client.get("/exercise/workout/pick", params={"q": "划船"}).text
    assert "挂片式器械划船" in page                                    # 以前只列 12 个，这个排不到
    from app.services import movements as mv
    with new_session() as db:
        names = [m.name for m in mv.search_movements(db, "器械划船")]
        assert names[0] in ("坐姿器械划船", "挂片式器械划船")
        assert mv.search_movements(db, "坐姿器械划船")[0].name == "坐姿器械划船"
    every = client.get("/exercise/workout/pick", params={"q": ""}).text
    assert "还有" in every and "继续输入缩小范围" in every


MIGRATION_0016 = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0015")
with get_engine().begin() as c:
    mid = lambda k: c.execute(text("SELECT id FROM movements WHERE builtin_key = :k"), {"k": k}).scalar()
    for i, day in [(1, "2026-11-01"), (2, "2026-11-05")]:
        c.execute(text("INSERT INTO exercises (id, local_date, source, origin, name, kcal, method, is_estimate, "
                       "breakdown_json, prs_json) VALUES (:i, :d, 'workout', '', '背部训练', 300, 'met', 1, '{}', '[]')"),
                  {"i": i, "d": day})
    def entry(eid, ex, key, sets):
        c.execute(text("INSERT INTO workout_entries (id, exercise_id, movement_id, sort, movement_name, log_type, "
                       "intensity, per_side, note) VALUES (:e, :x, :m, 0, 'x', 'weight_reps', 'compound', 0, '')"),
                  {"e": eid, "x": ex, "m": mid(key)})
        for n, (w, r, warm) in enumerate(sets):
            c.execute(text("INSERT INTO workout_sets (entry_id, sort, weight_kg, reps, warmup) VALUES (:e, :n, :w, :r, :h)"),
                      {"e": eid, "n": n, "w": w, "r": r, "h": warm})
    entry(1, 1, "u01", [(30, 10, 0)])
    entry(2, 2, "u01", [(20, 12, 1), (42.5, 8, 0)])                 # 最近一次
    c.execute(text("INSERT INTO training_days (id, name, name_norm, note, sort) VALUES (1, '背部日', '背部日', '', 1)"))
    c.execute(text("INSERT INTO training_day_items (training_day_id, movement_id, sort) VALUES (1, :a, 0), (1, :b, 1)"),
              {"a": mid("u01"), "b": mid("u02")})
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    for row in c.execute(text("SELECT sets_json FROM training_day_items ORDER BY sort")):
        print(row[0])
"""


def test_migration_0016(tmp_path):
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_0016, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    import json
    first, second = (json.loads(line) for line in proc.stdout.strip().splitlines()[-2:])
    assert [(r["w"], r["r"], r["kind"]) for r in first] == [("20", "12", "warmup"), ("42.5", "8", "work")]
    assert second == []                                             # 没练过的动作留空


def test_reorder_days_and_validation(client):
    bench, pull, squat = _mid("哑铃平板卧推"), _mid("高位下拉"), _mid("器械哈克深蹲")
    with new_session() as db:
        a = td.create_day(db, td.DayData(name="胸部日", movement_ids=[bench]))
        b = td.create_day(db, td.DayData(name="背部日", movement_ids=[pull]))
        c = td.create_day(db, td.DayData(name="腿部日", movement_ids=[squat]))
        ids = [a.id, b.id, c.id]

    # 正常重排（表单提交 303，fetch 提交 204）
    resp = client.post("/exercise/days/reorder", data={"ids": [str(ids[2]), str(ids[0]), str(ids[1])]},
                       follow_redirects=False)
    assert resp.status_code == 303
    with new_session() as db:
        assert [d.id for d in td.all_days(db)] == [ids[2], ids[0], ids[1]]
        assert [d.sort for d in td.all_days(db)] == [1, 2, 3]

    resp_fetch = client.post("/exercise/days/reorder", headers={"X-Requested-With": "fetch"},
                             data={"ids": [str(ids[1]), str(ids[2]), str(ids[0])]})
    assert resp_fetch.status_code == 204
    with new_session() as db:
        assert [d.id for d in td.all_days(db)] == [ids[1], ids[2], ids[0]]

    # 少给 / 多给 / 重复 / 非法 id → 400 且不改顺序
    expected = [ids[1], ids[2], ids[0]]
    for bad_ids in (
        [str(ids[1]), str(ids[2])],                                   # 少给
        [str(ids[1]), str(ids[2]), str(ids[0]), "999999"],            # 多给
        [str(ids[1]), str(ids[1]), str(ids[0])],                      # 重复
        [str(ids[1]), "abc", str(ids[0])],                            # 非数字
    ):
        bad = client.post("/exercise/days/reorder", data={"ids": bad_ids})
        assert bad.status_code == 400
        with new_session() as db:
            assert [d.id for d in td.all_days(db)] == expected


def test_copy_day_and_unique_name(client):
    bench, fly, squat = _mid("哑铃平板卧推"), _mid("坐姿器械夹胸"), _mid("器械哈克深蹲")
    sets_plan = {
        bench: [{"w": "30", "r": "10", "kind": "work"}, {"w": "32.5", "r": "8", "kind": "work"}],
        fly: [{"w": "45", "r": "12", "kind": "work"}],
    }
    with new_session() as db:
        chest = td.create_day(db, td.DayData(name="胸部日", note="周一主练", movement_ids=[bench, fly], sets=sets_plan))
        leg = td.create_day(db, td.DayData(name="腿部日", movement_ids=[squat]))
        chest_id, leg_id = chest.id, leg.id
        orig_json = [i.sets_json for i in chest.items]

    # 复制胸部日：跳到新编辑页并带提示
    resp = client.post(f"/exercise/days/{chest_id}/copy", follow_redirects=False)
    assert resp.status_code == 303 and "/exercise/days/" in resp.headers["location"]
    edit_page = client.get(resp.headers["location"]).text
    assert "已复制「胸部日」，可以改名和调整动作" in edit_page

    with new_session() as db:
        days = td.all_days(db)
        assert [d.name for d in days] == ["胸部日", "胸部日（副本）", "腿部日"]
        assert [d.sort for d in days] == [1, 2, 3]
        copy1 = days[1]
        assert copy1.note == "周一主练"
        assert [i.movement_id for i in copy1.items] == [bench, fly]
        assert [i.sets_json for i in copy1.items] == orig_json
        assert days[2].id == leg_id

    # 再复制一次原训练日：名称不重复（按 unique_name 加序号），仍排在原训练日后
    resp2 = client.post(f"/exercise/days/{chest_id}/copy", follow_redirects=False)
    assert resp2.status_code == 303
    with new_session() as db:
        days = td.all_days(db)
        assert [d.name for d in days] == ["胸部日", "胸部日（副本） 2", "胸部日（副本）", "腿部日"]
        assert [d.sort for d in days] == [1, 2, 3, 4]
