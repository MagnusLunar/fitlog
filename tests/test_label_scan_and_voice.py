"""任务 036：拍照识别营养成分表、纯函数换算、多模态 complete_json、＋ 抽屉 6 入口与语音入口测试。"""

from __future__ import annotations

import base64
import json
import re
from datetime import date

import httpx
import pytest

from app.config import APP_DIR
from app.core.label import LabelScanError, convert_label_to_per100
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import tasks as llm_tasks
from app.llm.client import VISION_UNSUPPORTED_MESSAGE, LLMError, complete_json, make_client
from app.llm.schemas import NutritionLabelScan
from app.models import Food, MealEntry
from app.services import foods as food_service
from app.services.foods import FoodData
from app.settings_store import LLMSettings
from app.timeutil import today_local

SAMPLE_PNG = (APP_DIR / "static" / "img" / "label-test.png").read_bytes()
SAMPLE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


def _scan(**overrides) -> NutritionLabelScan:
    base = {
        "found": True,
        "basis": "per100g",
        "serving_size": None,
        "serving_unit": None,
        "energy_value": 1680.0,
        "energy_unit": "kJ",
        "protein_g": 8.5,
        "fat_g": 12.0,
        "carbs_g": 64.5,
        "fiber_g": 3.2,
        "sugar_g": 4.0,
        "sodium_value": 420.0,
        "sodium_unit": "mg",
        "name_guess": "036测全麦苏打饼干",
        "notes": None,
    }
    base.update(overrides)
    return NutritionLabelScan(**base)


@pytest.fixture(autouse=True)
def cleanup_036(client):
    yield
    with new_session() as db:
        foods = db.query(Food).filter(Food.name.like("036测%")).all()
        for f in foods:
            db.query(MealEntry).filter(MealEntry.food_id == f.id).delete()
            db.delete(f)
        db.commit()


# ---------- 1. 纯函数换算 ----------


def test_convert_kj_to_kcal_and_sodium_g_to_mg():
    res = convert_label_to_per100(
        _scan(energy_value=1680.0, energy_unit="kJ", sodium_value=0.42, sodium_unit="g")
    )
    assert res.kcal == pytest.approx(round(1680.0 / 4.184, 2))
    assert res.protein == pytest.approx(8.5)
    assert res.fat == pytest.approx(12.0)
    assert res.carbs == pytest.approx(64.5)
    assert res.fiber == pytest.approx(3.2)
    assert res.sugar == pytest.approx(4.0)
    assert res.sodium_mg == pytest.approx(420.0)
    assert res.hints == ()


def test_convert_per_serving_to_per100g():
    res = convert_label_to_per100(
        _scan(
            basis="perServing",
            serving_size=30.0,
            serving_unit="g",
            energy_value=150.0,
            energy_unit="kcal",
            protein_g=3.0,
            fat_g=6.0,
            carbs_g=21.0,
            fiber_g=None,
            sugar_g=None,
            sodium_value=120.0,
            sodium_unit="mg",
        )
    )
    assert res.kcal == pytest.approx(500.0)
    assert res.protein == pytest.approx(10.0)
    assert res.fat == pytest.approx(20.0)
    assert res.carbs == pytest.approx(70.0)
    assert res.fiber is None and res.sugar is None
    assert res.sodium_mg == pytest.approx(400.0)
    assert any("每份 30g" in h and "每 100g" in h for h in res.hints)


def test_convert_per100ml_adds_ml_hint():
    res = convert_label_to_per100(
        _scan(
            basis="per100ml",
            energy_value=260.0,
            energy_unit="kJ",
            protein_g=3.2,
            fat_g=3.6,
            carbs_g=4.8,
            fiber_g=None,
            sugar_g=None,
            sodium_value=55.0,
            sodium_unit="mg",
        )
    )
    assert res.kcal == pytest.approx(round(260.0 / 4.184, 2))
    assert any("100ml" in h and "1ml ≈ 1g" in h for h in res.hints)


