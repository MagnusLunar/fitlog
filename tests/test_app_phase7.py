"""阶段 7 端到端：周期回顾（周 / 月）的数据与图表（不需要 LLM），AI 总结页的生成、列表、重新生成与删除。"""

import json
import re
from datetime import date, timedelta

import pytest

from app.db import new_session
from app.llm.client import LLMError
from app.models import AIReport, Exercise, Food, MealEntry, Weight
from app.services import reports as report_service
from app.timeutil import md_text, today_local

# 2025-03-03 是周一。本周 = 03-03 ~ 03-09，上一周 = 02-24 ~ 03-02
WEEK_START = date(2025, 3, 3)
PREV_START = date(2025, 2, 24)


@pytest.fixture(scope="module")
def seeded(client):
    client.post("/settings/profile", data={"sex": "male", "birth_year": "1990", "height_cm": "180", "activity": "sedentary"})
    client.post("/settings/goals", data={
        "target_weight_kg": "76", "kcal": "2000", "protein_g": "150", "fat_g": "60", "carbs_g": "215",
        "protein_per_kg": "1.8", "complete_day_min_kcal": "800",
    })
    client.post("/settings/exercise", data={"strength_met": "5", "default_cardio_met": "7", "adjust_strength": "1"})
    with new_session() as db:
        food = Food(name="测试套餐七", name_norm="测试套餐七", state="na", source="manual",
                    kcal=100.0, protein=8.0, fat=3.0, carbs=10.25)   # 8×4 + 3×9 + 10.25×4 = 100
        db.add(food)
        db.flush()
        # 上一周每天 2200 kcal；本周每天 1900 kcal，周六只记了 400 kcal，周日没记
        plan = {PREV_START + timedelta(days=i): 2200.0 for i in range(7)}
        plan.update({WEEK_START + timedelta(days=i): 1900.0 for i in range(5)})
        plan[WEEK_START + timedelta(days=5)] = 400.0
        for day, kcal in plan.items():
            db.add(MealEntry(local_date=day, meal="dinner", food_id=food.id, food_name=food.name, grams=kcal,
                             kcal=100.0, protein=8.0, fat=3.0, carbs=10.25))
        for i in range(14):                                   # 体重两周内从 82.0 匀速降到 80.7
            db.merge(Weight(local_date=PREV_START + timedelta(days=i), weight_kg=82.0 - 0.1 * i, source="manual"))
        db.add(Exercise(local_date=WEEK_START + timedelta(days=1), source="opengym", origin="webhook",
                        opengym_workout_id="w_phase7_a", name="Push", duration_min=60, kcal=380.0, kcal_net=300.0,
                        method="met", is_estimate=True, volume=8420.0, sets=17, reps=140,
                        prs_json=json.dumps([{"id": "0025", "name": "barbell bench press"}])))
        db.add(Exercise(local_date=WEEK_START + timedelta(days=3), source="manual", name="羽毛球", duration_min=60,
                        kcal=440.0, kcal_net=360.0, method="met", is_estimate=True))
        db.commit()
    return WEEK_START


def _charts(html):
    found = re.findall(r'<script type="application/json" id="chart-(\w+)">(.*?)</script>', html, re.S)
    return {key: json.loads(body) for key, body in found}


def _weekly(client, **params):
    return client.get("/reports", params={"kind": "weekly", "date": "2025-03-05", **params})


