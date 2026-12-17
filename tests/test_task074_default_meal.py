"""任务 074：默认餐次按当前时间计算与跨天刷新测试。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.templating import tz_offset_minutes
from app.timeutil import today_local

APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "app.js"


def test_tz_offset_minutes_and_body_attr(client, monkeypatch):
    """Asia/Shanghai 下 tz_offset_minutes() 返回 480，且页面 body 带 data-tz-offset。"""
    monkeypatch.setenv("FITLOG_TZ", "Asia/Shanghai")
    assert tz_offset_minutes() == 480

    resp = client.get("/diary")
    assert resp.status_code == 200
    assert 'data-tz-offset="480"' in resp.text
    assert "data-meal-labels=" in resp.text
    assert "夜宵" in resp.text


def test_diary_add_sheet_meal_auto_flag(client):
    """默认渲染带 data-meal-auto='1'；出错回显（服务端传了 quick_meal）时不带。"""
    resp = client.get("/diary/day")
    assert resp.status_code == 200
    assert 'id="diary-add-sheet"' in resp.text
    assert 'data-meal-auto="1"' in resp.text

    # /diary/quick 出错回显（传了合法 meal，但文本为空无法解析）
    err_resp = client.post(
        "/diary/quick",
        data={"date": today_local().isoformat(), "meal": "dinner", "text": "   "},
    )
    assert err_resp.status_code == 200
    assert 'id="diary-add-sheet"' in err_resp.text
    assert 'data-meal-auto="1"' not in err_resp.text


def test_app_js_dynamic_default_meal_and_visibility():
    """app.js 包含 currentDefaultMeal 规则阈值与 visibilitychange 跨天刷新逻辑。"""
    src = APP_JS.read_text(encoding="utf-8")
    m = re.search(r"function currentDefaultMeal\(\)\s*\{.*?\n  \}", src, re.DOTALL)
    assert m, "未找到 currentDefaultMeal()"
    fn_body = m.group(0)
    for token in ("Math.max(4", "< 10", "< 11", "< 14", "< 17", "< 21"):
        assert token in fn_body, token

    vis_m = re.search(r'addEventListener\("visibilitychange",\s*function\s*\(\)\s*\{.*?\n  \}\);', src, re.DOTALL)
    assert vis_m, "未找到 visibilitychange 处理"
    vis_body = vis_m.group(0)
    assert "currentDefaultMeal" in vis_body
    assert "fitlogCheckDay" in vis_body


def test_current_default_meal_js_logic_with_node():
    """用 Node 验证 app.js 里的 currentDefaultMeal() 时间分档结果。"""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node 不可用")

    src = APP_JS.read_text(encoding="utf-8")
    m = re.search(r"function currentDefaultMeal\(\)\s*\{.*?\n  \}", src, re.DOTALL)
    assert m
    fn_code = m.group(0)

    script = f"""
let mockHour = 0;
let mockDayStart = 0;
function serverNowParts() {{ return {{ hour: mockHour }}; }}
function dayStartHours() {{ return mockDayStart; }}
{fn_code}
const cases = [
  [22, 0, "night"],
  [20, 0, "dinner"],
  [2, 0, "night"],
  [9, 0, "breakfast"],
  [10, 0, "snack_am"],
  [12, 0, "lunch"],
  [15, 0, "snack"],
  [5, 6, "night"],
];
const out = cases.map(([h, ds, expected]) => {{
  mockHour = h;
  mockDayStart = ds;
  return {{ h, ds, expected, actual: currentDefaultMeal() }};
}});
console.log(JSON.stringify(out));
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
    results = json.loads(proc.stdout)
    for row in results:
        assert row["actual"] == row["expected"], row