def test_convert_missing_fields_and_not_found():
    # 部分可选字段缺失时保持 None，能量缺失但有宏量时仍可换算
    partial = convert_label_to_per100(
        _scan(
            energy_value=None,
            energy_unit=None,
            protein_g=10.0,
            fat_g=None,
            carbs_g=20.0,
            fiber_g=None,
            sugar_g=None,
            sodium_value=None,
            sodium_unit=None,
            name_guess=None,
            notes="碳水数字偏模糊",
        )
    )
    assert partial.kcal is None
    assert partial.protein == 10.0
    assert partial.fat is None
    assert partial.carbs == 20.0
    assert partial.sodium_mg is None
    assert partial.name_guess == ""
    assert partial.notes == "碳水数字偏模糊"

    # found=false
    with pytest.raises(LabelScanError, match="没认出营养成分表"):
        convert_label_to_per100(_scan(found=False))

    # 能量和三大营养素全部缺失
    with pytest.raises(LabelScanError, match="没认出营养成分表"):
        convert_label_to_per100(_scan(energy_value=None, protein_g=None, fat_g=None, carbs_g=None))

    # perServing 缺份量
    with pytest.raises(LabelScanError, match="每份重量"):
        convert_label_to_per100(_scan(basis="perServing", serving_size=None))


# ---------- 2. complete_json 带图片请求体与不支持识图提示 ----------


def test_complete_json_with_images_sends_image_url_data_uri():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        payload = {
            "found": True,
            "basis": "per100g",
            "serving_size": None,
            "serving_unit": None,
            "energy_value": 400,
            "energy_unit": "kcal",
            "protein_g": 8.5,
            "fat_g": 12.0,
            "carbs_g": 64.5,
            "fiber_g": None,
            "sugar_g": None,
            "sodium_value": 420,
            "sodium_unit": "mg",
            "name_guess": "饼干",
            "notes": None,
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]},
        )

    settings = LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="vlm", structured_mode="json_object")
    client = make_client(settings, transport=httpx.MockTransport(handler))
    res = complete_json(
        settings,
        purpose="scan_label",
        system="sys",
        user="识别图片",
        schema=NutritionLabelScan,
        images=[SAMPLE_PNG],
        client=client,
    )
    assert res.found is True and res.energy_value == 400

    user_msg = captured["body"]["messages"][1]
    assert user_msg["role"] == "user"
    assert isinstance(user_msg["content"], list)
    assert user_msg["content"][0] == {"type": "text", "text": "识别图片"}
    img_part = user_msg["content"][1]
    assert img_part["type"] == "image_url"
    expected_prefix = "data:image/png;base64,"
    assert img_part["image_url"]["url"].startswith(expected_prefix)
    decoded = base64.b64decode(img_part["image_url"]["url"][len(expected_prefix):])
    assert decoded == SAMPLE_PNG


def test_complete_json_with_images_400_returns_vision_unsupported_message():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "invalid content type"}})

    settings = LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="text-only", structured_mode="auto")
    client = make_client(settings, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError, match="当前 AI 模型不支持识图"):
        complete_json(
            settings,
            purpose="scan_label",
            system="sys",
            user="识别",
            schema=NutritionLabelScan,
            images=[SAMPLE_JPEG],
            client=client,
        )


# ---------- 3. POST /foods/label/scan 端到端路由测试 ----------


def test_label_scan_success_fills_form_values(client, monkeypatch):
    monkeypatch.setattr(
        llm_tasks,
        "scan_nutrition_label",
        lambda db, img_bytes, settings=None: _scan(
            basis="perServing",
            serving_size=30.0,
            serving_unit="g",
            energy_value=502.08,
            energy_unit="kJ",
            protein_g=3.0,
            fat_g=6.0,
            carbs_g=18.0,
            sodium_value=0.15,
            sodium_unit="g",
            name_guess="036测坚果棒",
        ),
    )
    resp = client.post(
        "/foods/label/scan",
        files={"image": ("label.png", SAMPLE_PNG, "image/png")},
        data={"meal": "lunch", "from": "diary"},
    )
    assert resp.status_code == 200
    html = resp.text
    assert "以下数值由 AI 从标签识别，核对后保存" in html
    assert "标签按每份 30g 标注，已换算成每 100g" in html
    assert 'value="036测坚果棒"' in html
    assert 'value="400"' in html  # 502.08 / 4.184 * (100/30) = 400
    assert 'value="10"' in html   # 3 * 100 / 30
    assert 'value="20"' in html   # 6 * 100 / 30
    assert 'value="60"' in html   # 18 * 100 / 30
    assert 'value="500"' in html  # 0.15g * 1000 * 100 / 30 = 500mg
    assert 'name="label_scan" value="1"' in html
    assert re.search(r'<option value="lunch"\s+selected>', html)


