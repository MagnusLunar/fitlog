"""离线检查手机布局。项目根目录运行 .venv/Scripts/python.exe scripts/check_mobile_layout.py

需要本机已有 Node、Playwright 和 Chromium。默认只保存异常截图，传 --screenshots 目录
可保存全部组合。只在临时库里造示例数据，浏览器请求由本地模板和静态文件直接应答。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render_samples(tmp: str) -> tuple[list[str], dict[str, str]]:
    # 在导入应用之前指定空数据目录，避免读取或写入现有账本。
    os.environ.update(DATA_DIR=tmp, FITLOG_APP_MODE="1", TZ="Asia/Shanghai", LOG_LEVEL="WARNING")
    for key in ("FITLOG_APP_TOKEN", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        os.environ.pop(key, None)
    from app import settings_store as store
    from app.config import get_config

    if get_config().data_dir != Path(tmp).resolve() or get_config().db_path.exists():
        raise RuntimeError("手机布局检查需要独立的空数据目录")

    from app.db import get_engine, new_session
    from app.main import app
    from app.models import (
        AIReport, BodyFat, Exercise, Food, MealEntry, Measurement, Movement, Plan, Recipe, RecipeItem,
        TrainingDay, TrainingDayItem, WaterLog, Weight, WorkoutEntry, WorkoutSet,
    )
    from app.timeutil import month_nav, today_local
    from app.web import TestClient

    samples = {}
    pages = []
    rendered = set()

    def page(url: str, status: int = 200) -> None:
        response = client.get(url, headers={"accept": "text/html"})
        if response.status_code != status:
            raise RuntimeError(f"{url} 返回 {response.status_code}，预期 {status}")
        rendered.add(response.template.name)
        samples[url] = response.text
        pages.append(url)

    def submit(url: str, **fields: str) -> None:
        response = client.post(url, data=fields)
        if response.status_code != 303:
            raise RuntimeError(f"临时账本初始化失败，{url} 返回 {response.status_code}")

    try:
        with TestClient(app, follow_redirects=False) as client:
            today = today_local()
            previous_month = month_nav(today, today).prev
            page("/welcome")
            submit("/welcome/accept")
            page("/welcome/setup")
            samples["/welcome/recommend"] = client.post("/welcome/recommend", data={
                "sex": "female", "birth_year": today.year - 30, "height_cm": 170,
                "current_weight_kg": 68.5, "activity": "light",
            }).raise_for_status().text
            submit("/welcome/skip")
            with new_session() as db:
                store.save(db, store.Profile(sex="female", height_cm=170, birth_year=today.year - 30, activity="light"))
                store.save(db, store.Goals(kcal=1700, protein_g=130, fat_g=65, carbs_g=185))
                nutrition = dict(kcal=165, protein=12, fat=5, carbs=18, sodium_mg=210)
                food = Food(name="示例午餐", name_norm="示例午餐", favorite=True, **nutrition)
                dish = Food(name="示例菜谱", name_norm="示例菜谱", source="recipe", **nutrition)
                day = TrainingDay(name="上肢力量训练", name_norm="上肢力量训练")
                movement = db.query(Movement).filter_by(active=True, log_type="weight_reps").first()
                db.add_all([food, dish, day])
                db.flush()
                food_id, movement_id = food.id, movement.id
                db.add_all([
                    Recipe(food=dish, cooked_weight_g=500, items=[
                        RecipeItem(food_id=food_id, food_name=food.name, grams=500, **nutrition),
                    ]),
                    TrainingDayItem(training_day_id=day.id, movement_id=movement_id, sets_json='[{"w":"25","r":"10"}]'),
                    AIReport(kind="daily", period_start=today, period_end=today,
                             model="示例模型", output_md="## 今日总结\n饮食与运动记录"),
                    Weight(local_date=today - timedelta(days=5), weight_kg=111),
                    Weight(local_date=today, weight_kg=110.5),
                    BodyFat(local_date=today - timedelta(days=5), pct=31.2),
                    BodyFat(local_date=today, pct=30.5),
                    Measurement(local_date=today, kind="waist", value_cm=80.5),
                    WaterLog(local_date=today, ml=1250),
                    MealEntry(local_date=today, meal="lunch", food_id=food_id, food_name=food.name, grams=500,
                              **nutrition),
                    Exercise(local_date=today, source="manual", name="户外步行", duration_min=40, kcal=230),
                    Exercise(local_date=today, source="workout", name=day.name, duration_min=45, kcal=180,
                             entries=[WorkoutEntry(
                                 movement_id=movement_id, movement_name=movement.name, log_type=movement.log_type,
                                 intensity=movement.intensity, sets=[WorkoutSet(weight_kg=25, reps=10)],
                             )]),
                ])
                # 超过五项才能验证计划条仍可独立横滑。
                db.add_all(Plan(name=f"计划{i}", sort_order=i) for i in range(1, 8))
                db.commit()
            for url in (
                "/", "/diary", "/exercise", "/weight", "/plans", "/reports", "/balance", "/ai", "/more", "/settings",
                "/foods", "/foods/new", f"/foods/{food_id}", "/foods/categorize", "/recipes/new", "/recipes/1",
                "/movements", "/movements/new", f"/movements/{movement_id}", "/exercise/evaluation",
                "/exercise/days", "/exercise/days/new", "/exercise/days/1", "/exercise/workout/new?day=1",
                "/exercise/workout/2", "/plans/new", "/plans/1/edit", "/ai/r/1", "/settings/guide",
            ):
                page(url)
            page("/missing", 404)
            for url in (
                f"/?date={today - timedelta(days=7)}", f"/exercise/body?month={previous_month}",
                "/diary/quick-foods?kind=frequent", "/diary/quick-foods?kind=favorite",
                f"/diary/quick-sheet?food_id={food_id}", f"/plans/1/day?date={today}",
                "/exercise/workout/pick?q=", "/foods/pick?q=",
                f"/plans/calendar?plan=1&month={previous_month}",
                f"/weight/body?range=90&month={previous_month}",
                "/today", f"/api/calendar?month={today:%Y-%m}",
                f"/diary?date={today - timedelta(days=7)}",
                f"/exercise/week?start={today - timedelta(days=today.weekday() + 7)}",
            ):
                samples[url] = client.get(url).raise_for_status().text
            samples["/recipes/preview"] = client.post("/recipes/preview", data={
                "item_food_id": food_id, "item_snapshot_id": "", "item_grams": 500, "cooked_weight_g": 500,
            }).raise_for_status().text
            samples["/diary/quick"] = client.post("/diary/quick", data={
                "date": str(today), "meal": "lunch", "text": "待确认的示例食品 100g",
            }).raise_for_status().text

            # 登录和密码设置只在网页版出现。密码仅存在于本次临时库。
            os.environ["FITLOG_APP_MODE"] = "0"
            page("/setup")
            password = secrets.token_urlsafe(20)
            submit("/setup", password=password, password2=password)
            page("/settings?web=1")
            client.cookies.clear()
            page("/login")
            expected = {p.name for p in (ROOT / "app/templates").glob("*.html")} - {"base.html"}
            if rendered != expected:
                raise RuntimeError(f"页面覆盖发生变化，请检查 {rendered ^ expected}")
            return pages, samples
    finally:
        get_engine().dispose()
        logging.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="指定目录并保存所有组合的截图")
    args = parser.parse_args()
    if not shutil.which("node"):
        print("未找到 Node，无法运行手机布局检查。", file=sys.stderr)
        return 77
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="fitlog-layout-") as tmp:
        pages, samples = render_samples(tmp)
    params = {"pages": pages, "samples": samples,
              "screenshots": str(args.screenshots.resolve()) if args.screenshots else None}
    return subprocess.run(["node", "scripts/check_mobile_layout.cjs"], cwd=ROOT,
                          input=json.dumps(params, ensure_ascii=False).encode("utf-8")).returncode


if __name__ == "__main__":
    sys.exit(main())