def test_weekly_review_period_and_comparison(client, seeded):
    html = _weekly(client).text
    assert "周回顾" in html and f"{md_text(date(2025, 3, 3))} ~ {md_text(date(2025, 3, 9))}" in html
    assert "这个周期还没有结束" not in html and "查看本周" in html
    # 本期对上期：平均摄入只统计 5 个完整记录日（周六 400 kcal 不完整、周日没记）
    assert "本期对上期" in html and "1900 kcal" in html and "2200 kcal" in html and "−300 kcal" in html
    assert "5 天 / 7" in html and "7 天 / 7" in html
    assert "2 次" in html and "8420 kg" in html and "820 kcal" in html and "2h" in html
    # 平均蛋白质 = 1900 × 8% = 152 g；本周平均体重 81.0 → 1.88 g/kg
    assert "152 g" in html and "1.88 g/kg" in html
    assert "实测反推的总消耗" in html
    assert "每日数据" in html and html.count("未记录") == 1 and "不完整" in html
    assert "7 日均值" not in html and "最好" not in html
    # 不再在这一页放 AI 评估，只留一个去 AI 总结页的链接
    assert "/ai?kind=weekly&amp;start=2025-03-03" in html and "生成 AI 评估" not in html


def test_adherence_days(client, seeded):
    html = _weekly(client).text
    # 热量 2000 ±10% = 1800–2200；蛋白质 ≥ 150 × 90% = 135 g：5 个完整记录日都达标（不完整的周六不计）
    assert re.search(r"热量达标</div>\s*<div class=\"stat-value\">5 <small>/ 5 天", html)
    assert re.search(r"蛋白质达标</div>\s*<div class=\"stat-value\">5 <small>/ 5 天", html)
    assert "1800–2200 kcal" in html and "不低于 135 g" in html
    # 饮水：周期内每天都算，没记的按 0；钠：这些食物没有钠数据，显示灰色「—」与小字说明
    assert re.search(r"饮水达标</div>\s*<div class=\"stat-value\">0 <small>/ 7 天", html)
    assert re.search(
        r'钠达标</div>\s*<div class="stat-value muted">—</div>\s*<div class="muted stat-empty-note">没有可判断的日子</div>',
        html,
    )
    assert '<div class="stat-value small muted">没有可判断的日子</div>' not in html
    # 上一周每天 2200：正好在上限上，算达标
    previous = client.get("/reports", params={"kind": "weekly", "date": "2025-02-26"}).text
    assert re.search(r"热量达标</div>\s*<div class=\"stat-value\">7 <small>/ 7 天", previous)


def test_adherence_rules_unit():
    from app.core.nutrition import Nutrition
    from app.services.review import adherence
    from app.services.summary import DaySummary
    from app.settings_store import Goals

    def day(n, kcal, protein, complete=True):
        return DaySummary(day=date(2025, 1, n), intake=Nutrition(kcal=kcal, protein=protein), complete=complete,
                          exercise_kcal=0, exercise_for_balance=0)

    days = [day(1, 1799, 100), day(2, 1800, 135), day(3, 2200, 134.9), day(4, 2201, 200), day(5, 500, 10, False),
            DaySummary(day=date(2025, 1, 6), intake=None, complete=False, exercise_kcal=0, exercise_for_balance=0)]
    goals = Goals(kcal=2000, protein_g=150, water_ml=2000, sodium_mg=2000)
    water = {date(2025, 1, 1): 2000, date(2025, 1, 2): 1999}
    sodium = {date(2025, 1, 1): 2000, date(2025, 1, 2): 2001, date(2025, 1, 9): 1}     # 9 号不在周期里
    rows = {r.key: (r.met, r.total) for r in adherence(days, goals, water, sodium)}
    assert rows == {"kcal": (2, 4), "protein": (2, 4), "water": (1, 6), "sodium": (1, 2)}
    assert adherence(days, Goals(water_ml=0, sodium_mg=0), {}, {}) == []                # 没设目标的项目不出现


@pytest.fixture(scope="module")
def girths(client, seeded):
    """这个模块用的围度记录；用完删掉，不影响其他测试文件里"第一次记录"的判断。"""
    from app.services import measurement as measurement_service

    days = (date(2025, 2, 20), date(2025, 2, 25), date(2025, 3, 5))
    with new_session() as db:
        measurement_service.set_value(db, days[0], "waist", 92.0, commit=False)
        measurement_service.set_value(db, days[2], "waist", 90.5, commit=False)
        measurement_service.set_value(db, days[2], "arm", 34.0, commit=False)     # 之前没量过上臂
        measurement_service.set_value(db, days[1], "hip", 100.0, commit=False)    # 03-03 这一周没量臀围
        db.commit()
    yield
    with new_session() as db:
        for day in days:
            measurement_service.delete_day(db, day)


