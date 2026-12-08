"""任务 051 验收测试：版本号单一来源、APP 隐藏退出登录、能量平衡手机列表、力量进步展开、设置页字段不变。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from starlette.testclient import TestClient

import app as app_pkg
from app.core import progress as pg
from app.services import progress as progress_service
from app.services.plans import TodayRow, group_waiting_water_rows

ROOT = Path(__file__).resolve().parents[1]


# ---------- 1. 版本号只有一个来源 ----------

def test_version_single_source():
    init_text = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_text)
    assert m and m.group(1) == app_pkg.__version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", m.group(1))

    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    # versionName 不能写死成字符串，必须来自从 __init__.py 读出来的变量
    assert not re.search(r'versionName\s*=\s*"', gradle)
    assert re.search(r"versionName\s*=\s*appVersionName", gradle)
    assert 'rootProject.file("../app/__init__.py")' in gradle
    assert (ROOT / "app" / "__init__.py").exists()
    # gradle 里用的正则要能从 __init__.py 里读出同一个版本号
    pattern = re.search(r'Regex\("""(.+?)"""\)', gradle)
    assert pattern, "build.gradle.kts 里找不到读取版本号的 Regex"
    found = re.search(pattern.group(1), init_text)
    assert found and found.group(1) == app_pkg.__version__
    # versionCode 仍然手写
    assert re.search(r"versionCode\s*=\s*\d+", gradle)


def test_pages_show_app_version(client):
    # 任务 057：「更多」页底部的版本号删了（版本号只在 设置 → 通用 → 关于）
    assert app_pkg.__version__ not in client.get("/more").text
    # 任务 054：设置页底部那行删了，版本号在「通用 → 关于」组里
    html = client.get("/settings").text
    about = html[html.index('data-gen-group="about"'):]
    assert app_pkg.__version__ in about


# ---------- 5. APP 模式不显示退出登录 ----------

def test_app_mode_hides_logout_everywhere(client, app, monkeypatch):
    for path in ("/", "/more", "/settings"):
        assert "退出登录" in client.get(path).text, path
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)
    with TestClient(app, follow_redirects=False) as app_client:
        for path in ("/", "/more", "/settings"):
            resp = app_client.get(path)
            assert resp.status_code == 200, path
            assert "退出登录" not in resp.text, path
            assert 'action="/logout"' not in resp.text, path


# ---------- 2. 能量平衡手机列表 ----------

def test_balance_mobile_list_has_all_rows(client):
    html = client.get("/balance", params={"range": "30"}).text
    n_table = len(re.findall(r'<a href="/diary\?date=\d{4}-\d{2}-\d{2}">[\d/]+</a>', html))
    n_items = html.count('class="bal-daily-item"') + html.count('class="bal-daily-item is-extra"')
    assert n_table == n_items == 30
    # 默认显示 7 天，其余带 is-extra，并有展开按钮
    assert html.count('class="bal-daily-item is-extra"') == 23
    assert 'data-expand-btn="bal-daily"' in html
    assert 'data-expand-box="bal-daily"' in html
    assert "展开全部（30 天）" in html
    # 电脑版的表格仍在
    assert "bal-daily-desk" in html and '<table class="data-table">' in html
    # 说明收进 ⓘ
    assert 'id="bal-explain-tip"' in html and "两个总消耗怎么看" in html


# ---------- 7. 力量进步默认 8 个 ----------

def _fake_eval(n: int):
    movs = [
        pg.MovementProgress(
            key=f"m{i}", name=f"测试动作{i:02d}", unit="kg", sessions=4,
            first=80.0, latest=85.0, best=85.0,
            series=[(date(2026, 11, 1), 80.0), (date(2026, 11, 8), 85.0)],
            top_set="70kg×6", last_day=date(2026, 11, 8),
            change_pct=6.2, per_week_pct=3.1, status="progress",
        )
        for i in range(1, n + 1)
    ]
    return progress_service.Evaluation(
        start=date(2026, 10, 12), end=date(2026, 12, 6),
        params=pg.EvalParams(), workouts=12, work_sets=100, volume_kg=25000.0,
        weeks=[date(2026, 11, 2), date(2026, 11, 9)],
        weekly_volume=[12000.0, 13000.0],
        load={"acute_kg": 13000.0, "chronic_weekly_kg": 12000.0, "ratio": 1.08, "verdict": "负荷平稳"},
        progress=movs, muscles=[],
        balance={"pull_sets": 10.0, "push_sets": 10.0, "pull_push_ratio": 1.0,
                 "ham_sets": 8.0, "quad_sets": 10.0, "ham_quad_ratio": 0.8},
        prs=[],
        recovery={"days": 28, "complete_days": 20, "avg_balance_kcal": -300, "avg_protein_g": 140,
                  "protein_per_kg": 1.8, "weekly_loss_kg": 0.4, "weekly_loss_pct": 0.5, "strained": False},
        flags=[], unlabeled=[],
    )


def test_eval_strength_progress_expand_over_8(client, monkeypatch):
    monkeypatch.setattr(progress_service, "evaluate", lambda db, end=None, weeks=None: _fake_eval(8))
    html8 = client.get("/exercise/evaluation").text
    assert 'data-expand-btn="eval-mov"' not in html8
    assert html8.count('data-mov-key="m') == 8 and "is-extra" not in html8.split("data-eval-movements-table")[1].split("</table>")[0]

    monkeypatch.setattr(progress_service, "evaluate", lambda db, end=None, weeks=None: _fake_eval(12))
    html12 = client.get("/exercise/evaluation").text
    assert 'data-expand-btn="eval-mov"' in html12
    assert "展开全部（12 个）" in html12
    # HTML 里包含全部 12 行，前 8 行可见、后 4 行带 is-extra
    keys = re.findall(r'<tr data-status="[^"]*" data-mov-key="(m\d+)" class="([^"]*)"', html12)
    assert len(keys) == 12
    assert [k for k, c in keys if "is-extra" in c] == ["m9", "m10", "m11", "m12"]
    assert [k for k, _ in keys] == [f"m{i}" for i in range(1, 13)]  # 排序不变


# ---------- 3. 设置页字段不变 ----------

SETTINGS_FIELD_NAMES = {
    "activity", "adjust_strength", "api_key", "base_url", "birth_year", "carbs_g", "clear_api_key",
    "complete_day_min_kcal", "current_password", "current_weight_kg", "fat_g", "height_cm", "kcal", "model",
    "new_password", "new_password2", "pace_mode", "protein_g", "protein_per_kg",
    "rep_seconds", "rest_compound", "rest_major", "rest_other", "sex", "show_set_details", "sodium_mg",
    "target_date", "target_weight_kg", "water_ml", "weekly_loss_kg",
}


def test_settings_field_names_unchanged():
    files = [ROOT / "app" / "templates" / "settings.html"] + [
        ROOT / "app" / "templates" / "partials" / f"settings_{n}.html"
        for n in ("profile", "goals", "goal_plan", "exercise", "llm", "password")
    ]
    names: set[str] = set()
    for f in files:
        names |= set(re.findall(r'\bname="([^"]+)"', f.read_text(encoding="utf-8")))
    names = {n for n in names if not n.startswith("eval_")}  # eval_{{ key }} 是循环生成的
    assert names == SETTINGS_FIELD_NAMES


def test_settings_tab_renamed_ai_model(client):
    html = client.get("/settings").text
    assert "AI 模型" in html
    assert re.search(r'class="folder-tab"[^>]*>(?:\s*<span[^>]*>)?\s*LLM\s*<', html) is None


# ---------- 6. 计划页：连续「待检查」饮水时间点合并 ----------

def _water_row(plan, slot, idx, *, future=True, state="wait"):
    return TodayRow(row_type="slot_water", plan=plan, slot=slot, slot_index=idx, total_slots=5,
                    is_future=future, water_state=state)


def test_group_waiting_water_rows_merges_future_slots():
    from types import SimpleNamespace
    water, other = SimpleNamespace(id=1), SimpleNamespace(id=2)
    rows = [
        _water_row(water, "09:00", 1, future=False, state="explicit"),  # 已到点：保持原样
        _water_row(water, "12:00", 2, future=False, state="pending"),   # 可补喝：保持原样
        _water_row(water, "14:00", 3),
        _water_row(water, "16:00", 4),
        _water_row(water, "19:00", 5),
        TodayRow(row_type="slot_count", plan=other, slot="20:00", is_future=True),
    ]
    out = group_waiting_water_rows(rows)
    assert [r.row_type for r in out] == ["slot_water", "slot_water", "slot_water_group", "slot_count"]
    assert out[2].slots == ["14:00", "16:00", "19:00"]
    # 只有一个待检查时间点时不合并
    single = group_waiting_water_rows([_water_row(water, "19:00", 5)])
    assert [r.row_type for r in single] == ["slot_water"]
    # 原列表不被修改
    assert len(rows) == 6


# ---------- 第 2 轮：用户可见文字里不再出现「LLM」 ----------

def test_no_visible_llm_wording_in_templates():
    pat = re.compile(r"(?<![A-Za-z_\-])LLM(?![A-Za-z_])")
    bad = []
    for f in (ROOT / "app" / "templates").rglob("*.html"):
        text = f.read_text(encoding="utf-8")
        text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        for m in pat.finditer(text):
            bad.append(f"{f.name}: {text[max(0, m.start() - 15):m.end() + 15]!r}")
    assert not bad, bad
