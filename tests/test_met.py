"""运动消耗估算：MET 公式、ACSM 走 / 跑公式、力量 MET 的微调规则、整次训练的拆分。"""

import json
from pathlib import Path

import pytest

from app.core import met
from app.core.met import ExerciseParams, acsm_met, compute_manual, compute_workout, kcal_from_met, strength_met

FIXTURES = Path(__file__).parent / "fixtures"


def _workout(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["data"]["workout"]


def test_kcal_formula():
    # 消耗 kcal = MET × 体重(kg) × 时长(小时)
    assert kcal_from_met(5.0, 80, 60) == pytest.approx(400)
    assert kcal_from_met(8.3, 70, 30) == pytest.approx(8.3 * 70 * 0.5)
    assert kcal_from_met(5.0, 80, 0) == 0
    with pytest.raises(ValueError):
        kcal_from_met(5.0, 0, 60)


@pytest.mark.parametrize("speed, incline, expected_vo2, gait", [
    (6.0, 0, 3.5 + 0.1 * 100, "walk"),                                   # 100 m/min 平地步行 = 13.5
    (5.0, 10, 3.5 + 0.1 * (5000 / 60) + 1.8 * (5000 / 60) * 0.10, "walk"),  # 坡度 10% 的爬坡走
    (10.0, 0, 3.5 + 0.2 * (10000 / 60), "run"),                          # 平地 10 km/h 跑 = 36.83
    (10.0, 5, 3.5 + 0.2 * (10000 / 60) + 0.9 * (10000 / 60) * 0.05, "run"),
    (7.0, 0, 3.5 + 0.2 * (7000 / 60), "run"),                            # 分界点 7 km/h 起按跑步
    (6.9, 0, 3.5 + 0.1 * (6900 / 60), "walk"),
])
def test_acsm_walk_run(speed, incline, expected_vo2, gait):
    value, kind = acsm_met(speed, incline)
    assert kind == gait
    assert value == pytest.approx(expected_vo2 / 3.5)


def test_acsm_known_values_and_limits():
    assert acsm_met(6.0, 0)[0] == pytest.approx(3.857, abs=0.001)
    assert acsm_met(10.0, 0)[0] == pytest.approx(10.524, abs=0.001)
    assert acsm_met(5.0, 80)[0] == acsm_met(5.0, 30)[0]   # 坡度上限 30%
    assert acsm_met(5.0, -3)[0] == acsm_met(5.0, 0)[0]    # 负坡度按平地
    with pytest.raises(ValueError):
        acsm_met(0)


@pytest.mark.parametrize("avg_rpe, sets_per_min, expected, intensity, density", [
    (None, None, 5.0, 0, 0),
    (9.0, 0.3, 5.5, 0.5, 0),       # 接近力竭
    (5.5, 0.3, 4.5, -0.5, 0),      # 很轻松
    (7.5, 0.6, 5.5, 0, 0.5),       # 组间休息短
    (7.5, 0.2, 4.5, 0, -0.5),      # 组间休息长
    (9.0, 0.6, 6.0, 0.5, 0.5),     # 两项叠加，正好到上限
    (5.0, 0.1, 4.0, -0.5, -0.5),
    (8.5, 0.5, 6.0, 0.5, 0.5),     # 边界值算在内
    (6.0, 0.25, 4.0, -0.5, -0.5),
])
def test_strength_met_adjustments(avg_rpe, sets_per_min, expected, intensity, density):
    assert strength_met(5.0, avg_rpe, sets_per_min) == (expected, intensity, density)


def test_strength_met_is_clamped_and_can_be_fixed():
    assert strength_met(6.0, 9.5, 0.8)[0] == 6.0     # 上限 6.0
    assert strength_met(3.5, 4.0, 0.1)[0] == 3.5     # 下限 3.5
    assert strength_met(7.0, 9.5, 0.8, adjust=False) == (7.0, 0.0, 0.0)  # 关闭微调时用户填多少就是多少


def test_documented_example_workout():
    """文档里的 workout.finished 示例：61 分钟，体重 80.4 kg，1 个热身组 + 1 个正式组（RIR 2）。"""
    energy = compute_workout(_workout("opengym_workout_finished.json"), 80.4)
    s = energy.strength
    assert energy.cardio == [] and s.minutes == 61 and s.work_sets == 1
    assert s.avg_rpe == 8                      # RIR 2 → RPE 8：不触发强度修正
    assert s.intensity_adjust == 0 and s.density_adjust == -0.5   # 61 分钟只有 1 个正式组
    assert s.met == 4.5
    assert energy.kcal == pytest.approx(4.5 * 80.4 * 61 / 60)
    assert energy.kcal_net == pytest.approx(3.5 * 80.4 * 61 / 60)  # 净消耗用 MET − 1
    assert energy.notes == []


def test_mixed_strength_and_cardio_workout():
    energy = compute_workout(_workout("opengym_workout_cardio.json"), 80.0)
    treadmill, run, bike = energy.cardio
    # 跑步机 20 分钟，10 km/h，坡度 1% → ACSM 跑步公式
    assert treadmill.method == "ACSM 跑步公式"
    assert treadmill.met == pytest.approx((3.5 + 0.2 * (10000 / 60) + 0.9 * (10000 / 60) * 0.01) / 3.5)
    assert treadmill.kcal == pytest.approx(treadmill.met * 80 * 20 / 60)
    # 按距离记录的跑步：2 km / 12 分钟 → 速度 10 km/h
    assert run.speed_kmh == pytest.approx(10.0) and run.minutes == 12
    assert run.met == pytest.approx((3.5 + 0.2 * (10000 / 60)) / 3.5)
    # 室内单车，没有速度 → MET 表
    assert bike.method == "骑行 MET 表" and bike.met == 6.8
    # 力量部分的时长 = 总时长 75 − 有氧 42 = 33 分钟
    s = energy.strength
    assert s.minutes == pytest.approx(33)
    assert s.work_sets == 6                       # 深蹲 3 + 平板支撑 2 + 弓步（左右各一侧算 1 组）1，热身不算
    assert s.avg_rpe == pytest.approx((9 + 9 + 9.5) / 3)
    assert s.intensity_adjust == 0.5              # 平均 RPE 9.17
    assert s.density_adjust == -0.5               # 6 组 / 33 分钟 = 0.18 组/分钟
    assert s.met == 5.0
    expected = s.kcal + treadmill.kcal + run.kcal + bike.kcal
    assert energy.kcal == pytest.approx(expected)
    assert s.kcal == pytest.approx(5.0 * 80 * 33 / 60)
    assert energy.kcal_net < energy.kcal


def test_missing_weight_and_duration_are_flagged():
    workout = _workout("opengym_workout_finished.json")
    workout["durationMin"] = None
    energy = compute_workout(workout, None)
    assert energy.weight_kg == met.DEFAULT_WEIGHT_KG
    assert energy.strength.minutes == 2 * met.MINUTES_PER_SET_FALLBACK   # 2 组 × 2.5 分钟
    assert any("没有体重数据" in n for n in energy.notes)
    assert any("没有训练时长" in n for n in energy.notes)


def test_cardio_only_workout_does_not_count_rest_time():
    workout = {"durationMin": 40, "exercises": [
        {"name": "treadmill walking", "sets": [{"minutes": 30, "speedKmh": 6, "incline": 0}]},
    ]}
    energy = compute_workout(workout, 70)
    assert energy.strength is None
    assert energy.kcal == pytest.approx((13.5 / 3.5) * 70 * 30 / 60)
    assert any("只有有氧组" in n for n in energy.notes)


def test_unreasonable_duration_is_capped():
    workout = _workout("opengym_workout_finished.json")
    workout["durationMin"] = 900
    energy = compute_workout(workout, 80)
    assert energy.strength.minutes == met.MAX_DURATION_MIN
    assert any("可能是忘了结束" in n for n in energy.notes)


def test_cardio_kind_detection_and_defaults():
    params = ExerciseParams(default_cardio_met=6.0)
    workout = {"durationMin": 60, "exercises": [
        {"name": "rowing machine", "sets": [{"minutes": 10}]},
        {"name": "某种有氧", "sets": [{"minutes": 10}]},                       # 判断不出类型、没有速度
        {"name": "0412", "sets": [{"minutes": 10, "speedKmh": 9}]},           # 历史同步只有动作 id：有速度按走 / 跑
        {"name": "bike", "sets": [{"minutes": 10, "speedKmh": 23}]},
        {"name": "treadmill", "sets": [{"speedKmh": 8}]},                      # 没有时长，无法计算
    ]}
    energy = compute_workout(workout, 80, params)
    row, unknown, by_speed, bike = energy.cardio
    assert row.met == 7.0 and unknown.met == 6.0 and unknown.method == "默认有氧 MET"
    assert by_speed.method == "ACSM 跑步公式" and bike.met == 10.0
    assert any("没有时长" in n for n in energy.notes)


def test_custom_params_change_the_result():
    workout = _workout("opengym_workout_finished.json")
    fixed = compute_workout(workout, 80, ExerciseParams(strength_met=4.0, adjust_strength=False))
    assert fixed.strength.met == 4.0 and fixed.kcal == pytest.approx(4.0 * 80 * 61 / 60)


def test_empty_workout():
    energy = compute_workout({"durationMin": 30, "exercises": []}, 80)
    assert energy.kcal == 0 and energy.strength is None
    assert any("没有可计算的内容" in n for n in energy.notes)


def test_manual_activity():
    kcal, net, value, weight = compute_manual("badminton", 60, 75)
    assert value == 5.5 and weight == 75
    assert kcal == pytest.approx(5.5 * 75) and net == pytest.approx(4.5 * 75)
    assert compute_manual("yoga", 30, None)[3] == met.DEFAULT_WEIGHT_KG
    with pytest.raises(ValueError):
        compute_manual("unknown", 30, 75)


def test_activity_table_is_consistent():
    keys = [key for key, _, _ in met.ACTIVITIES]
    assert len(keys) == len(set(keys))
    assert all(1.0 < value < 20 for _, _, value in met.ACTIVITIES)
    for expected in ("walk_brisk", "run_8", "cycle_moderate", "swim_leisure", "badminton"):
        assert expected in met.ACTIVITY_MET