def test_weight_and_girth_changes(client, seeded, girths):
    from app.services import review

    with new_session() as db:
        weight = review.weight_change(db, WEEK_START, WEEK_START + timedelta(days=6))
        # 体重每天记：本期前最近一次 03-02 = 81.4，本期最后一次 03-09 = 80.7
        assert (weight.start_date, weight.end_date) == (date(2025, 3, 2), date(2025, 3, 9))
        assert weight.start_value == pytest.approx(81.4) and weight.change == pytest.approx(-0.7)
        girths = {c.key: c for c in review.girth_changes(db, WEEK_START, WEEK_START + timedelta(days=6))}
        assert set(girths) == {"waist", "arm"}                                            # 本期没量的不出现
        assert girths["waist"].change == pytest.approx(-1.5) and girths["waist"].start_date == date(2025, 2, 20)
        assert girths["arm"].change is None and girths["arm"].start_value is None
        assert review.weight_change(db, date(2023, 5, 8), date(2023, 5, 14)) is None
    html = _weekly(client).text
    assert "体重与围度变化" in html and "−0.7 kg" in html and "−1.5 cm" in html
    assert "没有更早的记录" in html and "臀围" not in html.split("体重与围度变化")[1].split("</table>")[0]


def test_weekly_charts_are_built_from_the_same_numbers(client, seeded):
    charts = _charts(_weekly(client).text)
    assert set(charts) == {"weight", "compare", "macros", "balance", "exercise"}

    # 每日摄入：本期对上期，按周几对齐
    compare = charts["compare"]
    assert compare["labels"] == ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    before, now, target = compare["series"]
    assert before["label"] == "上期" and before["soft"] is True and before["data"] == [2200] * 7
    assert now["label"] == "本期" and now["data"] == [1900, 1900, 1900, 1900, 1900, 400, None]
    assert before["slot"] == now["slot"] == 1                                # 同一种数据同一个颜色
    assert target["label"] == "目标 2000 kcal" and target["dash"] is True

    macros = charts["macros"]
    assert macros["stacked"] is True and [s["label"] for s in macros["series"]] == ["蛋白质", "脂肪", "碳水"]
    protein, fat, carbs = (s["data"] for s in macros["series"])
    # 1900 kcal 的一天：蛋白 152 g × 4 = 608，脂肪 57 g × 9 = 513，碳水 194.75 g × 4 = 779 → 合计 1900
    assert (protein[0], fat[0], carbs[0]) == (608, 513, 779)
    assert protein[0] + fat[0] + carbs[0] == 1900 and protein[6] is None

    assert charts["exercise"]["series"][0]["data"] == [None, 380, None, 440, None, None, None]   # 周回顾：本周每天
    assert "chart-exercise-weeks" not in _weekly(client).text                                   # 只有月回顾能切换到每周
    assert charts["exercise"]["series"][0]["slot"] == 3

    # 每日能量差：缺口和盈余分两组；不完整 / 没记的日子不画
    deficit, surplus = (s["data"] for s in charts["balance"]["series"])
    assert deficit[5] is None and deficit[6] is None and surplus == [None] * 7
    # 周一：BMR = 10 × 81.6 + 6.25 × 180 − 5 × 35 + 5 = 1771；总消耗 = 1771 × 1.2 = 2125.2；1900 − 2125.2 = −225
    assert deficit[0] == pytest.approx(1900 - (10 * 81.6 + 1125 - 175 + 5) * 1.2, abs=1)
    assert deficit[1] < deficit[0]                                # 周二有训练，缺口更大

    # 体重：上期 + 本期共 14 天的实际称重、趋势线、目标线，中间标出本期的起点
    weight = charts["weight"]
    assert len(weight["labels"]) == 14 and weight["labels"][0] == "2025-02-24"
    assert weight["divider"] == {"index": 7, "label": "本期"}
    assert weight["series"][0]["label"] == "体重" and weight["series"][0]["data"][7] == pytest.approx(81.3)
    assert [s["label"] for s in weight["series"][1:]] == ["趋势", "目标 76 kg"]
    # 三大营养素的周期平均占比写在图上面
    html = _weekly(client).text
    assert "蛋白质 32%" in html and "脂肪 27%" in html and "碳水 41%" in html


