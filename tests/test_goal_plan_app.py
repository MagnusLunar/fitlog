"""减重计划的页面流程：设置页换算与保存、按计划推荐、首页预计达标日期、AI 总结的输入。

会话级数据库是共用的：这里改了目标、个人资料和最近的体重，结束时全部恢复。
"""

import re
from datetime import timedelta

import pytest

from app import settings_store
from app.settings_store import Goals, Profile
from app.timeutil import md_text, today_local


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture()
def plan_env(client, db):
    """男 / 1990 / 175 cm / 久坐；最近 21 天每周称一次，每天降 0.1 kg，今天 80.0 kg。"""
    from app.models import Weight

    today = today_local()
    old_goals = settings_store.load(db, Goals)
    old_profile = settings_store.load(db, Profile)
    window = [w for w in db.query(Weight).filter(Weight.local_date >= today - timedelta(days=40))]
    saved = [(w.local_date, w.weight_kg, w.source) for w in window]
    for w in window:
        db.delete(w)
    days = [21, 14, 7, 0]
    for d in days:
        db.add(Weight(local_date=today - timedelta(days=d), weight_kg=round(80.0 + 0.1 * d, 1), source="manual"))
    db.commit()
    settings_store.save(db, Profile(sex="male", birth_year=1990, height_cm=175, activity="sedentary"))
    settings_store.save(db, Goals(target_weight_kg=78, kcal=2000, protein_g=150, fat_g=60, carbs_g=200))
    try:
        yield today
    finally:
        db.rollback()
        for d in days:
            row = db.get(Weight, today - timedelta(days=d))
            if row:
                db.delete(row)
        db.commit()
        for day, kg, source in saved:
            db.add(Weight(local_date=day, weight_kg=kg, source=source))
        db.commit()
        settings_store.save(db, old_goals)
        settings_store.save(db, old_profile)


def _form(**overrides) -> dict:
    data = {"current_weight_kg": "80", "target_weight_kg": "78", "kcal": "2000", "protein_g": "150",
            "fat_g": "60", "carbs_g": "200", "protein_per_kg": "1.8", "complete_day_min_kcal": "800",
            "water_ml": "2000", "sodium_mg": "2000", "target_date": "", "weekly_loss_kg": "", "pace_mode": "date"}
    data.update(overrides)
    return data


def test_plan_converts_date_to_rate_and_back(client, plan_env):
    today = plan_env
    html = client.post("/settings/goals/plan", data=_form(target_date=(today + timedelta(days=40)).isoformat())).text
    # 2 kg ÷ (40/7) 周 = 0.35 kg/周，缺口 0.35 × 7700 ÷ 7 = 385 kcal
    assert 'name="weekly_loss_kg"' in html and 'value="0.35"' in html and "按目标日期推算" in html
    assert "385 <small>kcal</small>" in html and "剩 40 天" in html
    assert 'name="pace_mode" value="date"' in html
    assert "公式估算" in html or "实测反推" in html
    assert "采用建议" in html and "data-fill-name=\"kcal\"" in html
    assert "0.4–0.8 kg" in html                       # 建议速度：体重 80 kg 的 0.5%–1%

    html = client.post("/settings/goals/plan", data=_form(weekly_loss_kg="0.5", pace_mode="rate")).text
    assert (today + timedelta(days=28)).isoformat() in html and "按每周减重推算" in html
    assert 'name="pace_mode" value="rate"' in html


