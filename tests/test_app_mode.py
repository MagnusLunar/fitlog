"""APP 模式（FITLOG_APP_MODE=1）与延迟导入 argon2 测试。"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from urllib.parse import quote

from app.web import TestClient


def test_app_mode_bypasses_login_and_hides_password_ui(app, monkeypatch):
    """APP 模式下无需登录即可访问首页、提交饮食记录，登录页跳首页，密码/退出入口隐藏。"""
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)

    with TestClient(app, follow_redirects=False) as c:
        # 未登录也能直接打开首页
        home = c.get("/")
        assert home.status_code == 200
        assert "退出登录" not in home.text

        # /login、/setup、/logout 直接跳首页
        assert c.get("/login").status_code == 303
        assert c.get("/login").headers["location"] == "/"
        assert c.get("/setup").status_code == 303
        assert c.get("/setup").headers["location"] == "/"
        assert c.post("/logout").status_code == 303
        assert c.post("/logout").headers["location"] == "/"

        # 设置页不显示修改密码区块和标签
        settings_resp = c.get("/settings")
        assert settings_resp.status_code == 200
        assert 'id="settings-password"' not in settings_resp.text
        assert 'href="#settings-password"' not in settings_resp.text
        assert "退出登录" not in settings_resp.text
        assert c.post("/settings/password", data={"current_password": "x"}).status_code == 404

        # 同源 127.0.0.1 表单提交不被 check_origin 拦截：创建食物并记一顿饭
        same_origin = {"Host": "127.0.0.1:18090", "Origin": "http://127.0.0.1:18090"}
        food_resp = c.post(
            "/foods",
            data={
                "name": "APP模式测试燕麦",
                "state": "raw",
                "kcal": "380",
                "protein": "13",
                "fat": "7",
                "carbs": "66",
            },
            headers=same_origin,
        )
        assert food_resp.status_code == 303
        food_id = food_resp.headers["location"].split("?", 1)[0].rstrip("/").split("/")[-1]
        assert food_id.isdigit()

        entry_resp = c.post(
            "/diary/entries",
            data={
                "date": "2026-12-05",
                "meal": "breakfast",
                "food_id": food_id,
                "grams": "50",
            },
            headers=same_origin,
        )
        assert entry_resp.status_code == 200
        assert "APP模式测试燕麦" in entry_resp.text

        # check_origin 依然拦截跨站写请求
        cross_origin = {"Host": "127.0.0.1:18090", "Origin": "http://evil.example"}
        blocked = c.post(
            "/diary/entries",
            data={"date": "2026-12-05", "meal": "lunch", "food_id": food_id, "grams": "50"},
            headers=cross_origin,
        )
        assert blocked.status_code == 403


def test_non_app_mode_still_requires_login(app, monkeypatch):
    """关闭 FITLOG_APP_MODE 后，电脑版行为完全不变。"""
    monkeypatch.delenv("FITLOG_APP_MODE", raising=False)

    with TestClient(app, follow_redirects=False) as c:
        resp = c.get("/")
        assert resp.status_code == 303
        assert resp.headers["location"].startswith(("/login", "/setup"))


def test_security_imports_without_argon2(tmp_path):
    """模拟安卓上未安装 argon2-cffi 时，导入 app.security 与 app.main 不报错。"""
    code = (
        "import sys\n"
        "class _BlockArgon2:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'argon2' or name.startswith('argon2.'):\n"
        "            raise ModuleNotFoundError('No module named argon2')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockArgon2())\n"
        "import app.security\n"
        "import app.main\n"
        "assert 'argon2' not in sys.modules\n"
        "print('IMPORT_OK')\n"
    )
    env = dict(os.environ)
    env["DATA_DIR"] = str(tmp_path)
    env["FITLOG_APP_MODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "IMPORT_OK" in proc.stdout


def test_app_token_blocks_without_cookie_and_allows_healthz(app, monkeypatch):
    """APP 模式启用启动口令时，无 cookie 一律 403，但 /healthz 例外。"""
    token = secrets.token_hex(32)
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.setenv("FITLOG_APP_TOKEN", token)

    with TestClient(app, follow_redirects=False) as c:
        for path in ("/", "/settings", "/export/all.json", "/static/css/theme.css"):
            resp = c.get(path)
            assert resp.status_code == 403, path
            assert "拒绝访问" in resp.text

        # /healthz 供启动探活，不需要口令
        health = c.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # 错口令、空口令、含非 ASCII 字符、非 GET 方法均拒绝，且不种 cookie
        for bad_url in (
            "/__app_auth?t=wrong-token&next=/",
            "/__app_auth?next=/",
            f"/__app_auth?t={quote('错误口令')}&next=/",
        ):
            bad = c.get(bad_url)
            assert bad.status_code == 403
            assert "fitlog_app" not in bad.headers.get("set-cookie", "")

        bad_post = c.post(f"/__app_auth?t={token}&next=/")
        assert bad_post.status_code == 403


def test_app_token_auth_sets_cookie_and_allows_full_flow(app, monkeypatch):
    """正确口令走 /__app_auth 写入会话 cookie 后可正常浏览、提交表单与导出。"""
    token = secrets.token_hex(32)
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.setenv("FITLOG_APP_TOKEN", token)

    with TestClient(app, follow_redirects=False) as c:
        auth = c.get(f"/__app_auth?t={token}&next=/settings")
        assert auth.status_code == 303
        assert auth.headers["location"] == "/settings"

        set_cookie = auth.headers.get("set-cookie", "")
        low = set_cookie.lower()
        assert f"fitlog_app={token}" in set_cookie
        assert "httponly" in low
        assert "samesite=strict" in low
        assert "path=/" in low
        assert "max-age=" not in low
        assert "expires=" not in low

        # 拿到 cookie 后可正常访问首页、设置页、导出与提交表单
        assert c.get("/").status_code == 200
        assert c.get("/settings").status_code == 200
        assert c.get("/export/all.json").status_code == 200

        same_origin = {"Host": "127.0.0.1:18090", "Origin": "http://127.0.0.1:18090"}
        food_resp = c.post(
            "/foods",
            data={
                "name": "口令测试鸡胸肉",
                "state": "cooked",
                "kcal": "165",
                "protein": "31",
                "fat": "3.6",
                "carbs": "0",
            },
            headers=same_origin,
        )
        assert food_resp.status_code == 303
        food_id = food_resp.headers["location"].split("?", 1)[0].rstrip("/").split("/")[-1]
        assert food_id.isdigit()

        entry_resp = c.post(
            "/diary/entries",
            data={
                "date": "2026-12-05",
                "meal": "dinner",
                "food_id": food_id,
                "grams": "120",
            },
            headers=same_origin,
        )
        assert entry_resp.status_code == 200
        assert "口令测试鸡胸肉" in entry_resp.text

        # 换一个失效/伪造 cookie 会被拦截
        c.cookies.clear()
        c.cookies.set("fitlog_app", "stale-or-wrong-token")
        assert c.get("/").status_code == 403


def test_app_token_next_rejects_external_urls(app, monkeypatch):
    """/__app_auth 的 next 参数只允许站内路径，站外地址全部回退到 /。"""
    token = secrets.token_hex(32)
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.setenv("FITLOG_APP_TOKEN", token)

    with TestClient(app, follow_redirects=False) as c:
        for evil in (
            "https://evil.example",
            "//evil.example/steal",
            "/\\evil.example",
            "javascript:alert(1)",
        ):
            resp = c.get(f"/__app_auth?t={token}&next={quote(evil, safe='')}")
            assert resp.status_code == 303
            assert resp.headers["location"] == "/", evil

        ok = c.get(f"/__app_auth?t={token}&next={quote('/diary?date=2026-12-05', safe='')}")
        assert ok.status_code == 303
        assert ok.headers["location"] == "/diary?date=2026-12-05"


def test_non_app_mode_ignores_app_token(app, monkeypatch):
    """非 APP 模式（电脑版）即使设了 FITLOG_APP_TOKEN 也完全不受影响。"""
    token = secrets.token_hex(32)
    monkeypatch.delenv("FITLOG_APP_MODE", raising=False)
    monkeypatch.setenv("FITLOG_APP_TOKEN", token)

    with TestClient(app, follow_redirects=False) as c:
        home = c.get("/")
        assert home.status_code == 303
        assert home.headers["location"].startswith(("/login", "/setup"))

        auth = c.get(f"/__app_auth?t={token}&next=/")
        assert auth.status_code == 404
        assert "fitlog_app" not in auth.headers.get("set-cookie", "")
