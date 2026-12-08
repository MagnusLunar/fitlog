"""按组记录训练：页面流程、保存与编辑、运动页显示、参数重算、导出、历史 CSV 转换、迁移 0013。"""

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import new_session
from app.models import Exercise, Movement, Weight, WorkoutEntry, WorkoutSet
from app.timeutil import md_text
from app.services import exercise as exercise_service
from app.services import history_convert as hc

ROOT = Path(__file__).resolve().parent.parent
DAY = date(2024, 3, 5)


def _movement(name: str) -> Movement:
    with new_session() as db:
        return db.scalars(select(Movement).where(Movement.name == name)).one()


@pytest.fixture(autouse=True)
def _clean(client):
    with new_session() as db:
        db.merge(Weight(local_date=date(2024, 3, 1), weight_kg=80.0, source="manual"))
        db.commit()
    yield
    with new_session() as db:
        for e in db.scalars(select(Exercise).where(Exercise.local_date.between(date(2024, 3, 1), date(2024, 3, 31)))):
            db.delete(e)
        db.query(Weight).filter(Weight.local_date == date(2024, 3, 1)).delete()
        db.commit()


def _form(entries: dict, **meta) -> dict:
    """entries: {key: (动作名, [每组的字段 dict])}"""
    data: dict = {"date": DAY.isoformat(), "duration": "", "name": "", "entry": [], **meta}
    for key, (name, rows) in entries.items():
        data["entry"].append(key)
        data[f"{key}_movement"] = str(_movement(name).id)
        for field in ("w", "r", "s", "m", "d", "v", "i", "rpe", "kind"):
            values = [row.get(field, "work" if field == "kind" else "") for row in rows]
            if any(values) or field == "kind":
                data[f"{key}_{field}"] = values
    return data


def _bench_and_walk(**meta):
    return _form({
        "e1": ("哑铃平板卧推", [{"w": "10", "r": "10", "kind": "warmup"}, {"w": "15", "r": "10"}, {"w": "15", "r": "8", "rpe": "9"}]),
        "e2": ("跑步机快走", [{"m": "20", "v": "5.5", "i": "3"}]),
    }, **meta)


def test_pages_picker_and_entry(client):
    page = client.get("/exercise/workout/new", params={"date": DAY.isoformat()})
    assert page.status_code == 200 and "记录训练" in page.text and f'value="{DAY.isoformat()}"' in page.text
    picked = client.get("/exercise/workout/pick", params={"q": "卧推"}).text
    assert "哑铃平板卧推" in picked and "杠铃平板卧推" in picked
    assert picked.index("哑铃平板卧推") < picked.index("杠铃平板卧推")         # 收藏的在前
    assert "动作库" in client.get("/exercise/workout/pick", params={"q": "不存在xyz"}).text
    entry = client.get("/exercise/workout/entry", params={"movement_id": _movement("哑铃平板卧推").id}).text
    assert 'name="entry"' in entry and "重量（kg · 每侧）" in entry
    cardio = client.get("/exercise/workout/entry", params={"movement_id": _movement("跑步机快走").id}).text
    assert "速度（km/h）" in cardio and "RPE" not in cardio
    assert "记录训练" in client.get("/exercise").text and "快速添加" in client.get("/exercise").text


def test_preview_returns_totals(client):
    html = client.post("/exercise/workout/preview", data=_bench_and_walk()).text
    assert "合计：2 个动作 · 2 个正式组" in " ".join(html.split()) and "训练量 540 kg" in " ".join(html.split())     # (15×10 + 15×8) × 2 侧
    assert 'hx-swap-oob="true"' in html and "约 " in html
    # 填错的组在预览里跳过，不报错
    assert "合计" in client.post("/exercise/workout/preview", data=_form({"e1": ("哑铃平板卧推", [{"w": "abc", "r": "10"}])})).text


