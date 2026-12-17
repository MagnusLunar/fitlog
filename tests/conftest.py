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
    from sqlalchemy import event

    from app import settings_store
    from app.db import get_engine, new_session, run_migrations
    from app.main import app as web_app
    from app.models import Setting
    from app.services.onboarding import PRIVACY_VERSION

    # 直接用 app 创建 TestClient 的 APP 模式测试也共用这份已完成设置的库。
    run_migrations()
    completed = settings_store.Onboarding(
        privacy_version=PRIVACY_VERSION, privacy_at="2026-12-17T12:00:00+08:00", guide_done=True)
    with new_session() as db:
        settings_store.save(db, completed)

    # 有些客户端测试会在运行中用 create_all 换到独立库，也要写入同样的初始状态。
    def seed_onboarding(table, connection, **kwargs):
        if not connection.get_execution_options().get("fresh_user"):
            connection.execute(table.insert().values(key=completed.KEY, value=completed.model_dump_json()))

    event.listen(Setting.__table__, "after_create", seed_onboarding)
    try:
        yield web_app
    finally:
        event.remove(Setting.__table__, "after_create", seed_onboarding)

    get_engine().dispose()
    # Windows 上打开着的日志文件删不掉，先关掉写到临时目录里的日志文件
    import logging

    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.FileHandler):
            root.removeHandler(handler)
            handler.close()
    shutil.rmtree(_TMP_DATA, ignore_errors=True)


@pytest.fixture
def fresh_client(app, monkeypatch, tmp_path):
    """首次使用专用空库。隔离其他测试的历史记录和同意状态。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from starlette.testclient import TestClient

    from app import db

    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)
    engine = create_engine(f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}")
    db.Base.metadata.create_all(engine.execution_options(fresh_user=True))
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(db, "_session_factory", lambda: factory)
    try:
        with TestClient(app, follow_redirects=False) as c:
            yield c
    finally:
        engine.dispose()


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
