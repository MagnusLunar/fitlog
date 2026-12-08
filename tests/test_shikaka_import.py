"""食卡卡导入：解析、换算、去重、消耗重算、与 openGym 训练的重叠、体重和围度不覆盖、撤销。"""

from datetime import date

import openpyxl
import pytest
from sqlalchemy import select

FOOD_HEADER = ["日期", "星期", "餐次", "食物", "份量", "单位", "热量(kcal)", "蛋白质(g/100g)",
               "碳水(g/100g)", "脂肪(g/100g)", "记录时间", "记录ID", "备注"]
SPORT_HEADER = ["日期", "时间", "项目", "时长/份量", "单位", "消耗(kcal)", "记录ID"]
BODY_HEADER = ["指标", "日期", "数值", "单位", "时间", "来源"]

FOODS = [
    ["2031-03-01", "周六", "午餐", "测试豆浆", 300, "毫升", 81, 3, 1.4, 1, "12:03", 9000001, None],
    ["2031-03-01", "周六", "夜宵", "测试橘子", 60, "克可食部分", 26.4, 0.8, 13.3, 0.3, "21:00", 9000002, None],
    ["2031-03-02", "周日", "早餐", "测试豆浆", 200, "毫升", 82, 2.78, 3, 1.96, "08:00", 9000003, None],
    ["2031-03-02", "周日", "上午加餐", "测试豆浆", 100, "毫升", 27, 3, 1.4, 1, "10:00", 9000004, None],
    ["2031-03-02", "周日", "晚餐", "测试怪单位", 1, "个", 80, 1, 1, 1, "19:00", 9000005, None],
]
SPORTS = [
    ["2031-03-01", "17:02", "力量训练（撸铁健身）", 30, "分钟", 175, 9100001],
    ["2031-03-01", "17:40", "徒步、快走", 14, "分钟", 89.83, 9100002],
    ["2031-03-02", "18:00", "力量训练（撸铁健身）", 36, "分钟", 210, 9100003],
    ["2031-03-02", "19:00", "测试怪运动", 20, "分钟", 100, 9100004],
    ["2031-03-02", "20:00", "走路", 3, "公里", 150, 9100005],
]
BODY = [
    ["体重", "2031-03-01", 89.1, "kg", "10:09", None],
    ["腰围", "2031-03-01", 92, "cm", "09:33", None],
    ["体重", "2031-03-02", 88.4, "kg", "08:37", None],
    ["臀围", "2031-03-02", 98.5, "cm", "08:40", None],
    ["体脂率", "2031-03-02", 22, "%", "08:41", None],
]


def _write(path, foods=FOODS, sports=SPORTS, body=BODY):
    wb = openpyxl.Workbook()
    for index, (title, header, rows) in enumerate([
            ("饮食明细", FOOD_HEADER, foods), ("运动记录", SPORT_HEADER, sports), ("身体数据", BODY_HEADER, body)]):
        ws = wb.active if index == 0 else wb.create_sheet()
        ws.title = title
        ws.append(header)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return path


@pytest.fixture()
def db(app):
    from app.db import new_session, run_migrations

    run_migrations()
    session = new_session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture()
def xlsx(tmp_path):
    return _write(tmp_path / "shikaka.xlsx")


def _cleanup(db):
    from app.models import Exercise, Measurement, Weight
    from app.services import shikaka_import as si

    si.rollback(db, apply=True)
    for row in db.scalars(select(Measurement).where(Measurement.local_date >= date(2031, 3, 1))):
        db.delete(row)
    for day in (date(2031, 3, 1), date(2031, 3, 2)):
        row = db.get(Weight, day)
        if row is not None:
            db.delete(row)
    for row in db.scalars(select(Exercise).where(Exercise.opengym_workout_id == "w_shikaka_test")):
        db.delete(row)
    db.commit()


