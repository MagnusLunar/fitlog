"""任务 018 单元测试：回顾版提示词、周期类型参数校验与范围文案（不启动已登录客户端）。"""

from __future__ import annotations

from datetime import date

from app.llm import prompts
from app.routers import ai as ai_router
from app.timeutil import md_text


def test_daily_review_prompt_structure_and_rules():
    text = prompts.DAILY_REVIEW_SYSTEM
    for heading in ("## 当天小结", "## 做得好的", "## 可以调整的", "## 之后可以借鉴的", "## 数据提醒"):
        assert heading in text, heading
    assert "## 今天接下来的建议" not in text
    assert "300 字左右" in text
    assert prompts._ANALYSIS_RULES in text


def test_asked_and_target_range_text():
    assert ai_router._asked("daily", "2026-11-19") == ("daily", date(2026, 11, 19))
    assert ai_router._asked("weekly", "2026-11-19") == ("weekly", date(2026, 11, 19))
    assert ai_router._asked("monthly", "2026-11-19") == ("monthly", date(2026, 11, 19))
    assert ai_router._asked("training", "2026-11-19") is None
    assert ai_router._asked("daily", "bad-date") is None

    assert ai_router._target_range_text("daily", date(2026, 11, 19), date(2026, 11, 19)) == "11 月 19 日 周四"
    assert ai_router._target_range_text("weekly", date(2026, 11, 16), date(2026, 11, 22)) == f"{md_text(date(2026, 11, 16))} ~ {md_text(date(2026, 11, 22))}"
    assert ai_router._target_range_text("monthly", date(2026, 11, 1), date(2026, 11, 30)) == "2026 年 11 月"
