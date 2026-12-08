"""训练评估的纯计算：e1RM、个人纪录、停滞 / 下降、每周组数、ACWR、平衡、风险提示。"""

import json
from datetime import date, timedelta

import pytest

from app.core import progress as pg
from app.timeutil import md_text

END = date(2026, 11, 15)          # 周日
P = pg.EvalParams()


def _entry(day, key="bench", name="卧推", weight=60.0, reps=8, sets=3, rpe=None, log_type="weight_reps",
           primary=("chest",), secondary=("triceps",), bw=80.0, warmup=0, per_side=False):
    rows = [pg.SetRec(weight_kg=weight * 0.5, reps=10, warmup=True) for _ in range(warmup)]
    rows += [pg.SetRec(weight_kg=weight, reps=reps, rpe=rpe) for _ in range(sets)]
    return pg.EntryRec(day=day, exercise_id=day.toordinal(), movement_key=key, name=name, log_type=log_type,
                       per_side=per_side, body_weight=bw, primary=primary, secondary=secondary, sets=rows)


def test_e1rm():
    assert pg.e1rm(100, 1) == 100
    assert pg.e1rm(100, 10) == pytest.approx(133.33, abs=0.01)
    assert pg.e1rm(100, 8, rpe=8) == pytest.approx(100 * (1 + 10 / 30))     # 留了 2 次
    assert pg.e1rm(100, 13) is None and pg.e1rm(0, 5) is None and pg.e1rm(100, 13, max_reps=15)
    assert pg.e1rm(100, 5, rpe=5) == pytest.approx(100 * (1 + 5 / 30))      # RPE < 6 不修正


def test_session_best_and_volume():
    e = _entry(END, weight=20, reps=10, sets=2, warmup=1, per_side=True)
    best = pg.session_best(e)
    assert best.work_sets == 2 and best.volume == 20 * 10 * 2 * 2 and best.top_set == "20kg×10"
    bw = _entry(END, log_type="bodyweight_reps", weight=10, reps=5, sets=1, bw=70)
    assert pg.entry_volume(bw) == 400
    b = pg.session_best(bw)
    assert b.e1rm is None and b.best_reps == 5 and b.score == 5 and b.top_set == "+10kg×5"


def test_bodyweight_tracks_reps_not_e1rm():
    """自重动作：体重下降不应被当成力量下降；看单组最多次数。"""
    days = [END - timedelta(days=7 * i) for i in range(3, -1, -1)]
    entries = [_entry(d, key="crunch", name="卷腹", log_type="bodyweight_reps", weight=0, reps=12 + i, bw=85 - 2 * i,
                      primary=("abs",), secondary=()) for i, d in enumerate(days)]
    history = pg.history_by_movement(entries)
    rec, sessions = history["crunch"]
    row = pg.movement_progress(rec, sessions, days[0], END, P)
    assert row.unit == "次" and row.status == "progress" and row.latest == 15
    prs = pg.find_prs(history)
    assert {p.kind for p in prs} == {"reps"} and prs[-1].unit == "次"


def test_prs_and_progress_status():
    days = [END - timedelta(days=7 * i) for i in range(7, -1, -1)]      # 8 周，每周一次
    entries = [_entry(d, weight=60 + 2.5 * i) for i, d in enumerate(days)]
    history = pg.history_by_movement(entries)
    prs = pg.find_prs(history)
    assert {p.kind for p in prs} == {"e1rm", "weight", "volume"} and len(prs) == 7 * 3   # 第一次不算
    rec, sessions = history["bench"]
    row = pg.movement_progress(rec, sessions, days[0], END, P)
    assert row.status == "progress" and row.change_pct > 25 and row.per_week_pct > 0 and len(row.series) == 8


def test_plateau_and_regress():
    days = [END - timedelta(days=7 * i) for i in range(7, -1, -1)]
    flat = [_entry(d, weight=70 if i < 3 else 72.5) for i, d in enumerate(days)]     # 前 3 周涨，之后不变
    rec, sessions = pg.history_by_movement(flat)["bench"]
    assert pg.movement_progress(rec, sessions, days[0], END, P).status == "plateau"
    drop = [_entry(d, weight=80) for d in days[:6]] + [_entry(d, weight=70) for d in days[6:]]
    rec, sessions = pg.history_by_movement(drop)["bench"]
    row = pg.movement_progress(rec, sessions, days[0], END, P)
    assert row.status == "regress" and row.change_pct < 0
    assert row.ref_best is not None and row.recent_avg is not None
    rec, sessions = pg.history_by_movement([_entry(END)])["bench"]
    assert pg.movement_progress(rec, sessions, days[0], END, P).status == "few"