def test_monthly_review_and_navigation(client, seeded):
    html = client.get("/reports", params={"kind": "monthly", "date": "2025-03-15"}).text
    assert "月回顾" in html and f"{md_text(date(2025, 3, 1))} ~ {md_text(date(2025, 3, 31))}" in html
    charts = _charts(html)
    assert len(charts["macros"]["labels"]) == 31 and len(charts["compare"]["labels"]) == 31
    assert charts["compare"]["labels"][0] == "1 日" and charts["compare"]["series"][1]["data"][2] == 1900   # 3 月 3 日
    assert "/reports?kind=monthly&amp;date=2025-02-01" in html    # 上一个月
    assert "/reports?kind=monthly&amp;date=2025-04-01" in html    # 下一个月
    assert client.get("/reports", params={"kind": "bogus"}).status_code == 200


def test_monthly_exercise_can_switch_to_weeks(client, seeded):
    html = client.get("/reports", params={"kind": "monthly", "date": "2025-03-15"}).text
    assert len(_charts(html)["exercise"]["labels"]) == 31                              # 默认每天
    assert 'data-chart-view="week"' in html and 'data-chart-pane="week" hidden' in html
    weeks = json.loads(re.search(r'id="chart-exercise-weeks">(.*?)</script>', html, re.S).group(1))
    # 2025-03-01 是周六：第一周只有 3/1–3/2，最后一周只有 3/31（跨月的周只算本月）
    assert weeks["labels"] == ["3/1–3/2", "3/3–3/9", "3/10–3/16", "3/17–3/23", "3/24–3/30", "3/31"]
    assert weeks["series"][0]["data"][1] == 820 and weeks["series"][0]["data"][0] is None


def test_default_period_looks_back_at_the_start_of_a_period():
    from app.routers.reports import default_anchor

    # 周一、周二默认看上一个完整周；周三起看本周
    assert default_anchor("weekly", date(2026, 11, 16)) == (date(2026, 11, 15), True)      # 周一
    assert default_anchor("weekly", date(2026, 11, 17)) == (date(2026, 11, 15), True)      # 周二
    assert default_anchor("weekly", date(2026, 11, 18)) == (date(2026, 11, 18), False)     # 周三
    # 每月 1、2 号默认看上个月
    assert default_anchor("monthly", date(2026, 12, 1)) == (date(2026, 11, 30), True)
    assert default_anchor("monthly", date(2026, 12, 2)) == (date(2026, 11, 30), True)
    assert default_anchor("monthly", date(2026, 12, 3)) == (date(2026, 12, 3), False)


def test_current_period_is_marked_in_progress_and_future_is_clamped(client, seeded):
    today = today_local()
    monday = today - timedelta(days=today.weekday())
    # 明确要求看本周：不退回上周
    html = client.get("/reports", params={"kind": "weekly", "date": today.isoformat()}).text
    assert monday.isoformat() in html and "先显示上一个完整的周" not in html
    if today.weekday() != 6:
        assert "这个周期还没有结束" in html
    # 不带日期打开：周一、周二显示上周，并给"查看本周"入口
    default = client.get("/reports", params={"kind": "weekly"}).text
    if today.weekday() < 2:
        assert "先显示上一个完整的周" in default and (monday - timedelta(days=7)).isoformat() in default
        assert f"/reports?kind=weekly&amp;date={today.isoformat()}" in default
    else:
        assert "先显示上一个完整的周" not in default and monday.isoformat() in default
    future = client.get("/reports", params={"kind": "weekly", "date": "2099-01-01"}).text
    assert monday.isoformat() in future and 'aria-disabled="true"' in future   # 没有"下一个周期"


