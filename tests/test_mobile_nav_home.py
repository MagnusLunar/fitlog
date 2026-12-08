"""任务 032：手机底部导航 A、＋ 抽屉、更多页、最近食物一键添加、手机首页测试。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

from app.core.nutrition import Nutrition
from app.models import Food, FoodPortion, MealEntry, Plan, WaterLog
from app.services import diary as diary_service
from app.templating import mobile_nav_active
from app.timeutil import get_tz, today_local
from app.web import TestClient


@pytest.fixture()
def db(app):
    from app.db import new_session

    session = new_session()
    yield session
    session.rollback()
    session.close()


def _extract_tabbar(html: str) -> str:
    m = re.search(r'<nav class="tabbar"[^>]*>(.*?)</nav>', html, re.S)
    assert m, "未找到底部导航 .tabbar"
    return m.group(1)


def test_more_page_normal_and_app_mode(client, app, monkeypatch):
    """正常模式 /more 返回 200 且带退出登录；APP 模式不显示退出登录。"""
    resp = client.get("/more")
    assert resp.status_code == 200
    for text in ("身体与习惯", "体重与围度", "计划", "回顾与分析", "周期回顾", "AI 总结", "应用", "设置", "退出登录"):
        assert text in resp.text, text
    # 手机底部导航应高亮「更多」
    tabbar = _extract_tabbar(resp.text)
    assert re.search(r'href="/more"[^>]*aria-current="page"', tabbar)

    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)
    with TestClient(app, follow_redirects=False) as app_client:
        app_resp = app_client.get("/more")
        assert app_resp.status_code == 200
        assert "体重与围度" in app_resp.text
        assert "退出登录" not in app_resp.text


def test_mobile_tabbar_items_and_active_mapping(client):
    """底部导航固定 5 格（首页、饮食、＋、运动、更多），各子路由高亮归属正确。"""
    html = client.get("/").text
    tabbar = _extract_tabbar(html)
    links = re.findall(r'<a href="([^"]+)"', tabbar)
    assert links == ["/", "/diary", "/exercise", "/more"]
    assert 'data-plus-toggle' in tabbar
    assert 'id="plus-sheet"' in html
    assert 'hx-get="/diary/quick-foods?kind=frequent"' in html
    assert 'hx-get="/diary/quick-foods?kind=favorite"' in html
    assert '/diary/recent-foods' not in html
    assert client.get("/diary/recent-foods").status_code == 404

    # 高亮归属逻辑覆盖
    cases = [
        ("/", "/"),
        ("/diary", "/diary"),
        ("/foods", "/diary"),
        ("/foods/12", "/diary"),
        ("/recipes", "/diary"),
        ("/exercise", "/exercise"),
        ("/exercise/days", "/exercise"),
        ("/exercise/workout/new", "/exercise"),
        ("/movements", "/exercise"),
        ("/weight", "/more"),
        ("/plans", "/more"),
        ("/plans/new", "/more"),
        ("/reports", "/more"),
        ("/balance", "/more"),
        ("/ai", "/more"),
        ("/settings", "/more"),
        ("/more", "/more"),
    ]
    for path, expected in cases:
        active = [href for href in ("/", "/diary", "/exercise", "/more") if mobile_nav_active(path, href)]
        assert active == [expected], f"{path} -> {active} != [{expected}]"

    # 实际渲染检查几个代表路由
    for path, expected in (("/", "/"), ("/foods", "/diary"), ("/movements", "/exercise"),
                           ("/weight", "/more"), ("/plans", "/more"), ("/settings", "/more")):
        page = client.get(path)
        assert page.status_code == 200, path
        tb = _extract_tabbar(page.text)
        assert re.search(rf'href="{re.escape(expected)}"[^>]*aria-current="page"', tb), (path, expected)


def test_default_meal_fixed_hours():
    """固定时间验证 default_meal 返回正确餐次。"""
    tz = get_tz()
    cases = [
        (1, "night"),
        (3, "night"),
        (7, "breakfast"),
        (9, "breakfast"),
        (10, "snack_am"),
        (12, "lunch"),
        (13, "lunch"),
        (15, "snack"),
        (18, "dinner"),
        (20, "dinner"),
        (22, "night"),
    ]
    for hour, expected in cases:
        dt = datetime(2026, 12, 5, hour, 30, tzinfo=tz)
        assert diary_service.default_meal(dt) == expected


def test_frequent_foods_window_sort_deleted_limit_and_last_grams(client, db):
    """「常用」：30 天外不算、按次数排序、次数相同时最近吃的在前、删除/停用不出现、最多 6 个、克数取最后一次。"""
    today = today_local()
    base_dt = datetime(2026, 12, 1, 8, 0, 0)
    created_foods: list[Food] = []
    created_entries: list[MealEntry] = []
    try:
        # 造 9 种食物：
        # 0: 近30天吃 3 次（最后克数 150g）-> 第 1
        # 1: 近30天吃 2 次，最后在 today -> 第 2（同为 2 次但比食物 2 更近）
        # 2: 近30天吃 2 次，最后在 today-5 -> 第 3
        # 3..6: 近30天各吃 1 次，日期依次为 today-1, today-2, today-3, today-4 -> 3,4,5 进前6，6 被截断
        # 7: 31 天前吃了 5 次（超出 30 天窗口，不该算入）
        # 8: 近30天吃 4 次，但随后被删除 -> 不出现
        # 9: 近30天吃 4 次，但停用 active=False -> 不出现
        for i in range(10):
            f = Food(name=f"037常用测试{i}", name_norm=f"037常用测试{i}", state="na", source="manual")
            f.set_per100(Nutrition(kcal=100 + i * 10, protein=10, fat=5, carbs=15))
            db.add(f)
            db.flush()
            created_foods.append(f)

        rows = [
            # 食物 0：3 次，最新在 today，克数 150g
            (0, today - timedelta(days=10), 80.0, 1),
            (0, today - timedelta(days=3), 90.0, 2),
            (0, today, 150.0, 3),
            # 食物 1：2 次，最新 today
            (1, today - timedelta(days=6), 100.0, 4),
            (1, today, 125.0, 5),
            # 食物 2：2 次，最新 today-5
            (2, today - timedelta(days=8), 100.0, 6),
            (2, today - timedelta(days=5), 110.0, 7),
            # 食物 3..6：各 1 次
            (3, today - timedelta(days=1), 60.0, 8),
            (4, today - timedelta(days=2), 70.0, 9),
            (5, today - timedelta(days=3), 80.0, 10),
            (6, today - timedelta(days=4), 90.0, 11),
            # 食物 7：31 天前 5 次（超出 30 天窗口）
            (7, today - timedelta(days=31), 200.0, 12),
            (7, today - timedelta(days=32), 200.0, 13),
            (7, today - timedelta(days=33), 200.0, 14),
            (7, today - timedelta(days=34), 200.0, 15),
            (7, today - timedelta(days=35), 200.0, 16),
            # 食物 8：4 次，后面硬删除
            (8, today, 100.0, 17),
            (8, today, 100.0, 18),
            (8, today, 100.0, 19),
            (8, today, 100.0, 20),
            # 食物 9：4 次，后面停用
            (9, today, 100.0, 21),
            (9, today, 100.0, 22),
            (9, today, 100.0, 23),
            (9, today, 100.0, 24),
        ]
        for idx, day, grams, mins in rows:
            e = diary_service.add_entry(db, day, "lunch", created_foods[idx], grams, commit=False)
            e.created_at = base_dt + timedelta(minutes=mins)
            created_entries.append(e)
        db.commit()

        # 硬删除食物 8（meal_entries.food_id 变 NULL），停用食物 9
        db.delete(created_foods[8])
        created_foods[9].active = False
        db.commit()

        items = diary_service.frequent_foods(db, days=30, limit=6)
        assert len(items) == 6
        assert [it.food_id for it in items] == [
            created_foods[0].id,
            created_foods[1].id,
            created_foods[2].id,
            created_foods[3].id,
            created_foods[4].id,
            created_foods[5].id,
        ]
        assert items[0].grams == pytest.approx(150.0)
        assert items[1].grams == pytest.approx(125.0)
        assert items[0].kcal == pytest.approx(150.0)

        # 通过路由 GET /diary/quick-foods?kind=frequent 检查渲染
        partial = client.get("/diary/quick-foods", params={"kind": "frequent"})
        assert partial.status_code == 200
        ids = [int(x) for x in re.findall(r'data-recent-add="(\d+)"', partial.text)]
        assert ids == [it.food_id for it in items]
        assert "037常用测试0" in partial.text
        assert "150 g" in partial.text
        assert '<span class="u">kcal</span>' in partial.text
        assert "037常用测试6" not in partial.text
        assert "037常用测试7" not in partial.text
        assert "037常用测试8" not in partial.text
        assert "037常用测试9" not in partial.text
    finally:
        for e in created_entries:
            row = db.get(MealEntry, e.id)
            if row is not None:
                db.delete(row)
        for f in created_foods:
            row = db.get(Food, f.id)
            if row is not None:
                db.delete(row)
        db.commit()


def test_favorite_foods_empty_ordering_portions_more_link_and_undo(client, db, monkeypatch):
    """「收藏」空态、排序、默认克数（记录/份量/100g）、超过 6 个显示全部收藏、recent-add 返回 id 并可删除撤销。"""
    today = today_local()
    # 先暂存已有收藏食物，测试结束后恢复，确保空态测试干净
    prev_fav_ids = [f.id for f in db.query(Food).filter(Food.favorite.is_(True)).all()]
    created_foods: list[Food] = []
    created_entries: list[MealEntry] = []
    try:
        for fid in prev_fav_ids:
            db.get(Food, fid).favorite = False
        db.commit()

        # 1. 没有收藏时显示空态提示
        empty_resp = client.get("/diary/quick-foods", params={"kind": "favorite"})
        assert empty_resp.status_code == 200
        assert "还没有收藏 · 在食物库点 ☆ 收藏常吃的食物" in empty_resp.text
        assert "全部收藏" not in empty_resp.text

        # 2. 建 1 个非收藏食物 + 7 个收藏食物：
        #    fav0: 吃过（克数 135g，today）-> 排第 1
        #    fav1: 吃过（克数 85g，today-2）-> 排第 2
        #    fav2: 没吃过，有份量「1 瓶 = 250g」「半瓶 = 125g」，名字 "037A份量收藏" -> 用 250g，排第 3
        #    fav3: 没吃过，无份量，名字 "037B默认收藏" -> 用 100g，排第 4
        #    fav4..fav6: 没吃过，名字 "037C".."037E" -> 排 5、6，第 7 个被截断并触发「全部收藏 ›」
        non_fav = Food(name="037非收藏食物", name_norm="037非收藏食物", state="na", source="manual", favorite=False)
        non_fav.set_per100(Nutrition(kcal=200, protein=10, fat=5, carbs=20))
        db.add(non_fav)
        db.flush()
        created_foods.append(non_fav)

        specs = [
            ("037Z最近吃收藏", 140, []),
            ("037Y较早吃收藏", 120, []),
            ("037A份量收藏", 60, [("1 瓶", 250.0), ("半瓶", 125.0)]),
            ("037B默认收藏", 150, []),
            ("037C收藏五", 100, []),
            ("037D收藏六", 100, []),
            ("037E收藏七", 100, []),
        ]
        favs: list[Food] = []
        for name, kcal, portions in specs:
            f = Food(name=name, name_norm=name, state="na", source="manual", favorite=True)
            f.set_per100(Nutrition(kcal=kcal, protein=10, fat=5, carbs=15))
            for idx, (plabel, pgrams) in enumerate(portions):
                f.portions.append(FoodPortion(label=plabel, grams=pgrams, sort=idx))
            db.add(f)
            db.flush()
            created_foods.append(f)
            favs.append(f)

        e1 = diary_service.add_entry(db, today - timedelta(days=2), "breakfast", favs[1], 85.0, commit=False)
        e2 = diary_service.add_entry(db, today, "breakfast", favs[0], 135.0, commit=False)
        e_non = diary_service.add_entry(db, today, "breakfast", non_fav, 90.0, commit=False)
        created_entries.extend([e1, e2, e_non])
        db.commit()

        # 超过 6 个收藏：只出 6 个且显示「全部收藏 ›」指向 /foods?favorite=1
        fav_resp = client.get("/diary/quick-foods", params={"kind": "favorite"})
        assert fav_resp.status_code == 200
        ids = [int(x) for x in re.findall(r'data-recent-add="(\d+)"', fav_resp.text)]
        assert ids == [favs[0].id, favs[1].id, favs[2].id, favs[3].id, favs[4].id, favs[5].id]
        assert "037非收藏食物" not in fav_resp.text
        assert "037E收藏七" not in fav_resp.text
        assert "135 g" in fav_resp.text
        assert "250 g" in fav_resp.text
        assert "100 g" in fav_resp.text
        assert 'href="/foods?favorite=1"' in fav_resp.text
        assert "全部收藏 ›" in fav_resp.text

        # 取消第 7 个的收藏后恰好 6 个：不再显示「全部收藏」
        favs[6].favorite = False
        db.commit()
        fav6_resp = client.get("/diary/quick-foods", params={"kind": "favorite"})
        assert fav6_resp.status_code == 200
        assert "全部收藏" not in fav6_resp.text

        # 3. 固定时间为 12:15（午餐），测试 POST /diary/recent-add：
        #    (a) 吃过的食物 fav0 -> 用 135 g；返回 entry_id，并可用 /diary/entries/{id}/delete 撤销删除
        fixed_lunch = datetime(2026, 12, 5, 12, 15, tzinfo=get_tz())
        monkeypatch.setattr(diary_service, "now_local", lambda tz=None: fixed_lunch)

        resp = client.post("/diary/recent-add", data={"food_id": str(favs[0].id)})
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["ok"] is True
        assert payload["meal"] == "lunch"
        assert payload["grams"] == pytest.approx(135.0)
        assert payload["message"] == "已添加 037Z最近吃收藏 135 g 到午餐"
        entry_id = payload["entry_id"]
        assert isinstance(entry_id, int)

        db.expire_all()
        added = db.get(MealEntry, entry_id)
        assert added is not None
        assert added.local_date == today
        assert added.meal == "lunch"
        assert added.grams == pytest.approx(135.0)

        # 用返回的 entry_id 删除（撤销）后记录消失
        del_resp = client.post(f"/diary/entries/{entry_id}/delete")
        assert del_resp.status_code == 200
        db.expire_all()
        assert db.get(MealEntry, entry_id) is None

        #    (b) 没吃过但有份量的收藏食物 fav2 -> 用第一个份量 250 g
        resp_p = client.post("/diary/recent-add", data={"food_id": str(favs[2].id)})
        assert resp_p.status_code == 200
        p_data = resp_p.json()
        assert p_data["ok"] is True
        assert p_data["grams"] == pytest.approx(250.0)
        assert p_data["message"] == "已添加 037A份量收藏 250 g 到午餐"
        created_entries.append(db.get(MealEntry, p_data["entry_id"]))

        #    (c) 没吃过也无份量的收藏食物 fav3 -> 用默认 100 g
        resp_d = client.post("/diary/recent-add", data={"food_id": str(favs[3].id)})
        assert resp_d.status_code == 200
        d_data = resp_d.json()
        assert d_data["ok"] is True
        assert d_data["grams"] == pytest.approx(100.0)
        assert d_data["message"] == "已添加 037B默认收藏 100 g 到午餐"
        created_entries.append(db.get(MealEntry, d_data["entry_id"]))

        # 4. 跨站 Origin 应被 check_origin 拦下（403），非法 food_id 返回 400
        blocked = client.post(
            "/diary/recent-add",
            data={"food_id": str(favs[0].id)},
            headers={"Host": "testserver", "Origin": "http://evil.example"},
        )
        assert blocked.status_code == 403
        bad = client.post("/diary/recent-add", data={"food_id": "abc"})
        assert bad.status_code == 400
    finally:
        for e in created_entries:
            if e is None:
                continue
            row = db.get(MealEntry, e.id)
            if row is not None:
                db.delete(row)
        for f in created_foods:
            row = db.get(Food, f.id)
            if row is not None:
                db.delete(row)
        for fid in prev_fav_ids:
            row = db.get(Food, fid)
            if row is not None:
                row.favorite = True
        db.commit()


def test_plus_drawer_water_300ml_and_deep_links(client, db):
    """＋ 抽屉 +300ml 记水成功；/diary?add=dinner 预选晚餐；/exercise?quick=1 打开快速添加弹窗。"""
    today = today_local()
    try:
        client.post("/water", data={"total": "0"})
        r = client.post("/water", data={"add": "300"})
        assert r.status_code == 200
        db.expire_all()
        log = db.get(WaterLog, today)
        assert log is not None and log.ml == pytest.approx(300.0)

        diary_resp = client.get("/diary", params={"add": "dinner"})
        assert diary_resp.status_code == 200
        assert '<input type="hidden" name="meal" value="dinner" data-meal-sync>' in diary_resp.text

        ex_resp = client.get("/exercise", params={"quick": "1"})
        assert ex_resp.status_code == 200
        assert 'id="quick-add-dialog"' in ex_resp.text
        assert 'data-open="true"' in ex_resp.text
    finally:
        client.post("/water", data={"total": "0"})


def test_mobile_home_sections_present_alongside_desktop(client):
    """首页同时包含手机版总览（hm-top / hm-cards）和电脑版总览（home-bento），由 CSS 按宽度二选一。"""
    html = client.get("/").text
    assert 'class="hm-top"' in html
    assert 'class="hm-cards"' in html
    assert 'class="hm-hero"' in html
    assert 'class="card hm-macros"' in html
    assert 'class="hm-minis"' in html
    assert 'class="hm-dots"' in html
    assert 'class="bento home-bento"' in html
    assert 'page-home' in html


def test_mobile_home_plans_row_scroll_threshold_and_units(client, db):
    """首页手机版：计划数 ≤5 不带 is-scroll，>5 带上 is-scroll；数字均带单位简称。"""
    existing = db.query(Plan).all()
    created: list[Plan] = []
    try:
        # 先补足到恰好 2 个计划（若已有计划则按总数控制）
        base_cnt = len(existing)
        if base_cnt == 0:
            for i in range(2):
                p = Plan(name=f"035测试计划{i}", emoji="📋", kind="count", times="[]", daily_count=1, weekdays="1111111", sort_order=100 + i)
                db.add(p)
                created.append(p)
            db.commit()

        # 当前 ≤5 个计划：不应带 is-scroll
        if len(existing) + len(created) <= 5:
            html_le5 = client.get("/").text
            assert 'class="hm-plans-row"' in html_le5
            assert 'class="hm-plans-row is-scroll"' not in html_le5

        # 补到 6 个计划：应带上 is-scroll
        need = max(0, 6 - (len(existing) + len(created)))
        for i in range(need):
            p = Plan(name=f"035超五计划{i}", emoji="💊", kind="count", times="[]", daily_count=1, weekdays="1111111", sort_order=200 + i)
            db.add(p)
            created.append(p)
        db.commit()

        html_gt5 = client.get("/").text
        assert 'class="hm-plans-row is-scroll"' in html_gt5
        # 单位简称：饮水小卡带 ml，运动小卡带 kcal，三大营养素带 g，钠带 mg
        hm = html_gt5.split('<div class="hm-cards">')[1].split('<div class="bento home-bento">')[0]
        assert '<span class="u">ml</span>' in hm
        assert '<span class="u">kcal</span>' in hm
        assert '<span class="u">g</span>' in hm
        assert '<span class="u">mg</span>' in hm
    finally:
        for p in created:
            row = db.get(Plan, p.id)
            if row is not None:
                db.delete(row)
        db.commit()


def test_quick_sheet_fragment_and_recent_add_custom_grams_meal(client, db, monkeypatch):
    """任务 044：GET /diary/quick-sheet 返回每 100g 营养、份量胶囊、默认克数/餐次；POST /diary/recent-add 支持 grams/meal 及校验。"""
    today = today_local()
    food = Food(
        name="044测试鸡蛋",
        name_norm="044测试鸡蛋",
        state="cooked",
        category="肉蛋",
        kcal=143,
        protein=12.6,
        fat=8.8,
        carbs=2.8,
        active=True,
    )
    food.portions = [
        FoodPortion(label="1 个", grams=50, sort=0),
        FoodPortion(label="2 个", grams=100, sort=1),
        FoodPortion(label="半盘", grams=150, sort=2),
        FoodPortion(label="超出第四个", grams=300, sort=3),
    ]
    db.add(food)
    db.commit()
    created_entries: list[int] = []
    try:
        # 制造上次记录（120 g）
        prev = diary_service.add_entry(db, today - timedelta(days=1), "breakfast", food, 120)
        created_entries.append(prev.id)

        fixed_lunch = datetime(2026, 12, 6, 12, 30, tzinfo=get_tz())
        monkeypatch.setattr(diary_service, "now_local", lambda tz=None: fixed_lunch)

        # 1. GET /diary/quick-sheet?food_id= 返回完整片段
        resp = client.get("/diary/quick-sheet", params={"food_id": str(food.id)})
        assert resp.status_code == 200
        html = resp.text
        assert f'data-food-id="{food.id}"' in html
        assert 'data-kcal-100="143.0"' in html or 'data-kcal-100="143"' in html
        assert 'data-protein-100="12.6"' in html
        assert 'data-fat-100="8.8"' in html
        assert 'data-carbs-100="2.8"' in html
        assert 'value="120"' in html
        assert 'data-meal="lunch"' in html
        assert "添加到午餐" in html
        assert "上次 120 g" in html
        assert "1 个" in html and "2 个" in html and "半盘" in html
        assert "超出第四个" not in html  # 常用份量最多 3 个
        assert ">100 g<" in html
        assert "每 100 g · 143 kcal" in html

        # 非法 / 不存在 food_id
        assert client.get("/diary/quick-sheet", params={"food_id": "abc"}).status_code == 400
        assert client.get("/diary/quick-sheet", params={"food_id": "9999999"}).status_code == 404

        # 2. POST /diary/recent-add 带 grams 和 meal
        add_resp = client.post(
            "/diary/recent-add",
            data={"food_id": str(food.id), "grams": "180", "meal": "dinner"},
        )
        assert add_resp.status_code == 200
        payload = add_resp.json()
        assert payload["ok"] is True
        assert payload["grams"] == pytest.approx(180.0)
        assert payload["meal"] == "dinner"
        assert payload["message"] == "已添加 044测试鸡蛋（熟） 180 g 到晚餐"
        created_entries.append(payload["entry_id"])

        db.expire_all()
        entry = db.get(MealEntry, payload["entry_id"])
        assert entry is not None
        assert entry.local_date == today
        assert entry.meal == "dinner"
        assert entry.grams == pytest.approx(180.0)

        # 3. 不带 grams / meal 时保持默认行为（上次 180g、当前午餐）
        def_resp = client.post("/diary/recent-add", data={"food_id": str(food.id)})
        assert def_resp.status_code == 200
        def_data = def_resp.json()
        assert def_data["ok"] is True
        assert def_data["meal"] == "lunch"
        assert def_data["grams"] == pytest.approx(180.0)
        created_entries.append(def_data["entry_id"])

        # 4. 非法克数与非法餐次被拒绝
        for bad_grams in ("0", "0.5", "-10", "5001", "abc"):
            r = client.post("/diary/recent-add", data={"food_id": str(food.id), "grams": bad_grams, "meal": "lunch"})
            assert r.status_code == 400
            body = r.json()
            assert body["ok"] is False and body["detail"]

        r_bad_meal = client.post("/diary/recent-add", data={"food_id": str(food.id), "grams": "100", "meal": "brunch"})
        assert r_bad_meal.status_code == 400
        body_meal = r_bad_meal.json()
        assert body_meal["ok"] is False and "餐次" in body_meal["detail"]
    finally:
        for eid in created_entries:
            row = db.get(MealEntry, eid)
            if row is not None:
                db.delete(row)
        f_row = db.get(Food, food.id)
        if f_row is not None:
            db.delete(f_row)
        db.commit()