def test_regress_rules_and_flag_text():
    start = date(2026, 9, 21)
    end = date(2026, 11, 15)

    # 1. 「…60、60、53.3、60」（最近一次回到参考最好）→ 不是下降
    rebounded = [
        _entry(date(2026, 10, 31), key="row", name="坐姿绳索划船", weight=45, reps=10),
        _entry(date(2026, 11, 4), key="row", name="坐姿绳索划船", weight=45, reps=10),
        _entry(date(2026, 11, 8), key="row", name="坐姿绳索划船", weight=40, reps=10),
        _entry(date(2026, 11, 12), key="row", name="坐姿绳索划船", weight=45, reps=10),
    ]
    rec, sessions = pg.history_by_movement(rebounded)["row"]
    r1 = pg.movement_progress(rec, sessions, start, end, P)
    assert r1.status != "regress" and r1.ref_best is None and r1.recent_avg is None

    # 2. 「15、12、12、12、12、12」（一次高点在倒数第 2 次 28 天之前，之后一直持平）→ 不是下降，是停滞
    stale_high = [
        _entry(date(2026, 10, 6), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=15, primary=("abs",), secondary=()),
        _entry(date(2026, 10, 14), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=12, primary=("abs",), secondary=()),
        _entry(date(2026, 10, 21), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=12, primary=("abs",), secondary=()),
        _entry(date(2026, 10, 28), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=12, primary=("abs",), secondary=()),
        _entry(date(2026, 11, 4), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=12, primary=("abs",), secondary=()),
        _entry(date(2026, 11, 11), key="crunch", name="仰卧卷腹", log_type="bodyweight_reps", weight=0, reps=12, primary=("abs",), secondary=()),
    ]
    rec, sessions = pg.history_by_movement(stale_high)["crunch"]
    r2 = pg.movement_progress(rec, sessions, start, end, P)
    assert r2.status == "plateau" and r2.ref_best is None and r2.recent_avg is None

    # 3. 「60、60、60、53.3、53.3」→ 下降，flag 文案含空格与三个数，且可 JSON 序列化
    real_drop = [
        _entry(date(2026, 10, 20), key="row", name="坐姿绳索划船", weight=45, reps=10),
        _entry(date(2026, 10, 25), key="row", name="坐姿绳索划船", weight=45, reps=10),
        _entry(date(2026, 10, 30), key="row", name="坐姿绳索划船", weight=45, reps=10),
        _entry(date(2026, 11, 5), key="row", name="坐姿绳索划船", weight=40, reps=10),
        _entry(date(2026, 11, 10), key="row", name="坐姿绳索划船", weight=40, reps=10),
    ]
    rec, sessions = pg.history_by_movement(real_drop)["row"]
    r3 = pg.movement_progress(rec, sessions, start, end, P)
    assert r3.status == "regress" and r3.recent_avg == 53.3 and r3.latest == 53.3 and r3.ref_best == 60.0
    serialized = json.loads(json.dumps(pg.to_dict(r3), default=str))
    assert serialized["ref_best"] == 60.0 and serialized["recent_avg"] == 53.3
    flags = pg.build_flags(progress=[r3], muscles=[], load=None, bal={}, recovery={}, params=P)
    reg_flag = next(f for f in flags if f.title == "坐姿绳索划船力量下降")
    assert reg_flag.detail == "估算 1RM 最近 2 次平均 53.3 kg（最近一次 53.3 kg），之前 4 周最好 60 kg。"

    # 自重动作下降文案（中文之间不多加空格）
    bw_drop = [
        _entry(date(2026, 10, 25), key="pullup", name="引体向上", log_type="bodyweight_reps", weight=0, reps=15, primary=("lats",), secondary=()),
        _entry(date(2026, 11, 5), key="pullup", name="引体向上", log_type="bodyweight_reps", weight=0, reps=10, primary=("lats",), secondary=()),
        _entry(date(2026, 11, 10), key="pullup", name="引体向上", log_type="bodyweight_reps", weight=0, reps=10, primary=("lats",), secondary=()),
    ]
    rec, sessions = pg.history_by_movement(bw_drop)["pullup"]
    r_bw = pg.movement_progress(rec, sessions, start, end, P)
    assert r_bw.status == "regress" and r_bw.recent_avg == 10.0 and r_bw.ref_best == 15.0
    bw_flag = next(f for f in pg.build_flags(progress=[r_bw], muscles=[], load=None, bal={}, recovery={}, params=P)
                   if f.title == "引体向上力量下降")
    assert bw_flag.detail == "单组最多次数最近 2 次平均 10 次（最近一次 10 次），之前 4 周最好 15 次。"

    # 4. 倒数第 2 次之前 28 天内没有记录 → 不判下降
    no_recent_ref = [
        _entry(date(2026, 9, 25), key="bench", name="卧推", weight=60, reps=10),
        _entry(date(2026, 11, 5), key="bench", name="卧推", weight=45, reps=10),
        _entry(date(2026, 11, 10), key="bench", name="卧推", weight=45, reps=10),
    ]
    rec, sessions = pg.history_by_movement(no_recent_ref)["bench"]
    r4 = pg.movement_progress(rec, sessions, start, end, P)
    assert r4.status != "regress" and r4.ref_best is None and r4.recent_avg is None


