"""安卓（Chaquopy）内嵌服务入口：在后台线程里跑 127.0.0.1 的 fitlog 服务。

电脑上也可以直接导入测试，不依赖任何 Android/Java API。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import threading
import time
import traceback
from collections.abc import Generator
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request as UrlRequest, build_opener

import uvicorn

DEFAULT_PORT = 18090

_lock = threading.Lock()
_server: uvicorn.Server | None = None
_thread: threading.Thread | None = None
_port: int = 0
_data_dir: Path | None = None
_last_error: str = ""


class _EmbeddedServer(uvicorn.Server):
    """内嵌在后台线程 / JVM 进程里的 uvicorn 服务器：不安装任何信号处理器。"""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield


def _pick_port(preferred: int = DEFAULT_PORT) -> int:
    """优先使用固定端口；被占用时向系统申请一个空闲端口。"""
    for candidate in (preferred, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", candidate))
            return int(sock.getsockname()[1])
        except OSError:
            if candidate == 0:
                raise
        finally:
            sock.close()
    raise RuntimeError("无法分配本地端口")


def _reset_cached_runtime() -> None:
    """清理配置和数据库引擎缓存，确保环境变量改动生效（同一进程重启用）。"""
    from app.config import get_config
    from app.db import _session_factory, get_engine

    if get_engine.cache_info().currsize:
        get_engine().dispose()
    _session_factory.cache_clear()
    get_engine.cache_clear()
    get_config.cache_clear()
    from app import timeutil

    timeutil.reset_day_start_cache()


def _reconfigure_file_logging(data_dir: Path) -> None:
    """确保日志已写入当前 data_dir/logs/fitlog.log。"""
    from app.config import setup_logging

    root = logging.getLogger()
    target = (data_dir / "logs" / "fitlog.log").resolve()
    has_target = any(
        isinstance(h, logging.FileHandler) and Path(h.baseFilename).resolve() == target
        for h in root.handlers
    )
    if not has_target:
        for handler in list(root.handlers):
            if isinstance(handler, logging.FileHandler):
                root.removeHandler(handler)
                handler.close()
        if getattr(root, "_fitlog_configured", False):
            root._fitlog_configured = False  # type: ignore[attr-defined]
    setup_logging()


def configure_runtime(data_dir: str, tz_name: str = "") -> Path:
    """设置数据目录、时区、APP 模式环境变量，并清掉配置 / 数据库引擎缓存、接好文件日志。

    start_server（内嵌服务）和 native_bridge.init（闹钟接收器，不启动服务）共用。
    调用方需持有 _lock（本函数自己不加锁，避免重入）。
    """
    global _data_dir

    resolved = Path(data_dir).resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    _data_dir = resolved

    os.environ["DATA_DIR"] = str(resolved)
    if tz_name:
        os.environ["TZ"] = tz_name
    os.environ["FITLOG_APP_MODE"] = "1"

    _reset_cached_runtime()
    _reconfigure_file_logging(resolved)
    return resolved


def is_server_running() -> bool:
    """内嵌 uvicorn 服务线程是否还活着。"""
    return _thread is not None and _thread.is_alive() and _port > 0


def start_server(
    data_dir: str,
    tz_name: str = "",
    preferred_port: int = DEFAULT_PORT,
    token: str = "",
) -> int:
    """启动本地 fitlog 服务并返回实际监听端口。进程内幂等：已在运行时直接返回当前端口。"""
    global _server, _thread, _port, _last_error

    with _lock:
        if _thread is not None and _thread.is_alive() and _port > 0:
            return _port

        _last_error = ""
        resolved_data = configure_runtime(data_dir, tz_name)
        cleaned_token = token.strip()
        if cleaned_token:
            os.environ["FITLOG_APP_TOKEN"] = cleaned_token
        else:
            os.environ.pop("FITLOG_APP_TOKEN", None)

        log = logging.getLogger(__name__)

        from app.config import APP_DIR, BASE_DIR

        migrations_dir = Path(os.environ.get("FITLOG_MIGRATIONS_DIR") or (BASE_DIR / "migrations"))
        log.info(
            "准备启动内嵌 fitlog 服务 data_dir=%s tz=%s app_dir=%s migrations_exists=%s has_token=%s",
            resolved_data,
            os.environ.get("TZ", ""),
            APP_DIR,
            (migrations_dir / "env.py").is_file(),
            bool(cleaned_token),
        )

        port = _pick_port(preferred_port)

        from app.main import create_app

        web_app = create_app()
        config = uvicorn.Config(
            web_app,
            host="127.0.0.1",
            port=port,
            loop="asyncio",
            http="h11",
            lifespan="on",
            log_level="warning",
            log_config=None,
        )
        server = _EmbeddedServer(config)

        def _run() -> None:
            global _last_error
            try:
                server.run()
            except BaseException as exc:  # noqa: BLE001
                _last_error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
                log.exception("fitlog 内嵌服务异常退出")

        thread = threading.Thread(target=_run, name="fitlog-uvicorn", daemon=True)
        _server = server
        _thread = thread
        _port = port
        thread.start()
        return port


def wait_ready(port: int | None = None, timeout: float = 30.0) -> bool:
    """轮询 /healthz 直到服务就绪。后台线程提前报错退出时直接抛出 RuntimeError。"""
    target_port = port or _port
    if target_port <= 0:
        raise RuntimeError("fitlog 服务尚未启动")

    url = f"http://127.0.0.1:{target_port}/healthz"
    # 明确绕过系统代理/VPN，避免 127.0.0.1 请求被手机代理劫持
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if _last_error:
            raise RuntimeError(f"fitlog 启动失败：\n{_last_error}")
        if _thread is not None and not _thread.is_alive():
            detail = _last_error or "服务线程已提前退出，请查看日志"
            raise RuntimeError(f"fitlog 启动失败：\n{detail}")
        try:
            req = UrlRequest(url, headers={"Accept": "application/json"})
            with opener.open(req, timeout=1.5) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("status") == "ok" and payload.get("db") is True:
                        return True
        except (URLError, OSError, ValueError):
            pass
        time.sleep(0.15)

    if _last_error:
        raise RuntimeError(f"fitlog 启动失败：\n{_last_error}")
    return False


def get_port() -> int:
    return _port


def get_last_error() -> str:
    return _last_error


def read_log_tail(max_lines: int = 50) -> str:
    """读取当前数据目录下日志文件的最后若干行，用于启动失败页面排查。"""
    base = _data_dir
    if base is None:
        env_dir = os.environ.get("DATA_DIR")
        if env_dir:
            base = Path(env_dir)
    if base is None:
        return ""
    log_file = base / "logs" / "fitlog.log"
    if not log_file.is_file():
        return ""
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-max_lines:])


def stop_server(timeout: float = 5.0) -> None:
    """优雅停止内嵌服务（供测试与桌面验证脚本使用）。"""
    global _server, _thread, _port

    with _lock:
        server = _server
        thread = _thread
        _server = None
        _thread = None
        _port = 0

    if server is not None:
        server.should_exit = True
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)

    from app.db import get_engine

    if get_engine.cache_info().currsize:
        get_engine().dispose()