def test_create_edit_and_delete(client):
    before = _movement("哑铃平板卧推").use_count
    resp = client.post("/exercise/workout", data=_bench_and_walk(), follow_redirects=True)
    assert resp.status_code == 200 and "已保存「胸训练」" in resp.text
    with new_session() as db:
        ex = db.scalars(select(Exercise).where(Exercise.local_date == DAY, Exercise.source == "workout")).one()
        assert [e.movement_name for e in ex.entries] == ["哑铃平板卧推", "跑步机快走"]
        assert [s.warmup for s in ex.entries[0].sets] == [True, False, False]
        assert ex.sets == 2 and ex.volume == 540 and ex.kcal == pytest.approx(sum(e.kcal for e in ex.entries))
        assert ex.started_at is None and ex.duration_min == pytest.approx(ex.breakdown["workout"]["minutes"], abs=0.1)
        ex.started_at = datetime(2024, 3, 5, 11, 30)          # 以前填过的开始时间：编辑保存后保留
        db.commit()
        assert exercise_service.kcal_by_category(ex).keys() == {"strength", "cardio"}
        ex_id = ex.id
    assert _movement("哑铃平板卧推").use_count == before + 1

    day_html = client.get("/exercise", params={"month": "2024-03", "day": DAY.isoformat()}).text
    assert "编辑训练" in day_html and "热身 10kg×10、15kg×10、15kg×8" in day_html and "ACSM 步行公式" in day_html

    edit = client.get(f"/exercise/workout/{ex_id}").text
    assert "编辑训练" in edit and 'value="15"' in edit
    assert 'name="start"' not in edit and "开始时间" not in edit and "建议填" in edit
    upd = client.post(f"/exercise/workout/{ex_id}", data=_bench_and_walk(duration="40", name="周二推"), follow_redirects=True)
    assert "已保存「周二推」" in upd.text
    with new_session() as db:
        ex = db.get(Exercise, ex_id)
        assert ex.name == "周二推" and ex.duration_min == 40 and ex.breakdown["workout"]["scale"] is not None
        assert ex.started_at == datetime(2024, 3, 5, 11, 30)
        assert db.query(WorkoutEntry).filter(WorkoutEntry.exercise_id == ex_id).count() == 2

    client.post(f"/exercise/{ex_id}/delete", data={"month": ""})
    with new_session() as db:
        assert db.get(Exercise, ex_id) is None
        assert db.query(WorkoutEntry).filter(WorkoutEntry.exercise_id == ex_id).count() == 0
        assert db.query(WorkoutSet).count() == db.query(WorkoutSet).join(WorkoutEntry).count()   # 没有孤立的组


def test_last_time_reference(client):
    client.post("/exercise/workout", data=_bench_and_walk())
    entry = client.get("/exercise/workout/entry", params={"movement_id": _movement("哑铃平板卧推").id}).text
    assert f"上次 {md_text(date(2024, 3, 5))}：热身 10kg×10、15kg×10、15kg×8" in entry and 'placeholder="15"' in entry and 'value="15"' not in entry   # 058：上次的值是灰色占位，不预填
    # 组表格的"上次"列：表头是日期，每组对应上次同一组；增删组时 JS 按 data-prev 重排
    assert (f'<th class="set-prev" title="上次 {md_text(date(2024, 3, 5))}：热身 10kg×10、15kg×10、15kg×8">'
            f'上次 {md_text(date(2024, 3, 5))}</th>') in entry
    cells = re.findall(r'<td class="set-prev">([^<]*)</td>', entry)
    assert cells == ["热身 10kg×10", "15kg×10", "15kg×8"]
    assert "data-prev='[" in entry
    # 从没练过的动作："上次"列是破折号
    fresh = client.get("/exercise/workout/entry", params={"movement_id": _movement("坐姿器械夹胸").id}).text
    assert re.findall(r'<td class="set-prev">([^<]*)</td>', fresh) == ["—"] and '<th class="set-prev">上次</th>' in fresh


def test_validation_keeps_input(client):
    bad = _form({"e1": ("哑铃平板卧推", [{"w": "", "r": "10"}])})
    html = client.post("/exercise/workout", data=bad).text
    assert "请填写「哑铃平板卧推」第 1 组的重量" in html and 'value="10"' in html
    assert "请至少添加一个动作" in client.post("/exercise/workout", data={"date": DAY.isoformat()}).text
    assert "不能记录未来的日期" in client.post("/exercise/workout", data=_bench_and_walk(date="2099-01-01")).text
    assert "至少要填一组" in client.post("/exercise/workout", data=_form({"e1": ("哑铃平板卧推", [{}])})).text
    with new_session() as db:
        assert db.query(Exercise).filter(Exercise.local_date == DAY).count() == 0


