"""阶段 6 端到端：每日汇总、能量平衡、仪表盘、每日 AI 总结。"""

import json
from datetime import date, timedelta

import pytest

from app.db import new_session
from app.llm.client import LLMError
from app.settings_store import ExerciseSettings
from app import settings_store
from app.models import AIReport, Exercise, Food, MealEntry, Weight
from app.services import reports as report_service
from app.services import summary as summary_service
from app.timeutil import today_local

# 用一段远离其他测试数据的日期
BASE = date(2025, 6, 1)


@pytest.fixture(scope="module")
def seeded(client):
    """30 天数据：每天吃 2000 kcal（P150 F60 C215），体重从 80 kg 每天降 0.05 kg；第 3、10 天有运动。"""
    client.post("/settings/profile", data={"sex": "male", "birth_year": "1990", "height_cm": "180", "activity": "sedentary"})
    client.post("/settings/goals", data={
        "target_weight_kg": "76", "kcal": "2000", "protein_g": "150", "fat_g": "60", "carbs_g": "215",
        "protein_per_kg": "1.8", "complete_day_min_kcal": "800",
    })
    client.post("/settings/exercise", data={"strength_met": "5", "default_cardio_met": "7", "adjust_strength": "1"})
    with new_session() as db:
        food = Food(name="测试套餐六", name_norm="测试套餐六", state="na", source="manual",
                    kcal=200.0, protein=15.0, fat=6.0, carbs=21.5)
        db.add(food)
        db.flush()
        for i in range(30):
            day = BASE + timedelta(days=i)
            grams = 1000.0 if i != 20 else 150.0          # 第 20 天只记了 300 kcal：不完整
            if i != 25:                                    # 第 25 天完全没记
                db.add(MealEntry(local_date=day, meal="lunch", food_id=food.id, food_name=food.name, grams=grams,
                                 kcal=200.0, protein=15.0, fat=6.0, carbs=21.5))
            db.merge(Weight(local_date=day, weight_kg=80.0 - 0.05 * i, source="manual"))
        db.add(Exercise(local_date=BASE + timedelta(days=3), source="manual", name="羽毛球", activity_key="badminton",
                        duration_min=60, kcal=440.0, kcal_net=360.0, method="met", is_estimate=True))
        db.add(Exercise(local_date=BASE + timedelta(days=10), source="manual", name="骑行", duration_min=50,
                        kcal=400.0, kcal_net=None, method="watch", is_estimate=False))
        db.commit()
    return BASE


def test_daily_summary_numbers(client, seeded):
    with new_session() as db:
        days = summary_service.daily_summaries(db, seeded, seeded + timedelta(days=29))
    first, workout_day, partial, missing = days[0], days[3], days[20], days[25]
    assert first.intake.kcal == pytest.approx(2000) and first.complete
    # BMR：男，80 kg（第一天的 7 日均值就是当天），180 cm，35 岁 → 10×80 + 6.25×180 − 5×35 + 5 = 1755
    assert first.bmr == pytest.approx(1755)
    assert first.tdee == pytest.approx(1755 * 1.2)              # 久坐，没有运动
    assert first.balance == pytest.approx(2000 - 1755 * 1.2)
    # 有运动的那天：总消耗 = BMR × 1.2 + 运动
    assert workout_day.exercise_kcal == 440
    assert workout_day.tdee == pytest.approx(workout_day.bmr * 1.2 + 440)
    # BMR 用 7 日均值体重：第 3 天是第 0–3 天的平均
    avg = (80.0 + 79.95 + 79.9 + 79.85) / 4
    assert workout_day.weight_avg7 == pytest.approx(avg)
    assert workout_day.bmr == pytest.approx(10 * avg + 6.25 * 180 - 5 * 35 + 5)
    assert partial.intake.kcal == pytest.approx(300) and not partial.complete
    assert missing.intake is None and missing.balance is None and missing.tdee is not None


