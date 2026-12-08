"""任务 049 验收测试：表单类页面手机压缩、字段清单一致性、ⓘ 折叠说明与记录训练去重/toast。"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from app.db import new_session
from app.models import Food, Movement, TrainingDay, TrainingDayItem


CSS_FILE = Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "theme.css"
APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "app.js"
WORKOUT_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "workout.js"
TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "app" / "templates"

# 改动前（提交 81ac6bb）实测采集的字段清单（写死防回归）
FOOD_NEW_MAIN_FIELDS: set[str] = {
    "aliases",
    "carbs",
    "category",
    "drink_water_pct",
    "fat",
    "fiber",
    "is_drink",
    "kcal",
    "name",
    "note",
    "portion_grams",
    "portion_label",
    "protein",
    "sodium_mg",
    "state",
    "sugar",
}
FOOD_MERGE_FIELDS: set[str] = {"food_id", "q"}
FOOD_ACTIVE_FIELDS: set[str] = {"active"}

MOVEMENT_AI_FIELDS: set[str] = {"name"}
MOVEMENT_MAIN_FIELDS: set[str] = {
    "aliases",
    "body_part",
    "equipment",
    "intensity",
    "log_type",
    "met",
    "name",
    "name_en",
    "note",
    "per_side",
    "primary_muscles",
    "secondary_muscles",
}
MOVEMENT_ACTIVE_FIELDS: set[str] = {"active"}


class _MainFormFieldParser(HTMLParser):
    """提取 <main> 内每个 <form> 的 action 与所有带 name 属性的表单控件集合。"""

    def __init__(self) -> None:
        super().__init__()
        self.in_main = False
        self.form_stack: list[dict] = []
        self.forms: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "main":
            self.in_main = True
            return
        if not self.in_main:
            return
        if tag == "form":
            rec = {"action": attr_map.get("action") or "", "names": set()}
            self.form_stack.append(rec)
            self.forms.append(rec)
        elif tag in ("input", "select", "textarea") and self.form_stack:
            name = attr_map.get("name")
            if name:
                self.form_stack[-1]["names"].add(name)

    def handle_endtag(self, tag: str) -> None:
        if tag == "main":
            self.in_main = False
        elif tag == "form" and self.form_stack:
            self.form_stack.pop()


def _extract_main_forms(html: str) -> dict[str, set[str]]:
    parser = _MainFormFieldParser()
    parser.feed(html)
    return {f["action"]: f["names"] for f in parser.forms}


def test_food_form_fields_unchanged(client):
    """新建食物和编辑食物表单的所有 name= 字段集合与改动前完全一致。"""
    r_new = client.get("/foods/new")
    assert r_new.status_code == 200
    forms_new = _extract_main_forms(r_new.text)
    assert forms_new["/foods"] == FOOD_NEW_MAIN_FIELDS

    with new_session() as db:
        f = Food(
            name="049测试食物字段检查",
            name_norm="049测试食物字段检查",
            state="na",
            category="其他",
            kcal=100,
            protein=10,
            fat=5,
            carbs=3,
            source="manual",
            active=True,
        )
        db.add(f)
        db.commit()
        fid = f.id
    try:
        r_edit = client.get(f"/foods/{fid}")
        assert r_edit.status_code == 200
        forms_edit = _extract_main_forms(r_edit.text)
        assert forms_edit[f"/foods/{fid}"] == FOOD_NEW_MAIN_FIELDS
        assert forms_edit[f"/foods/{fid}/merge"] == FOOD_MERGE_FIELDS
        assert forms_edit[f"/foods/{fid}/active"] == FOOD_ACTIVE_FIELDS
    finally:
        with new_session() as db:
            row = db.get(Food, fid)
            if row is not None:
                db.delete(row)
                db.commit()


def test_movement_form_fields_unchanged(client):
    """新建动作和编辑动作表单的所有 name= 字段集合与改动前完全一致。"""
    r_new = client.get("/movements/new")
    assert r_new.status_code == 200
    forms_new = _extract_main_forms(r_new.text)
    assert forms_new["/movements/ai"] == MOVEMENT_AI_FIELDS
    assert forms_new["/movements"] == MOVEMENT_MAIN_FIELDS

    with new_session() as db:
        m = Movement(
            name="049测试动作字段检查",
            name_norm="049测试动作字段检查",
            body_part="胸",
            equipment="哑铃",
            log_type="weight_reps",
            intensity="moderate",
            primary_muscles="chest",
            source="custom",
            active=True,
        )
        db.add(m)
        db.commit()
        mid = m.id
    try:
        r_edit = client.get(f"/movements/{mid}")
        assert r_edit.status_code == 200
        forms_edit = _extract_main_forms(r_edit.text)
        assert forms_edit[f"/movements/{mid}"] == MOVEMENT_MAIN_FIELDS
        assert forms_edit[f"/movements/{mid}/active"] == MOVEMENT_ACTIVE_FIELDS
    finally:
        with new_session() as db:
            row = db.get(Movement, mid)
            if row is not None:
                db.delete(row)
                db.commit()


def test_forms_info_buttons_and_texts_in_dom(client):
    """各表单页 ⓘ 按钮与折叠说明面板一一配对，说明原文均保留在 HTML DOM 中。"""
    checks = [
        (
            "/foods/new",
            "page-food-form",
            ("food-name-tip", "food-state-tip", "food-alias-tip", "food-nutri-tip", "food-portions-tip"),
            ("名称已存在时会自动加序号", "生熟重量差别大", "快速录入时，名称和别名都会用来匹配"),
        ),
        (
            "/recipes/new",
            "page-recipe-form",
            ("recipe-intro-tip", "recipe-items-tip"),
            ("做菜前称每种原料的", "油、酱料等也要算进去"),
        ),
        (
            "/movements/new",
            "page-movement-form",
            (
                "mov-ai-tip",
                "mov-name-tip",
                "mov-alias-tip",
                "mov-logtype-tip",
                "mov-perside-tip",
                "mov-int-tip",
                "mov-met-tip",
                "mov-pm-tip",
                "mov-sm-tip",
            ),
            ("也可以跳过，直接在下面手动填写", "估算热量用：消耗 = MET", "训练评估按它统计每周组数"),
        ),
        (
            "/plans/new",
            "page-plan-form",
            ("plan-name-tip", "plan-remind-tip", "plan-times-tip", "plan-daily-tip"),
            ("最多 30 个字", "设了时间点时，每天目标次数等于时间点个数", "1 到 24 之间的整数"),
        ),
        (
            "/exercise/days/new",
            "page-day-form",
            ("day-name-tip", "day-items-tip"),
            ("名称已存在时会自动加序号", "按训练顺序排列。导入时各组优先带入"),
        ),
    ]
    for url, body_cls, tip_ids, snippets in checks:
        resp = client.get(url)
        assert resp.status_code == 200
        html = resp.text
        assert body_cls in html, f"{url} 缺少 body 类 {body_cls}"
        for tid in tip_ids:
            assert f'data-info-toggle="{tid}"' in html, f"{url} 缺少 ⓘ 触发器 {tid}"
            assert f'id="{tid}"' in html, f"{url} 缺少说明面板 {tid}"
        for text in snippets:
            assert text in html, f"{url} 缺少说明原文 {text}"


def test_workout_template_import_toast_and_no_dup_prev_line(client):
    """记录训练导入训练日返回 data-template-toast；有每组上次列的力量动作不渲染重复 mx-mv-sub。"""
    with new_session() as db:
        m = Movement(
            name="049卧推测试",
            name_norm="049卧推测试",
            body_part="胸",
            equipment="杠铃",
            log_type="weight_reps",
            intensity="vigorous",
            primary_muscles="chest",
            source="custom",
            active=True,
        )
        db.add(m)
        db.flush()
        td = TrainingDay(name="049测试日", name_norm="049测试日", note="")
        db.add(td)
        db.flush()
        db.add(
            TrainingDayItem(
                training_day_id=td.id,
                movement_id=m.id,
                sort=0,
                sets_json='[{"w":"60","r":"10","kind":"work"}]',
            )
        )
        db.commit()
        mid, td_id = m.id, td.id

    try:
        resp = client.get("/exercise/workout/template", params={"id": str(td_id)})
        assert resp.status_code == 200
        html = resp.text
        assert "data-template-toast=" in html
        assert "已导入「049测试日」的 1 个动作" in html
        assert 'id="template-notice"' in html
        # 无上次记录的力量动作也不会再多渲染无意义的 mx-mv-sub
        assert "mx-mv-sub" not in html
    finally:
        with new_session() as db:
            td_row = db.get(TrainingDay, td_id)
            if td_row is not None:
                db.delete(td_row)
            m_row = db.get(Movement, mid)
            if m_row is not None:
                db.delete(m_row)
            db.commit()

    # 确认 workout.js 包含 toast 调用，theme.css 包含手机端 049 样式分区
    js = WORKOUT_JS.read_text(encoding="utf-8")
    assert "data-template-toast" in js
    assert "FitlogToast.show" in js
    css = CSS_FILE.read_text(encoding="utf-8")
    assert "任务 049：表单类页面手机版压缩" in css
    assert re.search(r"body\.page-workout\s+#template-notice\s*\{\s*display:\s*none\s*!important;\s*\}", css)


def test_background_htmx_forms_skip_early_validation(client):
    """第 2 轮回归测试：全站带非 submit hx-trigger 的 form 均受跳过提前校验机制保护，提交仍保留 required 校验。"""
    js = APP_JS.read_text(encoding="utf-8")
    assert "function isBackgroundHtmxForm" in js
    assert 'document.addEventListener("htmx:trigger"' in js
    assert "restoreBgNoValidate" in js
    assert ".nutri-in-wrap" in js

    # 全站扫描所有带 hx-trigger 的 <form>，确认与已知清单一致且均不含 submit 触发器
    form_re = re.compile(r"<form\b[^>]*>", re.IGNORECASE | re.DOTALL)
    trig_re = re.compile(r'\bhx-trigger\s*=\s*"([^"]*)"', re.IGNORECASE)
    found: dict[str, str] = {}
    for path in sorted(TEMPLATES_DIR.rglob("*.html")):
        rel = path.relative_to(TEMPLATES_DIR).as_posix()
        text = path.read_text(encoding="utf-8")
        for m in form_re.finditer(text):
            tm = trig_re.search(m.group(0))
            if tm:
                found[rel] = tm.group(1)
                assert not re.search(r"(?:^|,)\s*submit(?:\s|$|\[|,)", tm.group(1))

    assert set(found.keys()) == {
        "foods.html",
        "movements.html",
        "partials/plans_list.html",
        "recipe_form.html",
        "workout_form.html",
    }

    # /recipes/new 仍保留 name 与 cooked_weight_g 的 required 校验，确保用户点保存时照常提示红字
    r = client.get("/recipes/new")
    assert r.status_code == 200
    assert re.search(r'<input[^>]*name="name"[^>]*required', r.text)
    assert re.search(r'<input[^>]*name="cooked_weight_g"[^>]*required', r.text)