def test_label_scan_not_found_and_model_unsupported(client, monkeypatch):
    monkeypatch.setattr(
        llm_tasks,
        "scan_nutrition_label",
        lambda db, img_bytes, settings=None: _scan(found=False),
    )
    resp = client.post(
        "/foods/label/scan",
        files={"image": ("blank.png", SAMPLE_PNG, "image/png")},
        data={"meal": "lunch"},
    )
    assert resp.status_code == 200
    assert "没认出营养成分表" in resp.text

    # 模拟模型不支持图片（400）
    def raise_400(db, img_bytes, settings=None):
        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": {"message": "This model does not support image input"}})

        cfg = LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="text-only", structured_mode="auto")
        c = make_client(cfg, transport=httpx.MockTransport(handler))
        return complete_json(cfg, purpose="scan_label", system="s", user="u", schema=NutritionLabelScan,
                             images=[img_bytes], client=c)

    monkeypatch.setattr(llm_tasks, "scan_nutrition_label", raise_400)
    resp2 = client.post(
        "/foods/label/scan",
        files={"image": ("label.png", SAMPLE_PNG, "image/png")},
        data={"meal": "lunch"},
    )
    assert resp2.status_code == 200
    assert "换一个支持图片的模型" in resp2.text


def test_label_scan_rejects_non_image_and_oversized_file(client):
    # 非图片 MIME
    r1 = client.post(
        "/foods/label/scan",
        files={"image": ("note.txt", b"hello world", "text/plain")},
    )
    assert r1.status_code == 400
    assert "JPG、PNG 或 WebP" in r1.text

    # 伪造 MIME 但内容不是图片
    r2 = client.post(
        "/foods/label/scan",
        files={"image": ("fake.jpg", b"not-a-real-jpeg", "image/jpeg")},
    )
    assert r2.status_code == 400

    # 超过 4 MB
    big = SAMPLE_JPEG + (b"\x00" * (4 * 1024 * 1024))
    r3 = client.post(
        "/foods/label/scan",
        files={"image": ("big.jpg", big, "image/jpeg")},
    )
    assert r3.status_code == 400
    assert "4 MB" in r3.text


def test_label_scan_duplicate_name_shows_update_button_and_blocks_create(client, monkeypatch):
    with new_session() as db:
        existing = food_service.create_food(
            db,
            FoodData(
                name="036测纯牛奶",
                state="na",
                per100=Nutrition(kcal=60, protein=3.0, fat=3.2, carbs=4.8),
            ),
        )
        existing_id = existing.id

    monkeypatch.setattr(
        llm_tasks,
        "scan_nutrition_label",
        lambda db, img_bytes, settings=None: _scan(
            energy_value=66.0,
            energy_unit="kcal",
            protein_g=3.6,
            fat_g=3.8,
            carbs_g=5.0,
            sodium_value=52.0,
            sodium_unit="mg",
            name_guess="036测纯牛奶",
        ),
    )

    resp = client.post(
        "/foods/label/scan",
        files={"image": ("milk.png", SAMPLE_PNG, "image/png")},
        data={"meal": "breakfast", "from": "plus"},
    )
    assert resp.status_code == 200
    assert "库里已有「" in resp.text
    assert "036测纯牛奶" in resp.text
    assert "用识别结果更新它" in resp.text
    assert f'formaction="/foods/{existing_id}/label-prefill"' in resp.text

    # 强行提交新建（含重名）时不新建
    create_resp = client.post(
        "/foods",
        data={
            "label_scan": "1",
            "ai_estimated": "1",
            "label_meal": "breakfast",
            "label_from": "plus",
            "name": "036测纯牛奶",
            "state": "na",
            "kcal": "66",
            "protein": "3.6",
            "fat": "3.8",
            "carbs": "5.0",
        },
        follow_redirects=False,
    )
    assert create_resp.status_code == 200
    assert "用识别结果更新它" in create_resp.text
    with new_session() as db:
        assert db.query(Food).filter(Food.name.like("036测纯牛奶%")).count() == 1

    # 点「用识别结果更新它」进入编辑页并预填新数值
    prefill = client.post(
        f"/foods/{existing_id}/label-prefill",
        data={
            "label_scan": "1",
            "label_meal": "breakfast",
            "label_from": "plus",
            "kcal": "66",
            "protein": "3.6",
            "fat": "3.8",
            "carbs": "5.0",
            "sodium_mg": "52",
        },
    )
    assert prefill.status_code == 200
    assert f'action="/foods/{existing_id}"' in prefill.text
    assert 'value="66"' in prefill.text
    assert "原来的数值" in prefill.text