def test_plan_errors_and_risk_messages(client, plan_env):
    today = plan_env
    assert "目标日期必须晚于今天" in client.post("/settings/goals/plan", data=_form(target_date=today.isoformat())).text
    assert "暂不考虑增重" in client.post("/settings/goals/plan",
                                    data=_form(target_weight_kg="85", weekly_loss_kg="0.5", pace_mode="rate")).text
    # 1.3 kg/周 = 体重的 1.63%：警告，但只提示
    html = client.post("/settings/goals/plan", data=_form(weekly_loss_kg="1.3", pace_mode="rate")).text
    assert "<strong>警告</strong>" in html and "不影响保存" in html
    # 0.9 kg/周 = 1.13%：速度只是提醒；久坐资料下建议摄入约 2063 − 990 kcal，低于 BMR，另有一条警告
    html = client.post("/settings/goals/plan", data=_form(weekly_loss_kg="0.9", pace_mode="rate")).text
    assert "<strong>提醒</strong>：每周减 0.90 kg" in html
    assert re.search(r"<strong>警告</strong>：建议每日摄入 \d+ kcal 低于基础代谢", html)  # 具体值受其他测试留下的运动记录影响
    html = client.post("/settings/goals/plan", data=_form(weekly_loss_kg="0.3", pace_mode="rate")).text
    assert "<strong>提醒</strong>" not in html and "<strong>警告</strong>" not in html
    # 手动设定的每日热量低于 BMR（这份资料约 1690 kcal）
    html = client.post("/settings/goals/plan", data=_form(weekly_loss_kg="0.4", pace_mode="rate", kcal="1200")).text
    assert "设定的每日热量目标 1200 kcal 低于基础代谢" in html
    assert "先填目标体重" in client.post("/settings/goals/plan", data=_form(target_weight_kg="")).text


def test_save_plan_and_show_on_settings_and_home(client, db, plan_env):
    today = plan_env
    target_date = today + timedelta(days=40)
    resp = client.post("/settings/goals", data=_form(target_date=target_date.isoformat(), weekly_loss_kg="0.35"))
    assert "已保存" in resp.text
    db.expire_all()
    goals = settings_store.load(db, Goals)
    assert goals.target_date == target_date and goals.pace_mode == "date" and goals.weekly_loss_kg == 0.35
    assert "减重计划" in client.get("/settings").text and "385 <small>kcal</small>" in client.get("/settings").text

    # 速度太快只提示，照样能保存
    resp = client.post("/settings/goals", data=_form(weekly_loss_kg="1.5", pace_mode="rate"))
    assert "已保存" in resp.text and "<strong>警告</strong>" in resp.text
    # 日期模式下日期不能是今天或以前
    assert "目标日期必须晚于今天" in client.post("/settings/goals", data=_form(target_date=today.isoformat())).text

    client.post("/settings/goals", data=_form(target_date=target_date.isoformat()))
    home = client.get("/").text
    assert f"期限 {md_text(target_date)} · 剩 40 天" in home
    # 每天 −0.1 kg，从 80.0 到 78 要 20 天，比设定日期早 20 天
    projected = md_text(today + timedelta(days=20))
    assert "每周 −0.7 kg" in home and f"预计 {projected} 达标（早 20 天）" in home


def test_home_hides_projection_with_few_weigh_ins(client, db, plan_env):
    from app.models import Weight

    today = plan_env
    for d in (21, 14):
        db.delete(db.get(Weight, today - timedelta(days=d)))
    db.commit()
    home = client.get("/").text
    assert "预计 " not in home and "至少 3 次" not in home


def test_recommend_uses_plan_suggestion(client, plan_env):
    today = plan_env
    html = client.post("/settings/goals/recommend",
                       data=_form(target_date=(today + timedelta(days=40)).isoformat())).text
    assert "按减重计划推荐" in html and "尚未保存" in html
    suggested = re.search(r"每日热量取计划的建议摄入 (\d+) kcal", html).group(1)
    assert f'name="kcal" inputmode="decimal" step="1" min="500" max="10000" value="{suggested}"' in html


