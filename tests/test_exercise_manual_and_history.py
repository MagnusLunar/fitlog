"""运动：手动添加；openGym 对接删除后，历史导入的训练和体重保留、不再重算（迁移 0010）。"""

import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from app import settings_store
from app.db import new_session
from app.models import Exercise, Weight
from app.settings_store import ExerciseSettings
from app.timeutil import today_local

HISTORY_DAY = date(2026, 10, 26)


# ---------- 手动添加 ----------

def _undo_msg(resp):
    """撤销条的文字（在 HX-Trigger 响应头里）。"""
    return json.loads(resp.headers["HX-Trigger"])["fitlog:undo"]["message"]


def test_manual_exercise_by_met_and_by_watch(client):
    today = today_local()
    page = client.get("/exercise")
    assert page.status_code == 200 and "快速添加" in page.text and "羽毛球" in page.text

    by_met = client.post("/exercise", data={"date": today.isoformat(), "activity": "badminton", "minutes": "60", "month": ""})
    assert "已添加 羽毛球（休闲） · 1 小时" in _undo_msg(by_met) and "估算值" in by_met.text
    with new_session() as db:
        row = db.query(Exercise).filter(Exercise.activity_key == "badminton").order_by(Exercise.id.desc()).first()
        weight = row.weight_kg_used
        assert row.is_estimate and row.method == "met"
        assert row.kcal == pytest.approx(5.5 * weight * 1.0)       # MET × 体重 × 小时
        assert row.kcal_net == pytest.approx(4.5 * weight * 1.0)
    assert "MET 5.5 ×" in by_met.text                               # 计算明细可见

    by_watch = client.post("/exercise", data={"date": today.isoformat(), "activity": "", "minutes": "45",
                                              "kcal": "412", "name": "户外骑行", "month": ""})
    assert "已添加 户外骑行 · 45 分钟 · 412 kcal" in _undo_msg(by_watch)
    with new_session() as db:
        row = db.query(Exercise).filter(Exercise.name == "户外骑行").order_by(Exercise.id.desc()).first()
        assert row.kcal == 412 and row.method == "watch" and row.is_estimate is False and row.kcal_net is None
        watch_id = row.id
    assert "实测" in by_watch.text

    deleted = client.post(f"/exercise/{watch_id}/delete", data={"month": ""})
    assert "已删除 户外骑行" in _undo_msg(deleted)


def test_manual_exercise_validation(client):
    today = today_local()

    def post(**data):
        return client.post("/exercise", data={"date": today.isoformat(), "month": "", **data}).text

    assert "请选择运动类型，或直接填写消耗的 kcal" in post(minutes="30")
    assert "请填写时长，或直接填写消耗的 kcal" in post(activity="yoga")
    assert "时长不能大于" in post(activity="yoga", minutes="5000")
    assert "不能记录未来的日期" in client.post("/exercise", data={
        "date": (today + timedelta(days=1)).isoformat(), "activity": "yoga", "minutes": "30", "month": ""}).text
    assert 'value="5000"' in post(activity="yoga", minutes="5000")   # 保留输入


# ---------- openGym 对接已删除：历史数据保留 ----------

@pytest.fixture(scope="module")
def history(client):
    """一条早先从 openGym 导入的训练和当天的体重（与迁移前的数据形状一致）。"""
    breakdown = {"weight_kg": 80.4, "strength": {"met": 4.5, "minutes": 61, "kcal": 372.0, "base_met": 5.0,
                                                  "intensity_adjust": 0.0, "density_adjust": -0.5, "work_sets": 1},
                 "cardio": [], "notes": []}
    with new_session() as db:
        db.add(Exercise(local_date=HISTORY_DAY, source="opengym", origin="webhook", opengym_workout_id="w_hist_1",
                        name="Push", duration_min=61, kcal=372.0, kcal_net=289.0, method="met", is_estimate=True,
                        weight_kg_used=80.4, breakdown_json=json.dumps(breakdown), sets=17, volume=8420.0))
        db.merge(Weight(local_date=HISTORY_DAY, weight_kg=80.4, source="opengym_webhook"))
        db.commit()
    yield
    with new_session() as db:
        db.query(Exercise).filter(Exercise.opengym_workout_id == "w_hist_1").delete()
        db.query(Weight).filter(Weight.local_date == HISTORY_DAY).delete()
        db.commit()


