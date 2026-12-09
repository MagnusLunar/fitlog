"""测试公共配置：在导入应用之前把 DATA_DIR 指到临时目录，绝不碰真实数据。"""

import os
import shutil
import tempfile

import pytest

_TMP_DATA = tempfile.mkdtemp(prefix="fitlog-test-")
os.environ["DATA_DIR"] = _TMP_DATA
os.environ["TZ"] = "Asia/Shanghai"
for _name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "COOKIE_SECURE"):
    os.environ.pop(_name, None)

TEST_PASSWORD = "test-password"


@pytest.fixture(scope="session")
def app():
    from app.main import app as web_app

    yield web_app

    from app.db import get_engine

    get_engine().dispose()
    # Windows 上打开着的日志文件删不掉，先关掉写到临时目录里的日志文件
    import logging

    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.FileHandler):
            root.removeHandler(handler)
            handler.close()
    shutil.rmtree(_TMP_DATA, ignore_errors=True)


@pytest.fixture(scope="session")
def anon_client(app):
    """未登录的客户端（已完成首次密码设置之前 / 之后都可用）。"""
    from starlette.testclient import TestClient

    with TestClient(app, follow_redirects=False) as client:
        _drop_builtin_foods()
        yield client


def _drop_builtin_foods() -> None:
    """迁移 0021 会写入约 380 种内置食物。老测试按空食物库写（会新建「米饭」「鸡蛋」等），
    启动后先删掉内置食物；内置食物本身由 tests/test_builtin_foods.py 在独立数据库里测。"""
    from sqlalchemy import text

    from app.db import get_engine

    with get_engine().begin() as conn:
        ids = "SELECT id FROM foods WHERE source = 'builtin'"
        conn.execute(text(f"DELETE FROM food_aliases WHERE food_id IN ({ids})"))
        conn.execute(text(f"DELETE FROM food_portions WHERE food_id IN ({ids})"))
        conn.execute(text("DELETE FROM foods WHERE source = 'builtin'"))


@pytest.fixture(scope="session")
def client(app, anon_client):
    """已登录的客户端。首次使用时完成密码设置。"""
    from starlette.testclient import TestClient

    with TestClient(app, follow_redirects=False) as c:
        resp = c.post("/setup", data={"password": TEST_PASSWORD, "password2": TEST_PASSWORD})
        if resp.headers.get("location") != "/":
            # 密码已被其他测试设置过：直接登录
            resp = c.post("/login", data={"password": TEST_PASSWORD})
        assert resp.status_code == 303 and resp.headers["location"] == "/", resp.text
        yield c
