"""按动作和组记录的训练：估算用时、热量和训练量。全部是确定性计算，结果标注为估算值。

每个动作单独算：

    热量 kcal = MET × 体重(kg) × 用时(小时)

1. 用时
   - 重量 × 次数、自重 × 次数：每组 = 次数 × 每次秒数（默认 3 秒）+ 组间休息
     （休息按强度分档：大复合 120 秒，一般复合 90 秒，其他 60 秒，可在设置里调整）
   - 计时：每组 = 秒数 + 组间休息
   - 有氧：直接用填的分钟数
   填了训练总时长时，力量部分（非有氧）的估算用时按比例缩放，使 力量用时 + 有氧时长 = 总时长。
2. MET
   - 力量类按动作的强度分档（或动作指定的 MET）；正式组平均 RPE ≥ 8.5 加 0.5、≤ 6 减 0.5（可在设置里关闭）
   - 训练密度：力量部分平均每组（含休息）超过 2.25 分钟时，力量动作的 MET 再减 0.5——休息长，
     平均强度就低，不能按满强度乘更长的时间（和 RPE 修正同一个开关）
   - 有氧：走 / 跑填了速度时用 ACSM 公式（含坡度），骑行按速度分档，其他用动作的 MET
3. 净消耗用 MET − 1（这段时间的静息消耗已算在 BMR × 活动系数里），只存着备查，能量平衡一律用原值（任务 060）。
4. 训练量 = Σ 正式组 重量 × 次数；单侧动作 × 2；自重 × 次数按 (体重 + 额外负重) × 次数；计时、有氧不计。
   热身组计入热量，不计入训练量和组数。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.core import met as met_core

INTENSITY_MET: dict[str, float] = {"major": 6.0, "compound": 5.0, "isolation": 3.5, "bodyweight": 3.8,
                                   "power": 8.0, "core": 3.0}
DEFAULT_WEIGHT_KG = 70.0
MIN_MET = 1.5
SLOW_MIN_PER_SET = 2.25        # 力量部分平均每组超过这么多分钟（含休息）算低密度
SLOW_MET_ADJUST = -0.5


@dataclass
class WorkoutParams:
    rep_seconds: float = 3.0
    rest_major: float = 120.0       # 大复合
    rest_compound: float = 90.0     # 一般复合 / 器械
    rest_other: float = 60.0        # 孤立、自重、核心、爆发、计时
    adjust_rpe: bool = True
    default_cardio_met: float = 7.0

    def rest_for(self, intensity: str) -> float:
        if intensity == "major":
            return self.rest_major
        if intensity == "compound":
            return self.rest_compound
        return self.rest_other


@dataclass
class SetIn:
    weight_kg: float | None = None      # 重量；自重 × 次数时是额外负重；单侧动作是一侧的重量
    reps: int | None = None
    seconds: float | None = None
    minutes: float | None = None        # 有氧
    distance_km: float | None = None
    speed_kmh: float | None = None
    incline: float | None = None
    rpe: float | None = None
    warmup: bool = False


@dataclass
class EntryIn:
    name: str
    log_type: str                       # weight_reps / bodyweight_reps / time / cardio
    intensity: str
    per_side: bool = False
    met: float | None = None            # 动作指定的 MET（有氧的默认值）
    name_en: str = ""
    sets: list[SetIn] = field(default_factory=list)


@dataclass
class EntryResult:
    name: str
    category: str                       # strength / cardio / core（运动页按类别拆分消耗）
    minutes: float
    met: float
    kcal: float
    kcal_net: float
    work_sets: int
    reps: int
    volume_kg: float
    method: str                         # 怎么得到 MET 的，显示在计算明细里
    estimated_minutes: float            # 缩放前的估算用时（有氧 = 填的时长）
    notes: list[str] = field(default_factory=list)


@dataclass
class SessionResult:
    entries: list[EntryResult]
    weight_kg: float
    kcal: float
    kcal_net: float
    minutes: float
    work_sets: int
    reps: int
    volume_kg: float
    scale: float | None                 # 按总时长缩放力量用时的比例；None = 没缩放
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _category(entry: EntryIn) -> str:
    if entry.log_type == "cardio" or entry.intensity == "cardio":
        return "cardio"
    if entry.intensity == "core":
        return "core"
    return "strength"


def _cardio_met(entry: EntryIn, s: SetIn, params: WorkoutParams) -> tuple[float, str, float | None]:
    """一段有氧的 (MET, 说明, 速度)。"""
    speed = s.speed_kmh
    if not speed and s.distance_km and s.minutes:
        speed = s.distance_km / s.minutes * 60.0
    kind = met_core.cardio_kind(f"{entry.name_en} {entry.name}")
    if kind == "foot" and speed:
        value, gait = met_core.acsm_met(speed, s.incline or 0.0)
        return value, f"ACSM {'步行' if gait == 'walk' else '跑步'}公式", speed
    if kind == "cycle" and speed:
        return met_core.cycling_met(speed), "骑行按速度分档", speed
    if entry.met is not None:
        return entry.met, "动作的 MET", speed
    return params.default_cardio_met, "默认有氧 MET", speed


def _rpe_adjust(sets: list[SetIn]) -> float:
    efforts = [s.rpe for s in sets if s.rpe is not None and not s.warmup]
    if not efforts:
        return 0.0
    avg = sum(efforts) / len(efforts)
    return 0.5 if avg >= 8.5 else (-0.5 if avg <= 6.0 else 0.0)


def compute_session(entries: list[EntryIn], weight_kg: float | None, params: WorkoutParams | None = None,
                    duration_min: float | None = None) -> SessionResult:
    params = params or WorkoutParams()
    notes: list[str] = []
    if not weight_kg or weight_kg <= 0:
        weight_kg = DEFAULT_WEIGHT_KG
        notes.append(f"没有体重记录，按 {DEFAULT_WEIGHT_KG:g} kg 估算；记录体重后保存一次即可重算。")

    raw: list[tuple[EntryIn, float, float, str, list[str]]] = []   # (动作, 估算分钟, MET, 说明, 备注)
    for entry in entries:
        entry_notes: list[str] = []
        if entry.log_type == "cardio":
            minutes = 0.0
            met_minutes = 0.0
            methods = []
            for s in entry.sets:
                if not s.minutes or s.minutes <= 0:
                    continue
                value, method, speed = _cardio_met(entry, s, params)
                minutes += s.minutes
                met_minutes += value * s.minutes
                methods.append(method + (f"，{speed:.1f} km/h" if speed else "") + (f"，坡度 {s.incline:g}%" if s.incline else ""))
            met_value = met_minutes / minutes if minutes else (entry.met or params.default_cardio_met)
            method = "；".join(dict.fromkeys(methods)) or "没有填时长"
        else:
            rest = params.rest_for(entry.intensity) / 60.0
            minutes = 0.0
            for s in entry.sets:
                work = (s.seconds or 0.0) / 60.0 if entry.log_type == "time" else (s.reps or 0) * params.rep_seconds / 60.0
                minutes += work + rest
            base = entry.met if entry.met is not None else INTENSITY_MET.get(entry.intensity, 5.0)
            adjust = _rpe_adjust(entry.sets) if params.adjust_rpe else 0.0
            met_value = max(MIN_MET, base + adjust)
            method = f"MET {base:g}" + (f"，RPE 修正 {adjust:+.1f}" if adjust else "")
        raw.append((entry, minutes, met_value, method, entry_notes))

    cardio_minutes = sum(m for e, m, *_ in raw if e.log_type == "cardio")
    strength_minutes = sum(m for e, m, *_ in raw if e.log_type != "cardio")
    scale = None
    if duration_min and strength_minutes > 0:
        target = duration_min - cardio_minutes
        if target > 0:
            scale = target / strength_minutes
            notes.append(f"按填写的总时长 {duration_min:g} 分钟，力量部分的估算用时 {strength_minutes:.0f} 分钟"
                         f"调整为 {target:.0f} 分钟（× {scale:.2f}）。")
        else:
            notes.append("填写的总时长不比有氧时长长，力量部分按估算用时计算。")

    density_adjust = 0.0
    strength_sets = sum(len(e.sets) for e, *_ in raw if e.log_type != "cardio")
    if params.adjust_rpe and strength_sets:
        per_set = strength_minutes * (scale or 1.0) / strength_sets
        if per_set > SLOW_MIN_PER_SET:
            density_adjust = SLOW_MET_ADJUST
            notes.append(f"力量部分平均每组 {per_set:.1f} 分钟（含休息），超过 {SLOW_MIN_PER_SET:g} 分钟，"
                         f"训练密度低，力量动作的 MET {SLOW_MET_ADJUST:+.1f}。")

    results: list[EntryResult] = []
    for entry, minutes, met_value, method, entry_notes in raw:
        used = minutes * scale if (scale and entry.log_type != "cardio") else minutes
        if density_adjust and entry.log_type != "cardio":
            met_value = max(MIN_MET, met_value + density_adjust)
            method += f"，密度修正 {density_adjust:+.1f}"
        work = [s for s in entry.sets if not s.warmup]
        volume = 0.0
        if entry.log_type == "weight_reps":
            volume = sum((s.weight_kg or 0.0) * (s.reps or 0) for s in work) * (2 if entry.per_side else 1)
        elif entry.log_type == "bodyweight_reps":
            volume = sum((weight_kg + (s.weight_kg or 0.0)) * (s.reps or 0) for s in work) * (2 if entry.per_side else 1)
        results.append(EntryResult(
            name=entry.name, category=_category(entry), minutes=used, met=met_value,
            kcal=met_core.kcal_from_met(met_value, weight_kg, used),
            kcal_net=met_core.kcal_from_met(max(met_value - 1.0, 0.0), weight_kg, used),
            work_sets=len(work) if entry.log_type != "cardio" else 0,
            reps=sum(s.reps or 0 for s in work) if entry.log_type in ("weight_reps", "bodyweight_reps") else 0,
            volume_kg=volume, method=method, estimated_minutes=minutes, notes=entry_notes,
        ))
    return SessionResult(
        entries=results, weight_kg=weight_kg,
        kcal=sum(r.kcal for r in results), kcal_net=sum(r.kcal_net for r in results),
        minutes=sum(r.minutes for r in results), work_sets=sum(r.work_sets for r in results),
        reps=sum(r.reps for r in results), volume_kg=sum(r.volume_kg for r in results),
        scale=scale, notes=notes,
    )


@dataclass
class TimeParts:
    """一次训练估算用时的组成（分钟），用来按实际总时长校准组间休息。"""
    work: float          # 力量部分的动作时间（次数 × 每次秒数、计时组的秒数）
    rest: float          # 力量部分按当前参数的组间休息合计
    cardio: float        # 有氧（填的时长）
    sets: int            # 力量部分的组数（含热身组）


def time_parts(entries: list[EntryIn], params: WorkoutParams | None = None) -> TimeParts:
    params = params or WorkoutParams()
    parts = TimeParts(0.0, 0.0, 0.0, 0)
    for entry in entries:
        if entry.log_type == "cardio":
            parts.cardio += sum(s.minutes or 0.0 for s in entry.sets if s.minutes and s.minutes > 0)
            continue
        rest = params.rest_for(entry.intensity) / 60.0
        for s in entry.sets:
            parts.work += (s.seconds or 0.0) / 60.0 if entry.log_type == "time" else (s.reps or 0) * params.rep_seconds / 60.0
            parts.rest += rest
            parts.sets += 1
    return parts