def test_label_scan_save_with_grams_adds_today_meal_entry(client):
    resp = client.post(
        "/foods",
        data={
            "label_scan": "1",
            "ai_estimated": "1",
            "label_meal": "lunch",
            "label_from": "diary",
            "label_grams": "50",
            "name": "036测蛋白棒",
            "state": "na",
            "kcal": "380",
            "protein": "30",
            "fat": "10",
            "carbs": "42",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location.startswith("/diary?notice=")

    # 跳回饮食页显示「已加到午餐：036测蛋白棒 50g」
    diary_resp = client.get(location)
    assert diary_resp.status_code == 200
    assert "已加到午餐：036测蛋白棒 50g" in diary_resp.text

    with new_session() as db:
        food = db.query(Food).filter(Food.name == "036测蛋白棒").one()
        assert food.source == "ai"
        entries = db.query(MealEntry).filter(
            MealEntry.food_id == food.id,
            MealEntry.local_date == today_local(),
            MealEntry.meal == "lunch",
        ).all()
        assert len(entries) == 1
        assert entries[0].grams == pytest.approx(50.0)


# ---------- 4. ＋ 抽屉 4 入口（无拍标签/说一句）、饮食页语音和拍标签入口、新建食物按钮与设置页「测试识图」 ----------


def test_plus_drawer_has_four_entries_and_diary_keeps_label_and_voice(client):
    home_html = client.get("/").text
    m = re.search(r'<div id="plus-sheet"[^>]*>(.*?)</div>\s*<nav class="tabbar"', home_html, re.S)
    assert m
    sheet_html = m.group(1)
    assert len(re.findall(r'class="plus-act"', sheet_html)) == 4
    for label in ("饮食", "体重", "运动", "+300ml"):
        assert label in sheet_html
    for removed in ("拍标签", "说一句", "data-label-scan", "data-plus-voice"):
        assert removed not in sheet_html

    # 饮食页 ?add=lunch&tab=quick&focus=1 渲染时停在快速录入标签且包含语音和拍标签按钮
    diary_resp = client.get("/diary", params={"add": "lunch", "tab": "quick", "focus": "1"})
    assert diary_resp.status_code == 200
    html = diary_resp.text
    assert 'data-quick-tab="quick" aria-selected="true"' in html
    assert 'data-quick-tab="one" aria-selected="false"' in html
    assert 'placeholder="说或输入，例如：中午一碗米饭两个鸡蛋"' in html
    assert 'data-voice-input' in html
    assert 'data-label-scan data-scan-from="diary"' in html

    # 新建食物页包含「从标签识别」按钮
    new_food_html = client.get("/foods/new").text
    assert "从标签识别" in new_food_html
    assert 'data-label-scan data-scan-from="food_new"' in new_food_html


def test_settings_test_vision_endpoint(client, monkeypatch):
    # 设置页包含「测试识图」按钮
    settings_html = client.get("/settings").text
    assert "测试识图" in settings_html
    assert "/settings/llm/test-vision" in settings_html

    monkeypatch.setattr(llm_tasks, "scan_nutrition_label", lambda db, img_bytes, settings=None: _scan())
    ok = client.post(
        "/settings/llm/test-vision",
        data={"base_url": "http://llm.test/v1", "api_key": "sk-test", "model": "vlm"},
    )
    assert ok.status_code == 200
    assert "✓ 当前模型支持识图" in ok.text

    def fail_vision(db, img_bytes, settings=None):
        raise LLMError(VISION_UNSUPPORTED_MESSAGE)

    monkeypatch.setattr(llm_tasks, "scan_nutrition_label", fail_vision)
    bad = client.post(
        "/settings/llm/test-vision",
        data={"base_url": "http://llm.test/v1", "api_key": "sk-test", "model": "text-only"},
    )
    assert bad.status_code == 200
    assert "不支持识图" in bad.text
