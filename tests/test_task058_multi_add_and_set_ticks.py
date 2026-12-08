"""任务 058：每组打 ✓ 只保存打勾的组、自动计时的时长、草稿恢复接口、连续添加用到的接口。"""

import json
import re
from datetime import date

import pytest
from sqlalchemy import select

from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Exercise, Food, MealEntry, Movement, TrainingDay, TrainingDayItem, Weight
from app.services import workouts as ws
from app.timeutil import today_local

DAY = date(2024, 4, 9)
BENCH = "哑铃平板卧推"
WALK = "跑步机快走"


def _movement(name: str) -> Movement:
    with new_session() as db:
        return db.scalars(select(Movement).where(Movement.name == name)).one()


@pytest.fixture(autouse=True)
def _clean(client):
    with new_session() as db:
        db.merge(Weight(local_date=date(2024, 4, 1), weight_kg=80.0, source="manual"))
        db.commit()
    yield
    with new_session() as db:
        for e in db.scalars(select(Exercise).where(Exercise.local_date.between(date(2024, 4, 1), date(2024, 4, 30)))):
            db.delete(e)
        db.query(Weight).filter(Weight.local_date == date(2024, 4, 1)).delete()
        db.commit()


def _form(entries: dict, **meta) -> dict:
    """entries: {key: (动作名, [每组的字段 dict，可含 done / ph])}；默认 ticks=1。"""
    data: dict = {"date": DAY.isoformat(), "duration": "", "name": "", "entry": [], "ticks": "1", **meta}
    if data["ticks"] is None:
        del data["ticks"]
    ticks = "ticks" in data
    for key, (name, rows) in entries.items():
        data["entry"].append(key)
        data[f"{key}_movement"] = str(_movement(name).id)
        fields = ["w", "r", "s", "m", "d", "v", "i", "rpe", "kind"] + (["done", "ph"] if ticks else [])
        for field in fields:
            default = "work" if field == "kind" else ""
            values = [row.get(field, default) for row in rows]
            if any(values) or field in ("kind", "done", "ph"):
                data[f"{key}_{field}"] = values
    return data


def _saved() -> list[Exercise]:
    with new_session() as db:
        exs = list(db.scalars(select(Exercise).where(Exercise.local_date == DAY, Exercise.source == "workout")))
        for ex in exs:
            _ = ex.entries, [e.sets for e in ex.entries]
            db.expunge(ex)
        return exs


def _sets_by_movement(ex_id: int) -> dict:
    with new_session() as db:
        ex = db.get(Exercise, ex_id)
        return {e.movement_name: len(e.sets) for e in ex.entries}


def test_ticks_only_saves_ticked_sets(client):
    data = _form({
        "e1": (BENCH, [{"w": "15", "r": "10", "done": "1"}, {"w": "15", "r": "9", "done": "1"}, {"w": "15", "r": "8"}]),
        "e2": (WALK, [{"m": "20", "v": "5.5"}]),          # 一组都没勾：整个动作不入库
    })
    resp = client.post("/exercise/workout", data=data, follow_redirects=True)
    assert resp.status_code == 200 and "还没有完成的组" not in resp.text
    exs = _saved()
    assert len(exs) == 1
    assert _sets_by_movement(exs[0].id) == {BENCH: 2}


def test_ticks_nothing_ticked_is_error(client):
    data = _form({"e1": (BENCH, [{"w": "15", "r": "10"}, {"w": "15", "r": "9"}])})
    resp = client.post("/exercise/workout", data=data)
    assert "还没有完成的组" in resp.text
    assert _saved() == []


def test_without_ticks_old_form_saves_everything(client):
    data = _form({
        "e1": (BENCH, [{"w": "15", "r": "10"}, {"w": "15", "r": "9"}, {"w": "15", "r": "8"}]),
        "e2": (WALK, [{"m": "20", "v": "5.5"}]),
    }, ticks=None)
    assert "ticks" not in data
    resp = client.post("/exercise/workout", data=data, follow_redirects=True)
    assert resp.status_code == 200 and "还没有完成的组" not in resp.text
    exs = _saved()
    assert len(exs) == 1
    assert _sets_by_movement(exs[0].id) == {BENCH: 3, WALK: 1}


def _tick_one(**meta):
    return _form({"e1": (BENCH, [{"w": "15", "r": "10", "done": "1"}])}, **meta)


def test_timer_minutes_as_duration(client):
    client.post("/exercise/workout", data=_tick_one(timer_minutes="37.6"))
    ex = _saved()[0]
    assert ex.duration_min == 38 and ex.breakdown.get("duration_given") is True


def test_timer_minutes_min_one(client):
    client.post("/exercise/workout", data=_tick_one(timer_minutes="0.2"))
    ex = _saved()[0]
    assert ex.duration_min == 1 and ex.breakdown.get("duration_given") is True


def test_manual_duration_beats_timer(client):
    client.post("/exercise/workout", data=_tick_one(timer_minutes="37.6", duration="50"))
    ex = _saved()[0]
    assert ex.duration_min == 50


def test_timer_duration_unit():
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="37.6")) == 38
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="0.2")) == 1
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="9999")) == 600
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="")) is None
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="abc")) is None
    assert ws.timer_duration(ws.WorkoutForm(timer_minutes="0")) is None


