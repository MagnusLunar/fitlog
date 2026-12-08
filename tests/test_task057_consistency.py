"""任务 057：一致性与文案修正的测试（饮水按钮、运动撤销、体重覆盖撤销、dur / md 过滤器、更多页、份量芯片去重、首页缺口文案）。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import settings_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Exercise, Food, MealEntry, Movement, Weight, WorkoutEntry, WorkoutSet
from app.services import diary as diary_service
from app.services import summary as summary_service
from app.settings_store import Goals, Profile
from app.templating import fmt_duration, fmt_duration_short, fmt_num, templates
from app.timeutil import md_text, today_local

WORKOUT_DAY = date(2024, 4, 8)


def _undo(resp) -> dict:
    """响应头 HX-Trigger 里的撤销条内容：{"message": ..., "token": ...}。"""
    return json.loads(resp.headers["HX-Trigger"])["fitlog:undo"]


def _movement(name: str) -> Movement:
    with new_session() as db:
        return db.scalars(select(Movement).where(Movement.name == name)).one()


def _workout_form(entries: dict, day: date) -> dict:
    """entries: {key: (动作名, [每组的字段 dict])}，写法同 test_workouts。"""
    data: dict = {"date": day.isoformat(), "duration": "", "name": "", "entry": []}
    for key, (name, rows) in entries.items():
        data["entry"].append(key)
        data[f"{key}_movement"] = str(_movement(name).id)
        for field in ("w", "r", "s", "m", "d", "v", "i", "rpe", "kind"):
            values = [row.get(field, "work" if field == "kind" else "") for row in rows]
            if any(values) or field == "kind":
                data[f"{key}_{field}"] = values
    return data


@pytest.fixture(autouse=True)
def _clean(client):
    with new_session() as db:
        db.merge(Weight(local_date=date(2024, 4, 1), weight_kg=80.0, source="manual"))
        db.commit()
    yield
    with new_session() as db:
        for e in db.scalars(select(Exercise).where(Exercise.local_date.between(date(2024, 4, 1), date(2024, 4, 30)))):
            db.delete(e)
        for e in db.scalars(select(Exercise).where(Exercise.local_date == today_local(), Exercise.activity_key == "yoga")):
            db.delete(e)
        db.query(Weight).filter(Weight.local_date.in_([date(2024, 4, 1), date(2020, 1, 1)])).delete()
        db.commit()


# ---------- 饮食页饮水卡 ----------

def test_diary_water_button_uses_quick_water_ml(client):
    resp = client.post("/settings/quick-water", data={"ml": "250"})
    assert resp.status_code == 200 and resp.json()["ml"] == 250
    html = client.get("/diary").text
    assert 'data-plus-water="250"' in html
    # 旧的 +200 / +500 两个固定按钮没了
    assert "+200" not in html and "+500" not in html and "+ 200" not in html and "+ 500" not in html
    assert 'data-plus-water="200"' not in html and 'data-plus-water="500"' not in html
    # 换一个量，按钮跟着变
    client.post("/settings/quick-water", data={"ml": "300"})
    assert 'data-plus-water="300"' in client.get("/diary").text


# ---------- 运动：快速添加撤销 / 删除撤销 ----------

def test_quick_add_exercise_gives_undo_bar_and_undo_deletes(client):
    today = today_local()
    resp = client.post("/exercise", data={"date": today.isoformat(), "activity": "yoga", "minutes": "30", "month": ""})
    assert resp.status_code == 200
    trigger = _undo(resp)
    assert trigger["token"] and trigger["message"].startswith("已添加 瑜伽")
    assert "30 分钟" in trigger["message"] and "kcal" in trigger["message"]
    # 页顶不再有「已添加「xx」：…」提示
    assert "已添加「" not in resp.text
    with new_session() as db:
        assert db.scalars(select(Exercise).where(Exercise.local_date == today, Exercise.activity_key == "yoga")).first()

    undone = client.post(f"/undo/{trigger['token']}")
    assert undone.json()["ok"] is True and undone.json()["kind"] == "exercise_add"
    with new_session() as db:
        assert db.scalars(select(Exercise).where(Exercise.local_date == today, Exercise.activity_key == "yoga")).first() is None
    # 同一个令牌只能用一次
    assert client.post(f"/undo/{trigger['token']}").json()["ok"] is False


def test_delete_workout_has_no_confirm_and_undo_restores_everything(client):
    form = _workout_form({
        "e1": ("哑铃平板卧推", [{"w": "10", "r": "10", "kind": "warmup"}, {"w": "15", "r": "10"}, {"w": "15", "r": "8", "rpe": "9"}]),
        "e2": ("跑步机快走", [{"m": "20", "v": "5.5", "i": "3"}]),
    }, WORKOUT_DAY)
    assert client.post("/exercise/workout", data=form).status_code == 303
    with new_session() as db:
        ex = db.scalars(select(Exercise).where(Exercise.local_date == WORKOUT_DAY, Exercise.source == "workout")).one()
        ex_id, name, kcal = ex.id, ex.name, ex.kcal
        before_entries = [(e.movement_name, e.sort, [(s.weight_kg, s.reps, s.minutes, s.rpe, s.warmup) for s in e.sets]) for e in ex.entries]
    assert len(before_entries) == 2 and sum(len(sets) for _, _, sets in before_entries) >= 4

    page = client.get("/exercise", params={"month": "2024-04", "day": WORKOUT_DAY.isoformat()}).text
    assert f"/exercise/{ex_id}/delete" in page
    assert not re.search(rf'/exercise/{ex_id}/delete[^>]*(hx-confirm|onsubmit|data-confirm)', page)

    resp = client.post(f"/exercise/{ex_id}/delete", data={"month": "2024-04"})
    assert resp.status_code == 200
    trigger = _undo(resp)
    assert trigger["message"] == f"已删除 {name}"
    with new_session() as db:
        assert db.get(Exercise, ex_id) is None
        assert db.scalars(select(WorkoutEntry).where(WorkoutEntry.exercise_id == ex_id)).first() is None

    undone = client.post(f"/undo/{trigger['token']}").json()
    assert undone["ok"] is True and undone["kind"] == "exercise" and undone["date"] == WORKOUT_DAY.isoformat()
    with new_session() as db:
        back = db.scalars(select(Exercise).where(Exercise.local_date == WORKOUT_DAY, Exercise.source == "workout")).one()
        assert back.name == name and back.kcal == pytest.approx(kcal)
        after_entries = [(e.movement_name, e.sort, [(s.weight_kg, s.reps, s.minutes, s.rpe, s.warmup) for s in e.sets]) for e in back.entries]
        # 动作数和组数、各组内容都和删除前一致
        assert len(back.entries) == len(before_entries) == 2
        assert sum(len(e.sets) for e in back.entries) == sum(len(sets) for _, _, sets in before_entries)
        assert after_entries == before_entries
        assert db.query(WorkoutSet).join(WorkoutEntry).filter(WorkoutEntry.exercise_id == back.id).count() == \
            sum(len(sets) for _, _, sets in before_entries)


# ---------- 体重：覆盖撤销 ----------

def test_weight_overwrite_gives_undo_bar_and_undo_restores_old_value(client):
    day = date(2020, 1, 1)
    first = client.post("/weight", data={"date": day.isoformat(), "weight_kg": "83.7", "range": "30"})
    assert f"已记录 {md_text(day)} 的体重：83.7 kg" in first.text and "HX-Trigger" not in first.headers

    second = client.post("/weight", data={"date": day.isoformat(), "weight_kg": "83.5", "range": "30"})
    assert "已更新" not in second.text
    trigger = _undo(second)
    assert f"已把 {md_text(day)} 的体重从 83.7 改为 83.5" == trigger["message"]
    with new_session() as db:
        assert db.get(Weight, day).weight_kg == pytest.approx(83.5)

    assert client.post(f"/undo/{trigger['token']}").json()["ok"] is True
    with new_session() as db:
        assert db.get(Weight, day).weight_kg == pytest.approx(83.7)

    # 值没变时不弹撤销条
    same = client.post("/weight", data={"date": day.isoformat(), "weight_kg": "83.7", "range": "30"})
    assert "HX-Trigger" not in same.headers


# ---------- 过滤器 dur / md ----------

def test_fmt_duration_full_compact_and_signed():
    assert fmt_duration(30) == "30 分钟" and fmt_duration(60) == "1 小时" and fmt_duration(90) == "1 小时 30 分"
    assert fmt_duration(125) == "2 小时 5 分" and fmt_duration(29.6) == "30 分钟"
    assert fmt_duration(30, compact=True) == "30min" and fmt_duration(60, compact=True) == "1h"
    assert fmt_duration(90, compact=True) == "1h30" and fmt_duration(65, compact=True) == "1h05"
    assert fmt_duration(120, compact=True) == "2h"
    # 空值、0、负数（不带 signed）都是空串
    for empty in (None, "", 0, -5, "abc"):
        assert fmt_duration(empty) == "", empty
    # signed：带正负号，0 写成「0 分钟」/「0min」
    assert fmt_duration(30, signed=True) == "+30 分钟" and fmt_duration(-30, signed=True) == "−30 分钟"
    assert fmt_duration(90, signed=True) == "+1 小时 30 分" and fmt_duration(-90, compact=True, signed=True) == "−1h30"
    assert fmt_duration(0, signed=True) == "0 分钟" and fmt_duration(0, compact=True, signed=True) == "0min"
    assert fmt_duration(15, compact=True, signed=True) == "+15min"
    # 旧名字等于紧凑写法
    assert fmt_duration_short(45) == "45min" and fmt_duration_short(95) == "1h35" and fmt_duration_short(None) == ""
    # 模板里的过滤器
    tpl = templates.env.from_string("{{ a|dur }}|{{ a|dur(compact=true) }}|{{ b|dur(compact=true, signed=true) }}")
    assert tpl.render(a=90, b=-20) == "1 小时 30 分|1h30|−20min"


def test_md_text_this_year_other_year_short_year_strings_and_empty():
    today = date(2026, 12, 8)
    assert md_text(date(2026, 1, 5), today=today) == "1/5"
    assert md_text(date(2026, 12, 8), today=today) == "12/8"
    assert md_text(date(2025, 12, 8), today=today) == "2025/12/8"
    assert md_text(date(2025, 12, 8), today=today, short_year=True) == "25/12/8"
    assert md_text(date(2026, 12, 8), today=today, short_year=True) == "12/8"      # 今年不带年份
    assert md_text(date(2027, 3, 1), today=today) == "2027/3/1"                    # 未来的年份同样带年份
    assert md_text(datetime(2026, 2, 3, 18, 30), today=today) == "2/3"
    assert md_text("2026-02-03", today=today) == "2/3" and md_text("2024-02-03", today=today) == "2024/2/3"
    assert md_text("2024-02-03", today=today, short_year=True) == "24/2/3"
    assert md_text("2026-02-03T10:00:00", today=today) == "2/3"
    assert md_text(None) == "" and md_text("") == ""
    assert md_text("不是日期") == "不是日期"                                          # 认不出来的原样返回
    # 不传 today 时用「今天」
    assert md_text(today_local()) == f"{today_local().month}/{today_local().day}"
    tpl = templates.env.from_string("{{ d|md }}|{{ d|md(short_year=true) }}")
    assert tpl.render(d=date(2020, 5, 6)) == "2020/5/6|20/5/6"


# ---------- 「更多」页 ----------

def test_more_page_has_library_and_balance_entries_but_no_version(client):
    from app import __version__

    html = client.get("/more").text
    assert 'href="/foods"' in html and 'href="/movements"' in html and 'href="/balance"' in html
    assert "资料库" in html and "食物库" in html and "动作库" in html and "能量平衡" in html
    assert __version__ not in html
    assert not re.search(r"版本\s*v?\d", html) and "版本号" not in html


# ---------- ＋ 面板份量抽屉：「上次」和 100 g 芯片去重 ----------

def _food_with_last_grams(name: str, grams: float) -> int:
    with new_session() as db:
        food = Food(name=name, name_norm=name, state="na", source="manual")
        food.set_per100(Nutrition(kcal=120, protein=10, fat=2, carbs=15))
        db.add(food)
        db.commit()
        diary_service.add_entry(db, today_local(), "lunch", food, grams)
        return food.id


def test_portion_sheet_does_not_repeat_last_grams_chip(client):
    today = today_local()
    food_id = _food_with_last_grams("057去重测试米饭", 100)
    try:
        html = client.get("/diary/quick-sheet", params={"food_id": food_id, "date": today.isoformat(), "meal": "lunch"}).text
        assert html.count("上次 100 g") == 1
        assert html.count('data-pqty-chip="100"') == 1                 # 只有「上次」那一个，没有另一个 100 g 芯片
        assert not re.search(r'data-pqty-chip="100">100 g<', html)

        # 上次不是 100 g 时，「上次」和 100 g 芯片各一个
        with new_session() as db:
            for e in db.scalars(select(MealEntry).where(MealEntry.food_id == food_id)):
                e.grams = 150
            db.commit()
        html = client.get("/diary/quick-sheet", params={"food_id": food_id, "date": today.isoformat(), "meal": "lunch"}).text
        assert html.count("上次 150 g") == 1 and html.count('data-pqty-chip="150"') == 1
        assert html.count('data-pqty-chip="100"') == 1 and re.search(r'data-pqty-chip="100">100 g<', html)
    finally:
        with new_session() as db:
            for e in db.scalars(select(MealEntry).where(MealEntry.food_id == food_id)):
                db.delete(e)
            food = db.get(Food, food_id)
            if food:
                db.delete(food)
            db.commit()


# ---------- 首页第三行：缺口 / 盈余不带正负号（任务 060 起 = 总消耗 − 已吃） ----------

def test_home_planned_balance_says_deficit_or_surplus_without_sign(client):
    with new_session() as db:
        today = today_local()
        old_goals = settings_store.load(db, Goals)
        old_profile = settings_store.load(db, Profile)
        old_weight = db.get(Weight, today)
        old_w_val = (old_weight.weight_kg, old_weight.source) if old_weight else None
        entry_id = None
        try:
            settings_store.save(db, Profile(sex="male", birth_year=1990, height_cm=175, activity="sedentary"))
            if old_weight:
                old_weight.weight_kg = 80.0
            else:
                db.add(Weight(local_date=today, weight_kg=80.0, source="manual"))
            db.commit()
            basis = summary_service.energy_basis(db)
            s0 = summary_service.daily_summaries(db, today, today, basis)[0]
            tdee, eaten = s0.tdee, (s0.intake_kcal if s0.intake else 0.0)
            assert tdee is not None and tdee > eaten

            # 吃得比总消耗少：缺口，不带正负号
            home = client.get("/").text
            assert "按目标吃完" not in home
            amount = fmt_num(tdee - eaten, 0)
            assert f"{amount}<small>kcal</small>" in home
            assert f"−{amount}<small>kcal</small>" not in home and f"+{amount}<small>kcal</small>" not in home
            assert f"总消耗 {tdee:.0f} − 已吃 {eaten:.0f}" in home
            assert "warn-text" not in home.split("总消耗 " + f"{tdee:.0f}" + " − 已吃")[0].rsplit("b-mini", 1)[-1]

            # 吃得比总消耗多：盈余
            entry = MealEntry(local_date=today, meal="dinner", food_id=None, food_name="任务060测试", grams=100,
                              kcal=(tdee - eaten) + 500)
            db.add(entry)
            db.commit()
            entry_id = entry.id
            s1 = summary_service.daily_summaries(db, today, today, basis)[0]
            over = s1.intake_kcal - tdee
            assert over > 0
            home = client.get("/").text
            over_amount = fmt_num(over, 0)
            assert f'warn-text">{over_amount}<small>kcal</small>' in home
            assert f"−{over_amount}<small>kcal</small>" not in home
        finally:
            db.rollback()
            if entry_id is not None:
                gone = db.get(MealEntry, entry_id)
                if gone:
                    db.delete(gone)
            w = db.get(Weight, today)
            if old_w_val is None:
                if w:
                    db.delete(w)
            elif w:
                w.weight_kg, w.source = old_w_val
            else:
                db.add(Weight(local_date=today, weight_kg=old_w_val[0], source=old_w_val[1]))
            db.commit()
            settings_store.save(db, old_goals)
            settings_store.save(db, old_profile)
