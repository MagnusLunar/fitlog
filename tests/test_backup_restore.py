"""任务 030：数据库备份下载与从备份恢复测试。"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import text

from app.timeutil import md_text

from app.config import get_config
from app.db import get_engine, new_session
from app.models import Food, MealEntry, Weight
from app.services import backup as backup_service
from app.web import TestClient

DAY = date(2026, 12, 5)


@pytest.fixture
def restore_db_after(client, tmp_path):
    """在修改数据库的测试前后拍快照，结束后还原，避免影响串行全量测试里的其他文件。"""
    cfg = get_config()
    snap_path = tmp_path / "fixture-snap.db"
    backup_service.sqlite_backup(cfg.db_path, snap_path)
    try:
        yield cfg
    finally:
        get_engine().dispose()
        backup_service.sqlite_backup(snap_path, cfg.db_path)
        backup_service.safe_unlink(snap_path)
        # 清理本测试在 backups/ 下留下的文件，保持测试目录整洁
        backups_dir = cfg.data_dir / "backups"
        if backups_dir.is_dir():
            for p in backups_dir.glob("before-restore-*.db"):
                backup_service.safe_unlink(p)
        backup_service.safe_unlink(backup_service.last_backup_meta_path())


def _decode_redirect_query(location: str) -> tuple[str, dict[str, list[str]], str]:
    parsed = urlparse(location)
    return parsed.path, parse_qs(parsed.query), parsed.fragment


def _add_food_and_meal(food_name: str, grams: float = 100.0) -> None:
    with new_session() as db:
        food = Food(
            name=food_name,
            name_norm=food_name.lower(),
            state="cooked",
            source="manual",
            kcal=200.0,
            protein=20.0,
            fat=5.0,
            carbs=18.0,
        )
        db.add(food)
        db.flush()
        db.add(
            MealEntry(
                local_date=DAY,
                meal="lunch",
                food_id=food.id,
                food_name=food_name,
                grams=grams,
                kcal=200.0,
                protein=20.0,
                fat=5.0,
                carbs=18.0,
            )
        )
        db.commit()


def _meal_names() -> set[str]:
    with new_session() as db:
        return {row.food_name for row in db.query(MealEntry).all()}


def _build_old_version_db(target_dir: Path, revision: str = "0017") -> Path:
    """用子进程把一个全新数据库迁到较早的 Alembic 版本并写入一条特征记录。"""
    code = (
        "import os, sqlite3\n"
        "from alembic import command\n"
        "from alembic.config import Config\n"
        "from app.config import BASE_DIR, get_config\n"
        "cfg = Config()\n"
        "cfg.set_main_option('script_location', (BASE_DIR / 'migrations').as_posix())\n"
        f"command.upgrade(cfg, {revision!r})\n"
        "db_path = get_config().db_path\n"
        "conn = sqlite3.connect(str(db_path))\n"
        "conn.execute("
        "\"INSERT INTO foods (name, name_norm, state, source, note, favorite, active, use_count, "
        "kcal, protein, fat, carbs, created_at, updated_at) "
        "VALUES ('旧版本测试豆腐', '旧版本测试豆腐', 'cooked', 'manual', '', 0, 1, 0, "
        "80, 8, 4, 3, '2026-01-01 00:00:00', '2026-01-01 00:00:00')\""
        ")\n"
        "food_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]\n"
        "conn.execute("
        "\"INSERT INTO meal_entries (local_date, meal, food_id, food_name, grams, "
        "kcal, protein, fat, carbs, created_at) "
        "VALUES ('2026-11-01', 'dinner', ?, '旧版本测试豆腐', 200, 80, 8, 4, 3, '2026-01-01 00:00:00')\", "
        "(food_id,)"
        ")\n"
        "conn.commit()\n"
        "conn.close()\n"
    )
    env = dict(os.environ)
    env["DATA_DIR"] = str(target_dir)
    env["FITLOG_APP_MODE"] = "1"
    subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, text=True)
    return target_dir / "fitlog.db"


def test_settings_page_shows_backup_and_restore_ui(client):
    html = client.get("/settings").text
    assert "/settings/backup" in html
    assert "下载备份" in html
    assert "API Key" in html
    assert 'action="/settings/restore"' in html
    assert "恢复会用备份替换当前全部数据（当前数据会先自动另存一份），确定吗？" in html
    assert "data/fitlog.db" in html


def test_backup_download_returns_valid_sqlite_and_cleans_tmp(client, restore_db_after, tmp_path):
    _add_food_and_meal("备份下载验证鸡腿", grams=180.0)

    resp = client.get("/settings/backup")
    assert resp.status_code == 200
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "fitlog-backup-" in disposition
    assert ".db" in disposition
    assert "filename*=UTF-8''fitlog-backup-" in disposition
    assert resp.headers.get("cache-control") == "no-store"

    # 临时快照下载完后应被 BackgroundTask 删除
    tmp_dir = restore_db_after.data_dir / "restore-tmp"
    assert list(tmp_dir.glob("backup-*.db")) == []

    # 校验下载内容为合法 SQLite 且包含刚才写入的数据
    out = tmp_path / "downloaded.db"
    out.write_bytes(resp.content)
    assert resp.content.startswith(backup_service.SQLITE_HEADER_PREFIX)

    conn = sqlite3.connect(str(out))
    try:
        assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        names = {r[0] for r in conn.execute("SELECT food_name FROM meal_entries").fetchall()}
        assert "备份下载验证鸡腿" in names
    finally:
        conn.close()


def test_manual_metabolism_backup_round_trip(client, restore_db_after):
    from app.timeutil import today_local

    day = today_local().isoformat()
    client.post("/weight/body-fat", data={"date": day, "body_fat_pct": "30.2"})
    client.post("/settings/profile", data={"bmr_formula": "auto", "link_fat": "1"})
    baseline = client.get("/settings/backup").content
    client.post("/weight/body-fat", data={"date": day, "action": "delete"})
    client.post("/settings/profile", data={"bmr_formula": "manual", "manual_bmr": "1800"})
    response = client.post("/settings/restore", files={"file": ("health.db", baseline, "application/octet-stream")})
    assert response.status_code == 303 and "data_notice" in response.headers["location"]
    data = client.get("/export/all.json").json()
    assert data["body_fat"] == [{"date": day, "pct": 30.2}]
    assert data["bmr_settings"][-1]["link_fat"] and data["bmr_settings"][-1]["fat_pct"] == 30.2
    assert data["bmr_settings"][-1]["manual_kcal"] is None


def test_restore_replaces_data_and_keeps_max_5_safety_backups(client, restore_db_after):
    _add_food_and_meal("恢复前基线牛肉")
    baseline = client.get("/settings/backup").content
    assert baseline.startswith(backup_service.SQLITE_HEADER_PREFIX)

    # 备份后再新增一条记录和体重
    _add_food_and_meal("恢复后应消失的蛋糕")
    with new_session() as db:
        db.merge(Weight(local_date=date(2026, 12, 4), weight_kg=68.5, source="manual"))
        db.commit()
    assert "恢复后应消失的蛋糕" in _meal_names()

    # 连续执行 7 次恢复，确认每次都成功、数据被替换且 before-restore 最多只保留 5 份
    for i in range(7):
        resp = client.post(
            "/settings/restore",
            files={"file": (f"fitlog-backup-{i}.db", baseline, "application/octet-stream")},
        )
        assert resp.status_code == 303
        path, qs, frag = _decode_redirect_query(resp.headers["location"])
        assert path == "/settings"
        assert frag == "settings-data"
        assert "data_error" not in qs
        notice = qs["data_notice"][0]
        assert "已恢复：" in notice
        assert "饮食记录" in notice
        assert "可能需要重新登录" in notice

    # 确认数据回到基线：基线牛肉存在，后加的蛋糕消失
    names = _meal_names()
    assert "恢复前基线牛肉" in names
    assert "恢复后应消失的蛋糕" not in names

    # 确认页面展示成功提示
    page = client.get(resp.headers["location"])
    assert page.status_code == 200
    assert "已恢复：" in page.text

    # 确认 before-restore 文件生成且最多 5 份，且临时目录没有残留
    backups = list((restore_db_after.data_dir / "backups").glob("before-restore-*.db"))
    assert len(backups) == 5
    tmp_dir = restore_db_after.data_dir / "restore-tmp"
    assert list(tmp_dir.glob("upload-*.db")) == []


def test_restore_upgrades_older_migration_version(app, restore_db_after, monkeypatch, tmp_path):
    """恢复只迁移到较早版本（0017）的备份后，自动跑 run_migrations 升级到 head。"""
    old_db_path = _build_old_version_db(tmp_path / "old-data", revision="0017")
    old_bytes = old_db_path.read_bytes()

    # 验证旧库确实还停留在 0017 且还没有 plans 表
    conn = sqlite3.connect(str(old_db_path))
    try:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [("0017",)]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "plans" not in tables
    finally:
        conn.close()

    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.delenv("FITLOG_APP_TOKEN", raising=False)

    with TestClient(app, follow_redirects=False) as c:
        resp = c.post(
            "/settings/restore",
            files={"file": ("old-0017.db", old_bytes, "application/octet-stream")},
        )
        assert resp.status_code == 303
        path, qs, frag = _decode_redirect_query(resp.headers["location"])
        assert path == "/settings" and frag == "settings-data"
        assert "data_error" not in qs
        notice = qs["data_notice"][0]
        assert "已恢复：饮食记录 1 条" in notice
        # APP 模式下不显示"可能需要重新登录"
        assert "重新登录" not in notice

    # 验证当前库已经自动升级到最新 head，plans 表和 plan_alerts.drunk_at 都已存在，且旧数据完好
    with new_session() as db:
        ver = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert ver == _head_revision()
        cols = {r[1] for r in db.execute(text("PRAGMA table_info(plan_alerts)")).fetchall()}
        assert "drunk_at" in cols
        assert "旧版本测试豆腐" in {row.food_name for row in db.query(MealEntry).all()}


def _head_revision() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from pathlib import Path

    cfg = Config()
    cfg.set_main_option("script_location", (Path(__file__).resolve().parent.parent / "migrations").as_posix())
    return ScriptDirectory.from_config(cfg).get_current_head()


def test_restore_rejects_invalid_files_without_touching_current_data(client, restore_db_after, tmp_path):
    _add_food_and_meal("绝不能被破坏的记录")
    valid_bytes = client.get("/settings/backup").content

    # 1. 非 SQLite 文本文件
    not_sqlite = b"hello this is not a sqlite database"

    # 2. 损坏的 SQLite 文件（头部像 SQLite，内容截断/破坏）
    corrupted = backup_service.SQLITE_HEADER_PREFIX + b"\x00" * 50 + b"\xff" * 4096

    # 3. 合法 SQLite 但缺关键表
    missing_tables_path = tmp_path / "missing_tables.db"
    conn = sqlite3.connect(str(missing_tables_path))
    conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    missing_tables = missing_tables_path.read_bytes()

    # 4. 合法 fitlog 表结构但迁移版本比当前代码新
    newer_ver_path = tmp_path / "newer_ver.db"
    newer_ver_path.write_bytes(valid_bytes)
    conn = sqlite3.connect(str(newer_ver_path))
    conn.execute("UPDATE alembic_version SET version_num = '9999'")
    conn.commit()
    conn.close()
    newer_ver = newer_ver_path.read_bytes()

    cases = [
        ("empty.db", b"", "为空"),
        ("text.txt", not_sqlite, "SQLite"),
        ("corrupt.db", corrupted, "损坏"),
        ("other.db", missing_tables, "缺少必要的数据表"),
        ("future.db", newer_ver, "备份来自更新的版本，请先升级 APP"),
    ]

    for fname, payload, expected_hint in cases:
        resp = client.post(
            "/settings/restore",
            files={"file": (fname, payload, "application/octet-stream")},
        )
        assert resp.status_code == 303, fname
        path, qs, frag = _decode_redirect_query(resp.headers["location"])
        assert path == "/settings" and frag == "settings-data"
        assert "data_notice" not in qs, fname
        assert expected_hint in qs["data_error"][0], (fname, qs["data_error"][0])
        assert "绝不能被破坏的记录" in _meal_names(), fname

    # 不应残留任何上传临时文件
    tmp_dir = restore_db_after.data_dir / "restore-tmp"
    assert list(tmp_dir.glob("upload-*.db")) == []


def test_restore_rejects_oversized_file(client, restore_db_after, monkeypatch):
    monkeypatch.setattr(backup_service, "MAX_BACKUP_BYTES", 1024)
    resp = client.post(
        "/settings/restore",
        files={"file": ("huge.db", b"x" * 2048, "application/octet-stream")},
    )
    assert resp.status_code == 303
    _, qs, frag = _decode_redirect_query(resp.headers["location"])
    assert frag == "settings-data"
    assert "过大" in qs["data_error"][0]
    tmp_dir = restore_db_after.data_dir / "restore-tmp"
    assert list(tmp_dir.glob("upload-*.db")) == []


def test_restore_rolls_back_when_midway_error_occurs(client, restore_db_after, monkeypatch):
    """恢复过程中途抛异常时，自动用 before-restore 另存文件还原原数据。"""
    _add_food_and_meal("原库保留记录")
    snap = client.get("/settings/backup").content
    _add_food_and_meal("恢复前新增记录")

    def _boom_migrations() -> None:
        raise RuntimeError("模拟迁移异常")

    # 只在第一次（恢复阶段）抛异常，还原阶段放行
    calls = {"n": 0}
    real_run_migrations = backup_service.run_migrations

    def _flaky_migrations() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            _boom_migrations()
        real_run_migrations()

    monkeypatch.setattr(backup_service, "run_migrations", _flaky_migrations)

    resp = client.post(
        "/settings/restore",
        files={"file": ("snap.db", snap, "application/octet-stream")},
    )
    assert resp.status_code == 303
    _, qs, _ = _decode_redirect_query(resp.headers["location"])
    assert "恢复失败，已还原原数据" in qs["data_error"][0]
    assert "模拟迁移异常" in qs["data_error"][0]

    names = _meal_names()
    assert "原库保留记录" in names
    assert "恢复前新增记录" in names


def test_backup_and_restore_security_checks(anon_client, client, restore_db_after):
    anon_client.cookies.clear()
    r1 = anon_client.get("/settings/backup")
    assert r1.status_code == 303 and r1.headers["location"].startswith("/login")

    r2 = anon_client.post("/settings/restore", files={"file": ("a.db", b"abc", "application/octet-stream")})
    assert r2.status_code == 303 and r2.headers["location"].startswith("/login")

    # check_origin 拦截跨站写请求
    cross = client.post(
        "/settings/restore",
        files={"file": ("a.db", b"abc", "application/octet-stream")},
        headers={"Host": "testserver", "Origin": "http://evil.example"},
    )
    assert cross.status_code == 403


def test_app_mode_with_token_cookie_can_backup_and_restore(app, restore_db_after, monkeypatch):
    """APP 模式带启动口令 cookie 下，备份和恢复均能正常工作，无 cookie 被 403 拒绝。"""
    token = secrets.token_hex(32)
    monkeypatch.setenv("FITLOG_APP_MODE", "1")
    monkeypatch.setenv("FITLOG_APP_TOKEN", token)

    with TestClient(app, follow_redirects=False) as c:
        # 无 cookie 时备份和恢复均被拦截
        assert c.get("/settings/backup").status_code == 403
        assert c.post("/settings/restore", files={"file": ("a.db", b"abc", "application/octet-stream")}).status_code == 403

        # 换取口令 cookie
        auth = c.get(f"/__app_auth?t={token}&next=/settings")
        assert auth.status_code == 303

        _add_food_and_meal("APP口令备份基线食物")
        backup_resp = c.get("/settings/backup")
        assert backup_resp.status_code == 200
        backup_bytes = backup_resp.content
        assert backup_bytes.startswith(backup_service.SQLITE_HEADER_PREFIX)

        # 备份后再加一条记录
        _add_food_and_meal("APP口令恢复后消失食物")
        assert "APP口令恢复后消失食物" in _meal_names()

        same_origin = {"Host": "127.0.0.1:18090", "Origin": "http://127.0.0.1:18090"}
        restore_resp = c.post(
            "/settings/restore",
            files={"file": ("backup.db", backup_bytes, "application/octet-stream")},
            headers=same_origin,
        )
        assert restore_resp.status_code == 303
        path, qs, frag = _decode_redirect_query(restore_resp.headers["location"])
        assert path == "/settings" and frag == "settings-data"
        assert "已恢复：" in qs["data_notice"][0]
        assert "重新登录" not in qs["data_notice"][0]

        names = _meal_names()
        assert "APP口令备份基线食物" in names
        assert "APP口令恢复后消失食物" not in names


def test_last_backup_meta_recorded_and_handles_missing_or_corrupt(client, restore_db_after):
    """下载备份后生成 last-backup.json 并在设置页显示；缺失或损坏时回退为「从未备份」。"""
    meta_path = backup_service.last_backup_meta_path()
    backup_service.safe_unlink(meta_path)

    # 1. 文件不存在：显示「从未备份」
    html = client.get("/settings").text
    assert "从未备份" in html
    assert "上次备份：" not in html

    # 2. 文件损坏（非 JSON / 字段缺失 / 时间非法）：安全回退「从未备份」
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    for bad in ("{not valid json", "[]", '{"at": ""}', '{"at": "not-a-date"}'):
        meta_path.write_text(bad, encoding="utf-8")
        assert backup_service.read_last_backup() is None
        assert backup_service.last_backup_label() == ""
        bad_html = client.get("/settings").text
        assert "从未备份" in bad_html

    # 3. 下载备份后生成 last-backup.json，并在设置页显示格式化时间
    resp = client.get("/settings/backup")
    assert resp.status_code == 200
    assert meta_path.is_file()
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    assert isinstance(payload.get("at"), str) and payload["at"]

    label = backup_service.last_backup_label()
    assert re.fullmatch(r"(\d{1,4}/)?\d{1,2}/\d{1,2} \d{2}:\d{2}", label)  # 12/8 21:39（跨年带年份）
    after_html = client.get("/settings").text
    assert f"上次备份 {label}" in after_html
    assert f"上次备份：{label}" in after_html
    assert "从未备份" not in after_html


def test_settings_data_mobile_sheets_and_desktop_structure(client):
    """设置页同时包含手机两行入口、两个底部面板与电脑版原有导出/备份/恢复结构。"""
    html = client.get("/settings").text

    # 手机两行入口
    for marker in (
        'class="sd-mobile-list"',
        'data-sd-open="export"',
        'data-sd-open="backup"',
        "导出数据",
        "CSV / JSON",
        "备份与恢复",
    ):
        assert marker in html, marker

    # 两个底部面板与遮罩
    for marker in (
        'id="sd-scrim"',
        'id="sd-export-sheet"',
        'id="sd-backup-sheet"',
        'data-sd-export-url="/export/meals.csv"',
        'data-sd-export-url="/export/weights.csv"',
        'data-sd-export-url="/export/measurements.csv"',
        'data-sd-export-url="/export/exercises.csv"',
        'data-sd-export-url="/export/all.json"',
        'data-sd-export-submit disabled',
        "保存到手机",
        "CSV 可以用 Excel 打开；不含密码和 API Key",
        'data-sd-backup-download="/settings/backup"',
        "保存备份到手机",
    ):
        assert marker in html, marker

    # 电脑版原有导出链接、下载备份与恢复表单仍在 .sd-desktop 中
    assert 'class="sd-desktop"' in html
    desktop_part = html.split('class="sd-desktop"')[1].split('id="sd-scrim"')[0]
    for marker in (
        'href="/export/meals.csv"',
        'href="/export/weights.csv"',
        'href="/export/measurements.csv"',
        'href="/export/exercises.csv"',
        'href="/export/all.json"',
        'href="/settings/backup"',
        "下载备份",
        'action="/settings/restore"',
        "恢复会用备份替换当前全部数据（当前数据会先自动另存一份），确定吗？",
    ):
        assert marker in desktop_part, marker


def test_restore_preserves_last_backup_timestamp(client, restore_db_after):
    """恢复旧备份后，last-backup.json 记录的「上次备份」时间不会被改回旧值。"""
    _add_food_and_meal("保留上次备份时间测试菜")
    old_snap = client.get("/settings/backup").content
    assert old_snap.startswith(backup_service.SQLITE_HEADER_PREFIX)

    # 写入一个明确较晚的备份时间（与数据库里的旧数据无关）
    meta_path = backup_service.last_backup_meta_path()
    later_iso = "2026-12-05T18:30:00+08:00"
    meta_path.write_text(json.dumps({"at": later_iso}), encoding="utf-8")
    assert backup_service.last_backup_label() == f"{md_text(date(2026, 12, 5))} 18:30"

    # 从旧快照恢复数据库
    resp = client.post(
        "/settings/restore",
        files={"file": ("old.db", old_snap, "application/octet-stream")},
    )
    assert resp.status_code == 303
    _, qs, _ = _decode_redirect_query(resp.headers["location"])
    assert "data_error" not in qs

    # 恢复后 last-backup.json 依然是 12-05 18:30，设置页也照常显示该时间
    saved = json.loads(meta_path.read_text(encoding="utf-8"))
    assert saved["at"] == later_iso
    page = client.get(resp.headers["location"]).text
    stamp = f"{md_text(date(2026, 12, 5))} 18:30"
    assert f"上次备份 {stamp}" in page
    assert f"上次备份：{stamp}" in page
