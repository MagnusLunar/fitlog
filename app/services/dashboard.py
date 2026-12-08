"""首页仪表盘用的图表数据和今日指标。所有数字都在这里由代码算出，前端只负责画。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.trend import linear_regression
from app.models import Exercise, MealEntry, Weight
from app.services import diary as diary_service
from app.services import measurement as measurement_service
from app.services import water as water_service
from app.services import weight as weight_service
from app.services.summary import DaySummary
from app.settings_store import Goals
from app.timeutil import week_range

# 时间范围：键 → (显示名, 天数；None = 全部)
RANGES: dict[str, tuple[str, int | None]] = {
    "7": ("7 天", 7), "30": ("30 天", 30), "90": ("90 天", 90), "all": ("全部", None),
}
DEFAULT_RANGE = "30"
WEEK_OVER_MARGIN = 10.0   # 日期条上超过目标多少个百分点才标红
WEEK_RING_RADIUS = 13.0
WEEK_INNER_RADIUS = 7.0


def ring_metrics(percent: float | None, radius: float = 34.0) -> dict:
    """环形进度条的 SVG 参数（周长和已填充的弧长），超过 100% 按满环画。"""
    circumference = 2 * 3.141592653589793 * radius
    filled = max(0.0, min(percent or 0.0, 100.0)) / 100.0 * circumference
    return {"r": radius, "c": round(circumference, 1), "filled": round(filled, 1)}


def week_nav_dates(selected: date, today: date) -> tuple[date, date | None]:
    """一周日期条的上一周 / 下一周目标日期（周日未到今天时才允许翻到下一周）。"""
    prev_week = selected - timedelta(days=7)
    next_week = min(selected + timedelta(days=7), today) if week_range(selected)[1] < today else None
    return prev_week, next_week


def week_strip(
    db: Session,
    selected: date,
    today: date,
    basis=None,
    *,
    target_kcal: float | None = None,
) -> list[dict]:
    """一周日期条（参考 MacroFactor / MyFitnessPal / Apple 健身）：每天一个摄入完成度小圆环。

    status：none = 没有饮食记录，ok = 不超过目标的 110%（和周回顾「热量达标 ±10%」一致），over = 超过 110%，
    plain = 有记录但没设热量目标；未来的日子不可点。
    over 时外圈照常画满，额外计算内圈弧长 inner（(percent - 100) / 100 × 内圈周长，200% 及以上封顶一整圈）与超出热量 over_kcal。
    """
    monday, sunday = week_range(selected)
    totals = diary_service.day_totals(db, monday, min(sunday, today)) if monday <= today else {}
    target = target_kcal if target_kcal is not None else (basis.goals.kcal if basis is not None else None)
    strip = []
    for i in range(7):
        d = monday + timedelta(days=i)
        intake = totals.get(d)
        kcal = intake.kcal if intake is not None else None
        percent = (kcal / target * 100) if (kcal is not None and target) else None
        status = (
            "none" if kcal is None
            else ("plain" if percent is None else ("over" if percent > 100 + WEEK_OVER_MARGIN else "ok"))
        )
        ring = ring_metrics(percent if percent is not None else (100.0 if status == "plain" else 0.0), WEEK_RING_RADIUS)
        if status == "over":
            inner = ring_metrics(percent - 100.0, WEEK_INNER_RADIUS)
            over_kcal = kcal - target
        else:
            inner = None
            over_kcal = None
        strip.append({
            "day": d, "kcal": kcal, "percent": percent, "status": status,
            "ring": ring, "inner": inner, "over_kcal": over_kcal,
            "future": d > today, "today": d == today, "selected": d == selected,
        })
    return strip

# 图表配色槽位（见 static/css/theme.css 的 .viz-root）：颜色跟内容走，同一种数据在所有图里用同一个颜色
SLOT_INTAKE, SLOT_SURPLUS, SLOT_EXERCISE, SLOT_SODIUM, SLOT_WATER, SLOT_FAT, SLOT_BODY, SLOT_CARBS = 1, 2, 3, 4, 5, 6, 7, 8
SLOT_PROTEIN = SLOT_INTAKE


def first_record_day(db: Session) -> date | None:
    """最早的一条记录（饮食 / 体重 / 运动）是哪天。"""
    days = [db.scalar(select(func.min(column))) for column in
            (MealEntry.local_date, Weight.local_date, Exercise.local_date)]
    days = [d for d in days if d is not None]
    return min(days) if days else None


def range_start(db: Session, key: str, today: date) -> date:
    days = RANGES[key][1]
    if days is not None:
        return today - timedelta(days=days - 1)
    first = first_record_day(db)
    return min(first, today - timedelta(days=6)) if first else today - timedelta(days=6)


def _labels(days: list[date]) -> list[str]:
    return [d.isoformat() for d in days]


def _r(value: float | None, digits: int = 0) -> float | None:
    return None if value is None else round(value, digits)


@dataclass
class WeightTrend:
    chart: dict | None
    first: float | None = None
    last: float | None = None
    change: float | None = None
    per_week: float | None = None        # 回归斜率 × 7（kg/周）；少于 3 次记录时为 None
    count: int = 0


GOAL_NEAR_KG = 1.0


def weight_trend(db: Session, start: date, end: date, goal_kg: float | None) -> WeightTrend:
    """体重：实际称重的点连成线；记录 ≥ 3 次时加一条回归趋势线。

    选的范围比数据还长时，横轴从第一次称重开始，不留空白。
    目标线只在离称重范围 1 kg 以内时才画出来，否则只写在图例里，不让它把曲线压扁。
    """
    days, raw, _ = weight_service.series(db, start, end)
    first = next((i for i, v in enumerate(raw) if v is not None), None)
    if first is None:
        return WeightTrend(None)
    days, raw = days[first:], raw[first:]
    points = [(i, v) for i, v in enumerate(raw) if v is not None]
    series = [{"label": "体重", "data": raw, "type": "line", "slot": SLOT_BODY, "points": True,
               "area": True, "endLabel": True}]
    per_week = None
    fit = linear_regression([(float(i), v) for i, v in points]) if len(points) >= 3 else None
    if fit:
        slope, intercept = fit
        per_week = slope * 7
        first_i, last_i = points[0][0], points[-1][0]
        trend: list[float | None] = [None] * len(days)
        trend[first_i], trend[last_i] = round(intercept + slope * first_i, 2), round(intercept + slope * last_i, 2)
        series.append({"label": "趋势", "data": trend, "type": "line", "slot": 0, "points": False, "thin": True})
    values = [v for _, v in points]
    if goal_kg:
        near = min(values) - GOAL_NEAR_KG <= goal_kg <= max(values) + GOAL_NEAR_KG
        series.append({"label": f"目标 {goal_kg:g} kg", "type": "line", "slot": 0, "dash": True, "points": False,
                       "data": [goal_kg] * len(days), "inScale": near})
    return WeightTrend(
        chart={"labels": _labels(days), "unit": "kg", "series": series},
        first=values[0], last=values[-1],
        change=(values[-1] - values[0]) if len(values) >= 2 else None,
        per_week=per_week, count=len(values),
    )


def intake_chart(days: list[DaySummary], goals: Goals) -> dict | None:
    if not any(d.intake for d in days):
        return None
    # 逐根标记：今天高亮，已结束且超过目标 10% 的标为超标（和周回顾「热量达标 ±10%」一致）
    tones = [
        "over" if (not d.in_progress and goals.kcal and d.intake and d.intake_kcal > goals.kcal * 1.1) else ""
        for d in days
    ]
    tones[-1] = "hi"
    series = [{"label": "摄入", "type": "bar", "slot": SLOT_INTAKE, "data": [_r(d.intake_kcal) for d in days],
               "tones": tones}]
    if goals.kcal:
        series.append({"label": f"目标 {goals.kcal:g} kcal", "type": "line", "slot": 0, "dash": True,
                       "points": False, "data": [goals.kcal] * len(days), "inScale": True})
    return {"labels": _labels([d.day for d in days]), "unit": "kcal", "series": series}


def balance_chart(days: list[DaySummary]) -> dict | None:
    """每日能量差 = 摄入 − 估算总消耗，只画已结束的完整记录日（今天不画）。缺口和盈余分成两组，各用一个颜色。"""
    values = [_r(d.balance) if (d.counted and d.balance is not None) else None for d in days]
    if not any(v is not None for v in values):
        return None
    return {"labels": _labels([d.day for d in days]), "unit": "kcal", "stacked": True, "series": [
        {"label": "缺口（摄入 < 消耗）", "type": "bar", "slot": SLOT_INTAKE, "stack": "b",
         "data": [v if (v is not None and v < 0) else None for v in values]},
        {"label": "盈余（摄入 > 消耗）", "type": "bar", "slot": SLOT_SURPLUS, "stack": "b",
         "data": [v if (v is not None and v >= 0) else None for v in values]},
    ]}


def exercise_chart(days: list[DaySummary]) -> tuple[str, dict | None]:
    """运动消耗：范围不超过 14 天时按天画，否则按周（周一到周日）合计。返回 (标题, 图表)。"""
    if not any(d.exercise_kcal for d in days):
        return "运动消耗", None
    if len(days) <= 14:
        return "每日运动消耗", {"labels": _labels([d.day for d in days]), "unit": "kcal", "series": [
            {"label": "运动消耗", "type": "bar", "slot": SLOT_EXERCISE,
             "data": [_r(d.exercise_kcal) or None for d in days], "tones": [""] * (len(days) - 1) + ["hi"]}]}
    weeks: dict[date, float] = {}
    for d in days:
        monday = week_range(d.day)[0]
        weeks[monday] = weeks.get(monday, 0.0) + d.exercise_kcal
    return "每周运动消耗", {
        "labels": [f"{m.month}/{m.day} 周" for m in weeks], "unit": "kcal",
        "series": [{"label": "运动消耗", "type": "bar", "slot": SLOT_EXERCISE,
                    "data": [_r(v) or None for v in weeks.values()], "tones": [""] * (len(weeks) - 1) + ["hi"]}]}


@dataclass
class MeasureTrend:
    key: str
    label: str
    latest: float
    latest_date: date
    change: float | None          # 范围内最后一次 − 第一次
    count: int
    chart: dict | None            # 少于 2 次记录时不画图
    first_date: date | None = None  # 范围内第一次记录（"10-24 以来 ↓2.5 cm"）
    values: list[float] | None = None
    spark: dict | None = None


def spark_line_data(values: list[float | None], color: str, fill: str = "", w: int = 260, h: int = 48) -> dict | None:
    """把数值序列转成 inline SVG 折线坐标；有效点少于 2 个返回 None。"""
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return None
    ys = [v for _, v in pts]
    lo, hi = min(ys), max(ys)
    span = (hi - lo) or 1.0
    max_x = max(len(values) - 1, 1)
    pad_x, pad_y = 4.0, 6.0
    coords = [
        (pad_x + (i / max_x) * (w - pad_x * 2), pad_y + (hi - v) / span * (h - pad_y * 2))
        for i, v in pts
    ]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area = f"{coords[0][0]:.1f},{h} {poly} {coords[-1][0]:.1f},{h}" if fill else ""
    return {"w": w, "h": h, "points": poly, "area": area, "color": color, "fill": fill}


def spark_bars_data(
    values: list[float | None],
    *,
    colors: list[str] | None = None,
    default_color: str = "var(--food)",
    ref: float | None = None,
    w: int = 260,
    h: int = 48,
    compact_nonzero: bool = False,
) -> dict | None:
    """把数值序列转成 inline SVG 柱状图几何数据；没有正值返回 None。"""
    if compact_nonzero:
        pairs = [
            (v, colors[i] if colors else default_color)
            for i, v in enumerate(values)
            if v is not None and v > 0
        ]
        if not pairs:
            return None
        vals = [p[0] for p in pairs]
        cols = [p[1] for p in pairs]
    else:
        vals = [v if (v is not None and v > 0) else 0.0 for v in values]
        if not any(vals):
            return None
        cols = colors or [default_color] * len(vals)
    n = len(vals)
    hi = max(vals + ([ref] if ref is not None else [0.0])) or 1.0
    pad_y = 4.0
    gap = 4.0 if n <= 8 else 2.0
    slot_w = (w - gap * (n - 1)) / n
    bar_w = min(slot_w, 26.0)
    total_w = n * bar_w + (n - 1) * gap
    x0 = (w - total_w) / 2.0 if compact_nonzero else 0.0
    bars = []
    for i, (v, c) in enumerate(zip(vals, cols)):
        if v <= 0:
            continue
        bh = max(2.0, (v / hi) * (h - pad_y * 2))
        x = x0 + i * (bar_w + gap)
        y = h - pad_y - bh
        bars.append({"x": round(x, 1), "y": round(y, 1), "w": round(bar_w, 1), "h": round(bh, 1),
                     "rx": round(min(bar_w / 2.0, 4.0), 1), "color": c})
    ref_y = round(h - pad_y - (ref / hi) * (h - pad_y * 2), 1) if (ref is not None and ref <= hi) else None
    return {"w": w, "h": h, "bars": bars, "ref_y": ref_y}


def spark_balance_data(deficit_vals: list[float | None], surplus_vals: list[float | None],
                       w: int = 260, h: int = 48) -> dict | None:
    """把缺口/盈余两个序列合并成 0 轴上下双向迷你柱。"""
    n = len(deficit_vals)
    merged = [
        s if s is not None else d
        for d, s in zip(deficit_vals, surplus_vals)
    ]
    non_null = [v for v in merged if v is not None]
    if not non_null:
        return None
    top = max(max(non_null), 200.0)
    bot = min(min(non_null), -200.0)
    span = (top - bot) or 1.0
    zero_y = (top / span) * (h - 6.0) + 3.0
    gap = 2.0
    bar_w = (w - gap * max(n - 1, 0)) / max(n, 1)
    bars = []
    for i, v in enumerate(merged):
        if v is None:
            continue
        x = i * (bar_w + gap)
        if v >= 0:
            bh = max(2.0, (v / span) * (h - 6.0))
            bars.append({"x": round(x, 1), "y": round(zero_y - bh, 1), "w": round(bar_w, 1),
                         "h": round(bh, 1), "rx": 2.0, "color": "var(--warn)"})
        else:
            bh = max(2.0, (-v / span) * (h - 6.0))
            bars.append({"x": round(x, 1), "y": round(zero_y, 1), "w": round(bar_w, 1),
                         "h": round(bh, 1), "rx": 2.0, "color": "var(--food)"})
    return {"w": w, "h": h, "zero_y": round(zero_y, 1), "bars": bars}


def measurement_trends(db: Session, start: date, end: date) -> list[MeasureTrend]:
    """各部位围度在范围内的走势（每个部位一条迷你折线）。范围内没有记录的部位不出现。"""
    by_kind: dict[str, list[tuple[date, float]]] = {}
    for row in measurement_service.records(db):
        if start <= row.local_date <= end:
            by_kind.setdefault(row.kind, []).append((row.local_date, row.value_cm))
    result = []
    for key, label in measurement_service.KINDS:
        points = sorted(by_kind.get(key, []))
        if not points:
            continue
        vals = [v for _, v in points]
        chart = None
        if len(points) >= 2:
            chart = {"labels": [d.isoformat() for d, _ in points], "unit": "cm", "compact": True,
                     "series": [{"label": label, "type": "line", "slot": SLOT_BODY, "points": True,
                                 "area": True, "data": vals}]}
        spark = spark_line_data(vals, "var(--food-deep)", "rgba(233,138,79,0.12)", w=140, h=36)
        result.append(MeasureTrend(key, label, points[-1][1], points[-1][0],
                                   points[-1][1] - points[0][1] if len(points) >= 2 else None, len(points), chart,
                                   points[0][0], vals, spark))
    return result


def trend_summary(
    db: Session,
    days: list[DaySummary],
    start: date,
    today: date,
    goals: Goals,
    period,
    weight: WeightTrend,
    week_exercise_now: dict,
) -> dict:
    """首页趋势区 7 张摘要小卡的统计值与迷你图数据（复用现有图表序列，不另起公式）。"""
    span = [d.day for d in days]

    # 1. 体重迷你折线
    w_vals = weight.chart["series"][0]["data"] if weight.chart else []
    weight_spark = spark_line_data(w_vals, "var(--food-deep)", "rgba(233,138,79,0.14)")

    # 2. 每日摄入迷你柱 + 超标 10% 天数
    intake = intake_chart(days, goals)
    in_over_days = 0
    intake_spark = None
    if intake:
        in_series = intake["series"][0]
        tones = in_series.get("tones", [""] * len(in_series["data"]))
        in_over_days = sum(1 for d, t in zip(days, tones) if not d.in_progress and t == "over")
        cols = ["var(--food-deep)" if t == "hi" else ("var(--warn)" if t == "over" else "var(--food-bar)") for t in tones]
        intake_spark = spark_bars_data(in_series["data"], colors=cols, ref=goals.kcal)

    # 3. 每日能量差双向迷你柱 + 缺口/盈余天数
    balance = balance_chart(days)
    deficit_days = surplus_days = 0
    balance_spark = None
    if balance:
        bal_def = balance["series"][0]["data"]
        bal_sur = balance["series"][1]["data"]
        deficit_days = sum(1 for v in bal_def if v is not None)
        surplus_days = sum(1 for v in bal_sur if v is not None)
        balance_spark = spark_balance_data(bal_def, bal_sur)

    # 4. 每周/每日运动消耗迷你柱
    ex_title, ex_chart = exercise_chart(days)
    ex_spark = None
    if ex_chart:
        ex_series = ex_chart["series"][0]
        tones = ex_series.get("tones", [""] * len(ex_series["data"]))
        cols = ["var(--move-deep)" if t == "hi" else "var(--move-bar)" for t in tones]
        ex_spark = spark_bars_data(ex_series["data"], colors=cols, compact_nonzero=True)

    # 5. 饮水（只画有数据的天，含白水 + 饮品折算）。日均排除进行中的今天，和每日摄入同口径
    water_map = water_service.totals_between(db, start, today)
    water_vals = [water_map.get(d) for d in span]
    water_logged = [v for d, v in zip(days, water_vals) if not d.in_progress and v is not None and v > 0]
    water_avg = round(sum(water_logged) / len(water_logged)) if water_logged else None
    water_spark = spark_bars_data(water_vals, default_color="var(--water)", ref=goals.water_ml, compact_nonzero=True)

    # 6. 钠（图只画有数据的天；日均只算已结束的完整记录日：没记全的日子钠当然低，今天还没过完）
    sodium_map = sodium_by_day(db, start, today)
    sodium_vals = [sodium_map.get(d) for d in span]
    sodium_logged = [v for d, v in zip(days, sodium_vals) if d.counted and v is not None and v > 0]
    sodium_avg = round(sum(sodium_logged) / len(sodium_logged)) if sodium_logged else None
    sodium_spark = spark_bars_data(sodium_vals, default_color="var(--sodium)", ref=goals.sodium_mg, compact_nonzero=True)

    # 7. 围度
    measures = measurement_trends(db, start, today)

    return {
        "weight_spark": weight_spark,
        "intake_spark": intake_spark,
        "intake_over_days": in_over_days,
        "balance_spark": balance_spark,
        "deficit_days": deficit_days,
        "surplus_days": surplus_days,
        "exercise_title": ex_title,
        "exercise_spark": ex_spark,
        "week_exercise_kcal": week_exercise_now["kcal"] if period.exercise_count else None,
        "water_avg": water_avg,
        "water_days": len(water_logged),
        "water_spark": water_spark,
        "sodium_avg": sodium_avg,
        "sodium_days": len(sodium_logged),
        "sodium_spark": sodium_spark,
        "measures": measures,
    }


@dataclass
class SodiumToday:
    mg: float | None              # 已知钠含量的合计；一条都不知道时为 None
    known: int                    # 今天有钠数据的记录条数
    total: int                    # 今天的记录条数
    limit: float
    percent: float

    @property
    def over(self) -> bool:
        return self.mg is not None and bool(self.limit) and self.mg > self.limit


def sodium_today(db: Session, day: date, goals: Goals) -> SodiumToday:
    entries = diary_service.entries_for(db, day)
    known = [e.nutrition.sodium_mg for e in entries if e.nutrition.sodium_mg is not None]
    mg = sum(known) if known else None
    return SodiumToday(mg, len(known), len(entries), goals.sodium_mg,
                       (mg / goals.sodium_mg * 100) if (mg is not None and goals.sodium_mg) else 0.0)


def sodium_by_day(db: Session, start: date, end: date) -> dict[date, float]:
    return {day: n.sodium_mg for day, n in diary_service.day_totals(db, start, end).items()
            if n.sodium_mg is not None}


@dataclass
class WaterToday:
    ml: float
    goal: float
    percent: float
    plain_ml: float = 0.0
    drink_ml: float = 0.0
    quick: tuple[int, ...] = water_service.QUICK_ADD_ML


def water_today(db: Session, day: date, goals: Goals) -> WaterToday:
    plain = water_service.get(db, day)
    drink = water_service.drink_ml(db, day)
    ml = plain + drink
    return WaterToday(
        ml,
        goals.water_ml,
        (ml / goals.water_ml * 100) if goals.water_ml else 0.0,
        plain_ml=plain,
        drink_ml=drink,
    )
