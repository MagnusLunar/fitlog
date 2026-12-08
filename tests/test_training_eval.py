"""训练评估：页面、趋势图、AI 评估（模拟 LLM）、修改建议的采用 / 忽略、阈值设置、动作肌群、周报里的训练块、迁移 0015。"""

import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import new_session
from app.llm.schemas import TrainingEvaluationOut, TrainingProposal
from app.models import AIReport, Exercise, Movement, TrainingDay, Weight, WorkoutEntry, WorkoutSet
from app.services import progress as progress_service
from app.services import reports as report_service
from app.services import training_ai
from app.services import training_days as td
from app.settings_store import ExerciseSettings, LLMSettings, TrainingEvalSettings
from app.timeutil import md_text, today_local

ROOT = Path(__file__).resolve().parent.parent


def _movement(db, name):
    return db.scalars(select(Movement).where(Movement.name == name)).one()


@pytest.fixture()
def history(client):
    """最近 6 周：卧推每周加重，下拉不变（停滞），另有一次腿。"""
    today = today_local()
    ids = []
    with new_session() as db:
        db.merge(Weight(local_date=today - timedelta(days=60), weight_kg=80.0, source="manual"))
        bench, pulldown, squat = (_movement(db, n) for n in ("哑铃平板卧推", "高位下拉", "器械哈克深蹲"))
        for i in range(6):
            day = today - timedelta(days=7 * (5 - i) + 1)
            ex = Exercise(local_date=day, source="workout", origin="", name="上肢训练", kcal=200.0)
            for sort, (m, w) in enumerate(((bench, 20 + 2.5 * i), (pulldown, 50))):
                ex.entries.append(WorkoutEntry(movement_id=m.id, sort=sort, movement_name=m.name, log_type=m.log_type,
                                               intensity=m.intensity, per_side=m.per_side,
                                               sets=[WorkoutSet(sort=n, weight_kg=w, reps=10) for n in range(3)]))
            db.add(ex)
            db.flush()
            ids.append(ex.id)
        leg = Exercise(local_date=today - timedelta(days=3), source="workout", origin="", name="腿部训练", kcal=200.0)
        leg.entries.append(WorkoutEntry(movement_id=squat.id, sort=0, movement_name=squat.name, log_type=squat.log_type,
                                        intensity=squat.intensity, sets=[WorkoutSet(sort=0, weight_kg=80, reps=10)]))
        db.add(leg)
        db.commit()
        ids.append(leg.id)
    yield ids
    with new_session() as db:
        for i in ids:
            db.delete(db.get(Exercise, i))
        for r in db.scalars(select(AIReport).where(AIReport.kind == "training")):
            db.delete(r)
        for d in db.scalars(select(TrainingDay)):
            db.delete(d)
        db.query(Weight).filter(Weight.local_date == today - timedelta(days=60)).delete()
        settings_store.save(db, ExerciseSettings())
        settings_store.save(db, TrainingEvalSettings())
        settings_store.save(db, LLMSettings())
        db.commit()


def test_evaluation_numbers(history):
    with new_session() as db:
        ev = progress_service.evaluate(db)
    rows = {p.name: p for p in ev.progress}
    assert rows["哑铃平板卧推"].status == "progress" and rows["高位下拉"].status == "plateau"
    assert rows["器械哈克深蹲"].status == "few"
    assert ev.workouts == 7 and ev.work_sets == 37
    chest = next(m for m in ev.muscles if m.muscle == "chest")
    assert sum(chest.weeks) == 18
    assert any(p.movement == "哑铃平板卧推" and p.kind == "e1rm" for p in ev.prs)
    assert ev.balance["push_sets"] == 18 and ev.balance["pull_sets"] == 18
    assert ev.load is not None and "verdict" in ev.load and ev.load["verdict"]


def test_page_and_chart(client, history):
    page = client.get("/exercise/evaluation").text
    for text in ("训练评估", "力量进步", "各肌群每周组数", "近 14 天周均", "哑铃平板卧推", "停滞", "个人纪录", "平衡", "恢复", "生成 AI 评估"):
        assert text in page, text
    assert '<th class="num">近 7 天</th>' not in page
    assert "还没有配置 AI 模型" in page
    with new_session() as db:
        ev = progress_service.evaluate(db)
        ai_in = progress_service.to_ai_input(ev)
        key = str(_movement(db, "高位下拉").id)
    assert ev.load is not None and ev.load["verdict"] in page
    assert ai_in["acwr"]["verdict"] == ev.load["verdict"]
    assert all("ref_best" in m and "recent_avg" in m for m in ai_in["movements"])
    assert "weekly_sets_note" in ai_in
    assert all("recent_14_days_weekly_avg" in m and "last_7_days" not in m for m in ai_in["weekly_sets_by_muscle"])
    chart = client.get("/exercise/evaluation/chart", params={"key": key}).text
    assert "高位下拉" in chart and "e1rm-data-" in chart
    assert "训练评估" in client.get("/exercise").text
    assert client.get("/exercise/evaluation?weeks=4").status_code == 200