def test_empty_period_shows_placeholders(client, seeded):
    html = client.get("/reports", params={"kind": "weekly", "date": "2023-05-10"}).text
    assert html.count("这个周期没有可显示的数据") == 5 and "0 天 / 7" in html
    assert "本期没有称重，也没有量围度" in html


# ---------- AI 评估 ----------

REPLY = """## 总体评价
本周平均摄入 **1900 kcal**。

## 饮食分析
| 项目 | 数值 |
|---|---|
| 蛋白质 | 152 g |

## 下周期具体建议
1. 周末也记录饮食。<img src=x onerror=alert(1)>
"""


@pytest.fixture
def fake_llm(monkeypatch, client):
    client.post("/settings/llm", data={"base_url": "http://llm.test/v1", "api_key": "sk-test-key", "model": "report-model"})
    calls = []
    state = {"reply": REPLY, "error": None}

    def complete_text(settings, *, purpose, system, user, client=None, cancel=None):
        calls.append({"purpose": purpose, "system": system, "user": user})
        if state["error"]:
            raise state["error"]
        return state["reply"]

    monkeypatch.setattr(report_service, "complete_text", complete_text)
    return calls, state


def _generate(client, kind="weekly", start="2025-03-03", **extra):
    return client.post("/ai/generate", data={"kind": kind, "start": start, **extra})


def _reports(kind=None):
    with new_session() as db:
        query = db.query(AIReport)
        if kind:
            query = query.filter(AIReport.kind == kind)
        return query.order_by(AIReport.id).all()


def test_pages_do_not_call_llm(client, seeded, fake_llm):
    calls, _ = fake_llm
    assert _weekly(client).status_code == 200
    html = client.get("/ai", params={"kind": "weekly", "start": "2025-03-03"}).text
    assert calls == []
    # 从周期回顾页带着周期过来：预选「周」和这一期，右侧提示还没有总结
    assert 'data-kind="weekly"' in html and 'data-start="2025-03-03"' in html
    assert f"{md_text(date(2025, 3, 3))} ~ {md_text(date(2025, 3, 9))}" in html and "这个周期还没有总结" in html
    for old_label in ("今天的每日总结", "本周的周总结", "上周的周总结", "本月的月总结", "上月的月总结"):
        assert old_label not in html, old_label