def test_parse_converts_units_meals_and_per100(xlsx):
    from app.services import shikaka_import as si

    data = si.parse_xlsx(xlsx)
    assert len(data.foods) == 4 and len(data.sports) == 3
    first = data.foods[0]
    assert (first.ref, first.meal, first.grams) == ("shikaka:9000001", "lunch", 300)
    assert first.per100.kcal == pytest.approx(27.0)          # 81 kcal ÷ 300 × 100
    assert (first.per100.protein, first.per100.carbs, first.per100.fat) == (3, 1.4, 1)
    assert [f.meal for f in data.foods] == ["lunch", "night", "breakfast", "snack_am"]
    assert data.weights == {date(2031, 3, 1): 89.1, date(2031, 3, 2): 88.4}
    assert data.measurements == {(date(2031, 3, 1), "waist"): 92, (date(2031, 3, 2), "hip"): 98.5}
    assert data.other_body_rows == 1                         # 体脂率：不认识的指标
    assert [s.activity_key for s in data.sports] == ["strength", "walk_brisk", "strength"]
    assert len(data.problems) == 3                           # 怪单位的食物、怪运动、没有分钟数的运动
    assert any("个" in p for p in data.problems) and any("测试怪运动" in p for p in data.problems)


def test_parse_rejects_wrong_file(tmp_path):
    from app.services import shikaka_import as si

    wb = openpyxl.Workbook()
    wb.save(tmp_path / "other.xlsx")
    with pytest.raises(si.ShikakaImportError):
        si.parse_xlsx(tmp_path / "other.xlsx")
    with pytest.raises(si.ShikakaImportError):
        si.parse_xlsx(tmp_path / "missing.xlsx")


def test_dry_run_writes_nothing(db, xlsx):
    from app.models import Exercise, Food, MealEntry
    from app.services import shikaka_import as si

    report = si.run_import(db, si.parse_xlsx(xlsx), apply=False)
    assert (report.entries_new, report.sports_new, len(report.weights_new)) == (4, 3, 2)
    assert db.scalars(select(MealEntry).where(MealEntry.external_ref.like("shikaka:%"))).first() is None
    assert db.scalars(select(Exercise).where(Exercise.external_ref.like("shikaka:%"))).first() is None
    assert db.scalars(select(Food).where(Food.name == "测试豆浆")).first() is None


def test_import_is_exact_and_idempotent(db, xlsx):
    from app.models import Exercise, Food, MealEntry
    from app.services import diary, shikaka_import as si

    try:
        report = si.run_import(db, si.parse_xlsx(xlsx), apply=True)
        assert report.entries_new == 4 and sorted(report.foods_new) == ["测试橘子", "测试豆浆"]
        assert report.foods_varying == ["测试豆浆"]
        assert report.kcal_total == pytest.approx(81 + 26.4 + 82 + 27)

        # 每天的合计与表里的热量逐条相加一致
        totals = diary.day_totals(db, date(2031, 3, 1), date(2031, 3, 2))
        assert totals[date(2031, 3, 1)].kcal == pytest.approx(81 + 26.4)
        assert totals[date(2031, 3, 2)].kcal == pytest.approx(82 + 27)
        assert totals[date(2031, 3, 1)].protein == pytest.approx(3 * 3 + 0.8 * 0.6)

        # 食物库取最常用的一组数值（27 kcal 出现 2 次），每条记录保留自己的数值
        food = db.scalars(select(Food).where(Food.name == "测试豆浆")).one()
        assert food.kcal == pytest.approx(27.0) and food.use_count == 3 and "毫升" in food.note
        other = db.scalars(select(MealEntry).where(MealEntry.external_ref == "shikaka:9000003")).one()
        assert other.kcal == pytest.approx(41.0) and other.food_id == food.id

        # 运动消耗不用食卡卡的 89.83，而是 MET 4.3 × 当天体重 89.1 kg × 14 分钟
        walk = db.scalars(select(Exercise).where(Exercise.external_ref == "shikaka:9100002")).one()
        assert walk.kcal == pytest.approx(4.3 * 89.1 * 14 / 60)
        assert walk.kcal_net == pytest.approx(3.3 * 89.1 * 14 / 60)
        assert (walk.duration_min, walk.source, walk.is_estimate, walk.weight_kg_used) == (14, "manual", True, 89.1)
        assert walk.breakdown["manual"] == {"met": 4.3, "minutes": 14, "weight_kg": 89.1}
        assert report.sports_kcal == pytest.approx((5.0 * 89.1 * 30 + 4.3 * 89.1 * 14 + 5.0 * 88.4 * 36) / 60)
        assert report.sports_their_kcal == pytest.approx(175 + 89.83 + 210)

        from app.models import Measurement
        assert db.get(Measurement, (date(2031, 3, 1), "waist")).value_cm == 92
        assert len(report.measurements_new) == 2

        again = si.run_import(db, si.parse_xlsx(xlsx), apply=True)
        assert (again.entries_new, again.entries_existing) == (0, 4)
        assert (again.sports_new, again.sports_existing) == (0, 3)
        assert again.weights_new == [] and again.foods_new == [] and again.measurements_new == []
        assert len(list(db.scalars(select(MealEntry).where(MealEntry.external_ref.like("shikaka:%"))))) == 4
    finally:
        _cleanup(db)