def test_weekly_muscles_and_spike():
    weeks = pg.week_starts(END, 8)
    assert weeks[-1] == date(2026, 11, 9) and len(weeks) == 8
    # 之前 6 周每周 4 组，最近两周（14 天）每周 12 组：真的连续两周加量 → 报骤增
    entries = [_entry(END - timedelta(days=7 * i), sets=4) for i in range(2, 8)]
    entries += [_entry(END - timedelta(days=7), sets=12), _entry(END, sets=12)]
    rows = {m.muscle: m for m in pg.weekly_muscles(entries, weeks, END, P)}
    chest = rows["chest"]
    assert chest.weeks[-1] == 12 and chest.average == pytest.approx((4 * 6 + 12 * 2) / 8)
    assert rows["triceps"].weeks[-1] == 6                                  # 次要肌群 0.5 组
    assert chest.recent_weekly == 12 and chest.prior_weekly == 4
    assert rows["lats"].status == "none" and rows["forearms"].low == 5     # 小肌群参考区间减半
    flags = pg.build_flags(progress=[], muscles=list(rows.values()), load=None, bal={}, recovery={}, params=P)
    spike = next(f for f in flags if f.title == "胸组数骤增")
    assert "最近 14 天平均每周 12 组，之前 4 周平均每周 4 组。" == spike.detail


def test_rotation_split_no_false_spike():
    """胸 / 背 / 腿隔天轮换（每 6 天循环一次）：某 7 天内落进 2 次胸，旧 7 天窗口误报，新 14 天窗口不报。"""
    end = date(2026, 11, 15)
    weeks = pg.week_starts(end, 8)
    # 从 end-54 开始每 2 天一练：0=胸, 1=背, 2=腿 → end-6 与 end 都是胸（最近 7 天有 2 次胸 = 20 组）
    entries = []
    start = end - timedelta(days=54)
    day = start
    idx = 0
    while day <= end:
        part = idx % 3
        if part == 0:
            entries.append(_entry(day, key="bench", name="卧推", sets=10, primary=("chest",), secondary=()))
        elif part == 1:
            entries.append(_entry(day, key="row", name="划船", sets=10, primary=("lats",), secondary=()))
        else:
            entries.append(_entry(day, key="squat", name="深蹲", sets=10, primary=("quads",), secondary=()))
        day += timedelta(days=2)
        idx += 1

    # 旧逻辑验证：最近 7 天胸有 20 组，之前 4 周（end-34 ~ end-7）胸有 40 组（周均 10 组），20 > 10 * 1.5 且差 >= 4 → 旧逻辑会报
    old_last7 = pg.muscle_sets(entries, end - timedelta(days=6), end)["chest"]
    old_prior = pg.muscle_sets(entries, end - timedelta(days=34), end - timedelta(days=7))["chest"] / 4
    assert old_last7 == 20 and old_prior == 10
    assert old_last7 - old_prior >= 4 and old_last7 > old_prior * (1 + P.spike_pct / 100)

    # 新逻辑：最近 14 天（end-13~end）3 次胸 = 周均 15 组，之前 4 周（end-41~end-14）4 次胸 = 周均 10 组，
    # 增幅 50% 未超过严格 >50% 阈值 → 不报骤增
    muscles = pg.weekly_muscles(entries, weeks, end, P)
    chest = next(m for m in muscles if m.muscle == "chest")
    assert chest.recent_weekly == 15.0 and chest.prior_weekly == 10.0
    flags = pg.build_flags(progress=[], muscles=muscles, load=None, bal={}, recovery={}, params=P)
    assert not any("组数骤增" in f.title for f in flags)


