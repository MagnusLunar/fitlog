"""任务 046 验收测试：体重页手机版压缩、短日期控件、通用 ⓘ 折叠、围度展开全部、运动页两小项。"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select

from app.db import new_session
from app.models import Measurement, Weight
from app.services import measurement as measurement_service
from app.services import weight as weight_service
from app.timeutil import md_text, today_local

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


def test_weight_page_mobile_structure_and_goal_numbers(client):
    """体重页带 page-weight、紧凑顶栏、4 处 ⓘ、短日期属性，且主卡目标小节保留全部数字。"""
    today = today_local()
    start_day = today - timedelta(days=20)
    mid_day = today - timedelta(days=10)
    try:
        client.post("/settings/goals", data={"target_weight_kg": "78", "protein_per_kg": "1.8"})
        with new_session() as db:
            weight_service.set_weight(db, start_day, 85.0, "manual")
            weight_service.set_weight(db, mid_day, 82.5, "manual")
            weight_service.set_weight(db, today, 80.1, "manual")

        html = client.get("/weight", params={"range": "90"}).text
        assert "page-weight" in html
        assert 'class="mx-top w-mob-top"' in html
        assert 'href="#measurements"' in html
        # 体重、手动体脂和围度三个表单都启用通用短日期控件
        assert html.count("data-short-date") == 3
        assert 'hx-post="/weight/body-fat"' in html
        # 4 处 ⓘ 触发器与对应说明正文都在
        for tip_id in ("weight-record-tip", "weight-chart-tip", "weight-month-tip", "weight-measure-tip"):
            assert f'data-info-toggle="{tip_id}"' in html
            assert f'id="{tip_id}"' in html
        assert "每天一条；同一天再次记录会覆盖之前的值。" in html
        assert "圆点是每次实际称重" in html
        assert "点某一天查看或删除当天的记录" in html
        assert "只填这次量了的部位" in html

        # 提取主卡合并的目标小节，核对全部数字（目标、还差、起点体重、开始日期、已减、百分比）
        m = re.search(r'<div class="w-hero-goal">(.*?)</div>\s*</article>', html, re.S)
        assert m, "缺少主卡合并目标小节 .w-hero-goal"
        hero_goal = m.group(1)
        assert "目标 78 kg" in hero_goal
        assert "还差 2.1 kg" in hero_goal
        assert f"从 85 kg（{md_text(start_day)}）开始" in hero_goal
        assert "已减 4.9 kg" in hero_goal
        assert "完成 70%" in hero_goal
        # 电脑版独立目标卡依然保留
        assert "距目标 78 kg" in html
    finally:
        with new_session() as db:
            for d in (start_day, mid_day, today):
                row = db.get(Weight, d)
                if row is not None:
                    db.delete(row)
            db.commit()


def test_weight_hero_goal_empty_state_without_goal(client):
    """未设置目标体重时，主卡目标小节展示空状态和设置链接。"""
    client.post("/settings/goals", data={"target_weight_kg": "", "protein_per_kg": "1.8"})
    html = client.get("/weight").text
    m = re.search(r'<div class="w-hero-goal">(.*?)</div>\s*</article>', html, re.S)
    assert m
    assert "还没有设定目标体重" in m.group(1)
    assert 'href="/settings"' in m.group(1)


def test_measurements_history_collapse_over_and_within_five(client):
    """围度历史 >5 条时有「展开全部（N 条）」且 HTML 包含全部行；≤5 条时不显示该按钮。"""
    base = date(2021, 6, 1)
    days = [base + timedelta(days=i * 3) for i in range(7)]
    try:
        # 先写入 3 条（≤5 条）
        with new_session() as db:
            for i, d in enumerate(days[:3]):
                measurement_service.set_value(db, d, "waist", 90.0 - i * 0.5, commit=False)
            db.commit()

        html_3 = client.get("/weight").text
        assert "展开全部" not in html_3
        assert "data-measure-toggle" not in html_3
        assert 'class="w-m-extra"' not in html_3
        for d in days[:3]:
            assert d.isoformat() in html_3

        # 再补 4 条，共 7 条（>5 条）
        with new_session() as db:
            for i, d in enumerate(days[3:], start=3):
                measurement_service.set_value(db, d, "waist", 90.0 - i * 0.5, commit=False)
            db.commit()

        html_7 = client.get("/weight").text
        assert "展开全部（7 条）" in html_7
        assert 'data-measure-toggle data-total="7"' in html_7
        # HTML 里仍然包含全部 7 行（且多余的 2 行带 w-m-extra 类）
        assert html_7.count('class="w-m-extra"') == 2
        for d in days:
            assert d.isoformat() in html_7
            assert f">{md_text(d)}<" in html_7
        # 窄屏会把各项折行，每个数值要自带部位标签，不依赖上方表头。
        assert '<span class="w-mob-only">腰围 </span>89.5' in html_7
        # 手机简称表头和删除按钮 ✕ 都在
        for short in ("胸围", "腰围", "臀围", "上臂", "大腿", "小腿"):
            assert f'<span class="w-mob-only">{short}</span>' in html_7
        assert 'hx-post="/measurements/delete"' in html_7
        assert '>✕<' in html_7
    finally:
        with new_session() as db:
            for row in db.scalars(
                select(Measurement).where(
                    Measurement.local_date >= base,
                    Measurement.local_date <= days[-1],
                )
            ):
                db.delete(row)
            db.commit()


def test_exercise_mobile_small_fixes_and_generic_assets():
    """静态检查运动页两小项与通用短日期 / ⓘ 脚本。"""
    css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".mx-bars span { font-size: 10px;" in css
    assert ".mx-bars span { font-size: 9.5px;" not in css
    assert "body.page-exercise .ex-actions" in css
    assert "flex-wrap: nowrap;" in css
    assert "body.page-exercise .ex-actions:has(details.act-pop[open])" in css

    dp_js = (STATIC_DIR / "js" / "datepicker.js").read_text(encoding="utf-8")
    assert "data-short-date" in dp_js
    assert "date-short-wrap" in dp_js

    app_js = (STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "data-info-toggle" in app_js
    assert "data-measure-toggle" in app_js
    assert "data-smooth-scroll" in app_js
