"""任务 054：设置「数据」分页改名「通用」（数据 / 通知 / 关于三组）、通知权限面板、启动界面与耗时记录的静态检查。

原生部分（Kotlin / 资源文件）没法在这台机器上运行，这里只检查文件内容和数值是否对得上。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from app import __version__
from app.templating import FOLDER_TAB_SHORT, FOLDER_TABS, NOTIFY_BRANDS
from app.web import TestClient

ROOT = Path(__file__).resolve().parent.parent
ANDROID = ROOT / "android" / "app" / "src" / "main"
KOTLIN = ANDROID / "java" / "app" / "fitlog"
NS = "{http://schemas.android.com/apk/res/android}"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _app_client(app, monkeypatch):
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)
    return TestClient(app, follow_redirects=False)


# ---------- 一、分页改名与三组 ----------

def test_tab_label_and_short_name_are_general_but_key_is_data():
    tabs = {key: (href, name) for key, href, name in FOLDER_TABS["settings"]}
    assert tabs["data"] == ("#settings-data", "通用")  # 内部 key 和锚点不变
    assert FOLDER_TAB_SHORT["data"] == "通用"
    assert "导出与备份" not in [name for _, _, name in FOLDER_TABS["settings"]]


def test_settings_page_header_and_tab(client):
    html = client.get("/settings").text
    assert "资料 · 目标 · 通用" in html
    assert "资料 · 目标 · 数据" not in html
    assert 'id="settings-data"' in html and 'href="#settings-data"' in html
    assert ">通用<" in html


def test_general_tab_has_data_and_about_groups_in_browser(client):
    html = client.get("/settings").text
    assert 'data-gen-group="data"' in html
    assert 'data-gen-group="about"' in html
    # 数据组：导出、备份两行和电脑端三段都还在
    for text in ("导出数据", "备份与恢复", "/export/all.json", "/settings/backup", "/settings/restore"):
        assert text in html
    # 浏览器里没有「通知」组，也没有通知面板
    assert 'data-gen-group="notify"' not in html
    assert "sd-notify-sheet" not in html
    assert "data-gen-startup" not in html


def test_notify_group_only_in_app_mode(app, monkeypatch):
    with _app_client(app, monkeypatch) as c:
        html = c.get("/settings").text
    assert 'data-gen-group="notify"' in html
    assert "通知权限" in html
    assert 'data-sd-open="notify"' in html
    assert 'id="sd-notify-sheet"' in html
    assert "让提醒准时到" in html
    assert "允许通知" in html and "允许自启动" in html and "不限制后台" in html
    assert "其他品牌的路径" in html
    assert "不同系统版本菜单名可能略有差异" in html
    # 关于组里的「上次启动」行默认隐藏，由 JS 按 startupTiming() 填写
    assert "data-gen-startup hidden" in html


def test_all_brand_paths_rendered_in_app_mode(app, monkeypatch):
    with _app_client(app, monkeypatch) as c:
        html = c.get("/settings").text
    for brand in NOTIFY_BRANDS:
        assert f'data-gen-brand="{brand["key"]}"' in html
        assert brand["label"] in html
        assert brand["background"] in html
        if brand["autostart"]:
            assert brand["autostart"] in html


def test_brand_table_matches_task_sheet():
    by_key = {b["key"]: b for b in NOTIFY_BRANDS}
    assert by_key["vivo"]["match"] == ["vivo", "iqoo"]
    assert by_key["vivo"]["autostart"] == "应用详情 → 权限 → 自启动 → 打开"
    assert by_key["vivo"]["background"] == "应用详情 → 耗电 → 允许后台高耗电"
    assert by_key["xiaomi"]["match"] == ["xiaomi", "redmi"]
    assert by_key["xiaomi"]["autostart"] == "应用详情 → 自启动 → 打开"
    assert by_key["xiaomi"]["background"] == "应用详情 → 省电策略 → 无限制"
    assert by_key["oppo"]["match"] == ["oppo", "oneplus", "realme"]
    assert by_key["oppo"]["autostart"] == "应用详情 → 耗电管理 → 允许自启动"
    assert by_key["oppo"]["background"] == "应用详情 → 耗电管理 → 允许后台行为"
    assert by_key["huawei"]["match"] == ["huawei", "honor"]
    assert "关闭「自动管理」" in by_key["huawei"]["autostart"] and "允许自启动" in by_key["huawei"]["autostart"]
    assert by_key["huawei"]["background"] == "同一页打开「允许后台活动」"
    # 三星和原生安卓不需要自启动，后台都是「电池 → 不受限制」
    for key in ("samsung", "other"):
        assert by_key[key]["autostart"] == ""
        assert by_key[key]["background"] == "应用详情 → 电池 → 不受限制"
    assert by_key["other"]["match"] == []
    assert NOTIFY_BRANDS[-1]["key"] == "other"  # 兜底项放在最后


def test_version_is_in_about_group(client):
    html = client.get("/settings").text
    about = html[html.index('data-gen-group="about"'):]
    assert __version__ in about
    assert "版本" in about
    # 「更多」页底部的版本号删了（任务 057）：版本号只在这里
    assert __version__ not in client.get("/more").text


def test_settings_page_no_longer_has_bottom_version_line(client):
    html = client.get("/settings").text
    assert 'class="muted version"' not in html
    css = _read(ROOT / "app" / "static" / "css" / "theme.css")
    assert not re.search(r"(^|[\s,}])\.version\b", css, re.M)


# ---------- 二、vivo 卡删干净 ----------

def test_vivo_tip_removed_everywhere(client):
    assert "vivo-tip" not in client.get("/settings").text
    for rel in ("app/templates/settings.html", "app/templates/partials/settings_data.html",
                "app/static/js/plans-notify.js", "app/static/js/app.js", "app/static/css/theme.css"):
        text = _read(ROOT / rel)
        assert "vivo-tip" not in text, rel
        assert "VIVO_TIP" not in text, rel
        assert "initVivoTip" not in text, rel


def test_plans_notify_js_wires_general_tab():
    js = _read(ROOT / "app" / "static" / "js" / "plans-notify.js")
    for name in ("renderGeneral", "startupTiming", "fitlog:notify-state", "data-gen-act", "request-notify",
                 "open-notify-settings", "open-app"):
        assert name in js, name
    assert "deviceBrand" in js and "notifyState" in js


def test_app_js_opens_notify_sheet():
    js = _read(ROOT / "app" / "static" / "js" / "app.js")
    assert '"sd-notify-sheet"' in js
    assert 'kind === "notify"' in js
    assert "sdNotifyCtrl" in js


def test_plans_page_chip_still_there(client):
    # 053 的计划页通知胶囊不动
    assert "data-notif-status" in client.get("/plans").text


# ---------- 三、启动界面（原生，静态检查） ----------

def test_startup_tips_count_and_length():
    src = _read(KOTLIN / "StartupTips.kt")
    body = src[src.index("val TIPS"):src.index(")\n", src.index("val TIPS"))]
    tips = re.findall(r'^\s*"([^"]+)",\s*$', body, re.M)
    assert 18 <= len(tips) <= 24
    assert len(set(tips)) == len(tips)
    for tip in tips:
        assert len(tip) <= 28, tip
    assert "KEY_LAST_TIP" in src  # 记住上一条，保证和上次不重复


def test_loading_screen_dimensions_and_colors():
    src = _read(KOTLIN / "LoadingScreen.kt")
    for needle in ("#F6EEE6", "#E98A4F", "#3A2F2A", "#EADBCD", "#8A7F76", "#C8703A",
                   "dp(96)", "letterSpacing = 0.1f", "热量账本", "小技巧",
                   "BAR_WIDTH_DP = 120", "BAR_SEGMENT_DP = 45", "BAR_HEIGHT_DP = 3",
                   "bottomMargin = dp(120)", "BREAK_STRATEGY_BALANCED", "dp(18)", "dp(36)", "duration = 700L", "FADE_MS = 200L"):
        assert needle in src, needle
    assert "ProgressBar" not in src  # 不用系统转圈


def test_main_activity_uses_loading_screen_without_padding():
    src = _read(KOTLIN / "MainActivity.kt")
    assert "LoadingScreen(this)" in src
    assert "loadingView.setPadding" not in src  # 图标圆心要在整个窗口正中，不能被状态栏内边距顶上去
    assert "loadingView.fadeOut()" in src
    assert "setBrandVisible(FitlogServer.currentState() !is FitlogServer.State.Ready)" in src
    assert "fun startupTiming()" in src
    assert "reportFirstPage" in src
    assert "ProgressBar" not in src


def test_splash_icon_geometry_matches_loading_circle():
    """系统启动图的圆必须和 LoadingScreen 的 96dp 圆一样大、一样颜色、都在画布正中。"""
    root = ET.parse(ANDROID / "res" / "drawable" / "ic_splash_icon.xml").getroot()
    assert root.get(NS + "width") == "240dp" and root.get(NS + "height") == "240dp"
    assert root.get(NS + "viewportWidth") == "240" and root.get(NS + "viewportHeight") == "240"
    paths = root.findall("path")
    circle = paths[0]
    assert circle.get(NS + "fillColor") == "#E98A4F"
    data = circle.get(NS + "pathData")
    # M72,120 a48,48 ... ：起点 (72,120)，半径 48 → 圆心 (120,120)，直径 96
    m = re.match(r"M([\d.]+),([\d.]+)a([\d.]+),([\d.]+) 0 1,0 ([\d.-]+),0", data)
    assert m, data
    x0, y0, rx, ry, chord = (float(g) for g in m.groups())
    assert rx == ry == 48 and chord == 96
    assert (x0 + rx, y0) == (120, 120)
    # 火焰：围绕 (54,54) 放大 4/3，再平移 66 → 原来的中心落在 (120,120)
    group = root.find("group")
    scale = float(group.get(NS + "scaleX"))
    assert abs(scale - 96 / 72) < 1e-6
    assert float(group.get(NS + "pivotX")) + float(group.get(NS + "translateX")) == 120
    assert float(group.get(NS + "pivotY")) + float(group.get(NS + "translateY")) == 120
    # 火焰路径和桌面图标、启动界面里的相同
    flame = _read(ANDROID / "res" / "drawable" / "ic_launcher_foreground.xml")
    flame_path = re.search(r'pathData="([^"]+)"', flame).group(1)
    assert group.find("path").get(NS + "pathData") == flame_path
    loading = ET.parse(ANDROID / "res" / "drawable" / "ic_loading_flame.xml").getroot()
    assert loading.find("group/path").get(NS + "pathData") == flame_path
    assert loading.get(NS + "width") == "96dp" and loading.get(NS + "viewportWidth") == "72"


def test_v31_theme_sets_splash_icon_with_same_color_icon_background():
    text = _read(ANDROID / "res" / "values-v31" / "themes.xml")
    assert "windowSplashScreenAnimatedIcon" in text and "@drawable/ic_splash_icon" in text
    assert "windowSplashScreenBackground" in text and "#F6EEE6" in text
    # 图标背景色设成和窗口背景同色：让系统一定按「带图标背景」（240dp 画布 / 160dp 可见圆）处理
    assert re.search(r'name="android:windowSplashScreenIconBackgroundColor">#F6EEE6<', text)


def test_themes_have_transparent_bars_with_dark_icons():
    for rel in ("values", "values-v31"):
        text = _read(ANDROID / "res" / rel / "themes.xml")
        assert "android:statusBarColor" in text and "android:navigationBarColor" in text
        assert "windowLightStatusBar" in text and "windowLightNavigationBar" in text


# ---------- 四、启动耗时 ----------

def test_server_records_startup_timing():
    src = _read(KOTLIN / "FitlogServer.kt")
    for needle in ("SystemClock.elapsedRealtime()", "fun reportFirstPage", "fun lastStartupTiming",
                   "启动耗时", "Python.isStarted()", "0s（已在运行）", "Python $python · 服务", "就绪", "首屏",
                   "getSharedPreferences(PREFS", "app.startup"):
        assert needle in src, needle