def test_spike_prior_window_valid_days():
    """开始按组记录不满 14 天或之前 4 周有效天数不足 14 天时不报；部分有效天数按有效天数折算。"""
    end = date(2026, 10, 31)
    weeks = pg.week_starts(end, 8)

    # 1. 开始记录至今不满 14 天：prior_weekly 为 None，不报骤增
    short_entries = [_entry(end - timedelta(days=10), sets=4), _entry(end - timedelta(days=2), sets=20)]
    short_muscles = pg.weekly_muscles(short_entries, weeks, end, P)
    short_chest = next(m for m in short_muscles if m.muscle == "chest")
    assert short_chest.prior_weekly is None
    flags = pg.build_flags(progress=[], muscles=short_muscles, load=None, bal={}, recovery={}, params=P)
    assert not any("组数骤增" in f.title for f in flags)

    # 2. 之前 4 周（09-20 ~ 10-17）中，从 10-05 才开始记录（有效天数 13 天 < 14 天）：不做骤增判断
    just_under = [_entry(date(2026, 10, 5), sets=6), _entry(date(2026, 10, 20), sets=16), _entry(date(2026, 10, 27), sets=16)]
    under_muscles = pg.weekly_muscles(just_under, weeks, end, P)
    assert next(m for m in under_muscles if m.muscle == "chest").prior_weekly is None

    # 3. 从 10-01 开始记录：之前 4 周（09-20 ~ 10-17）有效天数为 17 天，组数 24 → 24 / 17 * 7 ≈ 9.9
    partial = [
        _entry(date(2026, 10, 1), sets=8),
        _entry(date(2026, 10, 8), sets=8),
        _entry(date(2026, 10, 15), sets=8),
        _entry(date(2026, 10, 22), sets=10),
        _entry(date(2026, 10, 29), sets=10),
    ]
    partial_muscles = pg.weekly_muscles(partial, weeks, end, P)
    chest = next(m for m in partial_muscles if m.muscle == "chest")
    assert chest.recent_weekly == 10.0
    assert chest.prior_weekly == round(24 / 17 * 7, 1)
    flags = pg.build_flags(progress=[], muscles=partial_muscles, load=None, bal={}, recovery={}, params=P)
    assert not any("组数骤增" in f.title for f in flags)


def test_acwr_and_balance():
    assert pg.acwr([_entry(END)], END) is None                             # 历史不足 3 周
    entries = [_entry(END - timedelta(days=7 * i), weight=50, reps=10, sets=4) for i in range(4)]
    load = pg.acwr(entries, END)
    assert load["ratio"] == 1.0 and load["acute_kg"] == 2000
    entries.append(_entry(END - timedelta(days=1), weight=50, reps=10, sets=8))
    assert pg.acwr(entries, END)["ratio"] > 1.5
    mix = [_entry(END, sets=10), _entry(END, key="row", primary=("upper_back", "lats"), sets=5),
           _entry(END, key="sq", primary=("quads",), sets=6), _entry(END, key="curl", primary=("hamstrings",), sets=2)]
    bal = pg.balance(mix, END, END, pg.muscle_sets(mix, END, END))
    assert bal["pull_push_ratio"] == 0.5 and bal["ham_quad_ratio"] == pytest.approx(0.33, abs=0.01)
    flags = pg.build_flags(progress=[], muscles=[], load=None, bal=bal, recovery={}, params=P)
    assert {f.title for f in flags} == {"拉的组数偏少", "腘绳肌练得偏少"}