def test_balance_uses_gross_exercise_even_if_net_option_stored(client, seeded):
    """任务 060：「扣除静息部分」已停用，即使库里存的是 true，能量平衡也一律用运动原值。"""
    day = seeded + timedelta(days=3)
    with new_session() as db:
        saved = settings_store.load(db, ExerciseSettings)
        old_value = saved.net_in_balance
        saved.net_in_balance = True
        settings_store.save(db, saved)
    try:
        with new_session() as db:
            gross = summary_service.daily_summaries(db, day, day)[0]
            watch = summary_service.daily_summaries(db, seeded + timedelta(days=10), seeded + timedelta(days=10))[0]
        assert gross.exercise_kcal == 440 and gross.exercise_for_balance == 440
        assert gross.tdee == pytest.approx(gross.bmr * 1.2 + 440)
        assert watch.exercise_for_balance == 400
        # 设置页没有这个开关，保存时也不读它
        assert "net_in_balance" not in client.get("/settings").text
        client.post("/settings/exercise", data={"strength_met": "5", "default_cardio_met": "7",
                                                "adjust_strength": "1", "net_in_balance": "1"})
        with new_session() as db:
            assert summary_service.daily_summaries(db, day, day)[0].exercise_for_balance == 440
    finally:
        with new_session() as db:
            saved = settings_store.load(db, ExerciseSettings)
            saved.net_in_balance = old_value
            settings_store.save(db, saved)


def test_period_summary(client, seeded):
    with new_session() as db:
        days = summary_service.daily_summaries(db, seeded, seeded + timedelta(days=29))
    p = summary_service.period_summary(days)
    assert (p.days, p.logged_days, p.complete_days) == (30, 29, 28)
    assert p.avg_intake_kcal == pytest.approx(2000)          # 不完整的那天不拉低平均
    assert p.avg_protein_g == pytest.approx(150)
    assert p.macro_share["protein"] == pytest.approx(600 / (600 + 540 + 860) * 100)
    assert p.exercise_count == 2 and p.exercise_days == 2 and p.exercise_kcal_total == 840
    assert p.weight_change < 0 and p.weight_start == pytest.approx(80.0)
    assert p.protein_per_kg == pytest.approx(150 / p.avg_weight)
    assert p.avg_balance < 0


def test_adaptive_tdee_from_real_tables(client, seeded):
    with new_session() as db:
        result = summary_service.adaptive(db, end=seeded + timedelta(days=27))
    # 摄入 2000，体重每天 −0.05 kg → 2000 + 0.05 × 7700 = 2385
    assert result.tdee == pytest.approx(2385, abs=1)
    assert result.intake_days == 26 and result.weight_days == 28   # 28 天里有 1 天不完整、1 天没记
    with new_session() as db:
        none = summary_service.adaptive(db, end=date(2024, 1, 31))
    assert none.tdee is None and "至少需要 14 天" in none.reason


def test_balance_page(client, seeded):
    html = client.get("/balance", params={"range": "30"}).text
    assert "能量平衡" in html and "Mifflin-St Jeor" in html
    assert "实测反推的总消耗" in html and "公式估算的日常消耗" in html
    assert "每日明细" in html
    assert client.get("/balance", params={"range": "bogus"}).status_code == 200


def test_dashboard(client, seeded):
    today = today_local()
    client.post("/weight", data={"date": today.isoformat(), "weight_kg": "78.6", "range": "30"})
    html = client.get("/").text
    for text in ("已摄入", "运动消耗", "缺口", "三大营养素", "78.6"):
        assert text in html, text
    assert 'class="ring' in html and 'class="sum-grid"' in html
    assert "开始使用" not in html              # 资料、目标、体重都有了，不再显示引导
    # AI 总结只留顶栏一个入口（任务 055）：底部那行「今日 AI 总结 · 去生成」已删除，全文和生成按钮都在 AI 总结页
    assert "home-ai-line" not in html and "今日 AI 总结" not in html and "尚未生成" not in html
    assert 'class="hm-ib" href="/ai"' in html and "生成今日建议" not in html and "/ai/daily" not in html


