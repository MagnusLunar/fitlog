"""任务 042：运动页手机版（概览、记录训练、子页面、双确认修复、保存条变量）测试。"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.models import Movement, TrainingDay, TrainingDayItem
from app.routers import exercise as exercise_router
from app.services import exercise as exercise_service
from app.templating import fmt_duration_short
from app.timeutil import today_local

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_fmt_duration_short():
    assert fmt_duration_short(155) == "2h35"
    assert fmt_duration_short(65) == "1h05"
    assert fmt_duration_short(120) == "2h"
    assert fmt_duration_short(45) == "45min"
    assert fmt_duration_short(0) == ""
    assert fmt_duration_short(None) == ""


def test_mobile_exercise_overview_empty_states(client):
    """没有训练日、今天没有运动时，手机概览空状态正常渲染且快捷按钮保留。"""
    resp = client.get("/exercise")
    assert resp.status_code == 200
    html = resp.text
    assert "本周还没有运动记录" in html
    assert "今天还没有运动" in html
    assert 'data-open-quick-modal' in html
    assert 'href="/exercise/workout/new"' in html
    assert "＋ 新建训练日" in html
    assert 'href="/exercise/days/new"' in html


def test_mobile_exercise_overview_structure_and_trends(client, db):
    """运动概览包含手机顶栏 3 个链接、趋势卡 2 周/4 周两套数据（4 周与电脑版一致）、训练日开始训练链接。"""
    today = today_local()
    # 造两条运动：今天一条，10 天前一条（落在 2 周和 4 周内）
    ex1 = exercise_service.add_manual(db, today, "walk_brisk", 40, None, "快走")
    ex2 = exercise_service.add_manual(db, today - timedelta(days=10), "run_8", 30, None, "慢跑")

    # 造一个训练日
    mv = Movement(
        name="042测试推胸",
        name_norm="042测试推胸",
        body_part="胸",
        equipment="器械",
        log_type="weight_reps",
        intensity="moderate",
        source="custom",
    )
    db.add(mv)
    db.flush()
    day = TrainingDay(name="042胸部日", name_norm="042胸部日")
    db.add(day)
    db.flush()
    db.add(TrainingDayItem(training_day_id=day.id, movement_id=mv.id))
    db.commit()

    try:
        # 校验 _context 里 4 周趋势与电脑版「近 4 周」一致
        ctx = exercise_router._context(db)
        desktop_4w = ctx["summaries"][1][1]
        mobile_4w = ctx["trend_4w"]["totals"]
        assert mobile_4w.active_days == desktop_4w.active_days
        assert mobile_4w.count == desktop_4w.count
        assert mobile_4w.minutes == pytest.approx(desktop_4w.minutes)
        assert mobile_4w.kcal == pytest.approx(desktop_4w.kcal)
        assert len(ctx["trend_2w"]["bars"]) >= 8
        assert len(ctx["trend_4w"]["bars"]) >= 22

        resp = client.get("/exercise")
        assert resp.status_code == 200
        html = resp.text
        assert "page-exercise" in html

        # 顶栏 3 个链接（训练日 / 训练评估 / 动作库）
        top_block = html.split('<header class="mx-top">')[1].split("</header>")[0]
        assert 'href="/exercise/days"' in top_block
        assert 'aria-label="训练日"' in top_block
        assert 'href="/exercise/evaluation"' in top_block
        assert 'aria-label="训练评估"' in top_block
        assert 'href="/movements"' in top_block
        assert 'aria-label="动作库"' in top_block

        # 趋势卡 2 周 / 4 周两套数据都在页面里
        assert 'data-mx-trend-tab="2w"' in html
        assert 'data-mx-trend-tab="4w"' in html
        assert 'data-mx-trend-pane="2w"' in html
        assert 'data-mx-trend-pane="4w" hidden' in html

        # 训练日卡片的开始训练链接
        tdays_block = html.split('<div class="mx-tdays">')[1].split('<article class="card mx-trend">')[0]
        assert f'href="/exercise/workout/new?day={day.id}"' in tdays_block
        assert "042胸部日" in tdays_block

        # 电脑版结构保留
        assert 'class="bento ex-bento"' in html
        assert 'class="month-card"' in html
    finally:
        db.delete(ex1)
        db.delete(ex2)
        db.delete(day)
        db.delete(mv)
        db.commit()


def test_evaluation_inline_script_no_duplicate_confirm(client):
    """evaluation.html 的内联脚本不再重复做 data-confirm，且 data-busy 在确认之后判断 defaultPrevented。"""
    tpl = (ROOT / "app" / "templates" / "evaluation.html").read_text(encoding="utf-8")
    script_m = re.search(r"<script>(.*)</script>", tpl, re.DOTALL)
    assert script_m is not None
    inline_js = script_m.group(1)
    assert "data-confirm" not in inline_js
    assert "window.confirm" not in inline_js
    assert "evt.defaultPrevented" in inline_js
    assert 'window.addEventListener("submit"' in inline_js


def test_mobile_workout_save_summary_initial_and_preview(client, db):
    """记录训练页初次渲染与 /exercise/workout/preview 返回均包含手机浮动保存条紧凑合计。"""
    mv = Movement(
        name="042卧推测试",
        name_norm="042卧推测试",
        body_part="胸",
        equipment="杠铃",
        log_type="weight_reps",
        intensity="vigorous",
        source="custom",
    )
    db.add(mv)
    db.commit()

    # 空训练页初次渲染
    resp = client.get("/exercise/workout/new")
    assert resp.status_code == 200
    html = resp.text
    assert "page-workout" in html
    assert 'class="mx-save-summary"' in html
    assert "还没有动作" in html
    assert 'data-mx-workout-help' in html
    assert 'data-replace-history' in html
    assert 'data-duration-warning' in html

    # 预览接口返回也带 .mx-save-summary 及更新后的合计
    prev = client.post(
        "/exercise/workout/preview",
        data={
            "date": today_local().isoformat(),
            "duration": "45",
            "name": "胸部训练",
            "entry": ["e1"],
            "e1_movement": str(mv.id),
            "e1_w": ["60", "60"],
            "e1_r": ["10", "10"],
            "e1_rpe": ["", ""],
            "e1_kind": ["work", "work"],
            "e1_note": "",
        },
    )
    assert prev.status_code == 200
    phtml = prev.text
    assert 'class="mx-save-summary"' in phtml
    assert "1 个动作 · 2 组" in phtml
    assert "训练量 1200 kg" in phtml


def test_mobile_subpages_back_links_and_shared_save_bar_var(client):
    """运动子页面带手机返回链接与 page-ex-sub；训练保存条与 .save-bar 共用 --save-bar-bottom。"""
    for url in ("/exercise/days", "/exercise/evaluation", "/movements"):
        r = client.get(url)
        assert r.status_code == 200
        assert "page-ex-sub" in r.text
        assert 'data-back-href="/exercise"' in r.text

    css = (ROOT / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert "body.page-workout article.workout-total" in css
    assert css.count("bottom: var(--save-bar-bottom);") >= 2
