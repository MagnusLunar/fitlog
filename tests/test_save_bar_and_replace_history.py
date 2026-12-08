"""任务 041：手机端保存条定位与整页表单无新增历史提交（data-replace-history）。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT / "app" / "templates"
CSS_FILE = ROOT / "app" / "static" / "css" / "theme.css"
APP_JS_FILE = ROOT / "app" / "static" / "js" / "app.js"
PLANS_JS_FILE = ROOT / "app" / "static" / "js" / "plans-form.js"
DATEPICKER_JS_FILE = ROOT / "app" / "static" / "js" / "datepicker.js"

FORM_TAG_RE = re.compile(r"<form\b[^>]*>", re.IGNORECASE | re.DOTALL)
METHOD_POST_RE = re.compile(r'\bmethod\s*=\s*["\']?post["\']?', re.IGNORECASE)
ACTION_RE = re.compile(r'\baction\s*=\s*"([^"]*)"', re.IGNORECASE)
REPLACE_HISTORY_RE = re.compile(r"\bdata-replace-history\b")


def _scan_post_forms() -> list[tuple[str, str, bool]]:
    """返回所有模板中 method=post 的表单：(相对路径, action 原文, 是否带 data-replace-history)。"""
    results: list[tuple[str, str, bool]] = []
    for path in sorted(TEMPLATES_DIR.rglob("*.html")):
        rel = path.relative_to(TEMPLATES_DIR).as_posix()
        text = path.read_text(encoding="utf-8")
        for match in FORM_TAG_RE.finditer(text):
            tag = match.group(0)
            if not METHOD_POST_RE.search(tag):
                continue
            act_m = ACTION_RE.search(tag)
            action = act_m.group(1) if act_m else ""
            has_attr = bool(REPLACE_HISTORY_RE.search(tag))
            results.append((rel, action, has_attr))
    return results


# 明确不应加 data-replace-history 的 POST 表单：(模板相对路径, action 原文)
EXPECTED_EXCLUDED: set[tuple[str, str]] = {
    # 认证 / 登出 / 首次设置
    ("base.html", "/logout"),
    ("more.html", "/logout"),
    ("login.html", "/login"),
    ("setup.html", "/setup"),
    # 恢复备份（整库替换）
    ("partials/settings_data.html", "/settings/restore"),
    # 从列表/记录页进入新建或编辑页（保留列表页在历史栈中）
    ("movements.html", "/movements/ai"),
    ("training_days.html", "/exercise/days/{{ d.id }}/copy"),
    ("partials/exercise_body.html", "/exercise/days/from-workout/{{ e.id }}"),
}

# 明确必须加 data-replace-history 的关键表单（覆盖编辑/新建/删除/批量/原地操作）
EXPECTED_INCLUDED: set[tuple[str, str]] = {
    ("food_form.html", "{{ '/foods/' ~ food.id if food else '/foods' }}"),
    ("food_form.html", "/foods/{{ food.id }}/estimate"),
    ("food_form.html", "/foods/{{ food.id }}/merge"),
    ("food_form.html", "/foods/{{ food.id }}/active"),
    ("food_form.html", "/foods/{{ food.id }}/delete"),
    ("recipe_form.html", "{{ '/recipes/' ~ recipe.id if recipe else '/recipes' }}"),
    ("recipe_form.html", "/foods/{{ recipe.food_id }}/active"),
    ("recipe_form.html", "/foods/{{ recipe.food_id }}/delete"),
    ("movement_form.html", "/movements/ai"),
    ("movement_form.html", "{{ '/movements/' ~ movement.id if movement else '/movements' }}"),
    ("movement_form.html", "/movements/{{ movement.id }}/active"),
    ("movement_form.html", "/movements/{{ movement.id }}/delete"),
    ("plan_form.html", "{{ '/plans/' ~ plan.id if plan else '/plans' }}"),
    ("training_day_form.html", "{{ '/exercise/days/' ~ day.id if day else '/exercise/days' }}"),
    ("workout_form.html", "{{ '/exercise/workout/' ~ workout.id if workout else '/exercise/workout' }}"),
    ("partials/food_categorize_result.html", "/foods/categorize/apply"),
    ("partials/food_table.html", "/foods/bulk"),
    ("partials/movement_table.html", "/movements/bulk"),
    ("partials/plans_today.html", "/plans/quick/water"),
    ("partials/plans_today.html", "/plans/quick/rehab"),
    ("evaluation.html", "/exercise/evaluation/generate"),
    ("evaluation.html", "/exercise/evaluation/{{ report.id }}/proposals/{{ c.index }}/apply"),
    ("evaluation.html", "/exercise/evaluation/{{ report.id }}/proposals/{{ c.index }}/dismiss"),
    ("evaluation.html", "/exercise/evaluation/{{ report.id }}/delete"),
}


def test_all_post_forms_replace_history_classification():
    """全量扫描模板中所有 method=post 表单：应加的都加了，下载/登录/登出/恢复备份及列表入口没加。"""
    forms = _scan_post_forms()
    assert len(forms) == 36, f"非 htmx POST 表单数量变化（当前 {len(forms)}），请更新清单"

    included_seen: set[tuple[str, str]] = set()
    excluded_seen: set[tuple[str, str]] = set()

    for rel, action, has_attr in forms:
        key = (rel, action)
        if key in EXPECTED_EXCLUDED:
            assert not has_attr, f"{rel} ({action}) 不应加 data-replace-history"
            excluded_seen.add(key)
        else:
            assert key in EXPECTED_INCLUDED, f"发现未登记的 POST 表单：{rel} ({action})"
            assert has_attr, f"{rel} ({action}) 缺少 data-replace-history"
            included_seen.add(key)

    assert included_seen == EXPECTED_INCLUDED
    assert excluded_seen == EXPECTED_EXCLUDED


def test_rendered_pages_replace_history_attrs(client):
    """抽查实际渲染出的编辑表单带 data-replace-history，登出与恢复备份表单不带。"""
    for url in (
        "/foods/new",
        "/recipes/new",
        "/movements/new",
        "/plans/new",
        "/exercise/days/new",
        "/exercise/workout/new",
    ):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "data-replace-history" in resp.text, f"{url} 未渲染 data-replace-history"

    settings_html = client.get("/settings").text
    restore_tags = [
        m.group(0)
        for m in FORM_TAG_RE.finditer(settings_html)
        if "/settings/restore" in m.group(0)
    ]
    assert restore_tags, "设置页应包含恢复备份表单"
    for tag in restore_tags:
        assert "data-replace-history" not in tag

    more_html = client.get("/more").text
    logout_tags = [
        m.group(0)
        for m in FORM_TAG_RE.finditer(more_html)
        if "/logout" in m.group(0)
    ]
    for tag in logout_tags:
        assert "data-replace-history" not in tag


def test_mobile_save_bar_css_and_scripts():
    """手机端保存条使用导航高度与 ＋ 凸出变量定位在导航上方，层级在内容之上、导航和抽屉之下。"""
    css = CSS_FILE.read_text(encoding="utf-8")
    assert ":root, :root:not([data-theme=dark])" in css
    assert "--tabbar-height: 58px;" in css
    assert "--tabbar-plus-protrude: 16px;" in css
    assert "--save-bar-bottom: calc(var(--tabbar-height) + var(--app-inset-bottom, env(safe-area-inset-bottom, 0px)) + var(--tabbar-plus-protrude) + 6px);" in css

    # 导航高度统一用变量，手机区不再出现写死的 calc(58px + ...)
    assert "calc(58px + var(--app-inset-bottom" not in css

    m = re.search(
        r"\.save-bar\s*\{\s*bottom:\s*var\(--save-bar-bottom\);\s*z-index:\s*(\d+);",
        css,
        re.DOTALL,
    )
    assert m is not None, "未找到手机端 .save-bar 的 bottom/z-index 规则"
    z_idx = int(m.group(1))
    assert 5 < z_idx < 35, f"手机端 .save-bar z-index={z_idx} 应在内容之上、抽屉/导航之下"

    app_js = APP_JS_FILE.read_text(encoding="utf-8")
    assert "data-replace-history" in app_js
    assert "location.replace" in app_js
    assert "DOMParser" in app_js
    assert "fitlog:main-swapped" in app_js
    assert "fitlog:main-swapped" in PLANS_JS_FILE.read_text(encoding="utf-8")
    assert "fitlog:main-swapped" in DATEPICKER_JS_FILE.read_text(encoding="utf-8")
