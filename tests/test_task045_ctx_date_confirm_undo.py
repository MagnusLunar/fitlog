"""任务 045 验收测试：上下文日期带入、拍标签带日期、轻删除撤销、自定义确认框、首页趋势两列小卡。"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.core import undo as undo_store
from app.core.nutrition import Nutrition
from app.db import new_session
from app.models import Food, MealEntry, Measurement, Weight
from app.services import diary as diary_service
from app.services import foods as food_service
from app.services import measurement as measurement_service
from app.services import weight as weight_service
from app.services.foods import FoodData
from app.timeutil import today_local

JS_DIR = Path(__file__).resolve().parents[1] / "app" / "static" / "js"


def _make_food(name: str) -> int:
    with new_session() as db:
        existing = food_service.find_active_by_name(db, name, "na")
        if existing is not None:
            return existing.id
        f = food_service.create_food(
            db,
            FoodData(
                name=name,
                state="na",
                per100=Nutrition(kcal=150, protein=12, fat=5, carbs=15, fiber=2, sugar=1, sodium_mg=80),
            ),
        )
        return f.id


def _parse_undo_trigger(resp) -> dict:
    raw = resp.headers.get("hx-trigger")
    assert raw, "响应头缺少 HX-Trigger"
    data = json.loads(raw)
    assert "fitlog:undo" in data
    info = data["fitlog:undo"]
    assert info.get("token") and info.get("message")
    return info


# ---------- 1. quick-sheet 与 recent-add 支持 date ----------


def test_quick_sheet_and_recent_add_with_date(client):
    fid = _make_food("045测试鸡胸")
    today = today_local()
    past = today - timedelta(days=3)
    future = today + timedelta(days=1)

    # quick-sheet：不传 date 默认今天
    r_today = client.get("/diary/quick-sheet", params={"food_id": str(fid)})
    assert r_today.status_code == 200
    assert f'data-date="{today.isoformat()}"' in r_today.text

    # quick-sheet：传过去日期
    r_past = client.get("/diary/quick-sheet", params={"food_id": str(fid), "date": past.isoformat()})
    assert r_past.status_code == 200
    assert f'data-date="{past.isoformat()}"' in r_past.text
    assert f"{past.month}/{past.day}" in r_past.text

    # quick-sheet：未来日期和格式错误均被拒绝
    for bad in (future.isoformat(), "not-a-date", "2026-99-99"):
        bad_resp = client.get("/diary/quick-sheet", params={"food_id": str(fid), "date": bad})
        assert bad_resp.status_code == 400
        assert bad_resp.json()["ok"] is False

    # recent-add：传过去日期加到指定日期，提示带日期
    add_past = client.post(
        "/diary/recent-add",
        data={"food_id": str(fid), "grams": "120", "meal": "lunch", "date": past.isoformat()},
    )
    assert add_past.status_code == 200
    body = add_past.json()
    assert body["ok"] is True
    assert body["date"] == past.isoformat()
    assert f"到 {past.month}/{past.day} 午餐" in body["message"]
    with new_session() as db:
        entry = db.get(MealEntry, body["entry_id"])
        assert entry is not None
        assert entry.local_date == past
        assert entry.meal == "lunch"
        assert entry.grams == pytest.approx(120.0)

    # recent-add：不传 date 加到今天
    add_today = client.post("/diary/recent-add", data={"food_id": str(fid), "grams": "80", "meal": "dinner"})
    assert add_today.status_code == 200
    body_t = add_today.json()
    assert body_t["ok"] is True
    assert body_t["date"] == today.isoformat()
    with new_session() as db:
        entry_t = db.get(MealEntry, body_t["entry_id"])
        assert entry_t is not None and entry_t.local_date == today

    # recent-add：未来日期与非法格式被拒绝
    for bad in (future.isoformat(), "2026/01/01", "abc"):
        bad_add = client.post("/diary/recent-add", data={"food_id": str(fid), "grams": "100", "date": bad})
        assert bad_add.status_code == 400
        assert bad_add.json()["ok"] is False


# ---------- 2. 拍标签从饮食页带 label_date ----------


def test_label_scan_carries_label_date_and_redirects_to_day(client):
    past = today_local() - timedelta(days=4)

    # 新建食物保存时带 label_date，加到那天并回跳 /diary?date=<past>&notice=...
    resp = client.post(
        "/foods",
        data={
            "label_scan": "1",
            "ai_estimated": "1",
            "label_meal": "dinner",
            "label_from": "diary",
            "label_date": past.isoformat(),
            "label_grams": "60",
            "name": "045拍标签酸奶",
            "state": "na",
            "kcal": "88",
            "protein": "4.2",
            "fat": "3.1",
            "carbs": "10.5",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    loc = resp.headers["location"]
    assert f"date={past.isoformat()}" in loc
    assert "notice=" in loc
    with new_session() as db:
        food = db.query(Food).filter(Food.name == "045拍标签酸奶").one()
        entry = (
            db.query(MealEntry)
            .filter(MealEntry.food_id == food.id, MealEntry.local_date == past, MealEntry.meal == "dinner")
            .one()
        )
        assert entry.grams == pytest.approx(60.0)
        food_id = food.id

    # 重名预填 /label-prefill 保留 label_date，且更新保存后仍加到那天并回跳带 date
    prefill = client.post(
        f"/foods/{food_id}/label-prefill",
        data={
            "label_scan": "1",
            "label_meal": "lunch",
            "label_from": "diary",
            "label_date": past.isoformat(),
            "kcal": "90",
        },
    )
    assert prefill.status_code == 200
    assert f'name="label_date" value="{past.isoformat()}"' in prefill.text

    upd = client.post(
        f"/foods/{food_id}",
        data={
            "label_scan": "1",
            "ai_estimated": "1",
            "label_meal": "lunch",
            "label_from": "diary",
            "label_date": past.isoformat(),
            "label_grams": "100",
            "name": "045拍标签酸奶",
            "state": "na",
            "kcal": "90",
            "protein": "4.2",
            "fat": "3.1",
            "carbs": "10.5",
        },
        follow_redirects=False,
    )
    assert upd.status_code == 303
    assert f"date={past.isoformat()}" in upd.headers["location"]
    with new_session() as db:
        entry2 = (
            db.query(MealEntry)
            .filter(MealEntry.food_id == food_id, MealEntry.local_date == past, MealEntry.meal == "lunch")
            .one()
        )
        assert entry2.grams == pytest.approx(100.0)


# ---------- 3. 轻删除与复制的撤销机制 ----------


def test_undo_meal_entry_delete_and_deleted_food_fallback(client):
    fid = _make_food("045撤销玉米")
    day = today_local() - timedelta(days=2)
    with new_session() as db:
        food = db.get(Food, fid)
        entry = diary_service.add_entry(db, day, "lunch", food, 180.0)
        entry_id = entry.id
        orig_kcal = entry.kcal
        orig_sodium = entry.sodium_mg

    # 删除饮食记录：响应头带 fitlog:undo
    del_resp = client.post(f"/diary/entries/{entry_id}/delete", headers={"HX-Request": "true"})
    assert del_resp.status_code == 200
    info = _parse_undo_trigger(del_resp)
    assert "045撤销玉米" in info["message"]
    assert "180" in info["message"]

    with new_session() as db:
        assert db.get(MealEntry, entry_id) is None

    # 撤销恢复，字段一致
    undo_resp = client.post(f"/undo/{info['token']}")
    assert undo_resp.status_code == 200
    assert undo_resp.json()["ok"] is True
    with new_session() as db:
        restored = (
            db.query(MealEntry)
            .filter(MealEntry.local_date == day, MealEntry.food_name == "045撤销玉米")
            .one()
        )
        assert restored.meal == "lunch"
        assert restored.grams == pytest.approx(180.0)
        assert restored.kcal == pytest.approx(orig_kcal)
        assert restored.sodium_mg == pytest.approx(orig_sodium)
        assert restored.food_id == fid
        restored_id = restored.id

    # 第二次用同一 token 返回 ok: false
    again = client.post(f"/undo/{info['token']}")
    assert again.status_code == 200
    assert again.json()["ok"] is False
    assert "超过撤销时间" in again.json()["message"]

    # 删除后把对应食物也删了，再撤销应将 food_id 置空但仍能恢复
    del2 = client.post(f"/diary/entries/{restored_id}/delete")
    token2 = _parse_undo_trigger(del2)["token"]
    with new_session() as db:
        f = db.get(Food, fid)
        db.delete(f)
        db.commit()
    undo2 = client.post(f"/undo/{token2}")
    assert undo2.json()["ok"] is True
    with new_session() as db:
        r2 = (
            db.query(MealEntry)
            .filter(MealEntry.local_date == day, MealEntry.food_name == "045撤销玉米")
            .one()
        )
        assert r2.food_id is None
        assert r2.grams == pytest.approx(180.0)


def test_undo_copy_meal(client):
    fid = _make_food("045复制燕麦")
    day = today_local() - timedelta(days=5)
    prev = day - timedelta(days=1)
    with new_session() as db:
        food = db.get(Food, fid)
        diary_service.add_entry(db, prev, "breakfast", food, 50.0)
        diary_service.add_entry(db, prev, "breakfast", food, 75.0)

    resp = client.post("/diary/copy", data={"date": day.isoformat(), "meal": "breakfast"})
    assert resp.status_code == 200
    info = _parse_undo_trigger(resp)
    assert "前一天早餐" in info["message"] and "2" in info["message"]

    with new_session() as db:
        assert len(diary_service.entries_for(db, day, "breakfast")) == 2

    undo_resp = client.post(f"/undo/{info['token']}")
    assert undo_resp.json()["ok"] is True
    with new_session() as db:
        assert len(diary_service.entries_for(db, day, "breakfast")) == 0


def test_undo_weight_and_measurements_delete_and_expiry(client):
    day = today_local() - timedelta(days=6)
    with new_session() as db:
        weight_service.set_weight(db, day, 71.25, "manual")
        measurement_service.set_value(db, day, "waist", 82.5, commit=False)
        measurement_service.set_value(db, day, "chest", 96.0, commit=False)
        db.commit()

    # 删体重 + 撤销
    w_del = client.post("/weight/delete", data={"date": day.isoformat(), "range": "90"})
    assert w_del.status_code == 200
    w_info = _parse_undo_trigger(w_del)
    with new_session() as db:
        assert db.get(Weight, day) is None

    w_undo = client.post(f"/undo/{w_info['token']}")
    assert w_undo.json()["ok"] is True
    with new_session() as db:
        w = db.get(Weight, day)
        assert w is not None and w.weight_kg == pytest.approx(71.25)

    # 删围度 + 撤销
    m_del = client.post("/measurements/delete", data={"date": day.isoformat(), "range": "90"})
    assert m_del.status_code == 200
    m_info = _parse_undo_trigger(m_del)
    with new_session() as db:
        assert db.get(Measurement, (day, "waist")) is None
        assert db.get(Measurement, (day, "chest")) is None

    m_undo = client.post(f"/undo/{m_info['token']}")
    assert m_undo.json()["ok"] is True
    with new_session() as db:
        assert db.get(Measurement, (day, "waist")).value_cm == pytest.approx(82.5)
        assert db.get(Measurement, (day, "chest")).value_cm == pytest.approx(96.0)

    # 过期 token 返回 ok: false
    expired_token = undo_store.put("weight", {"local_date": day.isoformat(), "weight_kg": 70.0}, ttl=-1.0)
    exp_resp = client.post(f"/undo/{expired_token}")
    assert exp_resp.status_code == 200
    assert exp_resp.json()["ok"] is False
    assert "超过撤销时间" in exp_resp.json()["message"]


# ---------- 4. 四大页面 data-ctx-date 与运动页补记按钮 ----------


def test_pages_expose_ctx_date_and_exercise_backfill(client):
    today = today_local()
    past = today - timedelta(days=3)

    home_html = client.get("/", params={"date": past.isoformat()}).text
    assert f'data-ctx-date="{past.isoformat()}"' in home_html

    diary_html = client.get("/diary", params={"date": past.isoformat()}).text
    assert f'id="diary-day" data-ctx-date="{past.isoformat()}"' in diary_html

    weight_html = client.get("/weight", params={"day": past.isoformat()}).text
    assert f'id="weight-body" data-ctx-date="{past.isoformat()}"' in weight_html

    ex_past = client.get("/exercise", params={"day": past.isoformat()}).text
    assert f'id="exercise-body" data-ctx-date="{past.isoformat()}"' in ex_past
    assert f'data-quick-date="{past.isoformat()}"' in ex_past
    assert "＋ 补记" in ex_past
    assert f'data-quick-date="{today.isoformat()}"' in ex_past
    assert f'/exercise/workout/new?date={past.isoformat()}' in ex_past

    ex_today = client.get("/exercise").text
    assert f'id="exercise-body" data-ctx-date="{today.isoformat()}"' in ex_today
    assert "＋ 补记" not in ex_today


# ---------- 5. 不再使用 window.confirm / 原生 confirm( ----------


def test_no_native_confirm_in_js():
    pattern = re.compile(r"(?:window\.)?\bconfirm\s*\(")
    for js_file in sorted(JS_DIR.glob("*.js")):
        text = js_file.read_text(encoding="utf-8")
        matches = pattern.findall(text)
        assert not matches, f"{js_file.name} 仍包含原生 confirm() 调用: {matches}"