def test_settings_change_recalculates(client):
    client.post("/exercise/workout", data=_form({"e1": ("杠铃颈后深蹲", [{"w": "100", "r": "5"}] * 3)}))
    with new_session() as db:
        before = db.scalars(select(Exercise).where(Exercise.local_date == DAY)).one().kcal
    resp = client.post("/settings/exercise", data={"rep_seconds": "3", "rest_major": "240", "rest_compound": "90",
                                                   "rest_other": "60", "adjust_strength": "1"})
    assert "重新计算了" in resp.text
    with new_session() as db:
        after = db.scalars(select(Exercise).where(Exercise.local_date == DAY)).one().kcal
    assert after > before
    client.post("/settings/exercise", data={"rep_seconds": "3", "rest_major": "120", "rest_compound": "90",
                                            "rest_other": "60", "adjust_strength": "1"})


def _squat(day: date, duration: str = "", name: str = "腿部训练"):
    return _form({"e1": ("杠铃颈后深蹲", [{"w": "100", "r": "5"}] * 4)}, date=day.isoformat(),
                 duration=duration, name=name)


def test_duration_hint_and_change_duration(client):
    page = client.get("/exercise/workout/new", params={"date": DAY.isoformat()}).text
    assert "data-duration-warning" in page and 'id="duration-hint"' in page and "填入" not in page
    client.post("/exercise/workout", data=_squat(date(2024, 3, 2), duration="45"))
    client.post("/exercise/workout", data=_squat(date(2024, 3, 4)))                    # 没填总时长：不算
    with new_session() as db:
        from app.services import workouts as ws
        last = ws.last_duration(db, "腿部训练")
        assert last.local_date == date(2024, 3, 2) and last.duration_min == 45
        assert ws.last_duration(db, "腿部训练", before=date(2024, 3, 1)) is None
        ex = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 4))).one()
        ex_id, estimated_kcal, estimated_min = ex.id, ex.kcal, ex.duration_min
    page = client.get("/exercise/workout/new", params={"date": DAY.isoformat()}).text
    assert "填入" not in page                                           # 没有名称时不提示

    # 运动页：估算的时长标「估算」，「改时长」填 60 分钟后按总时长重算
    day_html = client.get("/exercise", params={"month": "2024-03", "day": "2024-03-04"}).text
    assert "改时长" in day_html and "（估算）" in day_html
    resp = client.post(f"/exercise/{ex_id}/duration", data={"duration": "60", "month": "2024-03", "day": "2024-03-04"})
    assert resp.status_code == 200 and "改为总时长 60 分钟" in resp.text
    with new_session() as db:
        ex = db.get(Exercise, ex_id)
        assert ex.duration_min == 60 and ex.breakdown["duration_given"] and ex.kcal > estimated_kcal
        assert any("训练密度低" in n for n in ex.breakdown["notes"])        # 4 组 60 分钟
    # 留空：回到估算
    client.post(f"/exercise/{ex_id}/duration", data={"duration": "", "month": "2024-03", "day": "2024-03-04"})
    with new_session() as db:
        ex = db.get(Exercise, ex_id)
        assert not ex.breakdown["duration_given"] and ex.duration_min == pytest.approx(estimated_min)
        assert ex.kcal == pytest.approx(estimated_kcal)
    bad = client.post(f"/exercise/{ex_id}/duration", data={"duration": "0", "month": "2024-03", "day": "2024-03-04"})
    assert "总时长必须在 1 到 600 之间" in bad.text
    assert client.post("/exercise/999999/duration", data={"duration": "30"}).status_code == 404


def test_duration_hint_from_training_day(client):
    from app.models import TrainingDay, TrainingDayItem

    client.post("/exercise/workout", data=_squat(date(2024, 3, 2), duration="52"))
    with new_session() as db:
        day = TrainingDay(name="腿部日", name_norm="测试腿部日")
        day.items.append(TrainingDayItem(movement_id=_movement("杠铃颈后深蹲").id, sort=0))
        db.add(day)
        db.commit()
        day_id = day.id
    try:
        page = client.get("/exercise/workout/new", params={"date": DAY.isoformat(), "day": str(day_id)}).text
        assert f"上次「腿部训练」（{md_text(date(2024, 3, 2))}）用时" in page and 'data-fill-value="52"' in page
        chip = client.get("/exercise/workout/template", params={"id": day_id}).text
        assert 'id="duration-hint"' in chip and 'hx-swap-oob="true"' in chip and "填入 52 分钟" in chip
    finally:
        with new_session() as db:
            db.delete(db.get(TrainingDay, day_id))
            db.commit()