def test_existing_food_and_weight_are_not_changed(db, xlsx):
    from app.core.nutrition import Nutrition
    from app.models import Food, MealEntry, Weight
    from app.models import Measurement
    from app.services import foods, measurement, shikaka_import as si, weight

    try:
        mine = foods.create_food(db, foods.FoodData(
            name="测试橘子", state="na", per100=Nutrition(kcal=50, protein=1, fat=0, carbs=12)))
        weight.set_weight(db, date(2031, 3, 1), 90.0, "manual")
        measurement.set_value(db, date(2031, 3, 1), "waist", 91.0)

        report = si.run_import(db, si.parse_xlsx(xlsx), apply=True)
        assert report.foods_reused == ["测试橘子"] and report.foods_new == ["测试豆浆"]
        db.refresh(mine)
        assert mine.kcal == 50                                   # 食物库里已有的不改
        entry = db.scalars(select(MealEntry).where(MealEntry.external_ref == "shikaka:9000002")).one()
        assert entry.food_id == mine.id and entry.kcal == pytest.approx(44.0)   # 记录用食卡卡当时的数值

        assert db.get(Weight, date(2031, 3, 1)).weight_kg == 90.0   # 已有体重不覆盖
        assert db.get(Weight, date(2031, 3, 2)).weight_kg == 88.4
        assert len(report.weights_new) == 1 and len(report.weights_kept) == 1
        assert db.get(Measurement, (date(2031, 3, 1), "waist")).value_cm == 91.0   # 已有围度不覆盖
        assert len(report.measurements_new) == 1 and len(report.measurements_kept) == 1
    finally:
        _cleanup(db)
        food = db.scalars(select(Food).where(Food.name == "测试橘子")).first()
        if food is not None:
            db.delete(food)
            db.commit()


def test_strength_on_opengym_days_is_skipped(db, xlsx):
    from app.models import Exercise
    from app.services import shikaka_import as si

    try:
        # 历史导入的 openGym 训练
        db.add(Exercise(local_date=date(2031, 3, 1), source="opengym", origin="sync",
                        opengym_workout_id="w_shikaka_test", name="腿部", duration_min=40, kcal=200.0))
        db.commit()

        report = si.run_import(db, si.parse_xlsx(xlsx), apply=True)
        assert report.sports_new == 2 and len(report.sports_skipped_overlap) == 1
        assert "2031-03-01" in report.sports_skipped_overlap[0]
        refs = set(db.scalars(select(Exercise.external_ref).where(Exercise.external_ref.like("shikaka:%"))))
        assert refs == {"shikaka:9100002", "shikaka:9100003"}     # 3 月 2 日没有 openGym 训练，力量照常导入
        kept = db.scalars(select(Exercise).where(Exercise.opengym_workout_id == "w_shikaka_test")).one()
        assert kept.kcal == 200.0                                  # 历史训练的消耗不再重算

        keep = si.run_import(db, si.parse_xlsx(xlsx), apply=True, keep_overlapping_strength=True)
        assert keep.sports_new == 1
    finally:
        _cleanup(db)


def test_rollback_removes_imported_rows_only(db, xlsx):
    from app.models import Food, MealEntry
    from app.services import diary, shikaka_import as si

    try:
        si.run_import(db, si.parse_xlsx(xlsx), apply=True)
        # 之后手动用了一次导入时新建的食物：撤销时这个食物和这条记录都要留下
        soy = db.scalars(select(Food).where(Food.name == "测试豆浆")).one()
        manual = diary.add_entry(db, date(2031, 3, 3), "lunch", soy, 100)

        preview = si.rollback(db, apply=False)
        assert (preview.entries, preview.exercises) == (4, 3)
        assert len(list(db.scalars(select(MealEntry).where(MealEntry.external_ref.like("shikaka:%"))))) == 4

        done = si.rollback(db, apply=True)
        assert (done.entries, done.exercises, done.foods) == (4, 3, 1)   # 只删掉没人用的「测试橘子」
        assert db.scalars(select(MealEntry).where(MealEntry.external_ref.like("shikaka:%"))).first() is None
        assert db.get(MealEntry, manual.id) is not None
        assert db.scalars(select(Food).where(Food.name == "测试豆浆")).first() is not None
        assert db.scalars(select(Food).where(Food.name == "测试橘子")).first() is None
    finally:
        for entry in db.scalars(select(MealEntry).where(MealEntry.local_date == date(2031, 3, 3))):
            db.delete(entry)
        db.commit()
        _cleanup(db)
        for food in db.scalars(select(Food).where(Food.name.in_(["测试豆浆", "测试橘子"]))):
            db.delete(food)
        db.commit()


