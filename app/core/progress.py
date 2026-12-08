"""训练评估：进步幅度和风险。全部是确定性计算，LLM 只读这里算好的结果。

1. 估算 1RM（e1RM，Epley 公式）：e1RM = 重量 × (1 + 次数 ÷ 30)，1 次时就是重量本身。
   只用正式组、次数不超过 12 次的组（次数越多估算越不准）。填了 RPE（≥ 6）时把没做完的次数加回去：
   有效次数 = 次数 + (10 − RPE)。单侧动作按填写的单侧重量算。
   自重动作（卷腹、引体等）不算 e1RM（按体重算会随减重下降），改看单组最多次数。
2. 个人纪录（PR）：和这个动作以前所有的训练比，e1RM、最大重量、单次训练量刷新了就算。第一次做的不算。
3. 每个动作的状态（评估窗口内）：
   - 数据少：窗口内少于 2 次
   - 下降：最近 2 次的平均比倒数第 2 次之前 28 天内（窗口内）的最好成绩低 5% 以上，且最近一次仍低于该最好成绩
   - 停滞：最近 N 周（默认 4 周）做了至少 3 次，但没有超过之前的最好成绩
   - 进步：最近一次比窗口内第一次高 1% 以上；否则持平
   - 近期没做：原本判为停滞或下降，但最近一次距今超过平时相邻训练间隔中位数的 2 倍（且至少超过 7 天）
4. 各肌群每周组数：每个正式组，主要肌群计 1 组，次要肌群计 0.5 组。参考区间默认 10–20 组。
5. 负荷：每天的训练量（kg）。ACWR = 最近 7 天 ÷（最近 28 天 ÷ 4），超过 1.5 是负荷骤增。
   某肌群最近 14 天的周平均组数比之前 4 周的周平均多 50% 以上（且至少多 4 组），也算骤增。
6. 失衡：上肢推（主要肌群是胸、三角肌前束、肱三头肌）和拉（背阔肌、上背、三角肌后束、肱二头肌）的组数比；
   腘绳肌和股四头肌的组数比。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

MUSCLES: dict[str, str] = {
    "chest": "胸",
    "front_delt": "三角肌前束",
    "side_delt": "三角肌中束",
    "rear_delt": "三角肌后束",
    "lats": "背阔肌",
    "upper_back": "上背",
    "lower_back": "下背",
    "biceps": "肱二头肌",
    "triceps": "肱三头肌",
    "forearms": "前臂",
    "abs": "腹肌",
    "quads": "股四头肌",
    "hamstrings": "腘绳肌",
    "glutes": "臀肌",
    "adductors": "内收肌",
    "calves": "小腿",
}
PUSH = ("chest", "front_delt", "triceps")
PULL = ("lats", "upper_back", "rear_delt", "biceps")
# 小肌群：每周组数的参考区间按一半算（前臂、小腿、内收肌、下背通常不单独练很多组）
MINOR_MUSCLES = ("forearms", "adductors", "lower_back", "calves")
STATUS_LABELS = {"progress": "进步", "steady": "持平", "plateau": "停滞", "regress": "下降", "idle": "近期没做", "few": "数据少"}
# 近期没做：距今超过平时训练间隔中位数的 IDLE_GAP_FACTOR 倍，且至少超过 IDLE_MIN_DAYS 天
IDLE_GAP_FACTOR = 2
IDLE_MIN_DAYS = 7
ACWR_LOW = 0.8
ACWR_SAFE_HIGH = 1.3


def parse_muscles(text: str | None) -> tuple[str, ...]:
    return tuple(m for m in dict.fromkeys((text or "").replace("，", ",").split(",")) if m in MUSCLES)


@dataclass
class EvalParams:
    window_weeks: int = 8
    e1rm_max_reps: int = 12
    sets_low: float = 10.0
    sets_high: float = 20.0
    plateau_weeks: int = 4
    acwr_high: float = 1.5
    spike_pct: float = 50.0
    pull_push_min: float = 0.7
    ham_quad_min: float = 0.6
    protein_min_per_kg: float = 1.6
    deficit_high: float = 750.0
    loss_rate_high: float = 1.0      # 每周减重占体重的百分比


@dataclass
class SetRec:
    weight_kg: float | None = None
    reps: int | None = None
    seconds: float | None = None
    rpe: float | None = None
    warmup: bool = False


@dataclass
class EntryRec:
    """一次训练里的一个动作（已经带上当天体重和动作的肌群）。"""

    day: date
    exercise_id: int
    movement_key: str                # 同一个动作的标识（动作 id；动作被删时用名称）
    name: str
    log_type: str
    per_side: bool = False
    body_weight: float | None = None
    primary: tuple[str, ...] = ()
    secondary: tuple[str, ...] = ()
    sets: list[SetRec] = field(default_factory=list)

    @property
    def work_sets(self) -> list[SetRec]:
        return [s for s in self.sets if not s.warmup and (s.reps or s.seconds)]


def e1rm(weight: float | None, reps: int | None, rpe: float | None = None, max_reps: int = 12) -> float | None:
    if not weight or weight <= 0 or not reps or reps <= 0 or reps > max_reps:
        return None
    effective = reps + (10 - rpe if rpe is not None and 6 <= rpe < 10 else 0)
    return weight if effective <= 1 else weight * (1 + effective / 30)


def _load(entry: EntryRec, s: SetRec) -> float | None:
    if entry.log_type == "weight_reps":
        return s.weight_kg
    if entry.log_type == "bodyweight_reps" and entry.body_weight:
        return entry.body_weight + (s.weight_kg or 0.0)
    return None


def entry_volume(entry: EntryRec) -> float:
    total = sum((_load(entry, s) or 0.0) * (s.reps or 0) for s in entry.work_sets)
    return total * (2 if entry.per_side else 1)


@dataclass
class SessionBest:
    day: date
    exercise_id: int
    e1rm: float | None
    max_weight: float | None
    volume: float
    work_sets: int
    top_set: str                     # 如"30kg×8"
    best_reps: int | None = None     # 自重动作：单组最多次数

    @property
    def score(self) -> float | None:
        """比较进步用的数：负重动作是 e1RM（kg），自重动作是单组最多次数。"""
        return self.e1rm if self.e1rm is not None else (float(self.best_reps) if self.best_reps else None)


def session_best(entry: EntryRec, max_reps: int = 12) -> SessionBest:
    if entry.log_type == "bodyweight_reps":
        # 自重动作按体重算的 e1RM 会随减重下降，没有比较意义；改看单组最多次数（额外负重相同的组之间比）
        top_set = max(entry.work_sets, key=lambda s: ((s.weight_kg or 0.0), s.reps or 0), default=None)
        reps = max((s.reps or 0 for s in entry.work_sets), default=0)
        top = ""
        if top_set is not None:
            top = (f"+{top_set.weight_kg:g}kg×" if top_set.weight_kg else "自重×") + str(top_set.reps or 0)
        return SessionBest(entry.day, entry.exercise_id, None, None, 0.0, len(entry.work_sets), top, reps or None)
    best, top, max_w = None, "", None
    for s in entry.work_sets:
        load = _load(entry, s)
        if load is not None and (max_w is None or load > max_w):
            max_w = load
        value = e1rm(load, s.reps, s.rpe, max_reps)
        if value is not None and (best is None or value > best):
            best = value
            top = f"{load:g}kg×{s.reps}" + (f" @RPE{s.rpe:g}" if s.rpe is not None else "")
    return SessionBest(entry.day, entry.exercise_id, best, max_w, entry_volume(entry), len(entry.work_sets), top)


def _merge(bests: list[SessionBest]) -> SessionBest:
    """同一天同一个动作做了两次：合并成一次。"""
    e1 = [b.e1rm for b in bests if b.e1rm is not None]
    mw = [b.max_weight for b in bests if b.max_weight is not None]
    reps = [b.best_reps for b in bests if b.best_reps]
    top = max(bests, key=lambda b: b.score or 0)
    return SessionBest(bests[0].day, bests[0].exercise_id, max(e1) if e1 else None, max(mw) if mw else None,
                       sum(b.volume for b in bests), sum(b.work_sets for b in bests), top.top_set,
                       max(reps) if reps else None)


def history_by_movement(entries: list[EntryRec], max_reps: int = 12) -> dict[str, tuple[EntryRec, list[SessionBest]]]:
    """每个动作按日期排列的每次最好成绩。值是 (最近一次的记录, [每次的成绩])。"""
    grouped: dict[str, dict[date, list[SessionBest]]] = {}
    latest: dict[str, EntryRec] = {}
    for e in sorted(entries, key=lambda e: (e.day, e.exercise_id)):
        if e.log_type not in ("weight_reps", "bodyweight_reps"):
            continue
        grouped.setdefault(e.movement_key, {}).setdefault(e.day, []).append(session_best(e, max_reps))
        latest[e.movement_key] = e
    return {k: (latest[k], [_merge(v) for _, v in sorted(days.items())]) for k, days in grouped.items()}


@dataclass
class PR:
    day: date
    exercise_id: int
    movement: str
    kind: str                        # e1rm / weight / volume / reps（自重动作的单组最多次数）
    value: float
    previous: float

    @property
    def label(self) -> str:
        return {"e1rm": "估算 1RM", "weight": "最大重量", "volume": "单次训练量", "reps": "单组最多次数"}[self.kind]

    @property
    def unit(self) -> str:
        return "次" if self.kind == "reps" else "kg"


def find_prs(history: dict[str, tuple[EntryRec, list[SessionBest]]]) -> list[PR]:
    prs: list[PR] = []
    for _, (rec, sessions) in history.items():
        best = {"e1rm": None, "weight": None, "volume": None, "reps": None}
        for s in sessions:
            values = {"e1rm": s.e1rm, "weight": s.max_weight, "volume": s.volume or None, "reps": s.best_reps}
            for kind, value in values.items():
                if value is None:
                    continue
                prev = best[kind]
                if prev is not None and value > prev * 1.001:
                    prs.append(PR(s.day, s.exercise_id, rec.name, kind, round(value, 1), round(prev, 1)))
                if prev is None or value > prev:
                    best[kind] = value
    return sorted(prs, key=lambda p: (p.day, p.movement, p.kind))


@dataclass
class MovementProgress:
    key: str
    name: str
    sessions: int                    # 窗口内的次数
    first: float | None              # 窗口内第一次的 e1RM
    latest: float | None
    best: float | None               # 窗口内最好
    change_pct: float | None         # 最近一次相对窗口内第一次
    per_week_pct: float | None       # 回归斜率，每周 %
    status: str
    top_set: str
    last_day: date
    series: list[tuple[date, float]]
    unit: str = "kg"                 # kg = 估算 1RM；次 = 自重动作的单组最多次数
    ref_best: float | None = None    # 下降判断用的参考成绩（倒数第 2 次之前 28 天内最好）
    recent_avg: float | None = None  # 最近 2 次的平均
    best_top_set: str | None = None  # 窗口内最好成绩那一次的实际组
    best_day: date | None = None     # 窗口内最好成绩那一次的日期
    ref_top_set: str | None = None   # 下降参考成绩那一次的实际组
    ref_day: date | None = None      # 下降参考成绩那一次的日期

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]


def _slope(points: list[tuple[date, float]]) -> float | None:
    if len(points) < 3:
        return None
    x0 = points[0][0]
    xs = [(d - x0).days for d, _ in points]
    ys = [v for _, v in points]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def _is_idle(days: list[date], end: date) -> bool:
    """最近一次训练距 end 超过平时相邻间隔中位数的 IDLE_GAP_FACTOR 倍（且至少超过 IDLE_MIN_DAYS 天）。"""
    if not days:
        return False
    gaps = sorted((days[i] - days[i - 1]).days for i in range(1, len(days)))
    med = gaps[len(gaps) // 2] if gaps else IDLE_MIN_DAYS
    return (end - days[-1]).days > max(IDLE_GAP_FACTOR * med, IDLE_MIN_DAYS)


def movement_progress(rec: EntryRec, sessions: list[SessionBest], start: date, end: date,
                      params: EvalParams) -> MovementProgress | None:
    in_window = [s for s in sessions if start <= s.day <= end and s.score is not None]
    if not in_window:
        return None
    before = [s.score for s in sessions if s.day < start and s.score is not None]
    series = [(s.day, round(s.score, 1)) for s in in_window]
    first, latest = in_window[0].score, in_window[-1].score
    best_session = max(in_window, key=lambda s: s.score)
    best = best_session.score
    change = (latest - first) / first * 100 if len(in_window) >= 2 else None
    slope = _slope(series)
    mean = sum(v for _, v in series) / len(series)
    per_week = slope * 7 / mean * 100 if slope is not None and mean else None

    status = "few"
    ref_best: float | None = None
    recent_avg: float | None = None
    ref_top_set: str | None = None
    ref_day: date | None = None
    if len(in_window) >= 2:
        second_last_day = in_window[-2].day
        ref_start = second_last_day - timedelta(days=28)
        earlier = [s for s in in_window[:-2] if ref_start <= s.day < second_last_day]
        ref_session = max(earlier, key=lambda s: s.score) if earlier else None
        recent = sum(s.score for s in in_window[-2:]) / 2
        span_start = end - timedelta(days=params.plateau_weeks * 7 - 1)
        recent_span = [s for s in in_window if s.day >= span_start]
        prior_best = max([s.score for s in in_window if s.day < span_start] + before, default=None)
        if ref_session is not None and recent < ref_session.score * 0.95 and latest < ref_session.score:
            status = "regress"
            ref_best = round(ref_session.score, 1)
            recent_avg = round(recent, 1)
            ref_top_set = ref_session.top_set
            ref_day = ref_session.day
        elif len(recent_span) >= 3 and (
                (prior_best is not None and max(s.score for s in recent_span) <= prior_best * 1.005)
                or (prior_best is None and max(s.score for s in recent_span[1:]) <= recent_span[0].score * 1.005)):
            status = "plateau"
        elif change is not None and change > 1:
            status = "progress"
        else:
            status = "steady"
    if status in ("plateau", "regress") and _is_idle([d for d, _ in series], end):
        status = "idle"
        ref_best = recent_avg = ref_top_set = ref_day = None
    return MovementProgress(rec.movement_key, rec.name, len(in_window), round(first, 1), round(latest, 1), round(best, 1),
                            None if change is None else round(change, 1),
                            None if per_week is None else round(per_week, 2), status,
                            in_window[-1].top_set, in_window[-1].day, series,
                            "次" if rec.log_type == "bodyweight_reps" else "kg",
                            ref_best, recent_avg, best_session.top_set, best_session.day, ref_top_set, ref_day)


def week_starts(end: date, weeks: int) -> list[date]:
    monday = end - timedelta(days=end.weekday())
    return [monday - timedelta(weeks=weeks - 1 - i) for i in range(weeks)]


def muscle_sets(entries: list[EntryRec], start: date, end: date) -> dict[str, float]:
    """[start, end] 内各肌群的组数（主要 1、次要 0.5）。"""
    totals = {m: 0.0 for m in MUSCLES}
    for e in entries:
        if not (start <= e.day <= end) or e.log_type == "cardio":
            continue
        n = len(e.work_sets)
        for m in e.primary:
            totals[m] += n
        for m in e.secondary:
            if m not in e.primary:
                totals[m] += n * 0.5
    return totals


@dataclass
class MuscleWeek:
    muscle: str
    label: str
    weeks: list[float]               # 每周组数（最后一周可能还没过完）
    average: float                   # 已过完的周的平均
    recent_weekly: float             # 最近 14 天平均每周组数
    prior_weekly: float | None       # 最近 14 天之前 4 周的周平均（有效天数不足 14 天时为 None）
    low: float
    high: float
    status: str                      # low / ok / high / none

    @property
    def status_label(self) -> str:
        return {"low": "偏少", "ok": "合适", "high": "偏多", "none": "未练"}[self.status]


def weekly_muscles(entries: list[EntryRec], weeks: list[date], end: date, params: EvalParams) -> list[MuscleWeek]:
    per_week = [muscle_sets(entries, w, w + timedelta(days=6)) for w in weeks]
    complete = [i for i, w in enumerate(weeks) if w + timedelta(days=6) <= end] or list(range(len(weeks)))
    first_day = min((e.day for e in entries), default=end)
    complete = [i for i in complete if weeks[i] + timedelta(days=6) >= first_day] or complete
    recent14 = muscle_sets(entries, end - timedelta(days=13), end)
    prior_start, prior_end = end - timedelta(days=41), end - timedelta(days=14)
    prior = muscle_sets(entries, prior_start, prior_end)
    # 之前 4 周只算已经开始按组记录的日子；有效天数少于 14 天时不做骤增判断
    if entries and first_day <= prior_end:
        valid_days = (prior_end - max(prior_start, first_day)).days + 1
    else:
        valid_days = 0
    rows = []
    for m, label in MUSCLES.items():
        values = [round(w[m], 1) for w in per_week]
        avg = sum(per_week[i][m] for i in complete) / len(complete)
        factor = 0.5 if m in MINOR_MUSCLES else 1.0
        low, high = params.sets_low * factor, params.sets_high * factor
        status = "none" if avg == 0 else ("low" if avg < low else ("high" if avg > high else "ok"))
        prior_weekly = round(prior[m] / valid_days * 7, 1) if valid_days >= 14 else None
        rows.append(MuscleWeek(m, label, values, round(avg, 1), round(recent14[m] / 2, 1), prior_weekly,
                               low, high, status))
    return rows


def acwr(entries: list[EntryRec], end: date) -> dict | None:
    """按训练量（kg）的急慢性负荷比。最早的训练距今不到 21 天时不算（慢性负荷还不可靠）。"""
    days = [e.day for e in entries if e.day <= end]
    if not days or (end - min(days)).days < 21:
        return None
    acute = sum(entry_volume(e) for e in entries if end - timedelta(days=6) <= e.day <= end)
    chronic_total = sum(entry_volume(e) for e in entries if end - timedelta(days=27) <= e.day <= end)
    chronic = chronic_total / 4
    if chronic <= 0:
        return None
    return {"acute_kg": round(acute), "chronic_weekly_kg": round(chronic), "ratio": round(acute / chronic, 2)}


def acwr_verdict(ratio: float, high: float) -> str:
    if ratio > high:
        return f"高于 {high:g}：负荷骤增"
    if ratio < ACWR_LOW:
        return f"低于 {ACWR_LOW:g}：负荷比平时少（减量、休息或伤病期间常见）"
    if ratio <= ACWR_SAFE_HIGH:
        return f"{ACWR_LOW:g}–{ACWR_SAFE_HIGH:g}：稳妥区间"
    return f"{ACWR_SAFE_HIGH:g}–{high:g}：偏高，接近警戒线"


def balance(entries: list[EntryRec], start: date, end: date, muscles: dict[str, float]) -> dict:
    push = pull = 0
    for e in entries:
        if not (start <= e.day <= end) or not e.primary:
            continue
        first = e.primary[0]
        if first in PUSH:
            push += len(e.work_sets)
        elif first in PULL:
            pull += len(e.work_sets)
    quads, hams = muscles.get("quads", 0.0), muscles.get("hamstrings", 0.0)
    return {
        "push_sets": push, "pull_sets": pull,
        "pull_push_ratio": round(pull / push, 2) if push else None,
        "quad_sets": round(quads, 1), "ham_sets": round(hams, 1),
        "ham_quad_ratio": round(hams / quads, 2) if quads else None,
    }


@dataclass
class Flag:
    level: str                       # high / medium / info
    category: str                    # 负荷 / 失衡 / 停滞 / 恢复 / 组数
    title: str
    detail: str
    detail_sets: str | None = None


def build_flags(*, progress: list[MovementProgress], muscles: list[MuscleWeek], load: dict | None, bal: dict,
                recovery: dict, params: EvalParams) -> list[Flag]:
    flags: list[Flag] = []
    if load and load["ratio"] > params.acwr_high:
        flags.append(Flag("high", "负荷", "近 7 天负荷骤增",
                          f"ACWR {load['ratio']:.2f}（最近 7 天 {load['acute_kg']} kg，过去 4 周周平均 {load['chronic_weekly_kg']} kg），"
                          f"高于 {params.acwr_high:g}。"))
    for m in muscles:
        if (m.prior_weekly is not None and m.prior_weekly > 0
                and m.recent_weekly - m.prior_weekly >= 4
                and m.recent_weekly > m.prior_weekly * (1 + params.spike_pct / 100)):
            flags.append(Flag("medium", "负荷", f"{m.label}组数骤增",
                              f"最近 14 天平均每周 {m.recent_weekly:g} 组，之前 4 周平均每周 {m.prior_weekly:g} 组。"))
    regress = [p for p in progress if p.status == "regress"]
    plateau = [p for p in progress if p.status == "plateau"]
    idle = [p for p in progress if p.status == "idle"]
    for p in regress:
        what = "估算 1RM " if p.unit == "kg" else "单组最多次数"
        recent_avg = p.recent_avg if p.recent_avg is not None else p.latest
        ref_best = p.ref_best if p.ref_best is not None else p.best
        detail_sets = None
        if p.top_set and p.ref_top_set and p.ref_day is not None:
            basis = "估算 1RM " if p.unit == "kg" else "单组最多次数"
            from app.timeutil import md_text   # 显示用的月日写法（12/8，跨年带年份）
            detail_sets = (
                f"最近一次 {md_text(p.last_day)} {p.top_set}，"
                f"之前 4 周最好 {md_text(p.ref_day)} {p.ref_top_set}（按{basis}比较）。"
            )
        flags.append(Flag("high" if recovery.get("strained") else "medium", STATUS_LABELS["regress"], f"{p.name}力量下降",
                          f"{what}最近 2 次平均 {recent_avg:g} {p.unit}（最近一次 {p.latest:g} {p.unit}），"
                          f"之前 4 周最好 {ref_best:g} {p.unit}。",
                          detail_sets=detail_sets))
    if plateau:
        flags.append(Flag("info", STATUS_LABELS["plateau"], f"{len(plateau)} 个动作停滞",
                          "、".join(p.name for p in plateau[:8]) + f"：最近 {params.plateau_weeks} 周没有超过之前的最好成绩。"))
    if idle:
        flags.append(Flag("info", STATUS_LABELS["idle"], f"{len(idle)} 个动作近期没练",
                          "、".join(p.name for p in idle) + "：超过平时训练间隔的两倍没有练。"))
    ratio = bal.get("pull_push_ratio")
    if ratio is not None and ratio < params.pull_push_min:
        flags.append(Flag("medium", "失衡", "拉的组数偏少",
                          f"上肢拉 {bal['pull_sets']} 组、推 {bal['push_sets']} 组，比值 {ratio:.2f}，低于 {params.pull_push_min:g}。"))
    hq = bal.get("ham_quad_ratio")
    if hq is not None and hq < params.ham_quad_min:
        flags.append(Flag("medium", "失衡", "腘绳肌练得偏少",
                          f"腘绳肌 {bal['ham_sets']:g} 组、股四头肌 {bal['quad_sets']:g} 组，比值 {hq:.2f}，低于 {params.ham_quad_min:g}。"))
    low = [m.label for m in muscles if m.status == "low" and m.muscle not in MINOR_MUSCLES]
    high = [m.label for m in muscles if m.status == "high"]
    if low:
        flags.append(Flag("info", "组数", "部分肌群每周组数偏少", "、".join(low) + "。"))
    if high:
        flags.append(Flag("medium", "组数", "部分肌群每周组数偏多", "、".join(high) + "，注意恢复。"))
    for note in recovery.get("issues", []):
        flags.append(Flag("high" if regress else "medium", "恢复", note["title"], note["detail"]))
    order = {"high": 0, "medium": 1, "info": 2}
    return sorted(flags, key=lambda f: order[f.level])


def recovery_issues(*, avg_balance: float | None, protein_per_kg: float | None, loss_pct_per_week: float | None,
                    params: EvalParams) -> list[dict]:
    issues = []
    if avg_balance is not None and -avg_balance > params.deficit_high:
        issues.append({"title": "热量缺口偏大", "detail": f"最近 14 天平均每天缺口 {-avg_balance:.0f} kcal，超过 {params.deficit_high:g} kcal。"})
    if protein_per_kg is not None and protein_per_kg < params.protein_min_per_kg:
        issues.append({"title": "蛋白质偏少", "detail": f"最近 14 天平均 {protein_per_kg:.2f} g/kg，低于 {params.protein_min_per_kg:g} g/kg。"})
    if loss_pct_per_week is not None and loss_pct_per_week > params.loss_rate_high:
        issues.append({"title": "减重偏快", "detail": f"最近 28 天的趋势是每周减体重的 {loss_pct_per_week:.2f}%，超过 {params.loss_rate_high:g}%。"})
    return issues


def to_dict(obj) -> dict:
    return asdict(obj)