def test_acwr_verdict():
    assert pg.acwr_verdict(0.69, 1.5) == "低于 0.8：负荷比平时少（减量、休息或伤病期间常见）"
    assert pg.acwr_verdict(0.99, 1.5) == "0.8–1.3：稳妥区间"
    assert pg.acwr_verdict(1.3, 1.5) == "0.8–1.3：稳妥区间"
    assert pg.acwr_verdict(1.4, 1.5) == "1.3–1.5：偏高，接近警戒线"
    assert pg.acwr_verdict(1.6, 1.5) == "高于 1.5：负荷骤增"
    assert pg.acwr_verdict(1.25, 1.2) == "高于 1.2：负荷骤增"


def test_recovery_issues():
    issues = pg.recovery_issues(avg_balance=-900, protein_per_kg=1.2, loss_pct_per_week=1.3, params=P)
    assert [i["title"] for i in issues] == ["热量缺口偏大", "蛋白质偏少", "减重偏快"]
    assert pg.recovery_issues(avg_balance=-400, protein_per_kg=2.0, loss_pct_per_week=0.6, params=P) == []
    assert pg.parse_muscles("chest,foo, ,triceps,chest") == ("chest", "triceps")


def test_idle_status_rules():
    """任务 021：近期没做状态只作用于停滞和下降，按中位间隔 × 2 与 7 天下限判断。"""
    start = date(2026, 9, 28)
    end = date(2026, 11, 22)

    # 1. 中位间隔 4 天、最近一次 11-10（距 end 12 天 > max(8, 7)）的停滞动作 → idle
    lat_days = [date(2026, 10, 25), date(2026, 10, 29), date(2026, 11, 2), date(2026, 11, 6), date(2026, 11, 10)]
    lat = [_entry(d, key="lat", name="哑铃侧平举", weight=10, reps=12) for d in lat_days]
    rec, sessions = pg.history_by_movement(lat)["lat"]
    r_idle = pg.movement_progress(rec, sessions, start, end, P)
    assert r_idle.status == "idle" and r_idle.status_label == "近期没做"

    # 同样的停滞动作，距 end 5 天（11-15）→ 仍是停滞
    r_still_plateau = pg.movement_progress(rec, sessions, start, date(2026, 11, 15), P)
    assert r_still_plateau.status == "plateau"

    # 2. 下降动作：中位间隔 4 天，距 end 12 天 → idle（且清掉下降参考）；距 end 5 天 → 仍是 regress
    drop_days = [date(2026, 10, 25), date(2026, 10, 29), date(2026, 11, 2), date(2026, 11, 6), date(2026, 11, 10)]
    drop_weights = [25, 25, 25, 20, 20]
    drop = [_entry(d, key="press", name="坐姿哑铃推举", weight=w, reps=12) for d, w in zip(drop_days, drop_weights)]
    rec, sessions = pg.history_by_movement(drop)["press"]
    r_drop_idle = pg.movement_progress(rec, sessions, start, end, P)
    assert r_drop_idle.status == "idle" and r_drop_idle.ref_best is None and r_drop_idle.ref_top_set is None
    r_drop_reg = pg.movement_progress(rec, sessions, start, date(2026, 11, 15), P)
    assert r_drop_reg.status == "regress"

    # 3. 进步动作距 end 12 天 → 仍是进步（不改成 idle）
    prog_days = [date(2026, 10, 25), date(2026, 10, 29), date(2026, 11, 2), date(2026, 11, 6), date(2026, 11, 10)]
    prog = [_entry(d, key="squat", name="深蹲", weight=60 + 5 * i, reps=10) for i, d in enumerate(prog_days)]
    rec, sessions = pg.history_by_movement(prog)["squat"]
    assert pg.movement_progress(rec, sessions, start, end, P).status == "progress"

    # 4. 只有 2 次训练（1 个间隔）时按这个间隔算；无间隔按 med=7（阈值 14 天）算
    assert pg._is_idle([date(2026, 11, 1), date(2026, 11, 6)], date(2026, 11, 16)) is False   # 间隔 5 天，距 10 天 <= 10
    assert pg._is_idle([date(2026, 11, 1), date(2026, 11, 6)], date(2026, 11, 17)) is True    # 距 11 天 > 10
    assert pg._is_idle([date(2026, 11, 10)], date(2026, 11, 24)) is False                     # med=7，距 14 天 <= 14
    assert pg._is_idle([date(2026, 11, 10)], date(2026, 11, 25)) is True                      # 距 15 天 > 14

    # 5. max(..., 7) 下限生效：中位间隔 2 天，距 end 6 天 → 不是 idle；距 end 8 天 → idle
    freq_days = [date(2026, 11, 2), date(2026, 11, 4), date(2026, 11, 6), date(2026, 11, 8)]
    freq = [_entry(d, key="curl", name="弯举", weight=15, reps=10) for d in freq_days]
    rec, sessions = pg.history_by_movement(freq)["curl"]
    assert pg.movement_progress(rec, sessions, start, date(2026, 11, 14), P).status == "plateau"   # 距 6 天 <= 7
    assert pg.movement_progress(rec, sessions, start, date(2026, 11, 16), P).status == "idle"      # 距 8 天 > 7


