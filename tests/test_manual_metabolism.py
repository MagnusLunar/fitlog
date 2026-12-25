"""手动记录独立于估算。跨日切换、补录和删除不得追溯修改能量平衡。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app import settings_store
from app.core import energy
from app.db import new_session
from app.models import BmrSetting, BodyFat, Exercise, MealEntry
from app.services import backup, goal_plan, measurement, metabolism, reports, summary, weight
from app.settings_store import Goals, Profile
from app.timeutil import today_local

DAY = timedelta(days=1)
PROFILE = dict(sex="male", birth_year=1990, height_cm=180, activity="sedentary")
FORM = dict(PROFILE, current_weight_kg=100, kcal=2000, protein_g=120, fat_g=60, carbs_g=200)


@pytest.fixture
def user(fresh_client):
    fresh_client.post("/welcome/accept")
    fresh_client.post("/welcome/skip")
    return fresh_client


def save_pct(client, day, pct):
    params = {"action": "delete"} if pct is None else {"body_fat_pct": pct}
    response = client.post("/weight/body-fat", data={"date": day.isoformat(), **params})
    assert response.status_code == 200
    return response.text


def test_default_and_record_only(user):
    today = today_local()
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="auto"))
    with new_session() as db:
        weight.set_weight(db, today, 100)
        measurement.set_value(db, today, "waist", 95)
        measurement.set_value(db, today, "neck", 40)
        before, = summary.daily_summaries(db, today, today)
        assert before.body_fat_pct and db.get(BmrSetting, today) is None
        assert 'name="link_fat"' not in user.get("/settings").text
    save_pct(user, today - DAY, "22.1")
    html = save_pct(user, today, "21.2")
    assert "手动体脂率 21.2%" in html and "manual-fat-data" in html
    assert "瘦体重 78.8 kg" in html and "当前仅记录" in html
    assert 'name="link_fat"' in user.get("/settings").text
    with new_session() as db:
        assert summary.daily_summaries(db, today, today) == [before]
        assert not db.get(BmrSetting, today)
        data = reports.build_period_input(db, "weekly", today - DAY, today)
        assert data["manual_body_fat"][-1]["body_fat_pct"] == 21.2
        assert data["body_composition"]["points"][0]["body_fat_pct"] == round(before.body_fat_pct, 1)
    save_pct(user, today, None)
    with new_session() as db:
        assert summary.daily_summaries(db, today, today) == [before]


def test_manual_without_weight_or_complete_profile(user):
    today = today_local()
    with new_session() as db:
        settings_store.save(db, Goals(kcal=1750))
    response = user.post("/settings/profile", data={"bmr_formula": "manual", "manual_bmr": "1800"})
    assert "当前手动填写 1800" in response.text
    assert "手动填写" in user.get("/balance").text
    assert "2160" in user.post("/settings/goals/recommend", data={"current_weight_kg": "100"}).text
    with new_session() as db:
        assert not summary.energy_basis(db).missing
        yesterday, current = summary.daily_summaries(db, today - DAY, today)
        assert yesterday.bmr is None and current.bmr == 1800 and current.tdee == 2160
        assert goal_plan.maintenance(db, 100, today).bmr == 1800
        assert settings_store.load(db, Goals).kcal == 1750
        assert backup.has_any_data(db)
    for path in ("/", "/reports", "/exercise", "/weight", "/settings"):
        assert user.get(path).status_code == 200
    exported = user.get("/export/all.json").json()
    assert exported["bmr_settings"][0]["manual_kcal"] == 1800


def test_manual_balance_includes_activity_and_exercise_once(user):
    today = today_local()
    with new_session() as db:
        weight.set_weight(db, today - DAY, 110)
        settings_store.save(db, Profile(**PROFILE))
        for day in [today - DAY, today]:
            db.add(Exercise(local_date=day, name="快走", source="manual", kcal=300))
            db.add(MealEntry(local_date=day, food_name="示例", meal="lunch", grams=200,
                             kcal=400, protein=10, fat=10, carbs=70))
        db.commit()
        old, = summary.daily_summaries(db, today - DAY, today - DAY)
    user.post("/settings/profile", data=dict(bmr_formula="manual", manual_bmr=1800))
    with new_session() as db:
        previous, current = summary.daily_summaries(db, today - DAY, today)
        assert previous.balance == old.balance and previous.tdee == old.tdee
        assert current.tdee == 2460 and current.balance == -1660
        rows = reports.build_period_input(db, "weekly", today - DAY, today)["daily_rows"]
        assert "bmr_source" not in rows[0] and rows[1]["bmr_source"] == "手动填写"
    assert "2460" in user.get("/exercise").text and "1660" in user.get("/").text


def test_switches_and_edits_do_not_recalculate_prior_days(user, monkeypatch):
    from app.routers import settings as profile_routes, weight as weight_routes
    today = today_local()
    day = today - 6 * DAY
    monkeypatch.setattr(profile_routes, "today_local", lambda: day)
    monkeypatch.setattr(weight_routes, "today_local", lambda: day)
    with new_session() as db:
        settings_store.save(db, Profile(**PROFILE, bmr_formula="mifflin"))
        weight.set_weight(db, day - DAY, 100)
        measurement.set_value(db, day - DAY, "waist", 90)
        measurement.set_value(db, day - DAY, "neck", 40)
        old, = summary.daily_summaries(db, day - DAY, day - DAY)
    user.post("/settings/profile", data=dict(bmr_formula="manual", manual_bmr=1800))
    day += DAY
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="manual", manual_bmr=1750))
    measured = day - 3 * DAY
    save_pct(user, measured, 25)
    day += DAY
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="auto", link_fat="1"))
    assert "手动体脂" in user.get("/settings").text
    day += DAY
    save_pct(user, measured, 30)
    day += DAY
    save_pct(user, measured, None)
    day += DAY
    save_pct(user, day, 35)
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="mifflin", link_fat="1"))
    day += DAY
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="auto"))
    with new_session() as db:
        days = summary.daily_summaries(db, today - 7 * DAY, today)
        assert days[0] == old
        assert [d.bmr for d in days[1:5]] == [1800, 1750, energy.bmr_katch_mcardle(75),
                                               energy.bmr_katch_mcardle(70)]
        assert days[5].body_fat_pct and days[5].bmr_source == "Katch-McArdle"
        assert days[6].bmr_source == "Mifflin-St Jeor"
        assert days[7].bmr == days[5].bmr
        assert goal_plan.maintenance(db, 100, days[2].day).bmr == 1750
        assert goal_plan.maintenance(db, 100, days[3].day).bmr == days[3].bmr
        assert [d.tdee for d in days] == [d.bmr * 1.2 for d in days]


def test_link_expiry_by_measurement_date_and_priority(user):
    today = today_local()
    save_pct(user, today - 90 * DAY, 20)
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="auto", link_fat=1))
    with new_session() as db:
        weight.set_weight(db, today, 100)
        yesterday, current, tomorrow = summary.daily_summaries(db, today - DAY, today + DAY)
        assert yesterday.body_fat_pct is None and current.body_fat_pct == 20
        assert tomorrow.body_fat_pct is None
    user.post("/settings/profile", data=dict(PROFILE, bmr_formula="manual", manual_bmr=1600, link_fat=1))
    save_pct(user, today, 30)
    with new_session() as db:
        assert metabolism.history(db, Profile(**PROFILE)).on(today).manual == 1600
        assert goal_plan.maintenance(db, 100, today).bmr == 1600
    assert user.get("/export/all.json").json()["body_fat"][-1]["pct"] == 30


def test_invalid_values_and_fat_only(user):
    day = today_local()
    for pct in ("", "0", "100", "NaN", "33.55"):
        assert "体脂率" in save_pct(user, day, pct)
    assert "未来" in save_pct(user, day + DAY, 30)
    for bmr in ("", 0, -1, "inf", "NaN"):
        resp = user.post("/settings/profile", data=dict(PROFILE, bmr_formula="manual", manual_bmr=bmr))
        assert "已保存" not in resp.text
    with new_session() as db:
        assert not db.scalar(select(BodyFat)) and not db.scalar(select(BmrSetting))
        assert settings_store.load(db, Profile) == Profile()
    assert "手动体脂率 23.4%" in save_pct(user, day, 23.4)
    with new_session() as db:
        assert backup.has_any_data(db)
        assert not weight.all_weights(db)


@pytest.mark.parametrize("fields,bmr", [
    ({"body_fat_pct": "30"}, None),
    ({"body_fat_pct": "30", "link_fat": "1"}, energy.bmr_katch_mcardle(70)),
    ({"body_fat_pct": "30", "link_fat": "1", "manual_bmr": "1800"}, 1800),
])
def test_guide_preview_is_read_only_and_matches_save(fresh_client, fields, bmr):
    c = fresh_client
    c.post("/welcome/accept")
    assert "基础代谢与体脂率（选填）" in c.get("/welcome/setup").text
    assert c.post("/welcome/setup", data=dict(FORM, body_fat_pct="100")).status_code == 400
    rec = c.post("/welcome/recommend", data={**FORM, **fields}).json()
    today = today_local()
    with new_session() as db:
        assert db.get(BodyFat, today) is None and db.get(BmrSetting, today) is None
    assert c.post("/welcome/setup", data={**FORM, **fields}).status_code == 303
    with new_session() as db:
        current, = summary.daily_summaries(db, today, today)
        assert db.get(BodyFat, today).pct == 30
        assert current.bmr == (bmr or energy.bmr_mifflin_st_jeor("male", 100, 180, today.year - 1990))
        assert rec["maintenance_kcal"] == round(current.tdee)
        assert settings_store.load(db, Goals).kcal == 2000