def test_generate_weekly_summary(client, seeded, fake_llm, girths):
    calls, _ = fake_llm
    resp = _generate(client)
    assert resp.status_code == 200 and len(calls) == 1
    assert "已生成 3/3 ~ 3/9 的周总结" in resp.text
    # Markdown 渲染：标题、加粗、表格；原始 HTML 被转义
    assert "<h2>总体评价</h2>" in resp.text and "<strong>1900 kcal</strong>" in resp.text
    assert "<table>" in resp.text and "<td>152 g</td>" in resp.text
    assert "<img" not in resp.text and "&lt;img" in resp.text
    assert "report-model" in resp.text and "重新生成" in resp.text and "查看当时发给 AI 的数据" in resp.text
    # 左边的列表：类型、周期和纯文本预览（去掉了 Markdown 记号）
    assert 'class="ai-item selected"' in resp.text and "总体评价 本周平均摄入 1900 kcal" in resp.text

    call = calls[0]
    assert call["purpose"] == "report_weekly"
    for heading in ("## 总体评价", "## 饮食分析", "## 训练分析", "## 体重与围度", "## 下周期具体建议", "## 数据质量提醒"):
        assert heading in call["system"]
    assert "不要编造" in call["system"] and "3–5 条" in call["system"]
    # 围度的规则：只谈给出的部位，没给的不要提
    assert "只谈数据里 measurements 列出的部位" in call["system"] and "完全不要提围度" in call["system"]

    data = json.loads(call["user"])       # 发给 LLM 的输入：全部由代码汇总
    assert data["report_type"] == "周总结"
    assert data["profile"]["goals"] == {"target_weight_kg": 76.0, "daily_kcal": 2000.0, "protein_g": 150.0,
                                        "fat_g": 60.0, "carbs_g": 215.0}
    summary, previous = data["period_summary"], data["previous_period_summary"]
    assert (summary["start"], summary["end"]) == ("2025-03-03", "2025-03-09")
    assert summary["avg_intake_kcal"] == 1900 and summary["complete_log_days"] == 5 and summary["workouts"] == 2
    assert summary["avg_protein_g"] == 152 and summary["avg_protein_g_per_kg"] == 1.88
    assert summary["training_volume_kg"] == 8420 and summary["weight_change_kg"] == pytest.approx(-0.6)
    assert previous["avg_intake_kcal"] == 2200 and previous["start"] == "2025-02-24"
    rows = data["daily_rows"]
    assert len(rows) == 7 and rows[0]["date"] == "2025-03-03" and rows[0]["weekday"] == "周一"
    assert rows[0]["intake_kcal"] == 1900 and rows[0]["protein_g"] == 152 and rows[0]["complete"] is True
    assert rows[5]["complete"] is False and rows[6]["intake_kcal"] is None      # 漏记的天如实标出
    push, badminton = data["workouts"]
    assert push == {"date": "2025-03-04", "name": "Push", "source": "历史导入", "duration_min": 60, "kcal": 380,
                    "kcal_is_estimate": True, "work_sets": 17, "volume_kg": 8420,
                    "personal_records": ["barbell bench press"]}
    assert badminton["name"] == "羽毛球" and badminton["source"] == "手动记录"
    assert "sk-test-key" not in call["user"]

    # 实际称重和围度由代码算好：只有本期量过的部位（腰围、上臂围），没量的臀围不出现
    assert data["weight_measured"] == {"part": "体重", "before_period_kg": 81.4, "before_period_date": "2025-03-02",
                                       "latest_in_period_kg": 80.7, "latest_in_period_date": "2025-03-09",
                                       "change_kg": -0.7}
    assert data["measurements"] == [
        {"part": "腰围", "before_period_cm": 92.0, "before_period_date": "2025-02-20",
         "latest_in_period_cm": 90.5, "latest_in_period_date": "2025-03-05", "change_cm": -1.5},
        {"part": "上臂围", "before_period_cm": None, "before_period_date": None,
         "latest_in_period_cm": 34.0, "latest_in_period_date": "2025-03-05", "change_cm": None},
    ]

    saved = _reports("weekly")
    assert len(saved) == 1
    assert (saved[0].period_start, saved[0].period_end, saved[0].model) == (date(2025, 3, 3), date(2025, 3, 9), "report-model")
    assert saved[0].output_md == REPLY and json.loads(saved[0].input_json) == data
    # 之后从周期回顾页过来，直接显示已保存的总结
    assert "<h2>总体评价</h2>" in client.get("/ai", params={"kind": "weekly", "start": "2025-03-03"}).text


def test_period_without_measurements_sends_no_girth_block(client, seeded, fake_llm, girths):
    data = report_service_input("weekly", date(2025, 2, 24))
    # 02-24 这一周只量了臀围（02-25）；之前没有记录，所以只有一个值
    assert [m["part"] for m in data["measurements"]] == ["臀围"] and data["measurements"][0]["change_cm"] is None
    empty = report_service_input("weekly", date(2023, 5, 8))
    assert "measurements" not in empty and "weight_measured" not in empty


def report_service_input(kind, start):
    with new_session() as db:
        return report_service.build_period_input(db, kind, *report_service.period_bounds(kind, start))