def test_webhook_endpoint_is_gone(anon_client):
    resp = anon_client.post("/api/webhooks/opengym", content=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code in (401, 404, 405) or resp.status_code >= 300
    assert resp.status_code != 200


def test_settings_page_has_no_opengym(client):
    html = client.get("/settings").text
    assert "openGym" not in html and "签名密钥" not in html and "settings-opengym" not in html
    assert client.post("/settings/opengym", data={"base_url": "http://web"}).status_code in (404, 405)


def test_history_workout_is_labelled_and_kept(client, history):
    html = client.get("/exercise", params={"month": "2026-10", "day": HISTORY_DAY.isoformat()}).text
    assert "Push" in html and "历史导入" in html and "openGym 事件日志" not in html
    assert "事件日志" not in html and "重新计算" not in html
    assert "力量：MET 4.5" in html                                   # 计算明细照常显示
    weight_html = client.get("/weight", params={"month": "2026-10", "day": HISTORY_DAY.isoformat()}).text
    assert "openGym" not in weight_html


def test_saving_params_keeps_history_kcal_and_hidden_params(client, history):
    with new_session() as db:
        saved = settings_store.load(db, ExerciseSettings)
        saved.strength_met = 5.5
        settings_store.save(db, saved)
    resp = client.post("/settings/exercise", data={"net_in_balance": "1"})
    assert "已保存" in resp.text and "重新计算" not in resp.text
    with new_session() as db:
        settings = settings_store.load(db, ExerciseSettings)
        assert settings.net_in_balance is False and settings.strength_met == 5.5   # 开关已停用（不再读表单）；页面上没有的参数原样保留
        row = db.query(Exercise).filter(Exercise.opengym_workout_id == "w_hist_1").one()
        assert row.kcal == 372.0
        settings.strength_met = 5.0
        settings_store.save(db, settings)
    assert client.post("/exercise/recalc", data={"month": ""}).status_code in (404, 405)


MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0009")
with get_engine().begin() as c:
    c.execute(text("INSERT INTO settings (key, value) VALUES ('opengym', '{}')"))
    c.execute(text("INSERT INTO settings (key, value) VALUES ('exercise', '{}')"))
    c.execute(text("INSERT INTO webhook_events (event_id, type, is_test, raw_body, status, detail) "
                   "VALUES ('evt_1', 'workout.finished', 0, '{}', 'processed', '')"))
    c.execute(text("INSERT INTO exercises (local_date, source, origin, opengym_workout_id, name, kcal, method, "
                   "is_estimate, breakdown_json, prs_json) VALUES ('2026-10-26', 'opengym', 'webhook', 'w_1', "
                   "'Push', 372, 'met', 1, '{}', '[]')"))
    c.execute(text("INSERT INTO weights (local_date, weight_kg, source) VALUES ('2026-10-26', 80.4, 'opengym_webhook')"))
    c.execute(text("INSERT INTO foods (id, name, name_norm, state, source, kcal, protein, fat, carbs, use_count) "
                   "VALUES (1, 'a', 'a', 'na', 'manual', 1, 0, 0, 0, 1)"))
    c.execute(text("INSERT INTO meal_entries (local_date, meal, food_id, food_name, grams, kcal, protein, fat, carbs) "
                   "VALUES ('2026-10-26', 'lunch', 1, 'a', 100, 1, 0, 0, 0)"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    print("webhook_events" in inspect(c).get_table_names())
    print(",".join(r[0] for r in c.execute(text("SELECT key FROM settings ORDER BY key"))))
    print(c.execute(text("SELECT source, opengym_workout_id, kcal FROM exercises")).one())
    print(c.execute(text("SELECT weight_kg, source FROM weights")).one())
    print(c.execute(text("SELECT food_id FROM meal_entries")).scalar())
"""


def test_migration_0010(tmp_path):
    """升级到 0009 → 插入 openGym 相关数据 → 升级到最新：事件表和 openGym 配置删除，其他都在。"""
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(root)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    lines = proc.stdout.strip().splitlines()[-5:]
    assert lines == ["False", "exercise", "('opengym', 'w_1', 372.0)", "(80.4, 'opengym_webhook')", "1"]
