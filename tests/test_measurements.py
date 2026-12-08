"""新增的餐次、围度记录与导出、删除某天录入的饮食记录。"""

from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select

from app.timeutil import md_text


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_six_meals_in_order(client):
    from app.services.diary import MEALS

    assert [label for _, label in MEALS] == ["早餐", "上午加餐", "午餐", "下午加餐", "晚餐", "夜宵"]
    page = client.get("/diary").text
    positions = [page.index(label) for _, label in MEALS]
    assert positions == sorted(positions)


def test_measurement_page_flow(client, db):
    from app.models import Measurement

    day, later = "2020-05-01", "2020-05-20"
    try:
        page = client.get("/weight").text
        for label in ("胸围", "腰围", "臀围", "上臂围", "大腿围", "小腿围"):
            assert label in page

        saved = client.post("/measurements", data={"date": day, "waist": "92", "chest": "99.5", "range": "90"})
        assert saved.status_code == 200 and "腰围 92 cm" in saved.text and "胸围 99.5 cm" in saved.text
        client.post("/measurements", data={"date": later, "waist": "88.5", "range": "90"})
        db.expire_all()
        assert db.get(Measurement, (date(2020, 5, 1), "waist")).value_cm == 92
        assert db.get(Measurement, (date(2020, 5, 1), "hip")) is None          # 留空的部位不记录

        # 同一天同一部位再次记录 → 覆盖；没填的部位保持不变
        client.post("/measurements", data={"date": day, "waist": "91", "range": "90"})
        db.expire_all()
        assert db.get(Measurement, (date(2020, 5, 1), "waist")).value_cm == 91
        assert db.get(Measurement, (date(2020, 5, 1), "chest")).value_cm == 99.5

        body = client.get("/weight").text
        assert f"较 {md_text(date(2020, 5, 1))} ↓ 2.5 cm" in body                                      # 腰围 91 → 88.5
        assert "仅一次记录" in body                                              # 胸围只有一次

        for bad in ({"date": day, "range": "90"}, {"date": day, "waist": "5"}, {"date": "2999-01-01", "waist": "90"}):
            resp = client.post("/measurements", data=bad)
            assert resp.status_code == 200 and 'class="notice err"' in resp.text

        csv_text = client.get("/export/measurements.csv").text
        assert "2020-05-01,腰围,91" in csv_text and "2020-05-20,腰围,88.5" in csv_text
        exported = client.get("/export/all.json").json()["measurements"]
        assert {"date": day, "kind": "chest", "label": "胸围", "value_cm": 99.5}.items() <= next(
            m for m in exported if m["date"] == day and m["kind"] == "chest").items()

        gone = client.post("/measurements/delete", data={"date": day, "range": "90"})
        assert "已删除 2020-05-01 的围度记录" in gone.text
        assert "不存在" in client.post("/measurements/delete", data={"date": day, "range": "90"}).text
    finally:
        for row in db.scalars(select(Measurement).where(Measurement.local_date >= date(2020, 5, 1),
                                                         Measurement.local_date <= date(2020, 5, 31))):
            db.delete(row)
        db.commit()


def test_measurements_require_login(anon_client):
    assert anon_client.post("/measurements", data={"date": "2020-05-01", "waist": "90"}).status_code in (303, 401)
    assert anon_client.get("/export/measurements.csv").status_code in (303, 401)


def test_delete_entered_on_removes_only_that_days_input(db):
    from app.core.nutrition import Nutrition
    from app.models import Food, MealEntry
    from app.services import cleanup, diary, foods

    per100 = Nutrition(kcal=100, protein=10, fat=1, carbs=10)
    target = date(2029, 7, 10)
    entered = datetime(2029, 7, 10, 4, 0, tzinfo=timezone.utc).replace(tzinfo=None)      # 上海时间 7 月 10 日 12:00
    other_day = datetime(2029, 7, 9, 10, 0, tzinfo=timezone.utc).replace(tzinfo=None)    # 上海时间 7 月 9 日
    made = []
    try:
        old_food = foods.create_food(db, foods.FoodData(name="清理测试旧食物", state="na", per100=per100))
        test_food = foods.create_food(db, foods.FoodData(name="清理测试新食物", state="na", per100=per100))
        kept_food = foods.create_food(db, foods.FoodData(name="清理测试仍在用", state="na", per100=per100))
        old_food.created_at = other_day
        test_food.created_at = kept_food.created_at = entered
        made = [old_food, test_food, kept_food]

        def entry(food, created, day=date(2029, 7, 8), ref=None):
            row = diary.add_entry(db, day, "lunch", food, 100, commit=False)
            row.created_at, row.external_ref = created, ref
            return row

        doomed = [entry(old_food, entered), entry(test_food, entered)]       # 当天录入的（记在别的日期上也算）
        survivors = [entry(old_food, other_day), entry(kept_food, other_day),
                     entry(test_food, entered, ref="shikaka:clean-1")]         # 导入的记录不动
        db.commit()
        doomed_ids, survivor_ids = [e.id for e in doomed], [e.id for e in survivors]

        preview = cleanup.delete_entered_on(db, target, apply=False)
        assert len(preview.entries) == 2 and db.get(MealEntry, doomed_ids[0]) is not None   # 预览不删除

        # 新食物仍被导入的记录使用 → 保留；把那条导入记录去掉后再算，才会被删
        assert preview.foods == [] and set(preview.foods_kept) == {"清理测试新食物", "清理测试仍在用"}

        done = cleanup.delete_entered_on(db, target, apply=True)
        assert len(done.entries) == 2
        db.expire_all()
        assert all(db.get(MealEntry, i) is None for i in doomed_ids)
        assert all(db.get(MealEntry, i) is not None for i in survivor_ids)
        assert db.scalars(select(Food).where(Food.name == "清理测试新食物")).first() is not None

        db.delete(db.get(MealEntry, survivor_ids[2]))
        db.commit()
        again = cleanup.delete_entered_on(db, target, apply=True)
        assert again.entries == [] and again.foods == ["清理测试新食物"] and again.foods_kept == ["清理测试仍在用"]
        assert db.scalars(select(Food).where(Food.name == "清理测试旧食物")).first() is not None
    finally:
        db.rollback()
        for row in db.scalars(select(MealEntry).where(MealEntry.local_date == date(2029, 7, 8))):
            db.delete(row)
        for row in db.scalars(select(Food).where(Food.name.like("清理测试%"))):
            db.delete(row)
        db.commit()
