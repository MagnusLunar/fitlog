"""阶段 1 端到端：首次设置密码、登录保护、设置页。

测试按文件内顺序执行；anon_client 相关的测试必须排在 client（会设置密码）之前。
"""

from app.settings_store import LLMSettings
from tests.conftest import TEST_PASSWORD

SECRET_KEY = "sk-test-1234567890abcdefWXYZ"


def test_healthz_needs_no_login(anon_client):
    resp = anon_client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok" and body["db"] is True
    assert body["tz"] == "Asia/Shanghai"


def test_first_visit_redirects_to_setup(anon_client):
    resp = anon_client.get("/")
    assert resp.status_code == 303 and resp.headers["location"] == "/setup"
    assert anon_client.get("/login").headers["location"] == "/setup"
    assert "设置登录密码" in anon_client.get("/setup").text


def test_setup_validates_password(anon_client):
    short = anon_client.post("/setup", data={"password": "123", "password2": "123"})
    assert short.status_code == 200 and "至少" in short.text
    mismatch = anon_client.post("/setup", data={"password": "abcdef1", "password2": "abcdef2"})
    assert "不一致" in mismatch.text


def test_setup_then_dashboard(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "开始使用" in resp.text


def test_setup_cannot_be_reused_to_reset_password(client, anon_client):
    resp = anon_client.post("/setup", data={"password": "hacked-pw", "password2": "hacked-pw"})
    assert resp.status_code == 303 and resp.headers["location"] == "/login"
    assert anon_client.get("/setup").headers["location"] == "/login"
    # 原密码仍然有效
    assert anon_client.post("/login", data={"password": "hacked-pw"}).status_code == 401


def test_pages_require_login(client, anon_client):
    anon_client.cookies.clear()
    resp = anon_client.get("/settings")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?next=/settings"
    # HTMX 局部请求：返回 HX-Redirect 让浏览器整页跳转
    hx = anon_client.post("/settings/profile", data={"sex": "male"}, headers={"HX-Request": "true"})
    assert hx.status_code == 401
    assert hx.headers["HX-Redirect"].startswith("/login")


def test_login_wrong_then_right(client, anon_client):
    anon_client.cookies.clear()
    wrong = anon_client.post("/login", data={"password": "nope"})
    assert wrong.status_code == 401 and "密码不正确" in wrong.text
    right = anon_client.post("/login", data={"password": TEST_PASSWORD, "next": "/settings"})
    assert right.status_code == 303 and right.headers["location"] == "/settings"
    assert anon_client.get("/settings").status_code == 200
    # 外部地址不会被当作跳转目标
    anon_client.cookies.clear()
    evil = anon_client.post("/login", data={"password": TEST_PASSWORD, "next": "https://evil.example"})
    assert evil.headers["location"] == "/"
    # 退出
    assert anon_client.post("/logout").headers["location"] == "/login"
    assert anon_client.get("/").status_code == 303


def test_cross_site_post_is_rejected(client):
    resp = client.post(
        "/settings/profile",
        data={"sex": "male", "activity": "light"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403


def test_settings_page_renders(client):
    resp = client.get("/settings")
    assert resp.status_code == 200
    for text in ("个人资料", "目标", "AI 模型配置", "登录密码", "测试连接"):
        assert text in resp.text


def test_save_profile(client):
    ok = client.post("/settings/profile", data={
        "sex": "male", "birth_year": "1990", "height_cm": "178.5", "activity": "light",
    })
    assert ok.status_code == 200 and "已保存" in ok.text
    assert 'value="178.5"' in ok.text and 'value="1990"' in ok.text
    bad = client.post("/settings/profile", data={
        "sex": "male", "birth_year": "1990", "height_cm": "abc", "activity": "light",
    })
    assert "身高必须是数字" in bad.text
    # 出错时保留用户刚输入的内容，且不覆盖已保存的值
    assert 'value="abc"' in bad.text
    assert 'value="178.5"' in client.get("/settings").text


def test_recommend_goals_fills_form_without_saving(client):
    resp = client.post("/settings/goals/recommend", data={
        "current_weight_kg": "80", "target_weight_kg": "75", "protein_per_kg": "2.0",
    })
    assert resp.status_code == 200
    assert "尚未保存" in resp.text
    assert 'name="protein_g" inputmode="decimal" step="1" min="0" max="1000" value="160"' in resp.text
    assert 'name="fat_g" inputmode="decimal" step="1" min="0" max="1000" value="64"' in resp.text
    # 没点保存：设置页里仍然是空的
    page = client.get("/settings").text
    assert 'name="protein_g" inputmode="decimal" step="1" min="0" max="1000" value=""' in page


def test_recommend_requires_current_weight(client):
    resp = client.post("/settings/goals/recommend", data={"current_weight_kg": ""})
    assert "请填写当前体重" in resp.text


def test_save_goals(client):
    resp = client.post("/settings/goals", data={
        "target_weight_kg": "75", "kcal": "2000", "protein_g": "160", "fat_g": "64",
        "carbs_g": "196", "protein_per_kg": "2.0",
    })
    assert "已保存" in resp.text
    # 160×4 + 64×9 + 196×4 = 2000
    assert "三大营养素合计约 2000 kcal" in resp.text
    assert 'value="2000"' in client.get("/settings").text


def test_llm_key_is_masked_and_never_echoed(client):
    resp = client.post("/settings/llm", data={
        "base_url": "https://llm.example/v1/", "api_key": SECRET_KEY, "model": "some-model",
    })
    assert "已保存" in resp.text
    assert SECRET_KEY not in resp.text
    assert "sk-...WXYZ" in resp.text
    page = client.get("/settings").text
    assert SECRET_KEY not in page and "sk-...WXYZ" in page
    assert 'value="https://llm.example/v1"' in page  # 结尾的 / 被去掉

    # API Key 留空 = 不修改
    client.post("/settings/llm", data={"base_url": "https://llm.example/v1", "api_key": "", "model": "other-model"})
    from app import settings_store
    from app.db import new_session

    with new_session() as db:
        saved = settings_store.load(db, LLMSettings)
    assert saved.api_key == SECRET_KEY and saved.model == "other-model"

    # 勾选清除
    cleared = client.post("/settings/llm", data={
        "base_url": "https://llm.example/v1", "api_key": "", "model": "other-model", "clear_api_key": "1",
    })
    assert "尚未保存 API Key" in cleared.text


def test_llm_validation(client):
    resp = client.post("/settings/llm", data={"base_url": "llm.example", "model": "m"})
    assert "必须以 http:// 或 https:// 开头" in resp.text
    resp = client.post("/settings/llm", data={"base_url": "https://llm.example/v1", "model": " "})
    assert "请填写模型名" in resp.text


def test_llm_test_connection_reports_failure_without_crashing(client):
    # 端口 9 上没有服务：应得到友好的错误说明，而不是 500
    resp = client.post("/settings/llm/test", data={
        "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-x", "model": "m",
    })
    assert resp.status_code == 200
    assert "notice err" in resp.text
    assert "连不上 AI" in resp.text or "超时" in resp.text


def test_change_password_keeps_session_and_invalidates_others(client, anon_client):
    anon_client.cookies.clear()
    anon_client.post("/login", data={"password": TEST_PASSWORD})
    assert anon_client.get("/settings").status_code == 200

    wrong = client.post("/settings/password", data={
        "current_password": "bad", "new_password": "new-password", "new_password2": "new-password",
    })
    assert "当前密码不正确" in wrong.text

    ok = client.post("/settings/password", data={
        "current_password": TEST_PASSWORD, "new_password": "new-password", "new_password2": "new-password",
    })
    assert "密码已修改" in ok.text
    assert client.get("/settings").status_code == 200          # 当前设备保持登录
    assert anon_client.get("/settings").status_code == 303     # 其他设备的会话失效

    # 改回去，免得影响后续测试
    back = client.post("/settings/password", data={
        "current_password": "new-password", "new_password": TEST_PASSWORD, "new_password2": TEST_PASSWORD,
    })
    assert "密码已修改" in back.text
