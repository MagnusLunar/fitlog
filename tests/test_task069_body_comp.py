"""任务 069：海军公式、配对、公式选择、页面和报告输入。"""

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import db as database, settings_store
from app.core import body, energy
from app.services import body_comp, goal_plan, measurement, reports, summary, weight
from app.settings_store import AuthSettings, Profile
from app.timeutil import today_local

D = date(2025, 1, 6)
DAY = timedelta(days=1)
MALE = Profile(sex="male", height_cm=187, birth_year=1993)
FEMALE = Profile(sex="female", height_cm=165, birth_year=1993)


@pytest.fixture
def db(client, monkeypatch):
    # 独立的内存库，避免其它测试的早期颈围、称重等影响配对。
    with database.new_session() as original:
        auth = settings_store.load(original, AuthSettings)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "_session_factory", lambda: factory)
    with factory() as session:
        settings_store.save(session, auth)
        settings_store.save(session, MALE)
        yield session
    engine.dispose()


def sample(db, day=D):
    weight.set_weight(db, day, 83.2)
    measurement.set_value(db, day, "waist", 86)
    measurement.set_value(db, day, "neck", 40)


def test_navy_and_mass():
    assert body.navy_body_fat_pct("male", 187, 86, 40) == pytest.approx(14.21, abs=.05)
    assert body.navy_body_fat_pct("female", 165, 72, 32, 98) == pytest.approx(27.43, abs=.05)
    assert body.fat_mass(80, 15) == 12
    assert body.lean_mass(80, 15) == 68
    assert body.ffmi(80, 200) == 20
    assert body.normalized_ffmi(80, 200) == pytest.approx(18.78)
    assert body.bmi(80, 200) == 20


@pytest.mark.parametrize("args", [
    ("male", 0, 86, 40), ("male", 187, 40, 40), ("male", 187, 41, 40),
    ("female", 165, 72, 32), ("female", 165, 30, 90, 40), ("male", 187, 300, 30),
])
def test_invalid_navy(args):
    assert body.navy_body_fat_pct(*args) is None


def test_grades():
    for sex, limits in (("male", [17.99, 18, 20, 22, 25]), ("female", [13.99, 14, 16, 18, 21])):
        assert [body.ffmi_grade(sex, x) for x in limits] == ["偏低", "一般", "较好", "很好", "极高"]
    assert [body.bmi_grade(x) for x in [18.49, 18.5, 24, 28]] == ["偏瘦", "正常", "超重", "肥胖"]
    assert body.waist_height_grade(.5) == "偏高"
    assert body.waist_hip_grade("male", .9) == body.waist_hip_grade("female", .85) == "偏高"
    assert body.waist_hip_grade("male", .89) == "正常"


@pytest.mark.parametrize("offsets,expected", [([-1, 0, 1], 0), ([-3, 3], -3), ([-3, 2], 2),
                                              ([3], 3), ([-4, 4], None)])
def test_pairing(db, offsets, expected):
    for n in offsets:
        weight.set_weight(db, D + n * DAY, 80 + n)
    measurement.set_value(db, D, "waist", 86)
    measurement.set_value(db, D + DAY, "neck", 40)
    measurement.set_value(db, D + 2 * DAY, "neck", 41)
    points = body_comp.points(db, MALE)
    if expected is None:
        assert points == []
    else:
        p, = points
        assert p.weight_day == D + expected * DAY and p.weight_kg == 80 + expected
        assert p.neck_filled and p.neck_cm == 40 and not p.hip_filled


def test_female_and_latest_metrics(db):
    weight.set_weight(db, D, 60)
    weight.set_weight(db, D + 10 * DAY, 62)
    measurement.set_value(db, D, "waist", 72)
    measurement.set_value(db, D - DAY, "neck", 32)
    measurement.set_value(db, D + 31 * DAY, "hip", 98)
    card = body_comp.overview(db, FEMALE)
    assert card["latest"].hip_filled and not card["latest"].neck_filled
    assert card["metrics"][0][1] == "22.8 正常"
    assert "30 天内" in card["metrics"][2][1]
    measurement.set_value(db, D + 30 * DAY, "hip", 99)
    assert body_comp.overview(db, FEMALE)["metrics"][2][1] == "0.73 正常"