def test_best_ref_top_set_and_flag_detail_sets():
    """任务 021：best_top_set / ref_top_set 取值正确，detail_sets 文案、停滞排除 idle、idle 提示文案。"""
    start = date(2026, 9, 28)
    end = date(2026, 11, 22)

    # 下降动作：10-05 窗口内最高 30kg×12（早于倒数第 2 次 28 天之外），10-21 是 28 天内最高 25kg×12，最近两次 20kg×12
    crunch = [
        _entry(date(2026, 10, 5), key="crunch", name="坐姿器械卷腹", weight=30, reps=12),
        _entry(date(2026, 10, 21), key="crunch", name="坐姿器械卷腹", weight=25, reps=12),
        _entry(date(2026, 11, 13), key="crunch", name="坐姿器械卷腹", weight=20, reps=12),
        _entry(date(2026, 11, 17), key="crunch", name="坐姿器械卷腹", weight=20, reps=12),
    ]
    rec, sessions = pg.history_by_movement(crunch)["crunch"]
    r_reg = pg.movement_progress(rec, sessions, start, end, P)
    assert r_reg.status == "regress"
    assert r_reg.best_top_set == "30kg×12" and r_reg.best_day == date(2026, 10, 5)
    assert r_reg.ref_top_set == "25kg×12" and r_reg.ref_day == date(2026, 10, 21)

    # 停滞动作（近期有练）
    plat_days = [date(2026, 11, 1), date(2026, 11, 8), date(2026, 11, 15), date(2026, 11, 20)]
    plat = [_entry(d, key="leg", name="腿举", weight=100, reps=10) for d in plat_days]
    rec_p, ses_p = pg.history_by_movement(plat)["leg"]
    r_plat = pg.movement_progress(rec_p, ses_p, start, end, P)
    assert r_plat.status == "plateau" and r_plat.ref_top_set is None and r_plat.ref_day is None

    # 两个 idle 动作
    idle1_days = [date(2026, 10, 29), date(2026, 11, 2), date(2026, 11, 6), date(2026, 11, 10)]
    idle1 = [_entry(d, key="lat", name="哑铃侧平举", weight=10, reps=12) for d in idle1_days]
    idle2 = [_entry(d, key="tri", name="绳索过顶臂屈伸", weight=20, reps=12) for d in idle1_days]
    r_idle1 = pg.movement_progress(*pg.history_by_movement(idle1)["lat"], start, end, P)
    r_idle2 = pg.movement_progress(*pg.history_by_movement(idle2)["tri"], start, end, P)
    assert r_idle1.status == "idle" and r_idle2.status == "idle"

    flags = pg.build_flags(progress=[r_reg, r_plat, r_idle1, r_idle2], muscles=[], load=None, bal={}, recovery={}, params=P)
    reg_flag = next(f for f in flags if f.title == "坐姿器械卷腹力量下降")
    assert reg_flag.category == "下降"
    assert reg_flag.detail_sets == f"最近一次 {md_text(date(2026, 11, 17))} 20kg×12，之前 4 周最好 {md_text(date(2026, 10, 21))} 25kg×12（按估算 1RM 比较）。"
    assert "估算 1RM 最近 2 次平均" in reg_flag.detail

    plat_flag = next(f for f in flags if f.title == "1 个动作停滞")
    assert plat_flag.category == "停滞"
    assert "腿举" in plat_flag.detail
    assert "哑铃侧平举" not in plat_flag.detail and "绳索过顶臂屈伸" not in plat_flag.detail

    idle_flag = next(f for f in flags if f.title == "2 个动作近期没练")
    assert idle_flag.category == "近期没做"
    assert idle_flag.level == "info"
    assert idle_flag.detail == "哑铃侧平举、绳索过顶臂屈伸：超过平时训练间隔的两倍没有练。"
