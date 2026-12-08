"""任务 061：趋势范围原地切换、月历点外面不穿透、手机日记剩余/超出、图标去重。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from app import settings_store
from app.db import new_session
from app.models import MealEntry
from app.settings_store import Goals

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "app/static/js/app.js").read_text(encoding="utf-8")
PICKER_JS = (ROOT / "app/static/js/datepicker.js").read_text(encoding="utf-8")
BOOK_PATH = "M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zM4 21a2 2 0 0 1 2-2h13M9 8h6"
OLD_LIST_PATH = "M8 6h12M8 12h12M8 18h12"
DAY = date(2020, 3, 3)


def test_home_range_links_keep_scroll(client):
    html = client.get("/").text
    nav = html.split('class="range-row"')[1].split("</nav>")[0]
    links = re.findall(r"<a [^>]*>", nav)
    assert len(links) == 4
    assert all("data-keep-scroll" in a for a in links)


def test_app_js_keep_scroll_handler():
    assert "a[data-keep-scroll]" in APP_JS
    assert "swapMainFromHtml(html, true)" in APP_JS
    assert "history.replaceState" in APP_JS
    body = APP_JS.split("function swapMainFromHtml(html, keepScroll)")[1]
    assert "if (!keepScroll) window.scrollTo(0, 0);" in body.split("\n  }\n")[0]


def test_datepicker_swallows_outside_click_in_capture_phase():
    m = re.search(r'document\.addEventListener\("click", function \(evt\) \{(.*?)\}, true\);', PICKER_JS, re.S)
    assert m, "没有捕获阶段的 click 监听"
    body = m.group(1)
    assert "close(" in body and "evt.preventDefault()" in body and "evt.stopPropagation()" in body


@pytest.fixture()
def diary_env(client):
    with new_session() as db:
        old = settings_store.load(db, Goals)
        settings_store.save(db, old.model_copy(update={"kcal": 2000.0}))
    ids: list[int] = []
    yield ids
    with new_session() as db:
        for i in ids:
            row = db.get(MealEntry, i)
            if row:
                db.delete(row)
        db.commit()
        settings_store.save(db, old)


def _add(kcal):
    with new_session() as db:
        e = MealEntry(local_date=DAY, meal="dinner", food_id=None, food_name="任务061测试", grams=100, kcal=kcal)
        db.add(e)
        db.commit()
        return e.id


def _sum_left(client):
    html = client.get("/diary", params={"date": DAY.isoformat()}).text
    return html.split('<div class="md-sum-left">')[1].split('<div class="md-sum-mb">')[0]


def test_diary_summary_under_target(client, diary_env):
    diary_env.append(_add(500))
    left = _sum_left(client)
    assert 'class="v num left"' in left and "剩余 kcal" in left
    assert "超 " not in left and "超出" not in left


def test_diary_summary_over_target(client, diary_env):
    diary_env.append(_add(2500))
    left = _sum_left(client)
    assert 'class="v num over"' in left and "超出 kcal" in left
    assert re.search(r'class="v num over">\s*500\s*<', left)
    assert "超 " not in left.replace("超出 kcal", "")
    assert "剩余" not in left


def test_css_over_not_shrunk():
    css = (ROOT / "app/static/css/theme.css").read_text(encoding="utf-8")
    for m in re.finditer(r"[^{}]*\.md-sum-left \.v\.over[^{}]*\{([^}]*)\}", css):
        assert "font-size" not in m.group(1)


def test_foods_icon_differs_from_exercise_book(client):
    diary = client.get("/diary").text
    foods_btn = diary.split('href="/foods" aria-label="食物库"')[1].split("</a>")[0]
    assert BOOK_PATH not in foods_btn and "<path" in foods_btn
    exercise = client.get("/exercise").text
    assert BOOK_PATH in exercise                       # 动作库仍是书本


def test_exercise_days_icon_not_old_list(client):
    html = client.get("/exercise").text
    btn = html.split('href="/exercise/days" aria-label="训练日"')[1].split("</a>")[0]
    assert OLD_LIST_PATH not in btn and "<path" in btn