def test_auto_and_expiry(db):
    sample(db)
    weight.set_weight(db, D + 10 * DAY, 80)
    days = summary.daily_summaries(db, D - DAY, D + 91 * DAY)
    expected = energy.bmr_katch_mcardle(80 * (1 - 14.20835115 / 100))
    assert days[0].body_fat_pct is None
    assert days[11].bmr == pytest.approx(expected)
    assert days[-2].bmr == pytest.approx(expected)
    assert days[-1].bmr == energy.bmr_mifflin_st_jeor("male", 80, 187, 32)
    assert goal_plan.maintenance(db, 80, D).bmr == pytest.approx(expected)
    rec = energy.recommend_goals(80, body_fat_pct=days[11].body_fat_pct)
    assert rec.maintenance_kcal == round(expected * energy.activity_factor("sedentary"))


def test_auto_without_birth_year(db):
    day = today_local()
    sample(db, day)
    settings_store.save(db, Profile(sex="male", height_cm=187))
    basis = summary.energy_basis(db)
    assert not basis.missing
    assert summary.daily_summaries(db, day, day, basis)[0].bmr is not None


def test_profile_formula(db, client):
    day = today_local()
    sample(db, day)
    assert "当前用 Katch-McArdle" in client.get("/settings").text
    assert "Katch-McArdle" in client.get("/balance").text
    response = client.post("/settings/profile", data={**MALE.model_dump(), "bmr_formula": "mifflin"})
    assert "当前用 Mifflin-St Jeor" in response.text
    db.expire_all()
    assert settings_store.load(db, Profile).bmr_formula == "mifflin"
    daily, = summary.daily_summaries(db, day, day)
    assert daily.bmr == energy.bmr_mifflin_st_jeor("male", 83.2, 187, day.year - 1993)
    assert goal_plan.maintenance(db, 83.2, day).bmr == daily.bmr


def test_weight_page(db, client):
    weight.set_weight(db, D, 83.2)
    measurement.set_value(db, D, "waist", 86)
    page = client.get("/weight").text
    assert 'name="neck"' in page and "量一次颈围（喉结下方）" in page and "BMI 23.8" in page
    page = client.post("/measurements", data={"date": D.isoformat(), "neck": "40"}).text
    assert "标准化 FFMI" in page and "14.2" in page and "data-chart-view" not in page
    assert "颈围" in client.get("/export/measurements.csv").text
    measurement.set_value(db, D + DAY, "waist", 85)
    assert client.get("/weight").text.count("data-chart-pane=") == 4
    settings_store.save(db, FEMALE)
    assert "量一次臀围" in client.get("/weight").text
    settings_store.save(db, Profile(height_cm=187))
    assert "在设置里填性别和身高" in client.get("/weight").text


@pytest.mark.parametrize("kind", ["weekly", "monthly"])
def test_period_input(db, kind):
    if kind == "monthly":
        settings_store.save(db, MALE.model_copy(update={"bmr_formula": "mifflin"}))
    sample(db)
    assert "body_composition" not in reports.build_period_input(db, kind, D + DAY, D + 6 * DAY)
    data = reports.build_period_input(db, kind, D, D + 6 * DAY)["body_composition"]
    assert len(data["points"]) == 1 and data["points"][0]["body_fat_pct"] == 14.2
    for i in [1, 2]:
        measurement.set_value(db, D + i * DAY, "waist", 86 - i)
    data = reports.build_period_input(db, kind, D, D + 6 * DAY)["body_composition"]
    assert [p["date"] for p in data["points"]] == [D.isoformat(), (D + 2 * DAY).isoformat()]