def test_calibration_suggests_and_applies_rests(client):
    def rests():
        from app import settings_store
        from app.settings_store import ExerciseSettings
        with new_session() as db:
            s = settings_store.load(db, ExerciseSettings)
            return s.rest_major, s.rest_compound, s.rest_other

    with new_session() as db:
        if db.scalars(select(Exercise).where(Exercise.source == "workout")).first() is None:
            assert "还无法校准" in client.get("/settings/exercise/calibrate").text
    # 4 组深蹲（大复合）：动作 1 分钟 + 休息 8 分钟估算 9 分钟；实际都是 13 分钟 → 休息 × 1.5
    for d in (2, 3, 4):
        client.post("/exercise/workout", data=_squat(date(2024, 3, d), duration="13"))
    client.post("/exercise/workout", data=_squat(date(2024, 3, 6)))                    # 没填总时长的：会被重算
    with new_session() as db:
        from app.services import workouts as ws
        cal = ws.calibrate(db)
        estimated = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 6))).one()
        old_kcal = estimated.kcal
    assert cal.sessions >= 3 and cal.factor == pytest.approx(1.5, abs=0.01)
    assert cal.proposed["rest_major"] == 180 and cal.proposed["rest_compound"] == 135 and cal.proposed["rest_other"] == 90
    assert cal.error_after < cal.error_before
    html = client.get("/settings/exercise/calibrate").text
    assert "采用建议值并重算" in html and "180 秒" in html
    assert "按历史校准" in client.get("/settings").text

    try:
        resp = client.post("/settings/exercise/calibrate", data={"cal_rest_major": "180", "cal_rest_compound": "135",
                                                                 "cal_rest_other": "90"})
        assert "已采用校准的组间休息" in resp.text and "重新计算了" in resp.text
        assert rests() == (180, 135, 90)
        with new_session() as db:
            after = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 6))).one()
            assert after.duration_min == pytest.approx(13.0) and after.kcal > old_kcal
        assert "不能大于 600" in client.post("/settings/exercise/calibrate", data={"cal_rest_major": "999", "cal_rest_compound": "1",
                                                                         "cal_rest_other": "1"}).text
        assert rests() == (180, 135, 90)
    finally:
        client.post("/settings/exercise", data={"rep_seconds": "3", "rest_major": "120", "rest_compound": "90",
                                                "rest_other": "60", "adjust_strength": "1"})


