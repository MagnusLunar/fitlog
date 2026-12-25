"""有本地浏览器的开发机跑真实布局和触摸测试，纯 Python 环境不引入浏览器依赖。"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_android_webview_text_zoom_limit():
    """检查安卓初始化代码和离线模拟字号上限一致，防止改成所有人固定用大字。"""
    activity = ROOT / "android/app/src/main/java/app/fitlog/MainActivity.kt"
    source = activity.read_text(encoding="utf-8")
    assert "private const val MAX_WEB_TEXT_ZOOM = 150" in source
    setup = source.split("private fun setupWebView()", 1)[1].split("webView.addJavascriptInterface", 1)[0]
    assert "with(webView.settings)" in setup
    assert "textZoom = (resources.configuration.fontScale * 100).roundToInt().coerceAtMost(MAX_WEB_TEXT_ZOOM)" in setup
    # 调整系统字体由 Android 重建 Activity，重建后也需要重新设置上限。
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert not re.search(r'android:configChanges="[^"]*fontScale', manifest)
    script = (ROOT / "scripts/check_mobile_layout.cjs").read_text(encoding="utf-8")
    scales = script.split("const scales = [", 1)[1].split("]", 1)[0]
    assert max(map(int, scales.split(","))) == 150


def test_mobile_text_scaling_and_swipes():
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "scripts/check_mobile_layout.py"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode == 77:
        pytest.skip(result.stderr.strip().splitlines()[-1])
    assert result.returncode == 0, result.stdout + result.stderr
