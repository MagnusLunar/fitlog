"""任务 033：手机饮食页甲与添加抽屉测试。"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.core.nutrition import Nutrition
from app.models import Food, MealEntry
from app.services import diary as diary_service
from app.timeutil import today_local


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def test_diary_add_lunch_preselects_lunch_in_forms(client):
    """GET /diary?add=lunch 渲染时，添加表单（快速录入与逐条添加）的餐次均预选为午餐。"""
    resp = client.get("/diary", params={"add": "lunch"})
    assert resp.status_code == 200
    html = resp.text
    # 快速录入与逐条添加两个 input[data-meal-sync]（隐藏字段）均是 lunch；餐次在标题芯片里换
    selected_lunch = re.findall(r'<input type="hidden" name="meal" value="lunch"[^>]*data-meal-sync', html)
    assert len(selected_lunch) >= 2
    assert '<span data-sheet-meal-name>午餐</span>' in html


def test_mobile_diary_and_desktop_structures_both_present(client):
    """饮食页同时渲染手机专用结构与电脑版原有结构，由 CSS 按宽度切换。"""
    today = today_local()
    past = today - timedelta(days=2)

    html_today = client.get("/diary").text
    assert "page-diary" in html_today
    # 手机专用结构
    for marker in (
        'class="md-top"',
        'class="md-week"',
        'class="card md-sum"',
        'class="md-meals"',
        'class="md-water-row"',
        'class="md-sodium"',
        'id="diary-add-scrim"',
        'id="diary-add-sheet"',
        'data-sheet-copy',
    ):
        assert marker in html_today, marker
    # 电脑版原有结构仍在
    for marker in (
        'class="folder-tabs"',
        'class="day-nav"',
        'class="week-strip"',
        'class="diary-layout"',
        'class="diary-meals"',
        'class="diary-side"',
        'class="summary b-hero tone-food"',
        'id="diary-add"',
        'id="diary-water"',
    ):
        assert marker in html_today, marker
    # 今天时不显示顶栏「今」回到今天按钮；非今天时显示
    assert 'md-today-btn' not in html_today
    html_past = client.get("/diary", params={"date": past.isoformat()}).text
    assert 'md-today-btn' in html_past
    assert 'href="/foods"' in html_past
    assert '/ai?kind=daily' not in html_past   # 饮食页不再有 AI 总结入口（任务 055）


def test_mobile_meal_grouping_entry_ops_and_copy_meta(client, db):
    """手机端餐次分组：单空餐次独立成行、连续 3 空餐次并排成一行（下午/晚餐/夜宵）；条目操作与复制昨天元数据齐全。"""
    test_day = date(2024, 9, 12)
    prev_day = test_day - timedelta(days=1)
    food = Food(name="033手机测试鸡胸肉", name_norm="033手机测试鸡胸肉", state="cooked", source="manual")
    food.set_per100(Nutrition(kcal=165, protein=31, fat=3.6, carbs=0, sodium_mg=80))
    db.add(food)
    db.commit()
    created_entries: list[MealEntry] = []
    try:
        # 前一天早餐记 2 条，验证添加抽屉里带 yesterday=2 元数据
        created_entries.append(diary_service.add_entry(db, prev_day, "breakfast", food, 100))
        created_entries.append(diary_service.add_entry(db, prev_day, "breakfast", food, 120))
        # 当天早餐 1 条、午餐 1 条；上午加餐空（单独 1 个）、下午/晚餐/夜宵连续 3 个空
        created_entries.append(diary_service.add_entry(db, test_day, "breakfast", food, 150))
        created_entries.append(diary_service.add_entry(db, test_day, "lunch", food, 200))

        html = client.get("/diary", params={"date": test_day.isoformat()}).text
        md_section = html.split('<div class="md-meals">')[1].split('<aside class="diary-side">')[0]

        # 上午加餐单独压缩成一行（显示全称「上午加餐」）
        assert 'data-mobile-meal="snack_am"' in md_section
        assert '<span class="nm">上午加餐</span>' in md_section

        # 空餐次各占一行（下午、晚餐、夜宵），不再并排
        assert 'md-empty-grid' not in md_section
        assert 'class="md-meal is-empty" data-mobile-meal="dinner"' in md_section
        assert '<span class="nm">下午加餐</span>' in md_section
        assert '<span class="nm">晚餐</span>' in md_section
        assert '<span class="nm">夜宵</span>' in md_section

        # 条目展开操作区包含改克数、移到其他餐、食物详情、删除
        assert 'data-md-entry-toggle' in md_section
        assert 'class="md-it-ops" hidden' in md_section
        assert f'/diary/entries/{created_entries[2].id}"' in md_section
        assert f'/diary/entries/{created_entries[2].id}/move"' in md_section
        assert f'/diary/entries/{created_entries[2].id}/delete"' in md_section
        assert f'href="/foods/{food.id}"' in md_section

        # 添加抽屉带早餐前一天记录数元数据 data-m-breakfast-yesterday="2"
        assert 'data-m-breakfast-yesterday="2"' in html

        # 任务 035：手机饮食页餐头、条目的热量带 kcal 单位，摘要卡三大营养素带 g，饮水快捷胶囊带 ml
        assert re.search(r'<div class="md-meal-h">.*?<span class="kc num">\d+<span class="u">kcal</span></span>', md_section, re.S)
        assert re.search(r'<button type="button" class="md-it"[^>]*>.*?<span class="kc num">\d+<span class="u">kcal</span></span>', md_section, re.S)
        md_sum = html.split('<div class="card md-sum">')[1].split('<div class="diary-layout">')[0]
        assert md_sum.count('<span class="u">g</span>') == 3
        water_row = html.split('<div class="md-water-row">')[1].split('</div>')[0]
        assert re.search(r'data-plus-water="\d+"', water_row)
        assert '200<span class="u">ml</span>' not in water_row and '500<span class="u">ml</span>' not in water_row

        # 全天无记录的日期：6 个空餐次固定各占一行
        empty_day = date(2024, 9, 10)
        empty_html = client.get("/diary", params={"date": empty_day.isoformat()}).text
        empty_md = empty_html.split('<div class="md-meals">')[1].split('<aside class="diary-side">')[0]
        assert 'md-empty-grid' not in empty_md and empty_md.count('class="md-meal is-empty"') == 6

        # 逐条添加：失败时保留 data-keep-add-open="1"，成功时带 data-added-toast 且关闭抽屉
        err_resp = client.post(
            "/diary/entries",
            data={"date": test_day.isoformat(), "meal": "dinner", "food_id": "", "grams": "100"},
        )
        assert err_resp.status_code == 200
        assert 'data-keep-add-open="1"' in err_resp.text

        ok_resp = client.post(
            "/diary/entries",
            data={"date": test_day.isoformat(), "meal": "dinner", "food_id": str(food.id), "grams": "100"},
        )
        assert ok_resp.status_code == 200
        assert 'data-keep-add-open="1"' not in ok_resp.text
        assert 'data-added-toast="已添加到晚餐"' in ok_resp.text
    finally:
        db.rollback()
        db.query(MealEntry).filter(MealEntry.food_id == food.id).delete()
        row = db.get(Food, food.id)
        if row:
            db.delete(row)
        db.commit()


def test_diary_add_after_settle_only_handles_diary_day_swap():
    """任务 039：添加抽屉的 htmx:afterSettle 只响应 #diary-day 自身或其祖先容器的替换，不误关局部刷新。"""
    src = Path("app/static/js/app.js").read_text(encoding="utf-8")
    assert "function isDiaryDaySwap(evt, diaryDay)" in src
    assert "detail.target" in src and "detail.elt" in src
    assert "node.contains(diaryDay)" in src
    m = re.search(
        r'document\.addEventListener\("htmx:afterSettle",\s*function\s*\(evt\)\s*\{(?P<body>[\s\S]*?)\n\s*\}\);',
        src,
    )
    assert m is not None
    body = m.group("body")
    assert "isDiaryDaySwap(evt, diaryDay)" in body
    assert "diaryAddCtrl.close(false)" in body
    assert not Path("app/templates/partials/plus_recent.html").exists()


