"""任务 022 综合测试：
A. 今天不计入周期统计
B. 补历史白水脚本
C. 动作库 / 食物库使用次数和最近使用现算
D. 训练评估力量进步表状态标签与前端筛选
E. 手动运动可修改
F. .st-few 样式、404 页面、首页围度卡不换行
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import Base, new_session
from app.models import Exercise, Food, MealEntry, Movement, WaterLog, Weight, WorkoutEntry, WorkoutSet
from app.services import dashboard as dash
from app.services import diary as diary_service
from app.services import exercise as exercise_service
from app.services import foods as food_service
from app.services import movements as mv
from app.services import progress as progress_service
from app.services import quick_entry
from app.services import reports as report_service
from app.services import review as review_service
from app.services import summary as summary_service
from app.services import workouts as ws
from app.settings_store import Goals, Profile
from app.timeutil import md_text, today_local

ROOT = Path(__file__).resolve().parent.parent


# =====================================================================
# A. 今天不计入周期统计
# =====================================================================

def test_period_summary_excludes_in_progress_day_and_keeps_finished_period():
    d1, d2, d3 = date(2026, 11, 20), date(2026, 11, 21), date(2026, 11, 22)
    ex_today = Exercise(id=1, local_date=d3, source="manual", name="快走", kcal=250.0, duration_min=40.0, volume=1000.0)
    days = [
        summary_service.DaySummary(day=d1, intake=Nutrition(kcal=2000, protein=160, fat=60, carbs=205),
                                   complete=True, exercise_kcal=0.0, exercise_for_balance=0.0,
                                   weight=80.0, weight_avg7=80.0, tdee=2400.0, balance=-400.0, in_progress=False),
        summary_service.DaySummary(day=d2, intake=Nutrition(kcal=1800, protein=140, fat=60, carbs=175),
                                   complete=True, exercise_kcal=200.0, exercise_for_balance=200.0,
                                   weight=79.8, weight_avg7=79.9, tdee=2600.0, balance=-800.0, in_progress=False),
        summary_service.DaySummary(day=d3, intake=Nutrition(kcal=900, protein=60, fat=20, carbs=120),
                                   complete=True, exercise_kcal=250.0, exercise_for_balance=250.0,
                                   exercises=[ex_today], weight=79.5, weight_avg7=79.7, tdee=2650.0,
                                   balance=-1750.0, in_progress=True),
    ]
    assert days[0].counted is True
    assert days[2].complete is True and days[2].counted is False

    p = summary_service.period_summary(days)
    assert p.in_progress_day is True
    assert p.days == 2
    assert p.complete_days == 2
    assert p.avg_intake_kcal == pytest.approx(1900.0)
    assert p.avg_protein_g == pytest.approx(150.0)
    assert p.avg_balance == pytest.approx(-600.0)
    # 运动和体重照旧包含今天
    assert p.exercise_count == 1
    assert p.exercise_kcal_total == pytest.approx(450.0)
    assert p.training_volume_kg == pytest.approx(1000.0)
    assert p.weight_end == pytest.approx(79.7)
    assert p.avg_weight == pytest.approx((80.0 + 79.8 + 79.5) / 3)

    # 已结束的周期（不含今天）结果不变
    finished_days = days[:2]
    pf = summary_service.period_summary(finished_days)
    assert pf.in_progress_day is False
    assert pf.days == 2 and pf.complete_days == 2
    assert pf.avg_intake_kcal == pytest.approx(1900.0)
    assert pf.avg_balance == pytest.approx(-600.0)


def test_adherence_and_dashboard_charts_exclude_today():
    d1, d2 = date(2026, 11, 21), date(2026, 11, 22)
    days = [
        summary_service.DaySummary(day=d1, intake=Nutrition(kcal=2000, protein=150), complete=True,
                                   exercise_kcal=0, exercise_for_balance=0, tdee=2400, balance=-400, in_progress=False),
        summary_service.DaySummary(day=d2, intake=Nutrition(kcal=2500, protein=180), complete=True,
                                   exercise_kcal=0, exercise_for_balance=0, tdee=2400, balance=100, in_progress=True),
    ]
    goals = Goals(kcal=2000, protein_g=150, water_ml=2000, sodium_mg=2000)
    water = {d1: 2100.0, d2: 300.0}
    sodium = {d1: 1800.0, d2: 2600.0}
    ad = {r.key: (r.met, r.total) for r in review_service.adherence(days, goals, water, sodium)}
    assert ad == {"kcal": (1, 1), "protein": (1, 1), "water": (1, 1), "sodium": (1, 1)}

    # balance_chart 不画今天
    bal = dash.balance_chart(days)
    assert bal["series"][0]["data"] == [-400, None]
    assert bal["series"][1]["data"] == [None, None]

    # intake_chart 照常画今天，且今天不算超标
    inc = dash.intake_chart(days, goals)
    assert inc["series"][0]["data"] == [2000, 2500]
    assert inc["series"][0]["tones"] == ["", "hi"]


def test_day_row_and_period_vs_daily_ai_input(client):
    today = today_local()
    d_in_prog = summary_service.DaySummary(
        day=today, intake=Nutrition(kcal=1200, protein=80, fat=40, carbs=120), complete=True,
        exercise_kcal=0, exercise_for_balance=0, in_progress=True,
    )
    d_done = summary_service.DaySummary(
        day=today - timedelta(days=1), intake=Nutrition(kcal=1800, protein=120, fat=50, carbs=200), complete=True,
        exercise_kcal=0, exercise_for_balance=0, in_progress=False,
    )
    row_today = report_service._day_row(d_in_prog)
    row_done = report_service._day_row(d_done)
    assert row_today["in_progress"] is True
    assert "in_progress" not in row_done
    assert "in_progress=true 的那一天还没结束，不计入 period_summary 的平均值、完整记录日和能量差核对。" in report_service._NOTES

    with new_session() as db:
        start, end = report_service.period_bounds("weekly", today)
        period_in = report_service.build_period_input(db, "weekly", start, end)
        daily_in = report_service.build_daily_input(db, today)
    assert period_in["daily_rows"][-1].get("in_progress") is True
    assert any("in_progress=true 的那一天还没结束" in n for n in period_in["notes"])
    # 每日总结的输入不变
    assert "in_progress" not in daily_in["today"]
    assert not any("in_progress=true" in n for n in daily_in["notes"])


def test_reports_first_day_is_today_and_in_progress_ui(client, monkeypatch):
    """本期第一天就是今天时：上期只取对应 1 天且视为进行中（饮食为空、运动有数），不报错；
    今天周日时：上期运动包含上周日、上期平均摄入不含上周日。"""
    from app.routers import reports as reports_router
    from app.services import summary as summary_mod

    # 1. 本期第一天是周一（2024-06-10），上期周一 2024-06-03 有饮食和运动
    monday = date(2024, 6, 10)
    prev_monday = date(2024, 6, 3)
    created_meals: list[int] = []
    created_exs: list[int] = []
    try:
        with new_session() as db:
            m1 = MealEntry(local_date=prev_monday, meal="lunch", food_name="周一餐", grams=100,
                           kcal=1800, protein=120, fat=50, carbs=200)
            e1 = Exercise(local_date=prev_monday, source="manual", name="周一快走", duration_min=30, kcal=200.0)
            e2 = Exercise(local_date=monday, source="manual", name="今天快走", duration_min=45, kcal=300.0)
            db.add_all([m1, e1, e2])
            db.flush()
            created_meals.append(m1.id)
            created_exs.extend([e1.id, e2.id])
            db.commit()

        monkeypatch.setattr(reports_router, "today_local", lambda: monday)
        monkeypatch.setattr(summary_mod, "today_local", lambda: monday)
        monkeypatch.setattr(report_service, "now_local", lambda: datetime(2024, 6, 10, 12, 0))
        resp = client.get("/reports", params={"kind": "weekly", "date": monday.isoformat()})
        assert resp.status_code == 200
        html = resp.text
        assert "今天进行中，不计入" in html
        assert '<span class="muted">进行中</span>' in html
        assert "上期也只取前 0 天来比" in html
        assert "300 kcal" in html and "200 kcal" in html

        with new_session() as db:
            pin = report_service.build_period_input(db, "weekly", monday, monday + timedelta(days=6))
        assert pin["period_summary"]["days"] == 0 and pin["period_summary"]["workouts"] == 1
        assert pin["previous_period_summary"]["days"] == 0
        assert pin["previous_period_summary"]["avg_intake_kcal"] is None
        assert pin["previous_period_summary"]["workouts"] == 1
        assert pin["previous_period_summary"]["exercise_kcal_total_est"] == 200

        # 2. 今天周日（2024-06-16）：上周一到周六吃 2000 kcal，上周日（06-09）吃 1000 kcal 且有 260 kcal 运动
        sunday = date(2024, 6, 16)
        prev_sunday = date(2024, 6, 9)
        with new_session() as db:
            # 06-04 ~ 06-08 每天 2000 kcal（加上 06-03 的 1800 kcal，前 6 天平均 (1800 + 2000*5)/6 = 1966.67）
            for off in range(1, 6):
                m = MealEntry(local_date=prev_monday + timedelta(days=off), meal="lunch", food_name="日常餐",
                              grams=100, kcal=2000, protein=150, fat=60, carbs=200)
                db.add(m)
                db.flush()
                created_meals.append(m.id)
            # 上周日 06-09 故意吃 1000 kcal（如果误计入平均会拉低到 1829），并加一条周日运动 260 kcal
            m_psun = MealEntry(local_date=prev_sunday, meal="lunch", food_name="上周日餐",
                               grams=100, kcal=1000, protein=70, fat=30, carbs=110)
            e_psun = Exercise(local_date=prev_sunday, source="manual", name="上周日快走", duration_min=40, kcal=260.0)
            db.add_all([m_psun, e_psun])
            db.flush()
            created_meals.append(m_psun.id)
            created_exs.append(e_psun.id)
            db.commit()

        monkeypatch.setattr(reports_router, "today_local", lambda: sunday)
        monkeypatch.setattr(summary_mod, "today_local", lambda: sunday)
        monkeypatch.setattr(report_service, "now_local", lambda: datetime(2024, 6, 16, 18, 0))

        # AI 周总结输入：上期平均摄入不含上周日（1967 kcal、6/6 天），上期运动含上周日（2 次、460 kcal）
        with new_session() as db:
            sun_in = report_service.build_period_input(db, "weekly", monday, sunday)
        prev_sum = sun_in["previous_period_summary"]
        assert prev_sum["start"] == "2024-06-03" and prev_sum["end"] == "2024-06-09"
        assert prev_sum["days"] == 6 and prev_sum["complete_log_days"] == 6
        assert prev_sum["avg_intake_kcal"] == 1967
        assert prev_sum["workouts"] == 2 and prev_sum["exercise_kcal_total_est"] == 460

        # 周回顾页面同样体现：上期平均摄入 1967 kcal（不含上周日）、上期运动 2 次 / 460 kcal（含上周日）、前 6 天说明
        sun_html = client.get("/reports", params={"kind": "weekly", "date": sunday.isoformat()}).text
        assert f"上期同期 <small class=\"muted\">{md_text(date(2024, 6, 3))} ~ {md_text(date(2024, 6, 9))}</small>" in sun_html
        assert "1967 kcal" in sun_html
        assert "2 次" in sun_html and "460 kcal" in sun_html
        assert "6 天 / 6" in sun_html
        assert "上期也只取前 6 天来比" in sun_html
    finally:
        with new_session() as db:
            for mid in created_meals:
                row = db.get(MealEntry, mid)
                if row:
                    db.delete(row)
            for eid in created_exs:
                row = db.get(Exercise, eid)
                if row:
                    db.delete(row)
            db.commit()

    # 3. 能量平衡页今天一行显示「进行中」
    monkeypatch.undo()
    bal_html = client.get("/balance").text
    assert '<span class="muted">进行中</span>' in bal_html


def test_recovery_block_days_excludes_today(client):
    today = today_local()
    with new_session() as db:
        params = progress_service.eval_params(db)
        rec_today = progress_service.recovery_block(db, today, params)
        rec_past = progress_service.recovery_block(db, today - timedelta(days=5), params)
    assert rec_today["days"] == progress_service.RECOVERY_DAYS - 1
    assert rec_past["days"] == progress_service.RECOVERY_DAYS


# =====================================================================
# C. 动作库 / 食物库使用次数和最近使用现算
# =====================================================================

def test_food_usage_computed_from_meal_entries(client):
    prefix = "现算食物"
    f_ids: list[int] = []
    try:
        with new_session() as db:
            fa = food_service.create_food(db, food_service.FoodData(
                name=prefix + "A", state="na", per100=Nutrition(kcal=100, protein=10, fat=1, carbs=10)))
            fb = food_service.create_food(db, food_service.FoodData(
                name=prefix + "B", state="na", per100=Nutrition(kcal=100, protein=10, fat=1, carbs=10)))
            # 故意在旧列写入错误值，确保不会被读取
            fa.use_count, fa.last_used_at = 999, datetime(2026, 11, 22, 10, 0)
            fb.use_count, fb.last_used_at = 0, None
            db.commit()
            f_ids = [fa.id, fb.id]

            # 实际记录：B 用过 2 次（最近 2025-08-10），A 用过 1 次（2025-08-05）
            e1 = diary_service.add_entry(db, date(2025, 8, 5), "lunch", fa, 100)
            e2 = diary_service.add_entry(db, date(2025, 8, 1), "lunch", fb, 100)
            e3 = diary_service.add_entry(db, date(2025, 8, 10), "dinner", fb, 100)

            page = food_service.list_foods(db, food_service.FoodQuery(q=prefix, sort="use"))
            assert [f.id for f in page.foods] == [fb.id, fa.id]
            assert page.usage[fb.id] == (2, date(2025, 8, 10))
            assert page.usage[fa.id] == (1, date(2025, 8, 5))

            # 搜索排序 & 快速录入候选排序按现算值
            assert [f.id for f in food_service.search_foods(db, prefix)] == [fb.id, fa.id]
            refs, _ = quick_entry._food_refs(db)
            ref_map = {r.id: r.use_count for r in refs}
            assert ref_map[fb.id] == 2 and ref_map[fa.id] == 1

            # 按最近使用正序 / 倒序
            by_last = food_service.list_foods(db, food_service.FoodQuery(q=prefix, sort="last", desc=True))
            assert [f.id for f in by_last.foods] == [fb.id, fa.id]

            # 删除 B 最新一条记录后，B 次数变 1、最近使用退回 2025-08-01，A（08-05）排到前面
            diary_service.delete_entry(db, e3)
            page2 = food_service.list_foods(db, food_service.FoodQuery(q=prefix, sort="use"))
            assert [f.id for f in page2.foods] == [fa.id, fb.id]
            assert page2.usage[fb.id] == (1, date(2025, 8, 1))

            # 删除所有记录后变成 0 次、最近使用 None
            diary_service.delete_entry(db, e1)
            diary_service.delete_entry(db, e2)
            page3 = food_service.list_foods(db, food_service.FoodQuery(q=prefix, sort="count"))
            assert page3.usage[fa.id] == (0, None) and page3.usage[fb.id] == (0, None)
    finally:
        with new_session() as db:
            for fid in f_ids:
                db.query(MealEntry).filter(MealEntry.food_id == fid).delete()
                row = db.get(Food, fid)
                if row:
                    db.delete(row)
            db.commit()


def test_movement_usage_computed_from_workouts(client):
    prefix = "现算动作"
    m_ids: list[int] = []
    ex_ids: list[int] = []
    try:
        with new_session() as db:
            ma = mv.create_movement(db, mv.MovementData(
                name=prefix + "A", body_part="胸", equipment="哑铃", log_type="weight_reps", intensity="compound"))
            mb = mv.create_movement(db, mv.MovementData(
                name=prefix + "B", body_part="胸", equipment="哑铃", log_type="weight_reps", intensity="compound"))
            # 故意在旧列写假值，验证不被读取
            ma.use_count, ma.last_used_at = 50, datetime(2026, 11, 22, 9, 0)
            mb.use_count, mb.last_used_at = 0, None
            db.commit()
            m_ids = [ma.id, mb.id]
            # 旧列虽然是 50，但没有真实记录，所以 is_used=False、可删除
            assert mv.is_used(db, ma) is False and mv.can_delete(db, ma) is True

            # 创建 2 次训练：训练 1 含 B（同一训练里出现两次仍计 1 次），训练 2 含 A 和 B
            ex1 = Exercise(local_date=date(2025, 9, 1), source="workout", name="胸1", kcal=200)
            ex1.entries.append(WorkoutEntry(movement_id=mb.id, sort=0, movement_name=mb.name,
                                            log_type=mb.log_type, intensity=mb.intensity, per_side=False))
            ex1.entries.append(WorkoutEntry(movement_id=mb.id, sort=1, movement_name=mb.name,
                                            log_type=mb.log_type, intensity=mb.intensity, per_side=False))
            ex2 = Exercise(local_date=date(2025, 9, 10), source="workout", name="胸2", kcal=220)
            ex2.entries.append(WorkoutEntry(movement_id=ma.id, sort=0, movement_name=ma.name,
                                            log_type=ma.log_type, intensity=ma.intensity, per_side=False))
            ex2.entries.append(WorkoutEntry(movement_id=mb.id, sort=1, movement_name=mb.name,
                                            log_type=mb.log_type, intensity=mb.intensity, per_side=False))
            db.add_all([ex1, ex2])
            db.commit()
            ex_ids = [ex1.id, ex2.id]

            # B 练了 2 次（09-10），A 练了 1 次（09-10）→ B 排在 A 前面
            page = mv.list_movements(db, mv.MovementQuery(q=prefix, sort="use"))
            assert [m.id for m in page.movements] == [mb.id, ma.id]
            assert page.usage[mb.id] == (2, date(2025, 9, 10))
            assert page.usage[ma.id] == (1, date(2025, 9, 10))
            assert [m.id for m in mv.search_movements(db, prefix)] == [mb.id, ma.id]
            assert mv.is_used(db, ma) is True and mv.can_delete(db, ma) is False

            # 页面表格展示记录日期
            html = client.get("/movements/table", params={"q": prefix}).text
            assert md_text(date(2025, 9, 10)) in html

            # 编辑训练 2：把 B 换成 A（这里用 save_workout 或直接替换 entry），B 减少到 1 次（09-01）
            wf = ws.WorkoutForm(
                day="2025-09-10", name="胸2",
                entries=[ws.DraftEntry(key="e0", movement_id=ma.id, name=ma.name, name_en="", body_part="胸",
                                       log_type=ma.log_type, intensity=ma.intensity, per_side=False, met=None,
                                       sets=[{"w": "20", "r": "10", "s": "", "m": "", "d": "", "v": "", "i": "",
                                              "rpe": "", "kind": "work"}])],
            )
            ws.save_workout(db, wf, ex2)
            page2 = mv.list_movements(db, mv.MovementQuery(q=prefix, sort="last", desc=True))
            assert page2.usage[ma.id] == (1, date(2025, 9, 10))
            assert page2.usage[mb.id] == (1, date(2025, 9, 1))
            assert [m.id for m in page2.movements] == [ma.id, mb.id]

            # 删除训练 1 后，B 变 0 次且恢复可删
            db.delete(ex1)
            db.commit()
            ex_ids.remove(ex1.id)
            assert mv.is_used(db, mb) is False and mv.can_delete(db, mb) is True
            page3 = mv.list_movements(db, mv.MovementQuery(q=prefix, sort="use"))
            assert page3.usage[mb.id] == (0, None)
    finally:
        with new_session() as db:
            for eid in ex_ids:
                row = db.get(Exercise, eid)
                if row:
                    db.delete(row)
            for mid in m_ids:
                row = db.get(Movement, mid)
                if row:
                    db.delete(row)
            db.commit()


# =====================================================================
# D. 训练评估力量进步表状态标签与筛选
# =====================================================================

def test_evaluation_status_pills_and_filter_markup(client):
    today = today_local()
    ex_ids: list[int] = []
    try:
        with new_session() as db:
            m = db.scalars(select(Movement).where(Movement.name == "哑铃平板卧推")).first()
            for i in range(3):
                ex = Exercise(local_date=today - timedelta(days=14 - i * 5), source="workout", name="胸部训练", kcal=200)
                ent = WorkoutEntry(movement_id=m.id, sort=0, movement_name=m.name, log_type=m.log_type,
                                   intensity=m.intensity, per_side=m.per_side)
                ent.sets.append(WorkoutSet(sort=0, weight_kg=20.0 + i * 2.5, reps=10, warmup=False))
                ex.entries.append(ent)
                db.add(ex)
                db.flush()
                ex_ids.append(ex.id)
            db.commit()
        html = client.get("/exercise/evaluation").text
        # 去掉了最后的「状态」列，状态胶囊在动作名单元格里
        assert "<th>趋势</th></tr></thead>" in html
        assert "data-status=" in html
        assert 'data-status-filter' in html
        assert 'data-eval-filter-bar' in html
        assert 'data-eval-filter-clear' in html
    finally:
        with new_session() as db:
            for eid in ex_ids:
                row = db.get(Exercise, eid)
                if row:
                    db.delete(row)
            db.commit()


# =====================================================================
# E. 手动运动可修改
# =====================================================================

def test_manual_exercise_update_met_date_watch_and_404(client):
    today = today_local()
    d_old = today - timedelta(days=10)
    d_new = today - timedelta(days=2)
    created_ex_ids: list[int] = []
    created_weights: list[date] = []

    try:
        with new_session() as db:
            for d, kg in ((d_old, 80.0), (d_new, 70.0)):
                if db.get(Weight, d) is None:
                    db.add(Weight(local_date=d, weight_kg=kg, source="manual"))
                    created_weights.append(d)
                else:
                    db.get(Weight, d).weight_kg = kg
            db.commit()
            # 1. MET 估算手动运动（快走 MET=4.3）
            met_ex = exercise_service.add_manual(db, d_old, "walk_brisk", 30.0, None, "快走")
            watch_ex = exercise_service.add_manual(db, d_old, "", 40.0, 350.0, "手表骑行")
            workout_ex = Exercise(local_date=d_old, source="workout", name="胸部训练", kcal=250.0)
            db.add(workout_ex)
            db.commit()
            created_ex_ids = [met_ex.id, watch_ex.id, workout_ex.id]
            old_kcal = met_ex.kcal

        # 运动页对手动运动显示「修改」入口
        page = client.get("/exercise", params={"day": d_old.isoformat()}).text
        assert f'hx-post="/exercise/{met_ex.id}/manual"' in page
        assert f'hx-post="/exercise/{watch_ex.id}/manual"' in page
        assert f'hx-post="/exercise/{workout_ex.id}/manual"' not in page

        # 2. 改时长：60 分钟，仍在 d_old（80 kg）
        r1 = client.post(f"/exercise/{met_ex.id}/manual",
                         data={"date": d_old.isoformat(), "minutes": "60", "month": d_old.strftime("%Y-%m"), "day": d_old.isoformat()})
        assert r1.status_code == 200
        expected_1 = 4.3 * 80.0 * 1.0
        assert f"已修改「快走」：{old_kcal:.0f} → {expected_1:.0f} kcal（估算值）" in r1.text
        with new_session() as db:
            refreshed = db.get(Exercise, met_ex.id)
            assert refreshed.duration_min == pytest.approx(60.0)
            assert refreshed.kcal == pytest.approx(expected_1)
            assert refreshed.breakdown["manual"]["minutes"] == pytest.approx(60.0)
            assert refreshed.breakdown["manual"]["weight_kg"] == pytest.approx(80.0)

        # 3. 改日期到 d_new（70 kg）：按新日期体重重算，且月历跳到新日期
        r2 = client.post(f"/exercise/{met_ex.id}/manual",
                         data={"date": d_new.isoformat(), "minutes": "60", "month": d_old.strftime("%Y-%m"), "day": d_old.isoformat()})
        expected_2 = 4.3 * 70.0 * 1.0
        assert f"已修改「快走」：{expected_1:.0f} → {expected_2:.0f} kcal（估算值）" in r2.text
        assert f"{d_new.month} 月 {d_new.day} 日" in r2.text
        with new_session() as db:
            refreshed = db.get(Exercise, met_ex.id)
            assert refreshed.local_date == d_new
            assert refreshed.weight_kg_used == pytest.approx(70.0)
            assert refreshed.kcal == pytest.approx(expected_2)

        # 4. 未来日期报错
        future = (today + timedelta(days=1)).isoformat()
        r_fut = client.post(f"/exercise/{met_ex.id}/manual",
                            data={"date": future, "minutes": "30", "month": "", "day": d_new.isoformat()})
        assert "不能记录未来的日期" in r_fut.text

        # 5. 手表实测改 kcal（时长可空）
        r_watch = client.post(f"/exercise/{watch_ex.id}/manual",
                              data={"date": d_new.isoformat(), "minutes": "", "kcal": "420",
                                    "month": "", "day": d_old.isoformat()})
        assert "已修改「手表骑行」：350 → 420 kcal" in r_watch.text and "估算值" not in r_watch.text.split("已修改「手表骑行」")[1][:30]
        with new_session() as db:
            w = db.get(Exercise, watch_ex.id)
            assert w.local_date == d_new and w.duration_min is None and w.kcal == pytest.approx(420.0) and w.method == "watch"

        # 6. 对按组训练调用返回 404
        r_404 = client.post(f"/exercise/{workout_ex.id}/manual",
                            data={"date": d_old.isoformat(), "minutes": "30"})
        assert r_404.status_code == 404
    finally:
        with new_session() as db:
            for eid in created_ex_ids:
                row = db.get(Exercise, eid)
                if row:
                    db.delete(row)
            for d in created_weights:
                row = db.get(Weight, d)
                if row:
                    db.delete(row)
            db.commit()


# =====================================================================
# F. 三处小修：.st-few、404 页面、首页围度卡不换行
# =====================================================================

def test_not_found_html_vs_htmx_and_json(client):
    # 浏览器直接访问（GET + Accept: text/html）→ 404 HTML 页面，带侧边栏和按钮
    resp = client.get("/exercise/workout/999999", headers={"Accept": "text/html,application/xhtml+xml"})
    assert resp.status_code == 404
    assert "text/html" in resp.headers["content-type"]
    html = resp.text
    assert "没有找到" in html
    assert "训练记录不存在" in html
    assert "返回上一页" in html
    assert "回到首页" in html
    assert 'class="sidenav"' in html

    # 未匹配路径也返回友好 HTML
    resp_missing = client.get("/no-such-page-022", headers={"Accept": "text/html"})
    assert resp_missing.status_code == 404
    assert "没有找到" in resp_missing.text

    # HTMX 请求仍返回 JSON
    resp_hx = client.get("/exercise/workout/999999",
                         headers={"Accept": "text/html", "HX-Request": "true"})
    assert resp_hx.status_code == 404
    assert resp_hx.json() == {"detail": "训练记录不存在"}

    # 非 HTML Accept 仍返回 JSON
    resp_api = client.get("/exercise/workout/999999", headers={"Accept": "application/json"})
    assert resp_api.status_code == 404
    assert resp_api.json() == {"detail": "训练记录不存在"}


def test_css_st_few_and_measures_nowrap():
    css = (ROOT / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".st-steady, .st-few, .st-m-low { background: #EEF0F4; color: var(--ink3); }" in css
    assert ".st-plateau { background: var(--warn-bg); color: var(--warn-fg); }" in css
    assert ".st-idle { background: #EEF0F4; color: var(--ink3); border: 1px dashed #B4B8C8; }" in css
    assert ".sum-m-top > span { white-space: nowrap; flex-shrink: 0; }" in css