# ---------- 今日 AI 建议 ----------

@pytest.fixture
def fake_llm(monkeypatch, client):
    client.post("/settings/llm", data={"base_url": "http://llm.test/v1", "api_key": "sk-test-key", "model": "advice-model"})
    calls = []
    state = {"reply": "## 今日小结\n今天已摄入 **0 kcal**。\n\n<script>alert(1)</script>", "error": None}

    def complete_text(settings, *, purpose, system, user, client=None, cancel=None):
        calls.append({"purpose": purpose, "system": system, "user": user, "model": settings.model})
        if state["error"]:
            raise state["error"]
        return state["reply"]

    monkeypatch.setattr(report_service, "complete_text", complete_text)
    return calls, state


def _daily(client):
    return client.post("/ai/generate", data={"kind": "daily", "start": today_local().isoformat()})


def test_daily_summary_is_generated_only_on_click_and_stored(client, seeded, fake_llm):
    calls, state = fake_llm
    assert client.get("/").status_code == 200 and client.get("/ai").status_code == 200 and calls == []   # 打开页面不调用 LLM

    resp = _daily(client)
    assert resp.status_code == 200 and len(calls) == 1
    assert "<h2>今日小结</h2>" in resp.text and "<strong>0 kcal</strong>" in resp.text
    assert "<script>" not in resp.text and "&lt;script&gt;" in resp.text   # LLM 输出里的 HTML 被转义
    assert "advice-model" in resp.text and "重新生成" in resp.text and "每日总结" in resp.text

    call = calls[0]
    assert call["purpose"] == "report_daily"
    assert "只根据用户消息里提供的 JSON 数据作答" in call["system"] and "## 今日小结" in call["system"]
    data = json.loads(call["user"])                                       # 发给 LLM 的是代码汇总好的数据
    today = today_local()
    assert data["today"]["date"] == today.isoformat() and len(data["previous_7_days"]) == 7
    assert data["profile"]["goals"]["daily_kcal"] == 2000 and data["profile"]["age"] == today.year - 1990
    assert data["today"]["remaining_kcal_vs_goal"] == 2000 - (data["today"]["intake_kcal"] or 0)
    assert "adaptive_tdee" in data and "sk-test-key" not in call["user"]
    assert "measurements" not in data                                     # 每日总结不带围度

    with new_session() as db:
        saved = db.query(AIReport).filter(AIReport.kind == "daily").all()
        assert len(saved) == 1 and saved[0].model == "advice-model"
        assert json.loads(saved[0].input_json) == data and saved[0].period_start == today
        saved_id = saved[0].id

    # 首页顶栏 AI 按钮直达这条总结，并带绿点（有新总结）；全文不在首页
    home = client.get("/").text
    assert f'href="/ai/r/{saved_id}"' in home and f'data-ai-dot="{saved_id}"' in home and "<h2>今日小结</h2>" not in home
    assert "已生成" not in home and "home-ai-line" not in home

    again = _daily(client)                                                # 重新生成：新增一条，旧的保留
    assert again.text.count('<a class="ai-item') == 2 and "已有 2 条" in again.text


def test_daily_summary_failure_is_friendly(client, seeded, fake_llm):
    calls, state = fake_llm
    state["error"] = LLMError("请求超时：服务没有在规定时间内响应。")
    with new_session() as db:
        before = db.query(AIReport).count()
        latest = db.query(AIReport).order_by(AIReport.id.desc()).first().id
    resp = client.post("/ai/generate", data={"kind": "daily", "start": today_local().isoformat(), "id": str(latest)})
    assert resp.status_code == 200 and "生成失败：请求超时" in resp.text
    assert "<h2>今日小结</h2>" in resp.text        # 之前生成的那条还在
    with new_session() as db:
        assert db.query(AIReport).count() == before
