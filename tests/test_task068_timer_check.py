"""任务 068：自动计时明显偏短或偏长时，保存前提示并可填写实际用时。"""

import re
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import new_session
from app.models import Exercise, Movement, Weight

DAY = date(2024, 5, 12)
BENCH = "哑铃平板卧推"
ROOT = Path(__file__).resolve().parent.parent


def _movement(name: str) -> Movement:
    with new_session() as db:
        return db.scalars(select(Movement).where(Movement.name == name)).one()


@pytest.fixture(autouse=True)
def _clean(client):
    with new_session() as db:
        db.merge(Weight(local_date=date(2024, 5, 1), weight_kg=80.0, source="manual"))
        db.commit()
    yield
    with new_session() as db:
        for e in db.scalars(select(Exercise).where(Exercise.local_date.between(date(2024, 5, 1), date(2024, 5, 31)))):
            db.delete(e)
        db.query(Weight).filter(Weight.local_date == date(2024, 5, 1)).delete()
        db.commit()


def _form(sets_rows: list[dict], **meta) -> dict:
    data: dict = {
        "date": DAY.isoformat(),
        "duration": "",
        "name": "",
        "ticks": "1",
        "entry": ["e1"],
        "e1_movement": str(_movement(BENCH).id),
        **meta,
    }
    for field in ("w", "r", "kind", "done", "ph"):
        default = "work" if field == "kind" else ""
        data[f"e1_{field}"] = [row.get(field, default) for row in sets_rows]
    return data


def _saved() -> list[Exercise]:
    with new_session() as db:
        exs = list(db.scalars(select(Exercise).where(Exercise.local_date == DAY, Exercise.source == "workout")))
        for ex in exs:
            _ = ex.entries, [e.sets for e in ex.entries]
            db.expunge(ex)
        return exs


def test_workout_summary_renders_data_est_min(client):
    rows = [{"w": "20", "r": "10", "done": "1"} for _ in range(4)]
    resp = client.post("/exercise/workout/preview", data=_form(rows))
    assert resp.status_code == 200
    m = re.search(r'id="workout-summary"[^>]*data-est-min="(\d+)"', resp.text)
    assert m is not None, resp.text
    assert int(m.group(1)) > 0


def test_workout_summary_no_entries_omits_est_min(client):
    resp = client.post("/exercise/workout/preview", data={"date": DAY.isoformat(), "duration": "", "name": ""})
    assert resp.status_code == 200
    assert 'id="workout-summary"' in resp.text
    assert "data-est-min=" not in resp.text


def test_workout_js_timer_thresholds_and_buttons():
    js = (ROOT / "app" / "static" / "js" / "workout.js").read_text(encoding="utf-8")
    assert "data-est-min" in js
    assert "est * 0.5" in js
    assert "est * 3" in js and "> 180" in js
    assert "timerChecked" in js
    assert "用这个时长保存" in js
    assert "按估算" in js
    assert "计时没错，直接保存" in js
    assert "计时只有 " in js
    assert "看起来是练完才记的" in js
    assert "可能页面一直开着没关" in js


def test_app_confirm_supports_input_option():
    js = (ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "data-aconf-input" in js
    assert 'inputmode="numeric"' in js
    assert "opts.input" in js
    assert "data-aconf-err" in js
    assert 'action: "ok"' in js
    base_html = (ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert "data-aconf-input" in base_html
    assert 'inputmode="numeric"' in base_html


def test_save_with_manual_duration_45(client):
    rows = [{"w": "20", "r": "10", "done": "1"} for _ in range(3)]
    resp = client.post("/exercise/workout", data=_form(rows, duration="45", timer_minutes="1"), follow_redirects=True)
    assert resp.status_code == 200
    ex = _saved()[0]
    assert ex.duration_min == 45
    assert ex.breakdown.get("duration_given") is True


def test_save_with_timer_minutes_1_unchanged(client):
    rows = [{"w": "20", "r": "10", "done": "1"} for _ in range(3)]
    resp = client.post("/exercise/workout", data=_form(rows, duration="", timer_minutes="1"), follow_redirects=True)
    assert resp.status_code == 200
    ex = _saved()[0]
    assert ex.duration_min == 1
    assert ex.breakdown.get("duration_given") is True


def test_save_by_estimate_without_duration_or_timer(client):
    rows = [{"w": "20", "r": "10", "done": "1"} for _ in range(4)]
    resp = client.post("/exercise/workout", data=_form(rows, duration="", timer_minutes=""), follow_redirects=True)
    assert resp.status_code == 200
    ex = _saved()[0]
    assert ex.duration_min > 1
    assert ex.breakdown.get("duration_given") is False