def test_exercise_page_marks_prs(client, history):
    day = today_local() - timedelta(days=1)
    page = client.get(f"/exercise?month={day.strftime('%Y-%m')}&day={day.isoformat()}").text
    assert "个人纪录 ×3" in page


def _fake(proposals):
    def complete_json(settings, *, purpose, system, user, schema, on_mode_resolved=None, client=None):
        data = json.loads(user)
        assert purpose == "training_eval" and schema is TrainingEvaluationOut
        assert data["kcal_params"]["rest_major"]["value"] == 120 and data["training_days"]
        assert any(m["name"] == "高位下拉" and m["status"] == "停滞" for m in data["movements"])
        return TrainingEvaluationOut(report_md="## 总评\n卧推估算 1RM 在进步，**高位下拉**停滞。", proposals=proposals)
    return complete_json


def test_generate_and_apply_proposals(client, history, monkeypatch):
    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="http://llm.test/v1", api_key="sk", model="m"))
        ids = [_movement(db, n).id for n in ("高位下拉", "坐姿绳索划船")]
        td.create_day(db, td.DayData(name="背部日", movement_ids=ids))
    proposals = [
        TrainingProposal(kind="kcal_param", target="rest_major", field="", value="150", old_value=None, reason="实际时长更长"),
        TrainingProposal(kind="threshold", target="plateau_weeks", field="", value="3", old_value=None, reason="三分化"),
        TrainingProposal(kind="movement", target="高位下拉", field="secondary_muscles", value="肱二头肌,rear_delt",
                         old_value=None, reason="上背不算次要"),
        TrainingProposal(kind="training_day", target="背部日", field="replace", value="单臂哑铃划船",
                         old_value="坐姿绳索划船", reason="换个角度"),
        TrainingProposal(kind="training_day", target="背部日", field="add", value="不存在的动作", old_value=None, reason="x"),
        TrainingProposal(kind="threshold", target="acwr_high", field="", value="9", old_value=None, reason="超范围"),
    ]
    monkeypatch.setattr(training_ai, "complete_json", _fake(proposals))
    resp = client.post("/exercise/evaluation/generate", data={"weeks": "8"})
    assert resp.status_code == 303 and "notice=" in resp.headers["location"]
    with new_session() as db:
        report = training_ai.reports(db)[0]
        report_id = report.id
        view = training_ai.proposals_view(db, report)
    assert [bool(v["error"]) for v in view] == [False, False, False, False, True, True]
    assert view[0]["before"] == "120 秒" and view[0]["after"] == "150 秒"
    assert view[3]["after"] == "高位下拉、单臂哑铃划船"
    assert "动作库里没有启用中的「不存在的动作」" in view[4]["error"]
    page = client.get(f"/exercise/evaluation?report={report_id}").text
    assert "修改建议" in page and "高位下拉</strong>停滞" in page and "不能直接采用" in page

    for i in range(4):
        r = client.post(f"/exercise/evaluation/{report_id}/proposals/{i}/apply", data={"weeks": "8"})
        assert "notice=" in r.headers["location"], r.headers["location"]
    client.post(f"/exercise/evaluation/{report_id}/proposals/5/dismiss", data={})
    again = client.post(f"/exercise/evaluation/{report_id}/proposals/0/apply", data={})
    assert "error=" in again.headers["location"]                       # 不能重复采用
    with new_session() as db:
        assert settings_store.load(db, ExerciseSettings).rest_major == 150
        assert settings_store.load(db, TrainingEvalSettings).plateau_weeks == 3
        assert _movement(db, "高位下拉").secondary_muscles == "biceps,rear_delt"
        day = td.find_same(db, "背部日")
        assert [i.movement.name for i in day.items] == ["高位下拉", "单臂哑铃划船"]
        statuses = [p["status"] for p in db.get(AIReport, report_id).extra["proposals"]]
        assert statuses == ["applied"] * 4 + ["pending", "dismissed"]
    page = client.get(f"/exercise/evaluation?report={report_id}").text
    assert "已采用" in page and "已忽略" in page
    # AI 总结页能看到，并链接回训练评估页；不在那里重新生成
    ai = client.get(f"/ai?filter=training&id={report_id}").text
    assert "训练评估" in ai and "到训练评估页查看修改建议" in ai
    client.post(f"/exercise/evaluation/{report_id}/delete", data={})
    with new_session() as db:
        assert db.get(AIReport, report_id) is None


