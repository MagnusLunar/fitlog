"""任务 047 验收测试：周/月回顾、训练评估、AI 总结手机压缩与 AI 全文子页。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.core import progress as pg
from app.db import new_session
from app.models import AIReport
from app.services import progress as progress_service
from app.services import reports as report_service
from app.settings_store import LLMSettings
from app import settings_store
from app.timeutil import today_local

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


def _create_report(kind: str = "weekly", start: date = date(2026, 11, 9), end: date = date(2026, 11, 15),
                   md: str = "## 一、总体\n很好\n## 二、饮食\n不错\n## 三、建议\n继续") -> int:
    with new_session() as db:
        r = AIReport(
            kind=kind,
            period_start=start,
            period_end=end,
            input_json='{"user_note": "肩部减量测试"}',
            output_md=md,
            model="test-model",
            created_at=datetime.now(timezone.utc),
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        return r.id


def test_ai_detail_route_list_links_and_info_tips(client):
    """AI 全文地址 /ai/r/{id} 可打开、不存在返回 404；列表页有指向全文的链接且 ⓘ 原文保留。"""
    rid = _create_report()
    try:
        # 1. 不存在返回 404
        assert client.get("/ai/r/99999999").status_code == 404

        # 2. 列表页包含指向全文地址的链接、未配置提示和 ⓘ 说明原文
        list_html = client.get("/ai").text
        assert "page-ai-list" in list_html
        assert f'href="/ai/r/{rid}"' in list_html
        assert 'data-short-date' in list_html
        assert 'data-info-toggle="ai-gen-tip-1 ai-gen-tip-2"' in list_html
        assert "点「生成」才会调用 AI；程序先把数据汇总好再发给它" in list_html
        assert "周总结和月总结会带上本期量过的围度" in list_html

        # 3. 全文页可正常打开
        detail_html = client.get(f"/ai/r/{rid}").text
        assert "page-ai-detail" in detail_html
        assert "ai-detail-topbar" in detail_html
        assert 'data-back-href="/ai"' in detail_html
        assert "data-ai-toc" in detail_html
        assert "肩部减量测试" in detail_html
        assert "一、总体" in detail_html and "三、建议" in detail_html
    finally:
        with new_session() as db:
            row = db.get(AIReport, rid)
            if row is not None:
                db.delete(row)
                db.commit()


def test_ai_detail_regenerate_and_delete_headers(client, monkeypatch):
    """全文页重新生成返回新 ID 与 HX-Replace-Url；全文页删除返回 X-AI-Deleted-Redirect；列表页生成返回 X-AI-Created-Id。"""
    rid = _create_report(kind="daily", start=today_local(), end=today_local())
    created_ids: list[int] = [rid]
    with new_session() as db:
        old_llm = settings_store.load(db, LLMSettings)
        settings_store.save(db, LLMSettings(base_url="http://mock.local/v1", api_key="mock-key", model="mock-model"))

    def fake_complete(*args, **kwargs):
        return "## 第一节\n内容一\n## 第二节\n内容二\n## 第三节\n内容三"

    monkeypatch.setattr(report_service, "complete_text", fake_complete)
    try:
        # 1. 列表页生成：响应头带 X-AI-Created-Id
        resp_list = client.post("/ai/generate", data={
            "kind": "daily", "start": today_local().isoformat(), "filter": "all", "view": "list",
        })
        assert resp_list.status_code == 200
        new_id_1 = int(resp_list.headers["X-AI-Created-Id"])
        created_ids.append(new_id_1)
        assert "HX-Replace-Url" not in resp_list.headers

        # 2. 全文页重新生成：响应头带 X-AI-Created-Id 与 HX-Replace-Url
        resp_detail = client.post("/ai/generate", data={
            "kind": "daily", "start": today_local().isoformat(), "filter": "daily", "id": str(rid), "view": "detail",
        })
        assert resp_detail.status_code == 200
        new_id_2 = int(resp_detail.headers["X-AI-Created-Id"])
        created_ids.append(new_id_2)
        assert resp_detail.headers["HX-Replace-Url"] == f"/ai/r/{new_id_2}?filter=daily"

        # 3. 全文页删除：返回跳转头并真正删库
        resp_del = client.post(f"/ai/{new_id_2}/delete", data={"filter": "daily", "view": "detail"})
        assert resp_del.status_code == 200
        assert resp_del.headers["X-AI-Deleted-Redirect"] == "/ai?filter=daily&deleted=1"
        assert resp_del.headers["HX-Reswap"] == "none"
        with new_session() as db:
            assert db.get(AIReport, new_id_2) is None
    finally:
        with new_session() as db:
            settings_store.save(db, old_llm)
            for cid in created_ids:
                row = db.get(AIReport, cid)
                if row is not None:
                    db.delete(row)
            db.commit()


def test_reports_weekly_and_monthly_mobile_expand_and_info(client):
    """周回顾（7 天）不显示展开按钮；月回顾（>7 天）显示展开按钮且 HTML 含全部天数与 ⓘ 原文。"""
    # 取过去的完整周（7 天）和完整月（31 天）
    wk_html = client.get("/reports", params={"kind": "weekly", "date": "2026-01-12"}).text
    assert "page-reports" in wk_html
    assert 'id="report-date"' in wk_html and "data-short-date" in wk_html
    assert '<details class="r-notes" data-mob-collapse open>' in wk_html
    assert "计算说明" in wk_html
    assert 'data-expand-btn="r-daily"' not in wk_html
    assert wk_html.count('class="r-daily-item"') == 7

    mo_html = client.get("/reports", params={"kind": "monthly", "date": "2026-01-15"}).text
    assert 'data-expand-btn="r-daily"' in mo_html
    assert "展开全部（31 天）" in mo_html
    # 全部 31 天都在 HTML 中（前 7 条 + 24 条 is-extra）
    assert mo_html.count("r-daily-item") >= 31
    assert mo_html.count('class="r-daily-item is-extra"') == 24
    # 倒序：1/31 在 1/1 之前
    # （桌面表格里的日期现在也是 1/31 写法，所以只在手机的 r-daily-list 里比位置）
    mob = mo_html[mo_html.index('<ul class="r-daily-list"'):]
    assert mob.index('/diary?date=2026-01-31">1/31') < mob.index('/diary?date=2026-01-01">1/1')


def test_evaluation_flags_expand_and_info_tips(client, monkeypatch):
    """训练评估：风险提示超过 3 条时显示「展开其余」且保留全部条目；≤3 条时不显示；各段 ⓘ 保留原文。"""
    def _fake_eval(flag_count: int):
        flags = [
            pg.Flag(level="medium", category="停滞", title=f"风险项 {i}", detail=f"风险详情 {i}")
            for i in range(1, flag_count + 1)
        ]
        m = pg.MovementProgress(
            key="m1", name="杠铃卧推", unit="kg", sessions=4,
            first=80.0, latest=85.0, best=85.0,
            series=[(date(2026, 11, 1), 80.0), (date(2026, 11, 8), 85.0)],
            top_set="70kg×6", last_day=date(2026, 11, 8),
            change_pct=6.2, per_week_pct=3.1, status="progress",
        )
        return progress_service.Evaluation(
            start=date(2026, 10, 12), end=date(2026, 12, 6),
            params=pg.EvalParams(), workouts=12, work_sets=100, volume_kg=25000.0,
            weeks=[date(2026, 11, 2), date(2026, 11, 9)],
            weekly_volume=[12000.0, 13000.0],
            load={"acute_kg": 13000.0, "chronic_weekly_kg": 12000.0, "ratio": 1.08, "verdict": "负荷平稳"},
            progress=[m], muscles=[],
            balance={"pull_sets": 10.0, "push_sets": 10.0, "pull_push_ratio": 1.0,
                     "ham_sets": 8.0, "quad_sets": 10.0, "ham_quad_ratio": 0.8},
            prs=[],
            recovery={"days": 28, "complete_days": 20, "avg_balance_kcal": -300, "avg_protein_g": 140,
                      "protein_per_kg": 1.8, "weekly_loss_kg": 0.4, "weekly_loss_pct": 0.5, "strained": False},
            flags=flags, unlabeled=[],
        )

    monkeypatch.setattr(progress_service, "evaluate", lambda db, weeks=None: _fake_eval(3))
    html_3 = client.get("/exercise/evaluation").text
    assert 'data-expand-btn="eval-flags"' not in html_3
    assert "展开其余" not in html_3

    monkeypatch.setattr(progress_service, "evaluate", lambda db, weeks=None: _fake_eval(5))
    html_5 = client.get("/exercise/evaluation").text
    assert 'data-expand-btn="eval-flags"' in html_5
    assert "展开其余 2 条" in html_5
    # 全部 5 条均在 HTML 中
    for i in range(1, 6):
        assert f"风险项 {i}" in html_5
    # 各段 ⓘ 触发器与原文保留
    for tip_id in ("eval-tip-flags", "eval-tip-recovery", "eval-tip-movements", "eval-tip-muscles", "eval-tip-prs"):
        assert f'id="{tip_id}"' in html_5
    assert "估算 1RM = 重量 × (1 + 次数 ÷ 30)" in html_5
    assert "主要肌群计 1 组，次要计 0.5 组" in html_5
    assert "和这个动作以前所有的训练比" in html_5
    assert "data-eval-back-list" in html_5
    assert "↑ 回到列表" in html_5


def test_task047_small_fix_mx_tr_axis():
    """运动页趋势卡底轴字号 .mx-tr-axis 从 9.5px 调至 10px。"""
    css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".mx-tr-axis {" in css
    idx = css.index(".mx-tr-axis {")
    block = css[idx:idx + 140]
    assert "font-size: 10px;" in block
    assert "9.5px" not in block