def test_quick_add_training_day(client):
    """快速添加训练日：各组优先按上次的记录，从没练过的用训练日计划；两样都没有的转到「记录训练」表单补填。"""
    from app.models import TrainingDay, TrainingDayItem

    client.post("/exercise/workout", data=_squat(date(2024, 3, 2), duration="52"))
    plan = [{"m": "20", "v": "5", "i": "", "d": "", "kind": "work"}]
    with new_session() as db:
        day = TrainingDay(name="腿部日", name_norm="测试快速腿部日")
        day.items.append(TrainingDayItem(movement_id=_movement("杠铃颈后深蹲").id, sort=0,
                                         sets_json=json.dumps([{"w": "60", "r": "12", "kind": "work"}])))
        day.items.append(TrainingDayItem(movement_id=_movement("跑步机快走").id, sort=1, sets_json=json.dumps(plan)))
        db.add(day)
        db.commit()
        day_id = day.id
        never = db.scalars(select(Exercise).join(WorkoutEntry).where(
            WorkoutEntry.movement_id == _movement("跑步机快走").id)).first() is None
        # 一个从没练过的动作，用来测"既没记录也没计划"
        used = select(WorkoutEntry.movement_id).where(WorkoutEntry.movement_id.is_not(None))
        blank = db.scalars(select(Movement).where(Movement.active.is_(True), Movement.log_type == "weight_reps",
                                                  Movement.id.not_in(used))).first()
    try:
        page = client.get("/exercise", params={"month": "2024-03", "day": "2024-03-02"}).text
        assert 'data-quick-tab="day"' in page and f'value="{day_id}"' in page and 'data-last-minutes="52"' in page
        resp = client.post("/exercise/quick-day", data={"date": "2024-03-05", "training_day": str(day_id),
                                                       "duration": "60", "name": "", "month": "2024-03"})
        assert resp.status_code == 200 and "编辑训练" in resp.text
        # 任务 057：添加成功只给底部撤销条，不再有页顶提示
        assert "已添加 腿部训练" in json.loads(resp.headers["HX-Trigger"])["fitlog:undo"]["message"]
        with new_session() as db:
            ex = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 5),
                                                   Exercise.source == "workout")).one()
            names = [e.movement_name for e in ex.entries]
            assert names == ["杠铃颈后深蹲", "跑步机快走"] and ex.duration_min == 60 and ex.breakdown["duration_given"]
            assert [(s.weight_kg, s.reps) for s in ex.entries[0].sets] == [(100, 5)] * 4     # 上次的记录优先于计划
            if never:
                assert [s.minutes for s in ex.entries[1].sets] == [20]                       # 没练过：用计划
            db.delete(ex)
            db.commit()
        bad = client.post("/exercise/quick-day", data={"date": "2024-03-05", "training_day": "", "month": "2024-03"})
        assert "请选择训练日" in bad.text and 'data-quick-panel="day"' in bad.text
        future = client.post("/exercise/quick-day", data={"date": "2099-01-01", "training_day": str(day_id)})
        assert "不能记录未来的日期" in future.text

        # 加一个既没记录也没计划的动作：不保存，转到记录训练表单，所有动作都在，缺数字的标出来
        with new_session() as db:
            template = db.get(TrainingDay, day_id)
            template.items.append(TrainingDayItem(movement_id=blank.id, sort=2))
            db.commit()
        resp = client.post("/exercise/quick-day", headers={"HX-Request": "true"},
                           data={"date": "2024-03-05", "training_day": str(day_id), "duration": "60", "name": ""})
        assert resp.status_code == 204
        url = resp.headers["HX-Redirect"]
        assert url.startswith("/exercise/workout/new?") and f"day={day_id}" in url and "duration=60" in url
        with new_session() as db:
            assert db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 5),
                                                     Exercise.source == "workout")).first() is None
        form = client.get(url).text
        assert form.count("entry-missing") == 1 and blank.name in form and "跑步机快走" in form
        assert 'name="duration" value="60"' in form and "请先填好再保存" in form
        plain = client.post("/exercise/quick-day", data={"date": "2024-03-05", "training_day": str(day_id)},
                            follow_redirects=False)
        assert plain.status_code == 303 and plain.headers["location"].startswith("/exercise/workout/new?")
    finally:
        with new_session() as db:
            db.delete(db.get(TrainingDay, day_id))
            db.commit()


def test_folder_tabs(client):
    for url, active in (("/exercise", "/exercise"), ("/exercise/days", "/exercise/days"),
                        ("/exercise/workout/new", "/exercise/workout/new"), ("/movements", "/movements"),
                        ("/exercise/evaluation", "/exercise/evaluation"), ("/reports?kind=monthly", "/reports?kind=monthly")):
        html = client.get(url).text
        assert 'class="folder-panel"' in html and f'href="{active}" aria-current="page"' in html, url
        assert html.count('aria-current="page"', html.index("folder-tabs")) >= 1
    settings = client.get("/settings").text
    assert "data-local-tabs" in settings and 'href="#settings-llm"' in settings
    diary = client.get("/diary").text                                        # 食物库并入饮食的标签
    assert 'href="/diary" aria-current="page"' in diary and 'class="folder-tab" href="/foods"' in diary
    foods = client.get("/foods").text
    assert 'class="folder-tab" href="/foods" aria-current="page"' in foods
    sidenav = foods.split('class="sidenav"')[1].split("</nav>")[0]
    assert 'href="/foods"' not in sidenav and 'href="/diary" aria-current="page"' in sidenav   # 侧边栏高亮「饮食」
    assert "folder-tabs" not in client.get("/weight").text                   # 没有分页的页面不变