def test_daily_input_has_no_measurements(client, seeded):
    with new_session() as db:
        data = report_service.build_daily_input(db, date(2025, 3, 5))
    assert "measurements" not in data and "measurements" not in json.dumps(data)


def test_regenerate_adds_a_new_entry_and_old_one_stays(client, seeded, fake_llm):
    calls, state = fake_llm
    first_id = _reports("weekly")[0].id
    state["reply"] = "## 总体评价\n第二版评估。"
    resp = _generate(client, start="2025-03-06", filter="weekly")      # 周期内任意一天都归到同一周
    assert "第二版评估" in resp.text and len(_reports("weekly")) == 2
    assert resp.text.count('<a class="ai-item') == 2                       # 筛选"每周"：两条都在
    old = client.get("/ai/body", params={"id": str(first_id)})
    assert "<strong>1900 kcal</strong>" in old.text and "<html" not in old.text
    assert f"/ai/{first_id}/delete" in old.text
    latest_id = _reports("weekly")[-1].id
    fallback = client.get("/ai", params={"id": "999999"}).text                         # 不存在的 id 退回最新一条
    assert f'data-selected-id="{latest_id}"' in fallback
    assert "<p>第二版评估。</p>" in fallback and "还没有总结。点上面的按钮生成第一条。" not in fallback


def test_filter_and_monthly_summary(client, seeded, fake_llm):
    calls, state = fake_llm
    state["reply"] = "## 总体评价\n三月月总结。"
    resp = _generate(client, kind="monthly", start="2025-03-15", filter="monthly")
    assert "三月月总结" in resp.text and "2025 年 3 月" in resp.text
    assert resp.text.count('<a class="ai-item') == 1                # 筛选"每月"时列表里只有月总结
    data = json.loads(calls[-1]["user"])
    assert data["report_type"] == "月总结" and len(data["daily_rows"]) == 31
    assert data["previous_period_summary"]["start"] == "2025-02-01"
    everything = client.get("/ai/body", params={"filter": "all"}).text
    assert everything.count('<a class="ai-item') == len(_reports())
    weekly_only = client.get("/ai/body", params={"filter": "weekly"}).text
    assert "三月月总结" not in weekly_only and "第二版评估" in weekly_only


def test_delete_summary(client, seeded, fake_llm):
    monthly = _reports("monthly")[0]
    resp = client.post(f"/ai/{monthly.id}/delete", data={"filter": "all"})
    assert "已删除 2025 年 3 月 的月总结" in resp.text and "三月月总结" not in resp.text
    assert _reports("monthly") == [] and len(_reports("weekly")) == 2
    assert client.post(f"/ai/{monthly.id}/delete").status_code == 404


def test_generation_failure_is_friendly_and_saves_nothing(client, seeded, fake_llm):
    calls, state = fake_llm
    state["error"] = LLMError("认证失败：API Key 无效或已过期（401）。")
    before = len(_reports())
    latest = _reports("weekly")[-1].id
    resp = _generate(client, id=str(latest))
    assert resp.status_code == 200 and "生成失败：认证失败" in resp.text
    assert "第二版评估" in resp.text                   # 之前的总结仍然显示
    assert len(_reports()) == before
    assert _generate(client, kind="yearly").status_code == 400
    assert _generate(client, start="bad").status_code == 400
    assert _generate(client, start="2099-01-01").status_code == 400
    assert _generate(client, kind="daily", start="2099-01-01").status_code == 400


def test_generate_requires_llm_config(client, seeded):
    client.post("/settings/llm", data={"base_url": "http://llm.test/v1", "model": " "})   # 无效，不会保存
    from app import settings_store
    from app.settings_store import LLMSettings

    with new_session() as db:
        settings_store.save(db, LLMSettings(base_url="", api_key="", model=""))
    resp = _generate(client, start="2025-02-24")
    assert "尚未配置 AI 模型" in resp.text
    page = client.get("/ai").text
    assert "disabled" in page and "去配置" in page
