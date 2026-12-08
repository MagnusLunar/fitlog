"""日期月历的标记接口：记录完整 / 记得不全 / 有运动。"""

from datetime import date

from app.db import new_session
from app.models import Exercise, MealEntry

MONTH = "2019-03"   # 用一个其他测试不会碰的月份


def _meal(day, grams):
    # 每 100 g 200 kcal
    return MealEntry(local_date=day, meal="lunch", food_name="测试饭", grams=grams, kcal=200, protein=10, fat=5, carbs=20)


def test_marks_complete_partial_and_exercise(client, anon_client):
    with new_session() as db:
        db.add_all([
            _meal(date(2019, 3, 4), 500),                      # 1000 kcal：记录完整（默认阈值 800）
            _meal(date(2019, 3, 5), 100),                      # 200 kcal：记得不全
            _meal(date(2019, 3, 6), 300), _meal(date(2019, 3, 6), 200),   # 合计 1000：完整
            Exercise(local_date=date(2019, 3, 6), source="manual", name="跑步", kcal=300),
            Exercise(local_date=date(2019, 3, 9), source="manual", name="力量", kcal=200),
            _meal(date(2019, 4, 1), 500),                      # 下个月的不算
        ])
        db.commit()
    data = client.get("/api/calendar", params={"month": MONTH}).json()
    assert data["month"] == MONTH and len(data["today"]) == 10
    assert data["days"] == {
        "2019-03-04": {"food": "complete"},
        "2019-03-05": {"food": "partial"},
        "2019-03-06": {"food": "complete", "exercise": True},
        "2019-03-09": {"exercise": True},
    }
    # 无效的月份退回本月；未登录不能访问
    assert client.get("/api/calendar", params={"month": "bogus"}).json()["month"] == data["today"][:7]
    assert anon_client.get("/api/calendar", params={"month": MONTH}).status_code in (303, 401)


def test_pages_load_the_date_picker(client):
    for path in ("/diary", "/exercise", "/weight"):
        html = client.get(path).text
        assert "/static/js/datepicker.js" in html and 'type="date"' in html   # 脚本没加载时仍是原生日期框
    script = client.get("/static/js/datepicker.js")
    assert script.status_code == 200 and "/api/calendar?month=" in script.text
