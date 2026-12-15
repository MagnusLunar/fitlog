"""任务 070：一个相机识别饭菜或成分表。"""

import re

import pytest

from app.config import APP_DIR
from app.core.label import NOT_FOUND_MESSAGE
from app.core.nutrition import Nutrition
from app.db import new_session
from app.llm import tasks
from app.llm.client import LLMError
from app.llm.schemas import PhotoItem, PhotoScan
from app.models import Food, MealEntry
from app.services.foods import FoodData, create_food
from app.services.quick_entry import build_photo_draft
from app.settings_store import LLMSettings
from tests.test_app_phase3 import _confirm, _form_fields
from tests.test_label_scan_and_voice import SAMPLE_PNG, _scan

FORM = {"date": "2026-12-13", "meal": "lunch", "text": "070米饭 210"}
IMAGE = {"image": ("meal.png", SAMPLE_PNG, "image/png")}


@pytest.fixture
def plate(client, monkeypatch):
    with new_session() as db:
        for name in ("070米饭", "070清蒸鲈鱼"):
            create_food(db, FoodData(name, "cooked", Nutrition(116, 3, 0, 26)))
    scan = PhotoScan("meal", None, [
        PhotoItem("070米饭", 210, True, "cooked", 99, 3, 1, 20),
        PhotoItem("070奇异果沙拉", 80, False, "raw", 80, 2, 4, 9),
        PhotoItem("070清蒸鲈鱼片", 150, False, "cooked", 105, 15, 5, 0),
    ])
    monkeypatch.setattr(tasks, "scan_photo", lambda *a, **kw: scan)
    monkeypatch.setattr(tasks, "estimate_foods", lambda *a: pytest.fail("拍照不应二次估算"))
    yield scan
    with new_session() as db:
        for food in db.query(Food).filter(Food.name.like("070%")).all():
            db.query(MealEntry).filter_by(food_id=food.id).delete()
            db.delete(food)
        db.commit()


def photo(client, **fields):
    return client.post("/diary/photo", data={**FORM, **fields}, files=IMAGE)


def test_photo_draft_and_page(client, plate):
    with new_session() as db:
        draft = build_photo_draft(db, plate, FORM["text"])
        assert draft.source == "photo" and not draft.deterministic
        rice, salad, fish = draft.items
        assert rice.kind == "existing" and rice.food.kcal == 116 and not rice.grams_estimated
        assert salad.kind == "new" and salad.ai and salad.new["kcal"] == 80
        assert fish.kind == "choose" and fish.chosen_id == "new" and fish.new["kcal"] == 105
        assert fish.candidates[0].name == "070清蒸鲈鱼"
    html = photo(client).text
    assert "请确认 · 照片里有 3 样" in html and "2 样的克数是看照片估的" in html
    assert "⚖ 已称" in html and ">估</span>" in html and "±40–60%" in html
    assert "换成食物库里的" in html and "/diary/quick/estimate" not in html
    assert "按常见分量估计" not in html and 'data-keep-add-open="1"' in html
    for item in plate.items:
        item.weighed = True
    html = photo(client).text
    assert html.count("⚖ 已称") == 3 and "克数是看照片估的" not in html
    plate.items = plate.items[:1]
    assert 'id="quick-confirm"' in photo(client).text


@pytest.mark.parametrize("choose", [False, True])
def test_confirm_photo_and_retry(client, plate, choose):
    data = _form_fields(photo(client).text)
    if choose:
        with new_session() as db:
            data["item-2-food_id"] = str(db.query(Food).filter_by(name="070清蒸鲈鱼").one().id)
    bad = _confirm(client, data, **{"item-1-grams": "0"})
    assert "有条目需要修改" in bad.text
    restored = _form_fields(bad.text)
    assert restored["source"] == "photo" and restored["item-2-kcal"] == "105"
    assert restored["item-2-food_id"] == data["item-2-food_id"]
    done = _confirm(client, restored, **{"item-1-grams": "85"})
    assert "已添加 3 条到午餐" in done.text
    with new_session() as db:
        entries = db.query(MealEntry).filter(MealEntry.food_name.like("070%")).order_by(MealEntry.id).all()
        assert [(e.grams, e.kcal) for e in entries] == [(210, 116), (85, 80), (150, 116 if choose else 105)]
        for entry in entries[1:]:
            food = db.get(Food, entry.food_id)
            if choose and entry == entries[2]:
                assert food.name == "070清蒸鲈鱼"
            else:
                assert food.source == "ai" and food.note == "AI 估算（照片识别）"


