"""首次使用门禁、目标推荐和资料保存。"""

from dataclasses import asdict
from datetime import datetime

import pytest

from app import settings_store
from app.core.energy import recommend_goals
from app.db import new_session
from app.models import Exercise, MealEntry
from app.services import onboarding, weight
from app.settings_store import Goals, Onboarding, Profile
from app.timeutil import today_local

INPUTS = dict(sex="female", birth_year="1996", height_cm="168.5", activity="light",
              current_weight_kg="65.5", target_weight_kg="60")
FORM = dict(INPUTS, kcal="1800", protein_g="115", fat_g="60", carbs_g="200")


def test_consent_gate(fresh_client):
    c = fresh_client
    for path in ("/", "/diary", "/welcome/setup", "/settings/update?force=1"):
        response = c.get(path)
        assert response.status_code == 303 and response.headers["location"] == "/welcome"
    for path in ("/settings/llm/test", "/settings/profile", "/welcome/skip", "/welcome/setup", "/welcome/recommend"):
        assert c.post(path, data=FORM).headers["location"] == "/welcome"
    hx = c.post("/settings/profile", data=FORM, headers={"HX-Request": "true"})
    assert hx.status_code == 401 and hx.headers["HX-Redirect"] == "/welcome"
    with new_session() as db:
        assert not onboarding.is_existing_user(db)
        assert settings_store.load(db, Onboarding) == Onboarding()
    assert c.get("/healthz").status_code == c.get("/static/favicon.svg").status_code == 200
    assert c.post("/welcome/accept", headers={"Origin": "https://other.example"}).status_code == 403
    welcome = c.get("/welcome").text
    assert "欢迎使用热量账本" in welcome and "同意并继续" in welcome
    for html in (welcome, c.get("/missing", headers={"Accept": "text/html"}).text):
        assert "update.js" not in html and 'class="tabbar"' not in html


def test_desktop_requires_login(fresh_client, monkeypatch):
    monkeypatch.delenv("FITLOG_APP_MODE")
    c = fresh_client
    assert c.get("/welcome").headers["location"] == "/setup"
    assert c.get("/setup").status_code == 200
    c.post("/setup", data={"password": "demo-pass", "password2": "demo-pass"})
    assert c.get("/").headers["location"] == "/welcome"
    assert c.get("/welcome").status_code == 200
    c.cookies.clear()
    assert c.get("/login").status_code == 200
    assert c.post("/welcome/accept").headers["location"].startswith("/login")


@pytest.mark.parametrize("kind", ["profile", "weight", "meal", "exercise"])
def test_existing_users(fresh_client, kind):
    with new_session() as db:
        if kind == "profile":
            settings_store.save(db, Profile(sex="male", birth_year=1995, height_cm=180))
        elif kind == "weight":
            weight.set_weight(db, today_local(), 70)
        elif kind == "meal":
            db.add(MealEntry(local_date=today_local(), meal="lunch", food_name="米饭", grams=100, kcal=120))
        else:
            db.add(Exercise(local_date=today_local(), source="manual", name="跑步"))
        db.commit()
    assert fresh_client.post("/welcome/accept").headers["location"] == "/"
    with new_session() as db:
        assert settings_store.load(db, Onboarding).guide_done
    assert fresh_client.post("/welcome/setup", data=FORM).headers["location"] == "/"


def test_resume_skip_and_settings(fresh_client, monkeypatch):
    c = fresh_client
    assert c.post("/welcome/accept").headers["location"] == "/welcome/setup"
    assert c.get("/").headers["location"] == "/welcome/setup"
    assert "每日目标" in c.get("/welcome/setup").text
    assert c.post("/welcome/skip").headers["location"] == "/"
    assert c.get("/").status_code == 200
    assert c.get("/welcome/setup").headers["location"] == "/"
    with new_session() as db:
        state = settings_store.load(db, Onboarding)
        assert state.guide_done and state.privacy_version == onboarding.PRIVACY_VERSION
        day = datetime.fromisoformat(state.privacy_at).date()
        assert not onboarding.is_existing_user(db)
    settings = c.get("/settings").text
    assert "隐私说明" in settings and "你的数据只存在你自己的设备上" in settings
    assert f"你在 {day} 同意了本说明" in settings
    monkeypatch.setattr(onboarding, "PRIVACY_VERSION", state.privacy_version + 1)
    assert c.get("/").headers["location"] == "/welcome"
    assert c.post("/welcome/accept").headers["location"] == "/"


def test_recommend_and_save(fresh_client):
    c = fresh_client
    c.post("/welcome/accept")
    today = today_local()
    expected = recommend_goals(65.5, 60, sex="female", height_cm=168.5, age=today.year - 1996, activity="light")
    assert c.post("/welcome/recommend", data=INPUTS).json() == asdict(expected)
    with new_session() as db:
        assert not onboarding.is_existing_user(db)
        settings_store.save(db, Goals(water_ml=2500, sodium_mg=1800))
    assert c.post("/welcome/setup", data=FORM).headers["location"] == "/"
    with new_session() as db:
        assert settings_store.load(db, Profile) == Profile(
            sex="female", birth_year=1996, height_cm=168.5, activity="light")
        assert weight.all_weights(db) == {today: 65.5}
        assert settings_store.load(db, Goals) == Goals(
            target_weight_kg=60, kcal=1800, protein_g=115, fat_g=60, carbs_g=200, water_ml=2500, sodium_mg=1800)
        assert settings_store.load(db, Onboarding).guide_done
    assert c.get("/").status_code == 200


def test_invalid_setup_does_not_save(fresh_client):
    c = fresh_client
    c.post("/welcome/accept")
    for key, value in dict(height_cm="79", birth_year="1800", activity="unknown", sex="",
                           current_weight_kg="", target_weight_kg="401", kcal="499",
                           protein_g="-1", fat_g="nan", carbs_g="2001").items():
        response = c.post("/welcome/setup", data={**FORM, key: value})
        assert response.status_code == 400 and response.json()["error"]
    with new_session() as db:
        assert onboarding.needs_guide(db)
        assert settings_store.load(db, Profile) == Profile()
        assert settings_store.load(db, Goals) == Goals()
        assert not weight.all_weights(db)
    assert c.post("/welcome/setup", data=dict(FORM, target_weight_kg="")).headers["location"] == "/"
    with new_session() as db:
        assert settings_store.load(db, Goals).target_weight_kg is None
