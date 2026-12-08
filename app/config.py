"""启动配置：只从环境变量读取。可在网页上修改的配置存数据库，见 settings_store.py。"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

APP_DIR = Path(__file__).resolve().parent
BASE_DIR = APP_DIR.parent

DEFAULT_TZ = "Asia/Shanghai"
DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    tz_name: str
    cookie_secure: bool
    log_level: str
    # LLM 初始默认值：数据库里没有保存过 LLM 配置时使用
    llm_base_url: str
    llm_api_key: str
    llm_model: str

    @property
    def db_path(self) -> Path:
        return self.data_dir / "fitlog.db"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@lru_cache
def get_config() -> Config:
    data_dir = Path(os.environ.get("DATA_DIR") or (BASE_DIR / "data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    tz_name = (os.environ.get("TZ") or DEFAULT_TZ).strip()
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        logging.getLogger(__name__).warning("无法识别时区 %r，改用 %s", tz_name, DEFAULT_TZ)
        tz_name = DEFAULT_TZ

    return Config(
        data_dir=data_dir,
        tz_name=tz_name,
        cookie_secure=_truthy(os.environ.get("COOKIE_SECURE")),
        log_level=(os.environ.get("LOG_LEVEL") or "INFO").upper(),
        llm_base_url=(os.environ.get("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL).strip(),
        llm_api_key=(os.environ.get("LLM_API_KEY") or "").strip(),
        llm_model=(os.environ.get("LLM_MODEL") or "").strip(),
    )


def setup_logging() -> None:
    """日志同时写到标准输出和 data/logs/fitlog.log。日志里不写任何密钥。"""
    cfg = get_config()
    root = logging.getLogger()
    if getattr(root, "_fitlog_configured", False):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    # 日志时间按 TZ 配置的时区显示（精简版镜像里没有系统时区库，默认会是 UTC）
    fmt.converter = lambda timestamp: datetime.fromtimestamp(timestamp, cfg.tz).timetuple()
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    root.addHandler(stream)
    try:
        log_dir = cfg.data_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "fitlog.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError:
        root.warning("无法写入日志文件，只输出到控制台")
    root.setLevel(cfg.log_level if cfg.log_level in logging.getLevelNamesMapping() else "INFO")
    # httpx / httpcore 的 INFO 日志会打印请求地址，降到 WARNING
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._fitlog_configured = True  # type: ignore[attr-defined]