def test_sport_before_first_weight_uses_earliest_later_weight(db, tmp_path):
    from app.models import Exercise, Weight
    from app.services import shikaka_import as si

    # 1990 年：早于其他测试留下的任何体重记录
    path = _write(tmp_path / "early.xlsx", foods=[],
                  body=[["体重", "1990-01-05", 89.1, "kg", "10:00", None]],
                  sports=[["1990-01-01", "18:00", "骑行", 60, "分钟", 300, 9100010]])
    try:
        si.run_import(db, si.parse_xlsx(path), apply=True)
        ride = db.scalars(select(Exercise).where(Exercise.external_ref == "shikaka:9100010")).one()
        assert ride.weight_kg_used == 89.1                      # 之前没有体重 → 用之后最早的一次
        assert ride.kcal == pytest.approx(4.0 * 89.1)
    finally:
        _cleanup(db)
        row = db.get(Weight, date(1990, 1, 5))
        if row is not None:
            db.delete(row)
            db.commit()


def test_core_on_workout_core_days_is_skipped_and_deleted(db, tmp_path):
    from app.models import Exercise, WorkoutEntry
    from app.services import shikaka_import as si

    sports = [
        ["2031-03-01", "17:02", "核心训练（腹部、腰背）", 15, "分钟", 80, 9100011],   # 当天训练含核心动作：重复
        ["2031-03-02", "17:02", "核心训练（腹部、腰背）", 20, "分钟", 100, 9100012],  # 当天训练没有核心动作：保留
    ]
    path = _write(tmp_path / "core.xlsx", sports=sports)
    workouts = []
    try:
        for day, intensity in ((date(2031, 3, 1), "core"), (date(2031, 3, 2), "major")):
            w = Exercise(local_date=day, source="workout", origin="", activity_key="", name="腿部训练",
                         duration_min=60, kcal=400.0, opengym_workout_id=f"w_shikaka_core_{day.day}")
            w.entries.append(WorkoutEntry(movement_name="动作", log_type="weight_reps", intensity=intensity))
            db.add(w)
            workouts.append(w)
        db.commit()
        assert si.workout_core_days(db) >= {date(2031, 3, 1)}
        assert date(2031, 3, 2) not in si.workout_core_days(db)

        # 导入：3 月 1 日的核心训练跳过
        report = si.run_import(db, si.parse_xlsx(path), apply=True)
        assert report.sports_new == 1 and len(report.sports_skipped_core) == 1
        assert "2031-03-01" in report.sports_skipped_core[0]

        # 已经导入了的（旧数据）：用 --keep-overlapping-strength 补进来，再用清理脚本的逻辑删掉
        si.run_import(db, si.parse_xlsx(path), apply=True, keep_overlapping_strength=True)
        dupes = si.duplicate_core(db)
        assert [r.external_ref for r in dupes] == ["shikaka:9100011"]
        assert [r.external_ref for r in si.delete_duplicate_core(db)] == ["shikaka:9100011"]   # 预览不删
        assert len(si.duplicate_core(db)) == 1
        si.delete_duplicate_core(db, apply=True)
        assert si.duplicate_core(db) == []
        refs = set(db.scalars(select(Exercise.external_ref).where(Exercise.external_ref.like("shikaka:91000%"))))
        assert refs == {"shikaka:9100012"}
        assert db.get(Exercise, workouts[0].id) is not None                 # 训练本身不动
    finally:
        db.rollback()
        _cleanup(db)
        for row in db.scalars(select(Exercise).where(Exercise.opengym_workout_id.like("w_shikaka_core_%"))):
            db.delete(row)
        db.commit()