def test_required_choice_and_text_unchanged(client, plate):
    plate.items = plate.items[:1]
    plate.items[0].state = "na"
    with new_session() as db:
        create_food(db, FoodData("070米饭", "raw", Nutrition(350, 7, 2, 76)))
    html = photo(client).text
    assert "请选择这次吃的是哪一种" in html and "作为新食物保存" not in html
    assert "请选择对应的食物" in _confirm(client, _form_fields(html)).text
    html = client.post("/diary/quick", data=FORM).text
    assert "下面的内容还没有保存。核对并修改后点「确认并保存」" in html
    assert "data-photo-thumb" not in html and "⚖ 已称" not in html


def test_photo_nutrition_checks(client, plate):
    plate.items[1].protein_100g = 120
    plate.items[2].kcal_100g = 500
    with new_session() as db:
        draft = build_photo_draft(db, plate, "")
        assert "AI 给出的数值不合理" in draft.items[1].message
        assert draft.items[2].hint
    data = _form_fields(photo(client).text)
    rejected = _confirm(client, data)
    assert "有条目需要修改" in rejected.text
    assert _form_fields(rejected.text)["item-1-protein"] == "120"


def test_unreadable_label_in_diary(client, monkeypatch):
    scan = PhotoScan("label", _scan(found=False), [])
    monkeypatch.setattr(tasks, "scan_photo", lambda *args, **kwargs: scan)
    html = photo(client).text
    assert "没读清营养成分表，换个角度、拍清楚一点再试" in html
    assert NOT_FOUND_MESSAGE not in html and "按一餐重新识别" not in html
    assert 'data-keep-add-open="1"' in html


def test_label(client, monkeypatch):
    def scan(db, image, text, force):
        assert image == SAMPLE_PNG and text == FORM["text"] and force == "label"
        return PhotoScan("label", _scan(), [])

    monkeypatch.setattr(tasks, "scan_photo", scan)
    target = photo(client, force="label").json()["redirect"]
    assert target.startswith("/foods/new?scan=")
    html = client.get(target).text
    assert 'name="label_date" value="2026-12-13"' in html
    assert 'name="label_from" value="diary"' in html
    assert re.search(r'<option value="lunch"\s+selected>', html)
    assert "按一餐重新识别" in html


@pytest.mark.parametrize("kind", ["none", "meal", "error"])
def test_no_food(client, monkeypatch, kind):
    def scan(*args, **kwargs):
        if kind == "error":
            raise LLMError("模拟识别失败")
        return PhotoScan(kind, None, [])

    monkeypatch.setattr(tasks, "scan_photo", scan)
    with new_session() as db:
        before = (db.query(Food).count(), db.query(MealEntry).count())
        html = photo(client).text
        assert ("模拟识别失败" if kind == "error" else "照片里没认出食物或营养成分表，换个角度再拍一张") in html
        assert 'data-keep-add-open="1"' in html and 'id="quick-confirm"' not in html
        assert before == (db.query(Food).count(), db.query(MealEntry).count())


@pytest.mark.parametrize("force,kind", [("meal", "一餐饭菜"), ("label", "营养成分表")])
def test_force(monkeypatch, force, kind):
    cfg = LLMSettings(base_url="http://llm.test/v1", api_key="test", model="vlm")
    monkeypatch.setattr(tasks, "load_llm", lambda db: cfg)
    monkeypatch.setattr(tasks, "complete_json", lambda cfg, **kw: kw)
    result = tasks.scan_photo(None, SAMPLE_PNG, FORM["text"], force)
    assert result["user"] == FORM["text"] + f"\n用户确认这是{kind}，请按这一类识别"
    assert result["images"] == [SAMPLE_PNG] and result["schema"] is PhotoScan


@pytest.mark.parametrize("path", ["/diary/photo", "/foods/label/scan"])
def test_image_checks(client, path):
    for mime, content in [("text/plain", b"x"), ("image/png", b"bad"), ("image/png", b"x" * 4194305)]:
        resp = client.post(path, data=FORM, files={"image": ("test.png", content, mime)})
        assert resp.status_code == 400


def test_camera_and_message():
    html = (APP_DIR / "templates/partials/diary_day.html").read_text(encoding="utf8")
    assert 'data-scan-url="/diary/photo" title="拍照识别：饭菜或营养成分表" aria-label="拍照识别"' in html
    assert NOT_FOUND_MESSAGE == "没认出营养成分表。如果拍的是饭菜，请到饮食页的快速录入里拍照记一餐。"