def test_generate_requires_llm(client, history):
    resp = client.post("/exercise/evaluation/generate", data={})
    assert "error=" in resp.headers["location"]


def test_threshold_settings(client, history):
    data = {"rep_seconds": "3", "rest_major": "120", "rest_compound": "90", "rest_other": "60",
            **{f"eval_{k}": str(getattr(TrainingEvalSettings(), k)) for k in training_ai.THRESHOLDS}}
    data["eval_sets_low"] = "8"
    assert "已保存" in client.post("/settings/exercise", data=data).text
    data["eval_sets_low"] = "30"
    assert "下限必须小于上限" in client.post("/settings/exercise", data=data).text
    with new_session() as db:
        assert settings_store.load(db, TrainingEvalSettings).sets_low == 8
    settings_html = client.get("/settings").text
    assert '<details class="st-adv"' in settings_html and "高级（训练评估阈值）" in settings_html


def test_movement_form_muscles(client):
    resp = client.post("/movements", data={"name": "测试肌群动作", "body_part": "胸", "equipment": "哑铃",
                                           "log_type": "weight_reps", "intensity": "isolation",
                                           "primary_muscles": ["chest", "bad"], "secondary_muscles": ["chest", "front_delt"]})
    assert resp.status_code == 303
    with new_session() as db:
        m = _movement(db, "测试肌群动作")
        assert (m.primary_muscles, m.secondary_muscles) == ("chest", "front_delt")
        mid = m.id
    page = client.get(f"/movements/{mid}").text
    assert 'value="chest" checked' in page and "主要肌群" in page
    client.post(f"/movements/{mid}/delete")
    with new_session() as db:
        builtin = _movement(db, "哑铃平板卧推")
        assert builtin.primary_muscles == "chest" and "triceps" in builtin.secondary_muscles


def test_period_report_has_training_block(history):
    with new_session() as db:
        start, end = report_service.period_bounds("monthly", today_local())
        data = report_service.build_period_input(db, "monthly", start, end)
    block = data["training_progress"]
    assert "高位下拉" in block["movement_status"]["停滞"] and "胸" in block["weekly_sets_by_muscle"]
    assert block["acwr"] is not None and block["acwr"]["verdict"]


MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0014")
with get_engine().begin() as c:
    c.execute(text("INSERT INTO ai_reports (kind, period_start, period_end, model, input_json, output_md) "
                   "VALUES ('weekly', '2026-11-09', '2026-11-15', 'm', '{}', 'hi')"))
    c.execute(text("INSERT INTO exercises (id, local_date, source, origin, name, kcal, method, is_estimate, breakdown_json, "
                   "prs_json) VALUES (1, '2026-11-10', 'workout', '', '胸部训练', 300, 'met', 1, '{}', '[]')"))
    c.execute(text("INSERT INTO workout_entries (exercise_id, movement_id, sort, movement_name, log_type, intensity, per_side, note) "
                   "SELECT 1, id, 0, name, log_type, intensity, 0, '' FROM movements WHERE builtin_key = 'u14'"))
    c.execute(text("INSERT INTO training_days (id, name, name_norm, note, sort) VALUES (1, '胸部日', '胸部日', '', 1)"))
    c.execute(text("INSERT INTO training_day_items (training_day_id, movement_id, sort) "
                   "SELECT 1, id, 0 FROM movements WHERE builtin_key = 'u14'"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    print(c.execute(text("SELECT primary_muscles, secondary_muscles FROM movements WHERE builtin_key = 'u14'")).one())
    print(c.execute(text("SELECT count(*) FROM movements WHERE primary_muscles = '' AND body_part != '有氧'")).scalar())
    print(c.execute(text("SELECT output_md, extra_json FROM ai_reports")).one())
    print(c.execute(text("SELECT count(*) FROM workout_entries WHERE movement_id IS NOT NULL")).scalar(),
          c.execute(text("SELECT count(*) FROM training_day_items")).scalar())
"""


def test_migration_0015(tmp_path):
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().splitlines()[-4:] == ["('chest', 'front_delt,triceps')", "3", "('hi', '{}')", "1 1"]


def test_seed_covers_all_builtins():
    seed = json.loads((ROOT / "app" / "seed" / "movements.json").read_text(encoding="utf-8"))
    muscles = json.loads((ROOT / "app" / "seed" / "movement_muscles.json").read_text(encoding="utf-8"))["muscles"]
    from app.core.progress import MUSCLES

    assert {r[0] for r in seed["movements"] if r[3] != "有氧"} == set(muscles)
    for key, (primary, secondary) in muscles.items():
        assert all(m in MUSCLES for m in filter(None, (primary + "," + secondary).split(","))), key


def test_noop_proposal_is_rejected(client, history):
    with new_session() as db:
        current = settings_store.load(db, ExerciseSettings).rest_major
        d = training_ai.describe(db, {"kind": "kcal_param", "target": "rest_major", "field": "", "value": str(current)})
    assert "不需要修改" in d["error"]


def test_training_block_sets_and_evaluation_page_idle(client):
    """任务 021：_training_block 输出实际做的组与近期没做；训练评估页显示近期没做胶囊与说明句。"""
    today = today_local()
    ids = []
    try:
        with new_session() as db:
            db.merge(Weight(local_date=today - timedelta(days=60), weight_kg=80.0, source="manual"))
            crunch = _movement(db, "高位下拉")
            lat = _movement(db, "哑铃侧平举")
            # 1. 下降动作（最近一次距今 2 天，不会判 idle）：30kg×12 -> 25kg×12 -> 20kg×12 -> 20kg×12
            reg_plan = [(24, 25.0), (18, 25.0), (6, 20.0), (2, 20.0)]
            for offset, w in reg_plan:
                ex = Exercise(local_date=today - timedelta(days=offset), source="workout", origin="", name="上肢训练", kcal=200.0)
                ex.entries.append(WorkoutEntry(movement_id=crunch.id, sort=0, movement_name=crunch.name, log_type=crunch.log_type,
                                               intensity=crunch.intensity, per_side=crunch.per_side,
                                               sets=[WorkoutSet(sort=n, weight_kg=w, reps=12) for n in range(3)]))
                db.add(ex)
                db.flush()
                ids.append(ex.id)
            # 2. idle 动作：间隔 4 天做了 4 次，最近一次距今 12 天（停滞 → 近期没做）
            for offset in (24, 20, 16, 12):
                ex = Exercise(local_date=today - timedelta(days=offset), source="workout", origin="", name="肩部训练", kcal=150.0)
                ex.entries.append(WorkoutEntry(movement_id=lat.id, sort=0, movement_name=lat.name, log_type=lat.log_type,
                                               intensity=lat.intensity, per_side=lat.per_side,
                                               sets=[WorkoutSet(sort=n, weight_kg=10.0, reps=12) for n in range(3)]))
                db.add(ex)
                db.flush()
                ids.append(ex.id)
            db.commit()

            block = report_service._training_block(db, today - timedelta(days=6), today)
            assert block is not None
            assert "movements_detail 里是实际做的组（重量×次数）" in block["note"]
            assert "高位下拉" in block["movement_status"]["下降"]
            assert "哑铃侧平举" in block["movement_status"]["近期没做"]
            assert "哑铃侧平举" not in block["movement_status"]["停滞"]

            by_name = {d["动作"]: d for d in block["movements_detail"]}
            assert set(by_name) == {"高位下拉", "哑铃侧平举"}
            d_reg = by_name["高位下拉"]
            d_last = today - timedelta(days=2)
            d_best = today - timedelta(days=24)
            assert d_reg == {
                "动作": "高位下拉",
                "状态": "下降",
                "最近一次": f"{d_last.month}-{d_last.day} 20kg×12",
                "窗口内最好的一次": f"{d_best.month}-{d_best.day} 25kg×12",
            }
            # movements_detail 不含估算 1RM 数值（20kg×12 的 e1RM 是 28，25kg×12 是 35）
            detail_json = json.dumps(block["movements_detail"], ensure_ascii=False)
            assert "28" not in detail_json and "35" not in detail_json and "1RM" not in detail_json

            # flags 里的下降提示用的是实际做的组
            reg_flag = next(f for f in block["flags"] if f.startswith("高位下拉力量下降："))
            assert f"最近一次 {md_text(d_last)} 20kg×12" in reg_flag
            assert f"之前 4 周最好 {md_text(d_best)} 25kg×12（按估算 1RM 比较）。" in reg_flag
            assert "最近 2 次平均" not in reg_flag
            assert any("1 个动作近期没练：哑铃侧平举：超过平时训练间隔的两倍没有练。" == f for f in block["flags"])

        # 训练评估页：显示「近期没做」胶囊和说明句，且保留估算 1RM 版的下降提示
        page = client.get("/exercise/evaluation").text
        assert 'class="st st-idle st-filter" data-filter-status="idle"' in page and ">近期没做 1</button>" in page
        assert '<span class="st st-idle">近期没做</span>' in page
        assert "近期没做：超过平时训练间隔的两倍没有练（比如伤病停练），不算停滞。" in page
        assert "估算 1RM 最近 2 次平均" in page
    finally:
        with new_session() as db:
            for i in ids:
                row = db.get(Exercise, i)
                if row:
                    db.delete(row)
            db.query(Weight).filter(Weight.local_date == today - timedelta(days=60)).delete()
            db.commit()
