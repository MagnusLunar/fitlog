"""阶段 8：数据导出（CSV / JSON），以及导出内容不含任何密钥。"""

import csv
import io
import json
from datetime import date

import pytest

from app import settings_store
from app.db import new_session
from app.models import AIReport, Exercise, Food, MealEntry, Weight
from app.settings_store import Goals, LLMSettings

DAY = date(2024, 8, 8)
LLM_KEY = "sk-export-secret-key-0001"


@pytest.fixture(scope="module")
def seeded(client):
    with new_session() as db:
        food = Food(name="导出测试,带逗号", name_norm="导出测试,带逗号", state="cooked", source="ai",
                    kcal=150.0, protein=10.0, fat=5.0, carbs=16.25, sodium_mg=120.0)
        db.add(food)
        db.flush()
        db.add(MealEntry(local_date=DAY, meal="lunch", food_id=food.id, food_name="导出测试,带逗号（熟）", grams=200.0,
                         kcal=150.0, protein=10.0, fat=5.0, carbs=16.25, sodium_mg=120.0))
        db.merge(Weight(local_date=DAY, weight_kg=77.7, source="opengym_webhook"))
        db.add(Exercise(local_date=DAY, source="manual", name="导出测试运动", duration_min=30, kcal=222.0,
                        kcal_net=None, method="watch", is_estimate=False))
        llm = settings_store.load(db, LLMSettings)
        llm.base_url, llm.model, llm.api_key = "http://llm.test/v1", "export-model", LLM_KEY
        settings_store.save(db, llm)
        db.add(Exercise(local_date=DAY, source="opengym", origin="webhook", opengym_workout_id="w_export_1",
                        name="Push", duration_min=61, kcal=372.0, kcal_net=289.0, method="met", is_estimate=True,
                        breakdown_json=json.dumps({"strength": {"met": 4.5}}),
                        workout_json=json.dumps({"exercises": [{"name": "barbell bench press"}]})))
        db.add(AIReport(kind="daily", period_start=DAY, period_end=DAY, model="export-model",
                        input_json=json.dumps({"date": DAY.isoformat()}), output_md="## 总体评价\n导出测试总结。"))
        db.commit()
    return DAY


def _rows(resp):
    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")            # UTF-8 BOM：Excel 才能正确显示中文
    assert "attachment" in resp.headers["content-disposition"] and ".csv" in resp.headers["content-disposition"]
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"))))


def test_meals_csv(client, seeded):
    rows = _rows(client.get("/export/meals.csv"))
    assert rows[0][:5] == ["日期", "餐次", "食物", "克数", "热量(kcal)"]
    row = next(r for r in rows if r[0] == "2024-08-08")
    # 实际摄入 = 每 100g 值 × 克数 / 100：150 × 2 = 300 kcal，蛋白质 20 g，钠 240 mg
    assert row[:8] == ["2024-08-08", "午餐", "导出测试,带逗号（熟）", "200", "300", "20", "10", "32.5"]
    assert row[10] == "240" and row[8] == "" and row[11] == "150"   # 未知的纤维留空，不写 0


def test_weights_and_exercises_csv(client, seeded):
    weights = _rows(client.get("/export/weights.csv"))
    assert weights[0] == ["日期", "体重(kg)", "来源"]
    assert ["2024-08-08", "77.7", "历史导入"] in weights
    assert [r[0] for r in weights[1:]] == sorted(r[0] for r in weights[1:])   # 按日期排序

    exercises = _rows(client.get("/export/exercises.csv"))
    row = next(r for r in exercises if r[1] == "导出测试运动")
    assert row[0] == "2024-08-08" and row[2] == "手动" and row[4] == "30" and row[5] == "222" and row[6] == "否"
    history = next(r for r in exercises if r[1] == "Push" and r[0] == "2024-08-08")
    assert history[2] == "历史导入" and exercises[0][-1] == "历史导入ID"


def test_full_json_has_everything_but_secrets(client, seeded):
    resp = client.get("/export/all.json")
    assert resp.status_code == 200 and "application/json" in resp.headers["content-type"]
    text = resp.text
    for secret in (LLM_KEY,):
        assert secret not in text
    assert "password_hash" not in text and "$argon2" not in text and "api_key" not in text

    data = json.loads(text)
    assert set(data) >= {"app", "version", "exported_at", "settings", "foods", "recipes", "meal_entries",
                         "weights", "measurements", "water", "exercises", "ai_reports"}
    assert "webhook_events" not in data and "opengym" not in data["settings"]
    assert data["settings"]["llm"] == {"base_url": "http://llm.test/v1", "model": "export-model"}
    assert "goals" in data["settings"] and "profile" in data["settings"]
    food = next(f for f in data["foods"] if f["name"] == "导出测试,带逗号")
    assert food["per_100g"]["kcal"] == 150 and food["source_label"] == "AI 估算" and food["per_100g"]["fiber"] is None
    entry = next(e for e in data["meal_entries"] if e["date"] == "2024-08-08")
    assert entry["grams"] == 200 and entry["food_id"] == food["id"]
    assert {"date": "2024-08-08", "weight_kg": 77.7}.items() <= next(
        w for w in data["weights"] if w["date"] == "2024-08-08").items()
    # 历史导入的 openGym 训练带着原始内容和计算明细
    push = next(e for e in data["exercises"] if e["opengym_workout_id"] == "w_export_1")
    assert push["opengym_workout"]["exercises"][0]["name"] == "barbell bench press"
    assert push["breakdown"]["strength"]["met"] == 4.5 and push["origin"] == "webhook"
    assert data["ai_reports"]
    report = next(r for r in data["ai_reports"] if r["period_start"] == "2024-08-08")
    assert report["kind"] == "daily" and report["model"] == "export-model" and "导出测试总结" in report["output_markdown"]


def test_full_json_serializes_goals_target_date(client):
    """设了 Goals.target_date 后 /export/all.json 正常返回 200，且格式化为 YYYY-MM-DD。"""
    with new_session() as db:
        original = settings_store.load(db, Goals)
        updated = original.model_copy(update={"target_date": date(2026, 12, 31)})
        settings_store.save(db, updated)

    try:
        resp = client.get("/export/all.json")
        assert resp.status_code == 200
        assert "filename*=UTF-8''" in resp.headers["content-disposition"]
        data = json.loads(resp.text)
        assert data["settings"]["goals"]["target_date"] == "2026-12-31"
    finally:
        with new_session() as db:
            settings_store.save(db, original)


def test_export_requires_login(anon_client):
    anon_client.cookies.clear()
    for path in ("/export/meals.csv", "/export/weights.csv", "/export/exercises.csv", "/export/all.json"):
        resp = anon_client.get(path)
        assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def test_settings_page_links_to_exports(client):
    html = client.get("/settings").text
    for text in ("通用", "导出数据", "/export/meals.csv", "/export/weights.csv", "/export/exercises.csv", "/export/all.json"):
        assert text in html


def test_every_page_renders(client):
    """所有页面都能打开（模板没有运行时错误）。"""
    for path in ("/", "/diary", "/diary?date=2026-03-10", "/foods", "/foods/new", "/recipes/new", "/weight",
                 "/exercise", "/balance", "/reports", "/reports?kind=monthly", "/ai", "/settings"):
        assert client.get(path).status_code == 200, path
    assert client.get("/no-such-page").status_code == 404