def test_ai_inputs_include_plan(client, db, plan_env):
    from app.services import reports as report_service

    today = plan_env
    start, end = report_service.period_bounds("weekly", today)
    assert "weight_loss_plan" not in report_service.build_period_input(db, "weekly", start, end)

    target_date = today + timedelta(days=40)
    client.post("/settings/goals", data=_form(target_date=target_date.isoformat()))
    db.expire_all()
    data = report_service.build_period_input(db, "weekly", start, end)
    plan = data["weight_loss_plan"]
    assert plan["target_date"] == target_date.isoformat() and plan["planned_weekly_loss_kg"] == 0.35
    assert plan["set_by"] == "目标日期" and plan["daily_kcal_target_set_by_user"] == 2000
    assert plan["planned_daily_deficit_kcal"] == 385
    progress = plan["actual_progress"]
    assert progress["weigh_ins_last_28_days"] == 4 and progress["trend_kg_per_week_last_28_days"] == -0.7
    assert progress["projected_goal_date_at_current_pace"] == (today + timedelta(days=20)).isoformat()
    assert progress["projected_minus_target_days"] == -20
    assert "weight_loss_plan" in report_service.build_daily_input(db, today)


# ---------- 当前体重用趋势值、期限按速度现算 ----------

def test_current_weight_and_deadline(client, db, plan_env):
    from app.models import Weight
    from app.services import goal_plan

    today = plan_env
    current = goal_plan.current_weight(db, today)
    assert current.basis == "trend" and current.kg == 80.0 and "4 次称重的趋势值" in current.label

    # 按速度定的计划：期限按当前趋势体重现算，不用保存那天存下的日期
    goals = settings_store.load(db, Goals).model_copy(update={
        "pace_mode": "rate", "weekly_loss_kg": 0.5, "target_date": today + timedelta(days=200)})
    assert goal_plan.effective_target_date(goals, 80.0, today) == today + timedelta(days=28)
    # 按日期定的：用设定的日期；过期了就没有期限
    goals = goals.model_copy(update={"pace_mode": "date"})
    assert goal_plan.effective_target_date(goals, 80.0, today) == today + timedelta(days=200)
    goals = goals.model_copy(update={"target_date": today})
    assert goal_plan.effective_target_date(goals, 80.0, today) is None

    # 称重不够 3 次：退回最近一次称重
    for d in (21, 14):
        db.delete(db.get(Weight, today - timedelta(days=d)))
    db.commit()
    current = goal_plan.current_weight(db, today)
    assert current.basis == "latest" and current.kg == 80.0 and "最近一次称重" in current.label


def test_weight_page_and_review_show_plan(client, plan_env):
    today = plan_env
    target_date = today + timedelta(days=40)
    weight = client.get("/weight").text
    assert "期限" not in weight.split("体重趋势")[0]                     # 还没设计划
    assert "减重计划进度" not in client.get("/reports").text

    client.post("/settings/goals", data=_form(target_date=target_date.isoformat()))
    weight = client.get("/weight").text
    assert f"期限 {md_text(target_date)} · 剩 40 天" in weight
    assert f"按近 28 天速度预计 {md_text(today + timedelta(days=20))} 达标（早 20 天）" in weight

    review = client.get("/reports", params={"kind": "weekly", "date": today.isoformat()}).text
    assert "减重计划进度" in review and "−0.35 kg" in review and "−0.7 kg" in review
    assert "计划的 200%" in review and "早 20 天" in review and "近 28 天 4 次称重的趋势值" in review


def test_small_fixes(client, anon_client):
    assert anon_client.get("/favicon.ico").status_code == 200                   # 不需要登录
    assert anon_client.get("/favicon.ico").headers["content-type"].startswith("image/svg+xml")
    home = client.get("/").text
    assert 'rel="icon"' in home and "<span>更多</span></a>" in home             # 手机底部导航改为 5 格（回顾进「更多」）
    balance = client.get("/balance").text                                    # 回到周期回顾：用顶部的文件夹标签
    assert 'class="folder-tab" href="/reports?kind=weekly"' in balance and 'href="/balance" aria-current="page"' in balance
    tomorrow = (today_local() + timedelta(days=1)).isoformat()
    assert f'min="{tomorrow}"' in client.post("/settings/goals/plan", data=_form()).text
