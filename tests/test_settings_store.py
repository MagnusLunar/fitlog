"""设置存储（app/settings_store.py）的纯 Python JSON 兼容测试。

确保主机数据库里原来由 Pydantic 写出的 JSON 可以无损读入，再写出时格式保持一致。
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from app import settings_store
from app.db import new_session
from app.models import Setting
from app.settings_store import (
    AuthSettings,
    ExerciseSettings,
    Goals,
    LLMSettings,
    Profile,
    TrainingEvalSettings,
    ValidationError,
)

# 原先 Pydantic 2.14.3 的 model_dump_json() 写出的真实格式样例
PYDANTIC_SAMPLES = [
    (
        AuthSettings,
        '{"password_hash":"$argon2id$abc","session_version":2}',
    ),
    (
        LLMSettings,
        '{"base_url":"https://api.example.com/v1","api_key":"sk-123","model":"gpt-4o","structured_mode":"json_schema"}',
    ),
    (
        Profile,
        '{"sex":"male","birth_year":1992,"height_cm":175.5,"activity":"moderate"}',
    ),
    (
        Goals,
        '{"target_weight_kg":70.0,"kcal":1900.0,"protein_g":140.0,"fat_g":60.0,"carbs_g":200.0,'
        '"protein_per_kg":1.8,"complete_day_min_kcal":800.0,"water_ml":2000.0,"sodium_mg":2000.0,'
        '"target_date":"2026-12-31","weekly_loss_kg":0.5,"pace_mode":"date"}',
    ),
    (
        Goals,
        '{"target_weight_kg":null,"kcal":null,"protein_g":null,"fat_g":null,"carbs_g":null,'
        '"protein_per_kg":1.8,"complete_day_min_kcal":800.0,"water_ml":2000.0,"sodium_mg":2000.0,'
        '"target_date":null,"weekly_loss_kg":null,"pace_mode":"date"}',
    ),
    (
        ExerciseSettings,
        '{"strength_met":5.0,"default_cardio_met":7.0,"adjust_strength":true,"net_in_balance":false,'
        '"show_set_details":false,"rep_seconds":3.0,"rest_major":120.0,"rest_compound":90.0,"rest_other":60.0}',
    ),
    (
        TrainingEvalSettings,
        '{"window_weeks":8,"e1rm_max_reps":12,"sets_low":10.0,"sets_high":20.0,"plateau_weeks":4,'
        '"acwr_high":1.5,"spike_pct":50.0,"pull_push_min":0.7,"ham_quad_min":0.6,'
        '"protein_min_per_kg":1.6,"deficit_high":750.0,"loss_rate_high":1.0}',
    ),
]


@pytest.mark.parametrize("cls, raw_json", PYDANTIC_SAMPLES)
def test_roundtrip_pydantic_json(cls, raw_json):
    obj = cls.model_validate_json(raw_json)
    dumped = obj.model_dump_json()
    assert dumped == raw_json
    assert json.loads(dumped) == json.loads(raw_json)


def test_extra_fields_ignored_and_missing_fields_use_defaults():
    raw = '{"height_cm": 180, "legacy_removed_field": "old", "extra_num": 999}'
    p = Profile.model_validate_json(raw)
    assert p.height_cm == 180.0
    assert isinstance(p.height_cm, float)
    assert p.sex is None
    assert p.birth_year is None
    assert p.activity == "sedentary"
    assert not hasattr(p, "legacy_removed_field")


def test_type_coercion_matches_pydantic_rules():
    g = Goals.model_validate_json(
        '{"target_weight_kg": "72.5", "kcal": "1800", "water_ml": 2500, "target_date": "2026-10-01"}'
    )
    assert g.target_weight_kg == 72.5
    assert g.kcal == 1800.0 and isinstance(g.kcal, float)
    assert g.water_ml == 2500.0 and isinstance(g.water_ml, float)
    assert g.target_date == date(2026, 10, 1)

    p = Profile.model_validate_json('{"birth_year": "1990", "height_cm": "175"}')
    assert p.birth_year == 1990 and isinstance(p.birth_year, int)
    assert p.height_cm == 175.0 and isinstance(p.height_cm, float)

    e = ExerciseSettings.model_validate_json(
        '{"adjust_strength": "false", "net_in_balance": 1, "show_set_details": "yes"}'
    )
    assert e.adjust_strength is False
    assert e.net_in_balance is True
    assert e.show_set_details is True

    te = TrainingEvalSettings.model_validate_json('{"window_weeks": 12.0}')
    assert te.window_weeks == 12 and isinstance(te.window_weeks, int)


@pytest.mark.parametrize("cls, bad_json", [
    (Profile, "not json"),
    (Profile, "[1, 2, 3]"),
    (Profile, '{"sex": "other"}'),
    (Profile, '{"birth_year": "abc"}'),
    (Profile, '{"birth_year": 1990.5}'),
    (Goals, '{"target_weight_kg": "not-a-num"}'),
    (Goals, '{"target_date": "2026-13-40"}'),
    (Goals, '{"pace_mode": "invalid"}'),
    (ExerciseSettings, '{"adjust_strength": "maybe"}'),
    (AuthSettings, '{"session_version": null}'),
])
def test_invalid_json_raises_validation_error(cls, bad_json):
    with pytest.raises(ValidationError):
        cls.model_validate_json(bad_json)


def test_load_falls_back_to_default_on_corrupt_db_row(anon_client):
    with new_session() as db:
        old = settings_store.load(db, Profile)
        try:
            row = db.get(Setting, Profile.KEY)
            if row is None:
                db.add(Setting(key=Profile.KEY, value='{"birth_year": "bad-int"}'))
            else:
                row.value = '{"birth_year": "bad-int"}'
            db.commit()

            loaded = settings_store.load(db, Profile)
            assert loaded == Profile.default()
        finally:
            settings_store.save(db, old)


def test_model_copy_returns_new_instance_and_coerces():
    g1 = Goals(kcal=2000, water_ml=2000)
    assert g1.kcal == 2000.0 and isinstance(g1.kcal, float)
    g2 = g1.model_copy(update={"kcal": 1850, "target_date": date(2026, 12, 1)})
    assert g1.kcal == 2000.0
    assert g2.kcal == 1850.0 and isinstance(g2.kcal, float)
    assert g2.water_ml == 2000.0
    assert g2.target_date == date(2026, 12, 1)