def _inputs(html: str, suffix: str) -> list[str]:
    return re.findall(r'<input[^>]*name="[^"]*_%s"[^>]*>' % suffix, html)


def test_new_page_uses_placeholders_and_edit_page_is_done(client):
    # 先留一条历史（旧表单：全部保存）
    client.post("/exercise/workout", data=_form({
        "e1": (BENCH, [{"w": "15", "r": "10"}, {"w": "17.5", "r": "8"}])}, ticks=None))
    ex_id = _saved()[0].id
    with new_session() as db:
        td = TrainingDay(name="058测试日", name_norm="058测试日", note="")
        db.add(td)
        db.flush()
        db.add(TrainingDayItem(training_day_id=td.id, movement_id=_movement(BENCH).id, sort=0,
                               sets_json='[{"w":"15","r":"10","kind":"work"},{"w":"17.5","r":"8","kind":"work"}]'))
        db.commit()
        td_id = td.id
    try:
        html = client.get("/exercise/workout/new", params={"day": str(td_id), "date": "2024-04-10"}).text
        assert 'name="ticks" value="1"' in html and 'name="timer_minutes"' in html
        ws_ = _inputs(html, "w")
        rs = _inputs(html, "r")
        assert len(ws_) == 2 and len(rs) == 2
        assert all('value=""' in i for i in ws_ + rs)
        assert 'placeholder="15"' in ws_[0] and 'placeholder="17.5"' in ws_[1]
        assert 'placeholder="10"' in rs[0] and 'placeholder="8"' in rs[1]
        assert len(_inputs(html, "done")) == 2 and len(_inputs(html, "ph")) == 2
        assert all('value=""' in i for i in _inputs(html, "done"))
        ph = re.search(r'name="[^"]*_ph"[^>]*value="([^"]*)"', html).group(1)
        assert json.loads(ph.replace("&#34;", '"').replace("&quot;", '"')) == {"w": "15", "r": "10"}

        edit = client.get(f"/exercise/workout/{ex_id}").text
        dones = _inputs(edit, "done")
        assert len(dones) == 2 and all('value="1"' in i for i in dones)
        assert 'value="15"' in _inputs(edit, "w")[0] and 'value="17.5"' in _inputs(edit, "w")[1]
        assert 'value="10"' in _inputs(edit, "r")[0]
    finally:
        with new_session() as db:
            db.query(TrainingDayItem).filter(TrainingDayItem.training_day_id == td_id).delete()
            db.query(TrainingDay).filter(TrainingDay.id == td_id).delete()
            db.commit()


def test_restore_redraws_form(client):
    ph = json.dumps({"w": "15", "r": "10"})
    data = _form({"e1": (BENCH, [{"w": "20", "r": "6", "done": "1", "ph": ph}, {"w": "", "r": "", "done": "", "ph": ph}])})
    resp = client.post("/exercise/workout/restore", data=data)
    assert resp.status_code == 200
    html = resp.text
    assert BENCH in html
    ws_, rs = _inputs(html, "w"), _inputs(html, "r")
    assert 'value="20"' in ws_[0] and 'value="6"' in rs[0]
    assert 'value=""' in ws_[1] and 'placeholder="15"' in ws_[1] and 'placeholder="10"' in rs[1]
    dones = _inputs(html, "done")
    assert 'value="1"' in dones[0] and 'value=""' in dones[1]
    phs = _inputs(html, "ph")
    assert len(phs) == 2 and "15" in phs[0] and "10" in phs[1]


def test_recent_add_returns_food_id_and_kcal(client):
    with new_session() as db:
        f = Food(name="058测试食物", name_norm="058测试食物", state="na", source="manual")
        f.set_per100(Nutrition(kcal=250, protein=10, fat=5, carbs=30))
        db.add(f)
        db.commit()
        fid = f.id
    try:
        resp = client.post("/diary/recent-add", data={"food_id": str(fid), "grams": "120", "meal": "lunch"})
        data = resp.json()
        assert data["ok"] is True and data["food_id"] == fid and data["grams"] == 120
        assert data["kcal"] == pytest.approx(250 * 120 / 100)
        eid = data["entry_id"]

        # 改克数
        client.post(f"/diary/entries/{eid}", data={"grams": "200"})
        with new_session() as db:
            assert db.get(MealEntry, eid).grams == pytest.approx(200)
        # 撤掉
        client.post(f"/diary/entries/{eid}/delete")
        with new_session() as db:
            assert db.get(MealEntry, eid) is None
    finally:
        with new_session() as db:
            db.query(MealEntry).filter(MealEntry.food_id == fid).delete()
            db.query(Food).filter(Food.id == fid).delete()
            db.commit()


def test_unticked_filled_count():
    def draft(rows):
        return type("D", (), {"sets": rows})()

    rows = [{"w": "15", "r": "10", "done": "1"}, {"w": "15", "r": "9", "done": ""}, {"w": "", "r": "", "done": ""},
            {"w": "20", "r": "", "done": ""}]
    wf = ws.WorkoutForm(ticks=True, entries=[draft(rows), draft([{"w": "1", "r": "1", "done": ""}])])
    assert ws.unticked_filled(wf) == 3
    wf.ticks = False
    assert ws.unticked_filled(wf) == 0
