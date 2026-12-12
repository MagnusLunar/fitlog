"""任务 067：饮食页饮水卡常用杯量、自定义量与去掉饮食页长按改量。"""

from __future__ import annotations

import re

import pytest

from app import settings_store
from app.models import WaterLog
from app.settings_store import QuickSettings
from app.timeutil import today_local


@pytest.fixture(autouse=True)
def _clean(client):
    from app.db import new_session

    def wipe():
        with new_session() as s:
            for row in s.query(WaterLog).all():
                s.delete(row)
            s.commit()
            settings_store.save(s, QuickSettings())

    wipe()
    yield
    wipe()


def _diary_water_block(html: str) -> str:
    m = re.search(r'<article id="diary-water".*?</article>', html, re.S)
    assert m, "未找到 #diary-water"
    return m.group(0)


def _plus_sheet_block(html: str) -> str:
    m = re.search(r'<div id="plus-sheet".*?<div class="plus-seg"', html, re.S)
    assert m, "未找到 #plus-sheet"
    return m.group(0)


def test_diary_water_has_presets_custom_input_and_no_long_press_edit(client):
    html = client.get("/diary").text
    card = _diary_water_block(html)

    # 5 个常用杯量按钮
    vals = re.findall(r'data-water-add="(\d+)"', card)
    assert vals == ["100", "200", "250", "330", "500"]
    for v in vals:
        assert f">{'+' + v}</button>" in card

    # 自定义输入、提交按钮与错误提示占位
    assert "data-water-custom-input" in card
    assert "data-water-custom-submit" in card
    assert 'data-water-custom-err role="alert" hidden' in card

    # 「改当天总量」折叠表单保留
    assert "<details class=\"water-total-details\">" in card
    assert "改当天总量" in card
    assert 'name="total"' in card

    # 饮食页饮水卡里没有长按输入框，+N 按钮的 aria-label 不含「长按」
    assert "data-plus-water-edit" not in card
    plus_btns = re.findall(r'<button[^>]*data-plus-water="[^"]+"[^>]*>', card)
    assert len(plus_btns) == 2
    for btn in plus_btns:
        assert "长按" not in btn


def test_plus_sheet_retains_water_long_press_edit(client):
    html = client.get("/diary").text
    sheet = _plus_sheet_block(html)
    assert "data-plus-water-edit" in sheet
    assert "data-plus-water-input" in sheet
    assert "长按改量" in sheet


def test_post_water_add_presets_and_custom_amount_accumulate(client):
    from app.db import new_session

    today = today_local().isoformat()
    r1 = client.post("/water", data={"add": "250", "date": today})
    assert r1.status_code == 200
    assert "<strong>250</strong>" in r1.text

    r2 = client.post("/water", data={"add": "37", "date": today})
    assert r2.status_code == 200
    assert "<strong>287</strong>" in r2.text

    with new_session() as s:
        row = s.get(WaterLog, today_local())
        assert row is not None and row.ml == pytest.approx(287.0)


def test_diary_water_skips_preset_matching_quick_water_ml(client):
    resp = client.post("/settings/quick-water", data={"ml": "250"})
    assert resp.status_code == 200 and resp.json()["ml"] == 250
    try:
        card = _diary_water_block(client.get("/diary").text)
        vals = re.findall(r'data-water-add="(\d+)"', card)
        assert vals == ["100", "200", "330", "500"]
        assert 'data-water-add="250"' not in card
    finally:
        client.post("/settings/quick-water", data={"ml": "300"})