def test_recalc_frozen_workouts(client):
    from app.services import workouts as ws

    client.post("/exercise/workout", data=_squat(date(2024, 3, 3), duration="40"))
    with new_session() as db:
        ex = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 3))).one()
        expected = ex.kcal
        ex.method, ex.kcal, ex_id = ws.FROZEN, 999.0, ex.id          # 模拟转换来的历史训练
        db.commit()
    with new_session() as db:
        rows = [r for r in ws.recalc_frozen(db) if r.exercise_id == ex_id]          # 预览：不写入
        assert rows[0].old_kcal == 999 and rows[0].new_kcal == pytest.approx(expected)
    with new_session() as db:
        assert db.get(Exercise, ex_id).kcal == 999 and db.get(Exercise, ex_id).method == ws.FROZEN
        ws.recalc_frozen(db, apply=True)
    with new_session() as db:
        ex = db.get(Exercise, ex_id)
        assert ex.method == "met" and ex.kcal == pytest.approx(expected) and ex.duration_min == 40
        assert [r for r in ws.recalc_frozen(db) if r.exercise_id == ex_id] == []


def test_export_includes_sets(client):
    client.post("/exercise/workout", data=_bench_and_walk())
    data = json.loads(client.get("/export/all.json").text)
    w = next(e for e in data["exercises"] if e["date"] == DAY.isoformat() and e["source"] == "workout")
    assert w["movements"][0]["name"] == "哑铃平板卧推" and len(w["movements"][0]["sets"]) == 3
    rows = client.get("/export/exercises.csv").content.decode("utf-8-sig")
    assert "训练" in rows


# ---------- 历史 CSV 转换 ----------

CSV = """日期,训练类型,动作,重量_kg,每组次数,组数,备注
2024/3/10,腿部,45°哈克深蹲,80,12,3,
2024/3/10,腿部,躺姿卷腹,自重,12,3,
2024/3/12,背部,哑铃弯举（每手）,7,12,3,每手重量
"""


def test_convert_history(client, tmp_path):
    path = tmp_path / "h.csv"
    path.write_text(CSV, encoding="utf-8-sig")
    rows = hc.parse_csv(path)
    with new_session() as db:
        old = Exercise(local_date=date(2024, 3, 10), source="opengym", origin="sync", name="Legs", kcal=300.0,
                       kcal_net=240.0, duration_min=50, breakdown_json='{"strength": {"met": 5}}', sets=6, volume=999)
        db.add(old)
        db.commit()
        old_id = old.id
        preview = hc.run(db, rows)
        assert not preview.applied and [p.target_id for p in preview.days] == [old_id, None]
        report = hc.run(db, rows, apply=True)
        assert report.applied and not report.unknown
    with new_session() as db:
        ex = db.get(Exercise, old_id)
        assert ex.source == "workout" and ex.origin == "converted" and ex.method == "frozen" and ex.name == "腿部训练"
        assert ex.kcal == 300.0 and ex.kcal_net == 240.0 and ex.duration_min == 50
        assert [e.movement_name for e in ex.entries] == ["器械哈克深蹲", "仰卧卷腹"]
        assert sum(e.kcal for e in ex.entries) == pytest.approx(300.0)         # 各动作按比例分摊
        assert ex.sets == 6 and ex.volume == 80 * 12 * 3 + 80 * 12 * 3          # 卷腹按体重 80 kg
        new = db.scalars(select(Exercise).where(Exercise.local_date == date(2024, 3, 12))).one()
        assert new.method == "met" and new.entries[0].per_side and new.entries[0].note == "每手重量"
    page = client.get(f"/exercise/workout/{old_id}").text
    assert "从历史记录转换来的训练" in page
    with new_session() as db:
        again = hc.run(db, rows, apply=True)
        assert all(p.skipped for p in again.days)                               # 不重复转换
        assert hc.rollback(db) == (1, 1)                                        # 预览
        assert hc.rollback(db, apply=True) == (1, 1)
    with new_session() as db:
        ex = db.get(Exercise, old_id)
        assert ex.source == "opengym" and ex.name == "Legs" and ex.volume == 999 and not ex.entries
        assert db.query(Exercise).filter(Exercise.local_date == date(2024, 3, 12)).count() == 0


WEBHOOK_JSON = json.dumps({"id": "w1", "durationMin": 30, "exercises": [
    {"id": "10671", "name": "lever stack seated chest press", "sets": [{"weight": 56, "reps": 10}, {"weight": 56, "reps": 10}]},
    {"id": "0200", "name": "cable pushdown (with rope attachment)", "sets": [{"weight": 36, "reps": 12}]},
]})


