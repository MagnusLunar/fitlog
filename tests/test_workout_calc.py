"""按组记录的训练：用时、热量、训练量的计算（core/workout.py）。"""

import pytest

from app.core import met as met_core
from app.core.workout import EntryIn, SetIn, WorkoutParams, compute_session, time_parts


def _strength(intensity="compound", sets=3, reps=10, weight=50.0, **kw):
    return EntryIn(name="动作", log_type="weight_reps", intensity=intensity,
                   sets=[SetIn(weight_kg=weight, reps=reps) for _ in range(sets)], **kw)


def test_strength_minutes_kcal_and_volume():
    r = compute_session([_strength()], 80.0)
    e = r.entries[0]
    # 每组 10 × 3 秒 + 90 秒休息 = 2 分钟，3 组 6 分钟；MET 5 × 80 kg × 6 分钟 ÷ 60 = 40 kcal
    assert e.minutes == pytest.approx(6.0) and e.met == 5.0 and e.kcal == pytest.approx(40.0)
    assert e.kcal_net == pytest.approx(4.0 * 80 * 6 / 60)
    assert e.volume_kg == 1500 and e.work_sets == 3 and e.reps == 30 and e.category == "strength"
    assert r.kcal == pytest.approx(40.0) and r.volume_kg == 1500


def test_rest_by_intensity_and_params():
    p = WorkoutParams(rep_seconds=4, rest_major=180, rest_compound=90, rest_other=30)
    major = compute_session([_strength("major", sets=1)], 80, p).entries[0]
    iso = compute_session([_strength("isolation", sets=1)], 80, p).entries[0]
    assert major.minutes == pytest.approx(40 / 60 + 3) and iso.minutes == pytest.approx(40 / 60 + 0.5)
    # 大复合每组 3.7 分钟（> 2.25）：密度低，MET 6 − 0.5；孤立每组 1.2 分钟不修正
    assert major.met == 5.5 and iso.met == 3.5


def test_per_side_bodyweight_time_and_warmup():
    per_side = _strength(sets=2, reps=10, weight=10, per_side=True)
    per_side.sets.insert(0, SetIn(weight_kg=5, reps=10, warmup=True))
    bodyweight = EntryIn(name="引体", log_type="bodyweight_reps", intensity="major",
                         sets=[SetIn(weight_kg=0, reps=8), SetIn(weight_kg=10, reps=5)])
    plank = EntryIn(name="平板支撑", log_type="time", intensity="core", sets=[SetIn(seconds=60), SetIn(seconds=60)])
    r = compute_session([per_side, bodyweight, plank], 80.0)
    a, b, c = r.entries
    assert a.volume_kg == 400 and a.work_sets == 2                 # 热身组不计训练量和组数
    assert a.minutes == pytest.approx(3 * (0.5 + 1.5))             # 但计入用时
    assert b.volume_kg == 80 * 8 + 90 * 5                          # (体重 + 额外负重) × 次数
    assert c.minutes == pytest.approx(2 * (1 + 1)) and c.volume_kg == 0 and c.category == "core"


def test_rpe_adjusts_met():
    hard = _strength(sets=2)
    for s in hard.sets:
        s.rpe = 9
    easy = _strength(sets=2)
    easy.sets[0].rpe = 5
    assert compute_session([hard], 80).entries[0].met == 5.5
    assert compute_session([easy], 80).entries[0].met == 4.5
    assert compute_session([hard], 80, WorkoutParams(adjust_rpe=False)).entries[0].met == 5.0


