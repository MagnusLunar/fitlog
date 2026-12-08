"""任务 005：AI 总结的「生成 / 停止」、本期备注、取消登记与提示词规则测试。"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

from app import settings_store
from app.db import new_session
from app.llm import prompts
from app.llm.client import LLMCancelled
from app.models import AIReport, Exercise, Food, MealEntry, Weight
from app.services import ai_jobs
from app.services import reports as report_service
from app.settings_store import Goals, LLMSettings
from app.timeutil import md_text, month_range, today_local, week_range


# ---------- ai_jobs 取消登记 ----------

def test_ai_jobs_cancel_check_clear_and_validation():
    job = "job-12345678-abcd"
    ai_jobs.clear(job)
    assert ai_jobs.is_cancelled(job) is False
    assert ai_jobs.cancel(job) is True
    assert ai_jobs.is_cancelled(job) is True
    ai_jobs.clear(job)
    assert ai_jobs.is_cancelled(job) is False

    for bad in ("", "short", "has space 1234", "bad/char1234", "a" * 65, "abcdefgh\n"):
        assert ai_jobs.cancel(bad) is False
        assert ai_jobs.is_cancelled(bad) is False


def test_ai_jobs_prunes_expired_entries(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ai_jobs.time, "monotonic", lambda: now[0])
    old_job = "old-job-12345678"
    new_job = "new-job-12345678"
    try:
        assert ai_jobs.cancel(old_job) is True
        assert ai_jobs.is_cancelled(old_job) is True
        now[0] += ai_jobs.TTL_SECONDS + 1
        assert ai_jobs.cancel(new_job) is True
        assert ai_jobs.is_cancelled(old_job) is False
        assert ai_jobs.is_cancelled(new_job) is True
    finally:
        ai_jobs.clear(old_job)
        ai_jobs.clear(new_job)


# ---------- report_note 与旧签名兼容 ----------

def test_report_note_handles_present_absent_and_invalid_json():
    with_note = AIReport(kind="weekly", period_start=date(2025, 3, 3), period_end=date(2025, 3, 9),
                         model="m", input_json=json.dumps({"user_note": "  肩膀受伤  "}), output_md="ok")
    without_note = AIReport(kind="weekly", period_start=date(2025, 3, 3), period_end=date(2025, 3, 9),
                            model="m", input_json=json.dumps({"other": 1}), output_md="ok")
    broken = AIReport(kind="weekly", period_start=date(2025, 3, 3), period_end=date(2025, 3, 9),
                      model="m", input_json="{broken", output_md="ok")
    assert report_service.report_note(with_note) == "肩膀受伤"
    assert report_service.report_note(without_note) == ""
    assert report_service.report_note(broken) == ""
    assert report_service.report_note(None) == ""


# ---------- 路由、备注、取消与页面结构 ----------

@pytest.fixture
def llm_env(monkeypatch, client):
    with new_session() as db:
        old_llm = settings_store.load(db, LLMSettings)
        existing_ids = {r.id for r in db.query(AIReport.id).all()}

    client.post("/settings/llm", data={"base_url": "http://llm.test/v1", "api_key": "sk-test", "model": "test-m"})
    calls = []

    def fake_complete_text(settings, *, purpose, system, user, client=None, cancel=None):
        calls.append({"purpose": purpose, "system": system, "user": user})
        if cancel is not None and cancel():
            raise LLMCancelled()
        return "## 总体评价\n一切正常。"

    monkeypatch.setattr(report_service, "complete_text", fake_complete_text)
    try:
        yield calls
    finally:
        with new_session() as db:
            for row in db.query(AIReport).all():
                if row.id not in existing_ids:
                    db.delete(row)
            db.commit()
            settings_store.save(db, old_llm)


def _count_reports() -> int:
    with new_session() as db:
        return db.query(AIReport).count()


def test_ai_page_single_form_and_default_selection(client, llm_env):
    html = client.get("/ai").text
    assert "只在点「生成」时调用" in html
    # 顶部生成卡片里只有一个提交到 /ai/generate 的表单，周期选择器为 日 / 周 / 月
    top_card = html.split('<div class="ai-layout">')[0]
    assert top_card.count('hx-post="/ai/generate"') == 1
    assert 'name="target"' not in top_card
    radios = re.findall(r'<input type="radio" name="kind"[^>]*>', top_card)
    assert len(radios) == 3
    assert "checked" in radios[0] and 'value="daily"' in radios[0]
    assert all("checked" not in r for r in radios[1:])
    assert f'name="start" value="{today_local().isoformat()}"' in top_card

    # 带 kind=monthly&start=2025-03-15 进来时预选「月」和该日期
    asked_html = client.get("/ai", params={"kind": "monthly", "start": "2025-03-15"}).text
    asked_top = asked_html.split('<div class="ai-layout">')[0]
    asked_radios = re.findall(r'<input type="radio" name="kind"[^>]*>', asked_top)
    assert len(asked_radios) == 3
    assert "checked" in asked_radios[2] and 'value="monthly"' in asked_radios[2]
    assert 'name="start" value="2025-03-15"' in asked_top
    assert "2025 年 3 月" in asked_top


def test_generate_with_note_empty_note_and_truncation(client, llm_env):
    calls = llm_env
    # 1. 带备注生成
    resp = client.post("/ai/generate", data={
        "kind": "weekly",
        "start": "2025-03-03",
        "note": "  11 月中旬肩膀受伤，推类减量  ",
        "filter": "all",
    })
    assert resp.status_code == 200
    data = json.loads(calls[-1]["user"])
    assert data["user_note"] == "11 月中旬肩膀受伤，推类减量"
    assert any("user_note 是用户自己写的本期情况说明" in n for n in data["notes"])
    # 详情显示「本期备注：」，重新生成 form 带原备注
    assert "本期备注：11 月中旬肩膀受伤，推类减量" in resp.text
    assert 'name="note" value="11 月中旬肩膀受伤，推类减量"' in resp.text

    # 2. 备注为空 → 不加 user_note，也不加提示语，详情不显示「本期备注：」
    resp_empty = client.post("/ai/generate", data={
        "kind": "weekly", "start": "2025-03-03", "note": "   ", "filter": "all",
    })
    assert resp_empty.status_code == 200
    data_empty = json.loads(calls[-1]["user"])
    assert "user_note" not in data_empty
    assert not any("user_note" in n for n in data_empty["notes"])
    detail_part = resp_empty.text.split('<article class="card ai-detail')[1]
    assert "本期备注：" not in detail_part

    # 3. 备注超 300 字被截断
    long_note = "伤" * 350
    resp_long = client.post("/ai/generate", data={
        "kind": "weekly", "start": "2025-03-03", "note": long_note, "filter": "all",
    })
    assert resp_long.status_code == 200
    data_long = json.loads(calls[-1]["user"])
    assert len(data_long["user_note"]) == 300


def test_cancel_endpoint_and_pre_cancelled_generation(client, llm_env):
    # /ai/cancel：非法返回 400，合法返回 204
    assert client.post("/ai/cancel", data={"job": "bad"}).status_code == 400
    assert client.post("/ai/cancel", data={}).status_code == 400

    job = "cancel-job-12345678"
    assert client.post("/ai/cancel", data={"job": job}).status_code == 204
    assert ai_jobs.is_cancelled(job) is True

    before = _count_reports()
    resp = client.post("/ai/generate", data={
        "kind": "weekly", "start": "2025-03-03", "job": job, "filter": "all",
    })
    assert resp.status_code == 200
    assert "已停止，这次没有保存" in resp.text
    assert _count_reports() == before
    assert ai_jobs.is_cancelled(job) is False  # finally 已清理


def test_ai_body_stopped_param_shows_notice(client, llm_env):
    resp = client.get("/ai/body", params={"stopped": "1"})
    assert resp.status_code == 200
    assert "已停止，这次没有保存" in resp.text
    normal = client.get("/ai/body")
    assert "已停止，这次没有保存" not in normal.text


def test_prompts_rules_and_period_length_requirements():
    for kw in (
        "JSON 字段名",
        "ACWR",
        "不要整段重复",
        "user_note",
        "受伤版",
        "维持、减量或暂停",
    ):
        assert kw in prompts._ANALYSIS_RULES, kw

    for kw in (
        "近 N 周",
        "days_with_exercise",
        '周总结写"下周"，月总结写"下个月"',
        "800–1200 字",
        "1200–2000 字",
    ):
        assert kw in prompts.PERIOD_REPORT_SYSTEM, kw


# ---------- 任务 018：过去某一天的每日回顾、日/周/月选择器与饮食页入口 ----------

_PAST_BASE = date(2024, 9, 1)
_PAST_DAY = date(2024, 9, 28)          # 周六：前面有 27 天完整数据，便于验证 adaptive_tdee
_PAST_EXERCISE_ONLY = date(2024, 9, 29)
_PAST_EMPTY = date(2024, 8, 15)


@pytest.fixture
def ai18_env(monkeypatch, client):
    with new_session() as db:
        old_llm = settings_store.load(db, LLMSettings)
        old_goals = settings_store.load(db, Goals)
        old_report_ids = {r.id for r in db.query(AIReport.id).all()}

    client.post("/settings/profile", data={
        "sex": "male", "birth_year": "1990", "height_cm": "180", "activity": "sedentary",
    })
    client.post("/settings/goals", data={
        "target_weight_kg": "75", "kcal": "2000", "protein_g": "150",
        "fat_g": "60", "carbs_g": "215", "protein_per_kg": "1.8", "complete_day_min_kcal": "800",
    })
    client.post("/settings/llm", data={
        "base_url": "http://llm.test/v1", "api_key": "sk-test-018", "model": "review-model",
    })

    created_food_ids: list[int] = []
    created_meal_ids: list[int] = []
    created_ex_ids: list[int] = []
    created_weight_days: list[date] = []

    with new_session() as db:
        food = Food(name="任务十八测试餐", name_norm="任务十八测试餐", state="na", source="manual",
                    kcal=200.0, protein=16.0, fat=6.0, carbs=20.5)
        db.add(food)
        db.flush()
        created_food_ids.append(food.id)
        for i in range(28):
            d = _PAST_BASE + timedelta(days=i)
            grams = 1100.0 if d == _PAST_DAY else 1000.0
            entry = MealEntry(local_date=d, meal="lunch", food_id=food.id, food_name=food.name, grams=grams,
                              kcal=200.0, protein=16.0, fat=6.0, carbs=20.5)
            db.add(entry)
            db.flush()
            created_meal_ids.append(entry.id)
            if db.get(Weight, d) is None:
                db.add(Weight(local_date=d, weight_kg=80.0 - 0.05 * i, source="manual"))
                created_weight_days.append(d)
        ex = Exercise(local_date=_PAST_EXERCISE_ONLY, source="manual", name="快走",
                      duration_min=45, kcal=210.0, kcal_net=160.0, method="met", is_estimate=True)
        db.add(ex)
        db.flush()
        created_ex_ids.append(ex.id)
        db.commit()

    calls = []
    state = {"reply": "## 当天小结\n这一天摄入 2200 kcal。\n\n## 之后可以借鉴的\n- 晚餐主食减量。"}

    def fake_complete_text(settings, *, purpose, system, user, client=None, cancel=None):
        calls.append({"purpose": purpose, "system": system, "user": user})
        return state["reply"]

    monkeypatch.setattr(report_service, "complete_text", fake_complete_text)

    try:
        yield calls, state
    finally:
        with new_session() as db:
            for row in db.query(AIReport).all():
                if row.id not in old_report_ids:
                    db.delete(row)
            for mid in created_meal_ids:
                row = db.get(MealEntry, mid)
                if row:
                    db.delete(row)
            for eid in created_ex_ids:
                row = db.get(Exercise, eid)
                if row:
                    db.delete(row)
            for d in created_weight_days:
                row = db.get(Weight, d)
                if row:
                    db.delete(row)
            for fid in created_food_ids:
                row = db.get(Food, fid)
                if row:
                    db.delete(row)
            settings_store.save(db, old_llm)
            settings_store.save(db, old_goals)
            db.commit()


def test_past_daily_review_generation_prompt_input_and_regenerate(client, ai18_env):
    calls, _ = ai18_env
    resp = client.post("/ai/generate", data={
        "kind": "daily",
        "start": _PAST_DAY.isoformat(),
        "filter": "all",
    })
    assert resp.status_code == 200 and len(calls) == 1
    assert "<h2>当天小结</h2>" in resp.text and "已生成 9 月 28 日 周六 的每日总结" in resp.text
    assert "重新生成" in resp.text
    assert 'data-kind="daily"' in resp.text and f'data-start="{_PAST_DAY.isoformat()}"' in resp.text
    assert f'name="start" value="{_PAST_DAY.isoformat()}"' in resp.text

    call = calls[0]
    assert call["purpose"] == "report_daily"
    assert call["system"] == prompts.DAILY_REVIEW_SYSTEM

    data = json.loads(call["user"])
    assert data["day_is_over"] is True
    assert "now_local_time" not in data
    today_block = data["today"]
    assert today_block["date"] == _PAST_DAY.isoformat()
    assert "remaining_kcal_vs_goal" not in today_block
    assert "remaining_protein_g_vs_goal" not in today_block
    assert today_block["kcal_vs_goal"] == 200
    assert today_block["protein_g_vs_goal"] == 26
    with new_session() as db:
        expected_adaptive = report_service._adaptive_block(db, _PAST_DAY)
    assert data["adaptive_tdee"] == expected_adaptive
    assert data["adaptive_tdee"]["tdee_kcal"] is not None

    # 没设目标时 kcal_vs_goal / protein_g_vs_goal 为 None
    client.post("/settings/goals", data={"complete_day_min_kcal": "800"})
    with new_session() as db:
        no_goal = report_service.build_daily_input(db, _PAST_DAY)
    assert no_goal["today"]["kcal_vs_goal"] is None and no_goal["today"]["protein_g_vs_goal"] is None


def test_today_daily_input_and_prompt_unchanged(client, ai18_env):
    calls, state = ai18_env
    today = today_local()
    state["reply"] = "## 今日小结\n继续保持。"
    resp = client.post("/ai/generate", data={"kind": "daily", "start": today.isoformat(), "filter": "all"})
    assert resp.status_code == 200 and len(calls) == 1
    assert calls[0]["system"] == prompts.DAILY_ADVICE_SYSTEM
    data = json.loads(calls[0]["user"])
    assert "now_local_time" in data
    assert "day_is_over" not in data
    assert "remaining_kcal_vs_goal" in data["today"]
    assert "remaining_protein_g_vs_goal" in data["today"]
    assert "kcal_vs_goal" not in data["today"]


def test_past_empty_day_skips_llm_and_exercise_only_day_allowed(client, ai18_env):
    calls, _ = ai18_env
    tomorrow = (today_local() + timedelta(days=1)).isoformat()
    assert client.post("/ai/generate", data={"kind": "daily", "start": tomorrow}).status_code == 400

    empty = client.post("/ai/generate", data={"kind": "daily", "start": _PAST_EMPTY.isoformat(), "filter": "all"})
    assert empty.status_code == 200
    assert calls == []
    assert "这一天没有饮食和运动记录，无法总结" in empty.text
    assert f'data-start="{_PAST_EMPTY.isoformat()}"' in empty.text

    ex_only = client.post("/ai/generate", data={
        "kind": "daily", "start": _PAST_EXERCISE_ONLY.isoformat(), "filter": "all",
    })
    assert ex_only.status_code == 200 and len(calls) == 1
    data = json.loads(calls[0]["user"])
    assert data["today"]["intake_kcal"] is None and data["today"]["kcal_vs_goal"] is None
    assert len(data["today"]["workouts"]) == 1


def test_ai_page_preselect_and_target_endpoint(client, ai18_env):
    calls, _ = ai18_env
    today = today_local()

    home = client.get("/ai").text
    assert calls == []
    assert 'data-kind="daily"' in home and f'data-start="{today.isoformat()}"' in home
    for old_label in ("今天的每日总结", "本周的周总结", "上周的周总结", "本月的月总结", "上月的月总结"):
        assert old_label not in home

    future_page = client.get("/ai", params={"kind": "daily", "start": "2099-01-01"}).text
    assert f'data-start="{today.isoformat()}"' in future_page

    client.post("/ai/generate", data={"kind": "daily", "start": _PAST_DAY.isoformat(), "filter": "all"})
    calls.clear()
    opened = client.get("/ai", params={"kind": "daily", "start": _PAST_DAY.isoformat()}).text
    assert calls == []
    assert 'data-kind="daily"' in opened and f'data-start="{_PAST_DAY.isoformat()}"' in opened
    assert "<h2>当天小结</h2>" in opened and "已有 1 条" in opened and "查看" in opened

    t_today = client.get("/ai/target", params={"kind": "daily", "date": today.isoformat()}).text
    assert "<html" not in t_today
    assert f"{today.month} 月 {today.day} 日" in t_today
    assert f"date={(today - timedelta(days=1)).isoformat()}" in t_today
    assert 'aria-label="下一期" disabled' in t_today

    t_past = client.get("/ai/target", params={"kind": "daily", "date": _PAST_DAY.isoformat()}).text
    assert "9 月 28 日 周六" in t_past and "已有 1 条" in t_past and "查看" in t_past
    assert f"date={(_PAST_DAY - timedelta(days=1)).isoformat()}" in t_past
    assert f"date={(_PAST_DAY + timedelta(days=1)).isoformat()}" in t_past
    assert 'aria-label="下一期" disabled' not in t_past

    t_week_past = client.get("/ai/target", params={"kind": "weekly", "date": _PAST_DAY.isoformat()}).text
    ws, we = week_range(_PAST_DAY)
    assert f"{md_text(ws)} ~ {md_text(we)}" in t_week_past
    assert "还没有总结" in t_week_past and "进行中" not in t_week_past
    assert f"date={(ws - timedelta(days=7)).isoformat()}" in t_week_past
    assert f"date={(we + timedelta(days=1)).isoformat()}" in t_week_past

    t_week_cur = client.get("/ai/target", params={"kind": "weekly", "date": today.isoformat()}).text
    cur_ws, cur_we = week_range(today)
    assert f"{md_text(cur_ws)} ~ {md_text(cur_we)}" in t_week_cur
    assert 'aria-label="下一期" disabled' in t_week_cur
    if cur_we > today:
        assert "进行中，数据只到今天" in t_week_cur

    t_month_past = client.get("/ai/target", params={"kind": "monthly", "date": _PAST_DAY.isoformat()}).text
    assert "2024 年 9 月" in t_month_past and "进行中" not in t_month_past
    assert "date=2024-08-01" in t_month_past and "date=2024-10-01" in t_month_past

    t_month_cur = client.get("/ai/target", params={"kind": "monthly", "date": today.isoformat()}).text
    _, cur_me = month_range(today)
    assert f"{today.year} 年 {today.month} 月" in t_month_cur
    assert 'aria-label="下一期" disabled' in t_month_cur
    if cur_me > today:
        assert "进行中，数据只到今天" in t_month_cur


def test_picker_state_preserved_after_body_stop_and_delete(client, ai18_env):
    gen = client.post("/ai/generate", data={"kind": "weekly", "start": _PAST_DAY.isoformat(), "filter": "all"})
    assert gen.status_code == 200
    assert 'data-kind="weekly"' in gen.text and f'data-start="{_PAST_DAY.isoformat()}"' in gen.text

    stopped = client.get("/ai/body", params={
        "filter": "all", "stopped": "1", "kind": "weekly", "start": _PAST_DAY.isoformat(),
    }).text
    assert "已停止，这次没有保存" in stopped
    assert 'data-kind="weekly"' in stopped and f'data-start="{_PAST_DAY.isoformat()}"' in stopped

    with new_session() as db:
        report = db.query(AIReport).filter(AIReport.kind == "weekly").order_by(AIReport.id.desc()).first()
        rid = report.id
    deleted = client.post(f"/ai/{rid}/delete", data={
        "filter": "all", "kind": "weekly", "start": _PAST_DAY.isoformat(),
    }).text
    assert "已删除" in deleted
    assert 'data-kind="weekly"' in deleted and f'data-start="{_PAST_DAY.isoformat()}"' in deleted


def test_diary_page_has_no_ai_daily_entry(client, ai18_env):
    """任务 055：AI 总结只留首页顶栏、电脑侧栏、「更多」页三个入口；饮食页的 AI 按钮和「✨ AI 总结这一天」链接都已删除。"""
    calls, _ = ai18_env
    today = today_local()
    tomorrow = today + timedelta(days=1)

    def assert_no_entry(html: str) -> None:
        assert "/ai?kind=daily" not in html
        assert "AI 总结这一天" not in html and "查看 AI 总结" not in html and "✨ AI 总结" not in html

    for day in (_PAST_DAY, today, tomorrow):
        assert_no_entry(client.get("/diary", params={"date": day.isoformat()}).text)
    assert calls == []

    client.post("/ai/generate", data={"kind": "daily", "start": _PAST_DAY.isoformat()})
    calls.clear()
    assert_no_entry(client.get("/diary", params={"date": _PAST_DAY.isoformat()}).text)
    assert_no_entry(client.get("/diary/day", params={"date": _PAST_DAY.isoformat()}).text)
    assert calls == []
