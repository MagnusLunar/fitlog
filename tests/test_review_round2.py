"""2026-11-18 第二轮评估的修改：周期没结束时上期只取同期、训练评估窗口从第一次训练那周开始。"""

from datetime import date, timedelta

from app.db import new_session
from app.services import progress as progress_service
from app.services import reports as report_service
from app.timeutil import md_text, today_local
from tests.test_training_eval import history  # noqa: F401  复用训练历史的 fixture


def test_comparison_same_days_while_period_runs():
    # 周三看本周：上期取上周一到上周三（上周三视为进行中）
    assert report_service.comparison_bounds("weekly", date(2026, 11, 16), date(2026, 11, 22), date(2026, 11, 18)) == (
        date(2026, 11, 9), date(2026, 11, 11), True)
    # 周日看本周：上期取上周一到上周日（上周日视为进行中，饮食不含、运动包含）
    assert report_service.comparison_bounds("weekly", date(2026, 11, 16), date(2026, 11, 22), date(2026, 11, 22)) == (
        date(2026, 11, 9), date(2026, 11, 15), True)
    # 周一看本周（第一天就是今天）：上期取上周一 1 天且视为进行中
    assert report_service.comparison_bounds("weekly", date(2026, 11, 16), date(2026, 11, 22), date(2026, 11, 16)) == (
        date(2026, 11, 9), date(2026, 11, 9), True)
    # 11-18 看本月：10-01 ~ 10-18（10-18 视为进行中）
    assert report_service.comparison_bounds("monthly", date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 18)) == (
        date(2026, 10, 1), date(2026, 10, 18), True)
    # 3-30 看本月：上个月只有 28 天，到 2-28 为止
    assert report_service.comparison_bounds("monthly", date(2027, 3, 1), date(2027, 3, 31), date(2027, 3, 30)) == (
        date(2027, 2, 1), date(2027, 2, 28), True)
    # 周期已结束：整期对整期
    assert report_service.comparison_bounds("weekly", date(2026, 11, 9), date(2026, 11, 15), date(2026, 11, 18)) == (
        date(2026, 11, 2), date(2026, 11, 8), False)


def test_reports_table_header(client):
    today = today_local()
    start, end = report_service.period_bounds("weekly", today)
    _, cmp_end, same = report_service.comparison_bounds("weekly", start, end, today)
    html = client.get("/reports", params={"kind": "weekly", "date": today.isoformat()}).text
    assert f"{'上期同期' if same else '上期'} <small class=\"muted\">" in html
    assert f"~ {md_text(cmp_end)}</small>" in html
    old = client.get("/reports", params={"kind": "weekly", "date": (start - timedelta(days=7)).isoformat()}).text
    assert "上期同期" not in old


def test_period_ai_input_uses_same_days(client):
    today = today_local()
    start, end = report_service.period_bounds("monthly", today)
    _, cmp_end, same = report_service.comparison_bounds("monthly", start, end, today)
    with new_session() as db:
        data = report_service.build_period_input(db, "monthly", start, end)
    assert data["previous_period_summary"]["end"] == cmp_end.isoformat()
    assert ("note" in data["previous_period_summary"]) == same
    assert data["period_summary"]["end"] == min(end, today).isoformat()


def test_evaluation_window_trimmed(history):  # noqa: F811
    with new_session() as db:
        first = min(e.day for e in progress_service.load_entries(db))
        ev = progress_service.evaluate(db, weeks=26)
    assert ev.weeks[0] <= first <= ev.weeks[0] + timedelta(days=6)   # 第一列就是第一次训练那周
    assert len(ev.weeks) < 26 and len(ev.weekly_volume) == len(ev.weeks)
    assert progress_service.to_ai_input(ev)["window"]["weeks"] == len(ev.weeks)