def test_convert_webhook_workout(client):
    """openGym 推送来的训练（只有整次热量、逐组明细在 workout_json 里）转成按组记录，可撤销。"""
    with new_session() as db:
        old = Exercise(local_date=date(2024, 3, 16), source="opengym", origin="webhook", name="胸部日", kcal=212.5,
                       kcal_net=170.0, duration_min=30, workout_json=WEBHOOK_JSON, sets=3, volume=1552)
        db.add(old)
        db.commit()
        old_id = old.id
        preview = hc.convert_webhooks(db)
        assert [(it.raw_name, it.movement.name) for it in preview[0].items] == [
            ("lever stack seated chest press", "坐姿器械推胸"), ("cable pushdown (with rope attachment)", "绳索三头下压")]
        assert preview[0].kcal_after is None
    with new_session() as db:
        assert db.get(Exercise, old_id).source == "opengym"                      # 预览不写入
        plans = hc.convert_webhooks(db, apply=True)
        assert plans[0].kcal_after is not None
    with new_session() as db:
        ex = db.get(Exercise, old_id)
        assert ex.source == "workout" and ex.origin == "converted" and ex.method == "met" and ex.name == "胸部日"
        assert ex.duration_min == 30 and ex.sets == 3 and ex.kcal != 212.5
        assert [(e.movement_name, len(e.sets)) for e in ex.entries] == [("坐姿器械推胸", 2), ("绳索三头下压", 1)]
        assert hc.convert_webhooks(db) == []                                     # 不重复转换
        assert hc.rollback(db, apply=True) == (1, 0)
    with new_session() as db:
        ex = db.get(Exercise, old_id)
        assert ex.source == "opengym" and ex.kcal == 212.5 and ex.kcal_net == 170.0 and not ex.entries


def test_convert_webhook_unknown_movement_writes_nothing(client):
    bad = json.dumps({"exercises": [{"name": "no such move", "sets": [{"weight": 1, "reps": 5}]}]})
    with new_session() as db:
        db.add(Exercise(local_date=date(2024, 3, 17), source="opengym", origin="webhook", name="x", kcal=100.0,
                        duration_min=20, workout_json=bad))
        db.commit()
        plans = hc.convert_webhooks(db, apply=True)
        assert plans[0].items[0].movement is None and plans[0].kcal_after is None
        assert db.query(WorkoutEntry).count() == 0


def test_convert_reports_unknown_movement(client, tmp_path):
    path = tmp_path / "h.csv"
    path.write_text("日期,训练类型,动作,重量_kg,每组次数,组数,备注\n2024/3/20,腿,不存在的动作,10,5,1,\n", encoding="utf-8")
    with new_session() as db:
        report = hc.run(db, hc.parse_csv(path), apply=True)
        assert report.unknown == ["不存在的动作"] and not report.applied
        assert db.query(Exercise).filter(Exercise.local_date == date(2024, 3, 20)).count() == 0
    with pytest.raises(hc.ConvertError):
        bad = tmp_path / "bad.csv"
        bad.write_text("a,b\n1,2\n", encoding="utf-8")
        hc.parse_csv(bad)


MIGRATION_SCRIPT = r"""
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from app.config import BASE_DIR
from app.db import get_engine

cfg = Config()
cfg.set_main_option("script_location", (BASE_DIR / "migrations").as_posix())
command.upgrade(cfg, "0012")
with get_engine().begin() as c:
    c.execute(text("INSERT INTO exercises (local_date, source, origin, name, kcal, method, is_estimate, breakdown_json, "
                   "prs_json) VALUES ('2026-10-26', 'opengym', 'sync', 'Push', 300, 'met', 1, '{}', '[]')"))
command.upgrade(cfg, "head")
with get_engine().connect() as c:
    names = inspect(c).get_table_names()
    print("workout_entries" in names, "workout_sets" in names)
    print(c.execute(text("SELECT name, kcal FROM exercises")).one())
"""


def test_migration_0013(tmp_path):
    script = tmp_path / "mig.py"
    script.write_text(MIGRATION_SCRIPT, encoding="utf-8")
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-X", "utf8", str(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().splitlines()[-2:] == ["True True", "('Push', 300.0)"]