def test_mobile_add_sheet_picker_layout_css_and_viewport_sync():
    """任务 039 第 2 轮：手机抽屉内逐条添加采用文档流搜索列表、单行省略、44px 行高、90dvh 上限与 visualViewport 同步。"""
    css = Path("app/static/css/theme.css").read_text(encoding="utf-8")
    assert "max-height: var(--sheet-max-h, 90dvh)" in css
    assert ".diary-add-sheet #diary-add form.add-entry .picker-results" in css
    assert "position: static" in css
    assert "max-height: 220px" in css
    assert "min-height: 44px" in css
    assert "text-overflow: ellipsis" in css
    js = Path("app/static/js/app.js").read_text(encoding="utf-8")
    assert "syncDiarySheetMaxHeight" in js
    assert "window.visualViewport" in js


def test_bottom_sheet_back_and_esc_close_top_open_sheet():
    """任务 071：popstate 和 Esc 按打开序号关最顶层抽屉，不按 bottomSheets 数组倒序。"""
    src = Path("app/static/js/app.js").read_text(encoding="utf-8")
    assert "function topOpenSheet()" in src
    assert "_openSeq" in src

    esc_bodies = [
        m.group("body")
        for m in re.finditer(
            r'document\.addEventListener\("keydown",\s*function\s*\(evt\)\s*\{\s*if\s*\(evt\.key\s*!==\s*"Escape"\)\s*return;(?P<body>[\s\S]*?)\n\s*\}\);',
            src,
        )
    ]
    assert any("topOpenSheet()" in b for b in esc_bodies)
    assert not any(re.search(r"bottomSheets\[[^\]]+\]\.isOpen\(\)", b) for b in esc_bodies)

    pop_m = re.search(
        r'window\.addEventListener\("popstate",\s*function\s*\(\)\s*\{(?P<body>[\s\S]*?)\n\s*\}\);',
        src,
    )
    assert pop_m is not None
    pop_body = pop_m.group("body")
    assert "topOpenSheet()" in pop_body
    assert pop_body.count("bottomSheets.length - 1") == 1
    assert not re.search(r"bottomSheets\[[^\]]+\]\.isOpen\(\)", pop_body)
