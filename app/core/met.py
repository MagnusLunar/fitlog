"""运动消耗估算（MET 法）。全部是确定性计算，结果一律标注为"估算值"。

基本公式：

    消耗 kcal = MET × 体重(kg) × 时长(小时)

MET（代谢当量）是活动能耗相对静息能耗的倍数，1 MET ≈ 1 kcal/kg/小时。
MET 取值参考 Compendium of Physical Activities（Ainsworth 等，2011）的常用条目；
跑步机上的走 / 跑用 ACSM 代谢公式按速度和坡度计算。这些都是人群平均值，个体差异可达 ±20%，
所以只作估算；有手表实测值时，手动添加运动并直接填写 kcal 更准。

一次分组记录的训练的算法（compute_workout，原先用于 openGym 训练，按动作记录训练时沿用）：

1. 有氧组（带 minutes / speedKmh / distanceKm 的组）逐组单独计算：
   - 走 / 跑类（按动作名判断；动作名未知但有速度时也按走 / 跑处理）：ACSM 公式
       步行（速度 < 7 km/h）：VO2 = 3.5 + 0.1·v + 1.8·v·坡度
       跑步（速度 ≥ 7 km/h）：VO2 = 3.5 + 0.2·v + 0.9·v·坡度
     v 的单位是 米/分钟，坡度是小数（5% = 0.05），VO2 单位 ml/kg/min，MET = VO2 / 3.5。
     ACSM 的步行公式适用于约 3–6 km/h，跑步公式适用于 8 km/h 以上；6–8 km/h 之间
     这里以 7 km/h 为界。
   - 骑行、划船、椭圆机等：按 MET 表取值（骑行按速度分档）。
   - 判断不出类型又没有速度：用"默认有氧 MET"（可在设置里调整）。
2. 力量部分的时长 = 训练总时长 − 有氧分钟数（训练里一组力量都没有时，不计力量部分）。
3. 力量部分的 MET：基础值默认 5.0（可在设置里调整），再按两条规则微调，结果限制在 3.5–6.0
   之间（Compendium 里抗阻训练从"轻到中等"的 3.5 到"高强度"的 6.0）：
   - 强度：正式组的平均 RPE（只有 RIR 时按 RPE = 10 − RIR 换算）≥ 8.5 → +0.5；≤ 6.0 → −0.5。
   - 密度：正式组数 ÷ 力量时长(分钟) ≥ 0.5（平均不到 2 分钟一组）→ +0.5；
           ≤ 0.25（平均 4 分钟以上一组）→ −0.5。
4. 同时给出"净消耗"（把 MET 换成 MET − 1）：这段时间即使不运动也会消耗 1 MET，
   它已经包含在 BMR × 活动系数里。净消耗只存着备查，能量平衡一律用原值（任务 060）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# ---------- 手动添加运动用的 MET 表（Compendium of Physical Activities 2011 的常用条目） ----------
# (键, 名称, MET)
ACTIVITIES: list[tuple[str, str, float]] = [
    ("walk", "散步（约 4 km/h）", 3.0),
    ("walk_brisk", "快走（约 5.5 km/h）", 4.3),
    ("run_8", "跑步（约 8 km/h）", 8.3),
    ("run_10", "跑步（约 10 km/h）", 9.8),
    ("run_11", "跑步（约 11 km/h）", 11.0),
    ("cycle_leisure", "骑行（休闲，< 16 km/h）", 4.0),
    ("cycle_moderate", "骑行（中等，19–22 km/h）", 8.0),
    ("cycle_stationary", "室内单车（中等强度）", 6.8),
    ("swim_leisure", "游泳（休闲）", 6.0),
    ("swim_laps", "游泳（自由泳连续游，中等强度）", 5.8),
    ("swim_fast", "游泳（自由泳，高强度）", 9.8),
    ("badminton", "羽毛球（休闲）", 5.5),
    ("badminton_match", "羽毛球（比赛强度）", 7.0),
    ("basketball", "篮球", 6.5),
    ("football", "足球（休闲）", 7.0),
    ("table_tennis", "乒乓球", 4.0),
    ("tennis", "网球", 7.3),
    ("elliptical", "椭圆机（中等强度）", 5.0),
    ("rowing", "划船机（中等强度）", 7.0),
    ("rope", "跳绳（中等速度）", 11.8),
    ("stairs", "爬楼梯（慢速）", 4.0),
    ("hiking", "徒步 / 爬山", 6.0),
    ("aerobics", "有氧操 / 跳舞", 7.3),
    ("hiit", "循环训练 / HIIT（高强度）", 8.0),
    ("strength", "力量训练", 5.0),
    ("core", "核心训练 / 徒手体能（中等强度）", 3.8),
    ("yoga", "瑜伽", 2.5),
]
ACTIVITY_MET: dict[str, float] = {key: met for key, _, met in ACTIVITIES}
ACTIVITY_LABELS: dict[str, str] = {key: label for key, label, _ in ACTIVITIES}

STRENGTH_MET_MIN, STRENGTH_MET_MAX = 3.5, 6.0
WALK_RUN_THRESHOLD_KMH = 7.0
MAX_GRADE = 0.30
MAX_DURATION_MIN = 300.0          # 超过 5 小时多半是忘了点结束
MINUTES_PER_SET_FALLBACK = 2.5    # 没有训练时长时，按每组 2.5 分钟估算力量时长
DEFAULT_WEIGHT_KG = 70.0


def kcal_from_met(met: float, weight_kg: float, minutes: float) -> float:
    """消耗 kcal = MET × 体重(kg) × 时长(小时)"""
    if met < 0 or weight_kg <= 0 or minutes < 0:
        raise ValueError("MET、体重、时长不能为负，体重必须大于 0")
    return met * weight_kg * minutes / 60.0


def acsm_met(speed_kmh: float, incline_percent: float = 0.0) -> tuple[float, str]:
    """ACSM 步行 / 跑步公式 → (MET, "walk" 或 "run")。坡度按百分比传入（5 = 5%）。"""
    if speed_kmh <= 0:
        raise ValueError("速度必须大于 0")
    speed = speed_kmh * 1000.0 / 60.0                       # 米/分钟
    grade = min(max(incline_percent, 0.0) / 100.0, MAX_GRADE)
    if speed_kmh < WALK_RUN_THRESHOLD_KMH:
        vo2, kind = 3.5 + 0.1 * speed + 1.8 * speed * grade, "walk"
    else:
        vo2, kind = 3.5 + 0.2 * speed + 0.9 * speed * grade, "run"
    return vo2 / 3.5, kind


def cycling_met(speed_kmh: float | None) -> float:
    """骑行按速度分档（Compendium：<16 km/h 4.0，16–19 6.8，19–22 8.0，22–25 10.0，>25 12.0）。"""
    if speed_kmh is None:
        return 6.8  # 没有速度：按室内单车中等强度
    if speed_kmh < 16:
        return 4.0
    if speed_kmh < 19:
        return 6.8
    if speed_kmh < 22:
        return 8.0
    if speed_kmh < 25:
        return 10.0
    return 12.0


# 按动作名（英文或中文）判断有氧类型
_CARDIO_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("foot", ("treadmill", "run", "jog", "walk", "hik", "跑", "走", "徒步")),
    ("cycle", ("bike", "cycl", "bicycle", "spin", "骑", "单车")),
    ("row", ("row", "划船")),
    ("elliptical", ("ellip", "椭圆")),
    ("stairs", ("stair", "step mill", "stepmill", "爬楼", "台阶")),
    ("swim", ("swim", "游泳")),
    ("rope", ("rope", "跳绳")),
]
_FIXED_CARDIO_MET = {"row": 7.0, "elliptical": 5.0, "stairs": 9.0, "swim": 6.0, "rope": 11.8}


def cardio_kind(name: str | None) -> str:
    text = (name or "").lower()
    for kind, keywords in _CARDIO_KEYWORDS:
        if any(k in text for k in keywords):
            return kind
    return "unknown"


@dataclass
class ExerciseParams:
    strength_met: float = 5.0
    default_cardio_met: float = 7.0
    adjust_strength: bool = True


@dataclass
class CardioPart:
    name: str
    minutes: float
    met: float
    kcal: float
    method: str                 # 说明用的是哪条规则
    speed_kmh: float | None = None
    incline: float | None = None


@dataclass
class StrengthPart:
    minutes: float
    met: float
    kcal: float
    base_met: float
    intensity_adjust: float
    density_adjust: float
    work_sets: int
    avg_rpe: float | None
    sets_per_min: float | None


@dataclass
class WorkoutEnergy:
    kcal: float                 # 总消耗 = Σ MET × 体重 × 小时
    kcal_net: float             # 净消耗 = Σ (MET − 1) × 体重 × 小时
    weight_kg: float
    duration_min: float | None
    strength: StrengthPart | None
    cardio: list[CardioPart] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _flatten_sets(sets: list[dict]) -> list[dict]:
    """左右分开记录的组（sides.left / sides.right）拆成两个部分。"""
    parts: list[dict] = []
    for s in sets or []:
        if not isinstance(s, dict):
            continue
        sides = s.get("sides")
        if isinstance(sides, dict):
            parts.extend(p for p in (sides.get("left"), sides.get("right")) if isinstance(p, dict))
        else:
            parts.append(s)
    return parts


def is_cardio_set(s: dict) -> bool:
    """带时长（分钟）、速度或距离的组算有氧组。只有 seconds 的是计时的力量组（如平板支撑）。"""
    return any(_number(s.get(k)) for k in ("minutes", "speedKmh", "distanceKm"))


def _cardio_minutes_and_speed(s: dict) -> tuple[float | None, float | None]:
    minutes = _number(s.get("minutes"))
    speed = _number(s.get("speedKmh"))
    distance = _number(s.get("distanceKm"))
    seconds = _number(s.get("seconds"))
    if not minutes and seconds:
        minutes = seconds / 60.0
    if not minutes and distance and speed:
        minutes = distance / speed * 60.0          # 时长 = 距离 ÷ 速度
    if not speed and distance and minutes:
        speed = distance / minutes * 60.0          # 速度 = 距离 ÷ 时长
    return (minutes if minutes and minutes > 0 else None), (speed if speed and speed > 0 else None)


def _cardio_part(name: str, s: dict, weight_kg: float, params: ExerciseParams) -> CardioPart | None:
    minutes, speed = _cardio_minutes_and_speed(s)
    if minutes is None:
        return None
    incline = _number(s.get("incline"))
    kind = cardio_kind(name)
    if kind == "foot" or (kind == "unknown" and speed):
        if speed:
            met, gait = acsm_met(speed, incline or 0.0)
            method = f"ACSM {'步行' if gait == 'walk' else '跑步'}公式"
        else:
            met, method = params.default_cardio_met, "默认有氧 MET（没有速度）"
    elif kind == "cycle":
        met, method = cycling_met(speed), "骑行 MET 表"
    elif kind in _FIXED_CARDIO_MET:
        met, method = _FIXED_CARDIO_MET[kind], "MET 表"
    else:
        met, method = params.default_cardio_met, "默认有氧 MET"
    return CardioPart(name=name, minutes=minutes, met=met, kcal=kcal_from_met(met, weight_kg, minutes),
                      method=method, speed_kmh=speed, incline=incline)


def strength_met(base: float, avg_rpe: float | None, sets_per_min: float | None,
                 adjust: bool = True) -> tuple[float, float, float]:
    """力量训练的 MET → (MET, 强度修正, 密度修正)。规则见本文件开头的说明。"""
    intensity = density = 0.0
    if adjust:
        if avg_rpe is not None:
            if avg_rpe >= 8.5:
                intensity = 0.5
            elif avg_rpe <= 6.0:
                intensity = -0.5
        if sets_per_min is not None:
            if sets_per_min >= 0.5:
                density = 0.5
            elif sets_per_min <= 0.25:
                density = -0.5
        met = min(max(base + intensity + density, STRENGTH_MET_MIN), STRENGTH_MET_MAX)
    else:
        met = base
    return met, intensity, density


def _effort(s: dict) -> float | None:
    """一组的主观强度，统一成 RPE：优先 rpe，否则 10 − rir。"""
    rpe = _number(s.get("rpe"))
    if rpe is not None:
        return rpe
    rir = _number(s.get("rir"))
    return None if rir is None else 10.0 - rir


def compute_workout(workout: dict, weight_kg: float | None, params: ExerciseParams | None = None) -> WorkoutEnergy:
    """估算一次分组记录的训练的消耗。workout 沿用 openGym 训练数据的结构（exercises → sets）
    （重量单位不影响热量计算）。weight_kg 为空时按 70 kg 估算并在备注里说明。"""
    params = params or ExerciseParams()
    notes: list[str] = []
    if not weight_kg or weight_kg <= 0:
        weight_kg = DEFAULT_WEIGHT_KG
        notes.append(f"没有体重数据，按 {DEFAULT_WEIGHT_KG:g} kg 估算；记录体重后可重新计算。")

    cardio: list[CardioPart] = []
    work_sets = 0
    strength_sets = 0
    skipped_cardio = 0
    efforts: list[float] = []
    for exercise in workout.get("exercises") or []:
        if not isinstance(exercise, dict):
            continue
        name = str(exercise.get("name") or exercise.get("id") or "")
        for original in exercise.get("sets") or []:
            if not isinstance(original, dict):
                continue
            parts = _flatten_sets([original])
            if parts and all(is_cardio_set(p) for p in parts):
                for p in parts:
                    part = _cardio_part(name, p, weight_kg, params)
                    if part is not None:
                        cardio.append(part)
                    else:
                        skipped_cardio += 1
                continue
            strength_sets += 1
            if original.get("warmup") is True:
                continue
            work_sets += 1
            efforts.extend(e for e in (_effort(p) for p in parts) if e is not None)

    cardio_minutes = sum(c.minutes for c in cardio)
    duration = _number(workout.get("durationMin"))
    if duration is not None and duration > MAX_DURATION_MIN:
        notes.append(f"训练时长 {duration:g} 分钟超过 {MAX_DURATION_MIN:g} 分钟，可能是忘了结束，按 {MAX_DURATION_MIN:g} 分钟计算。")
        duration = MAX_DURATION_MIN

    strength: StrengthPart | None = None
    if strength_sets:
        if duration is not None:
            strength_minutes = max(0.0, duration - cardio_minutes)
        else:
            strength_minutes = strength_sets * MINUTES_PER_SET_FALLBACK
            notes.append(f"没有训练时长，力量部分按每组 {MINUTES_PER_SET_FALLBACK:g} 分钟估算。")
        avg_rpe = sum(efforts) / len(efforts) if efforts else None
        sets_per_min = work_sets / strength_minutes if strength_minutes > 0 and work_sets else None
        met, intensity, density = strength_met(params.strength_met, avg_rpe, sets_per_min, params.adjust_strength)
        strength = StrengthPart(
            minutes=strength_minutes, met=met, kcal=kcal_from_met(met, weight_kg, strength_minutes),
            base_met=params.strength_met, intensity_adjust=intensity, density_adjust=density,
            work_sets=work_sets, avg_rpe=avg_rpe, sets_per_min=sets_per_min,
        )
    elif duration is not None and duration > cardio_minutes and cardio:
        notes.append("这次训练只有有氧组，有氧以外的时间（休息、准备）不计消耗。")

    parts_kcal = [(c.met, c.minutes) for c in cardio] + ([(strength.met, strength.minutes)] if strength else [])
    total = sum(kcal_from_met(met, weight_kg, minutes) for met, minutes in parts_kcal)
    net = sum(kcal_from_met(max(met - 1.0, 0.0), weight_kg, minutes) for met, minutes in parts_kcal)
    if skipped_cardio:
        notes.append(f"有 {skipped_cardio} 个有氧组没有时长（也无法由距离和速度推算），未计入。")
    if not parts_kcal:
        notes.append("这次训练没有可计算的内容（没有完成的组）。")
    if duration is None:
        counted = cardio_minutes + (strength.minutes if strength else 0.0)
        duration = counted or None
    return WorkoutEnergy(kcal=total, kcal_net=net, weight_kg=weight_kg, duration_min=duration,
                         strength=strength, cardio=cardio, notes=notes)


def compute_manual(activity_key: str, minutes: float, weight_kg: float | None) -> tuple[float, float, float, float]:
    """手动添加的运动：按 MET 表估算 → (kcal, 净 kcal, MET, 使用的体重)。"""
    if activity_key not in ACTIVITY_MET:
        raise ValueError("运动类型无效")
    weight = weight_kg if weight_kg and weight_kg > 0 else DEFAULT_WEIGHT_KG
    met = ACTIVITY_MET[activity_key]
    return (kcal_from_met(met, weight, minutes), kcal_from_met(max(met - 1.0, 0.0), weight, minutes), met, weight)