def test_cardio_methods():
    walk = EntryIn(name="跑步机快走", name_en="Treadmill Walk", log_type="cardio", intensity="cardio", met=4.3,
                   sets=[SetIn(minutes=20, speed_kmh=5.5, incline=3)])
    no_speed = EntryIn(name="跑步机快走", name_en="Treadmill Walk", log_type="cardio", intensity="cardio", met=4.3,
                       sets=[SetIn(minutes=20)])
    bike = EntryIn(name="户外骑行", name_en="Outdoor Cycling", log_type="cardio", intensity="cardio", met=6.8,
                   sets=[SetIn(minutes=60, distance_km=20)])
    rope = EntryIn(name="跳绳", name_en="Jump Rope", log_type="cardio", intensity="cardio", met=11.8,
                   sets=[SetIn(minutes=10)])
    r = compute_session([walk, no_speed, bike, rope], 80.0)
    expected, _ = met_core.acsm_met(5.5, 3)
    assert r.entries[0].met == pytest.approx(expected) and "ACSM" in r.entries[0].method
    assert r.entries[1].met == 4.3                                  # 没有速度：用动作的 MET
    assert r.entries[2].met == met_core.cycling_met(20.0)           # 由距离和时长推算速度
    assert r.entries[3].met == 11.8 and r.entries[3].kcal == pytest.approx(11.8 * 80 * 10 / 60)
    assert all(e.category == "cardio" for e in r.entries)


def test_duration_scales_strength_only():
    strength = _strength()                                          # 估算 6 分钟
    walk = EntryIn(name="快走", log_type="cardio", intensity="cardio", met=4.3, sets=[SetIn(minutes=10)])
    r = compute_session([strength, walk], 80.0, duration_min=22)
    assert r.scale == pytest.approx(2.0)
    assert r.entries[0].minutes == pytest.approx(12) and r.entries[0].estimated_minutes == pytest.approx(6)
    assert r.entries[1].minutes == 10 and r.minutes == pytest.approx(22)
    short = compute_session([strength, walk], 80.0, duration_min=8)
    assert short.scale is None and "不比有氧时长长" in short.notes[0]


def test_missing_weight_uses_default():
    r = compute_session([_strength()], None)
    assert r.weight_kg == 70 and "没有体重记录" in r.notes[0]


def test_density_adjusts_strength_met_only():
    cardio = EntryIn(name="跑步机", log_type="cardio", intensity="cardio", met=8.0, sets=[SetIn(minutes=10)])
    # 估算：3 组一般复合，每组 2 分钟，不修正
    normal = compute_session([_strength(), cardio], 80.0)
    assert normal.entries[0].met == 5.0 and not any("密度" in n for n in normal.notes)
    # 填了总时长 19 分钟：力量 9 分钟 / 3 组 = 3 分钟一组 > 2.25，力量 MET −0.5，有氧不变
    slow = compute_session([_strength(), cardio], 80.0, duration_min=19)
    assert slow.entries[0].minutes == pytest.approx(9.0) and slow.entries[0].met == 4.5
    assert "密度修正" in slow.entries[0].method and slow.entries[1].met == 8.0
    assert any("训练密度低" in n for n in slow.notes)
    # 正好 2.25 分钟不修正；关掉 RPE / 密度修正也不修正
    edge = compute_session([_strength(sets=4)], 80.0, duration_min=9)
    assert edge.entries[0].met == 5.0
    off = compute_session([_strength()], 80.0, WorkoutParams(adjust_rpe=False), duration_min=9)
    assert off.entries[0].met == 5.0
    # 不低于最低 MET
    core = EntryIn(name="卷腹", log_type="weight_reps", intensity="core", met=1.8,
                   sets=[SetIn(weight_kg=0, reps=10)])
    assert compute_session([core], 80.0, duration_min=10).entries[0].met == 1.5


def test_time_parts():
    plank = EntryIn(name="平板支撑", log_type="time", intensity="core", sets=[SetIn(seconds=60), SetIn(seconds=30)])
    cardio = EntryIn(name="跑步机", log_type="cardio", intensity="cardio", sets=[SetIn(minutes=12)])
    parts = time_parts([_strength("major", sets=2), plank, cardio])
    assert parts.work == pytest.approx(2 * 0.5 + 1.5) and parts.rest == pytest.approx(2 * 2 + 2 * 1)
    assert parts.cardio == 12 and parts.sets == 4
