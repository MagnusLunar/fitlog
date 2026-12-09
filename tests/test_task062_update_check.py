"""任务 062：检查更新（GitHub 最新正式版、缓存、红点、设置页「关于」）。全部用假的 GitHub，不联网。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import httpx
import pytest

from app import __version__
from app.services import update_check as uc
from app.timeutil import get_tz

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=get_tz())
SHA = "ab" * 32


def _bump(v: str) -> str:
    a, b, c = uc.parse_version(v)
    return f"{a}.{b}.{c + 1}"


NEXT = _bump(__version__)


def _release(tag: str, *, sha: str | None = SHA, url: str | None = None, body: str = "## 更新内容\n\n- 新增**检查更新**\n- 修了 `bug`\n\n## 下载\n\n- 安装包") -> dict:
    asset = {
        "name": f"fitlog-{tag.lstrip('v')}.apk",
        "size": 34_733_570,
        "browser_download_url": url or f"{uc.APK_URL_PREFIX}{tag}/fitlog-{tag.lstrip('v')}.apk",
    }
    if sha is not None:
        asset["digest"] = f"sha256:{sha}"
    return {
        "tag_name": tag,
        "html_url": f"{uc.RELEASES_URL}/tag/{tag}",
        "published_at": "2026-12-08T20:00:00Z",
        "body": body,
        "assets": [asset],
    }


class FakeGitHub:
    def __init__(self, status=200, payload=None, exc=None):
        self.status, self.payload, self.exc = status, payload, exc
        self.calls = 0

    def transport(self):
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            assert str(request.url) == uc.LATEST_API_URL
            assert request.method == "GET"
            if self.exc:
                raise self.exc
            return httpx.Response(self.status, json=self.payload)
        return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _clean_cache(client):
    path = uc.cache_path()
    path.unlink(missing_ok=True)
    yield
    path.unlink(missing_ok=True)


# ---------- 版本号 ----------

def test_parse_and_compare_versions():
    assert uc.parse_version("v0.3.3") == (0, 3, 3)
    assert uc.parse_version("0.10.0") == (0, 10, 0)
    assert uc.parse_version("0.3.3-beta") is None
    assert uc.parse_version("") is None
    assert uc.is_newer("0.10.0", "0.9.9")
    assert uc.is_newer("1.0.0", "0.99.99")
    assert not uc.is_newer("0.3.2", "0.3.2")
    assert not uc.is_newer("0.3.1", "0.3.2")
    assert not uc.is_newer("garbage", "0.3.2")
    assert uc.is_newer(NEXT)  # 默认和当前版本比


def test_release_notes_takes_update_section_and_strips_markdown():
    notes = uc.release_notes("热量账本\n\n## 更新内容\n\n- 新增**检查更新**\n* 见 [README](https://x)\n\n## 下载\n\n- apk")
    assert notes == "· 新增检查更新\n· 见 README"
    assert uc.release_notes("") == ""
    assert uc.release_notes("## 标题\n正文") == "标题\n正文"
    assert len(uc.release_notes("字" * 5000)) == uc.NOTES_MAX_CHARS


# ---------- 解析 GitHub 返回 ----------

def test_parse_release_picks_apk_with_digest():
    info = uc.parse_release(_release(f"v{NEXT}"))
    assert info["version"] == NEXT
    assert info["apk"]["sha256"] == SHA
    assert info["apk"]["url"].startswith(uc.APK_URL_PREFIX)
    assert info["apk"]["size"] == 34_733_570
    assert info["notes"] == "· 新增检查更新\n· 修了 bug"


def test_parse_release_rejects_apk_without_digest_or_foreign_url():
    assert uc.parse_release(_release(f"v{NEXT}", sha=None))["apk"] is None
    assert uc.parse_release(_release(f"v{NEXT}", sha="xyz"))["apk"] is None
    evil = _release(f"v{NEXT}", url="https://evil.example.com/fitlog.apk")
    assert uc.parse_release(evil)["apk"] is None


def test_parse_release_bad_tag():
    with pytest.raises(uc.UpdateCheckError):
        uc.parse_release({"tag_name": "nightly"})


# ---------- check() 和缓存 ----------

def test_force_check_finds_newer_and_caches():
    gh = FakeGitHub(payload=_release(f"v{NEXT}"))
    res = uc.check(force=True, now=NOW, transport=gh.transport())
    assert res["available"] is True
    assert res["current"] == __version__
    assert res["latest"]["version"] == NEXT
    assert res["error"] == ""
    assert gh.calls == 1
    assert uc.update_available() is True
    cached = json.loads(uc.cache_path().read_text(encoding="utf-8"))
    assert cached["latest"]["version"] == NEXT


def test_same_version_is_not_available():
    gh = FakeGitHub(payload=_release(f"v{__version__}"))
    res = uc.check(force=True, now=NOW, transport=gh.transport())
    assert res["available"] is False
    assert uc.update_available() is False


def test_auto_check_uses_cache_within_24h_and_refreshes_after():
    gh = FakeGitHub(payload=_release(f"v{NEXT}"))
    uc.check(force=False, now=NOW, transport=gh.transport())
    uc.check(force=False, now=NOW + timedelta(hours=23), transport=gh.transport())
    assert gh.calls == 1
    uc.check(force=False, now=NOW + timedelta(hours=25), transport=gh.transport())
    assert gh.calls == 2
    uc.check(force=True, now=NOW + timedelta(hours=25, minutes=1), transport=gh.transport())
    assert gh.calls == 3


@pytest.mark.parametrize("gh, msg", [
    (FakeGitHub(exc=httpx.ConnectError("boom")), "连不上 GitHub"),
    (FakeGitHub(exc=httpx.ReadTimeout("slow")), "超时"),
    (FakeGitHub(status=404, payload={}), "还没有正式版"),
    (FakeGitHub(status=403, payload={}), "太频繁"),
    (FakeGitHub(status=500, payload={}), "HTTP 500"),
])
def test_errors_are_readable_and_keep_previous_result(gh, msg):
    ok = FakeGitHub(payload=_release(f"v{NEXT}"))
    uc.check(force=True, now=NOW, transport=ok.transport())
    res = uc.check(force=True, now=NOW + timedelta(minutes=5), transport=gh.transport())
    assert msg in res["error"]
    # 失败不清掉上次查到的新版本
    assert res["available"] is True
    assert uc.update_available() is True


def test_failed_auto_check_counts_as_checked():
    gh = FakeGitHub(exc=httpx.ConnectError("boom"))
    uc.check(force=False, now=NOW, transport=gh.transport())
    uc.check(force=False, now=NOW + timedelta(hours=1), transport=gh.transport())
    assert gh.calls == 1


def test_corrupt_cache_is_ignored():
    uc.cache_path().write_text("{not json", encoding="utf-8")
    assert uc.update_available() is False
    assert uc.read_cache()["checked_at"] is None


# ---------- 路由与页面 ----------

def _seed_cache(version: str):
    uc.write_cache(NOW, uc.parse_release(_release(f"v{version}")))


def test_update_route_returns_cached_json_without_network(client, monkeypatch):
    _seed_cache(NEXT)
    monkeypatch.setattr(uc, "fetch_latest", lambda transport=None: pytest.fail("不该联网"))
    monkeypatch.setattr(uc, "now_local", lambda: NOW + timedelta(hours=1))
    r = client.get("/settings/update")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    data = r.json()
    assert data["available"] is True
    assert data["latest"]["apk"]["sha256"] == SHA
    assert data["repo_url"] == uc.REPO_URL


def test_update_route_force_fetches(client, monkeypatch):
    calls = []

    def fake_fetch(transport=None):
        calls.append(1)
        return uc.parse_release(_release(f"v{__version__}"))

    monkeypatch.setattr(uc, "fetch_latest", fake_fetch)
    data = client.get("/settings/update?force=1").json()
    assert calls == [1]
    assert data["available"] is False


def test_update_route_requires_login(anon_client):
    r = anon_client.get("/settings/update", follow_redirects=False)
    assert r.status_code in (302, 303, 401)


def test_settings_about_has_repo_and_update_rows(client):
    html = client.get("/settings").text
    assert 'data-gen-repo' in html and uc.REPO_URL in html
    assert 'data-upd-check' in html
    assert 'id="sd-update-sheet"' in html
    assert "/static/js/update.js" in html
    # 没有缓存：不显示「有新版本」，红点隐藏
    assert "有新版本</span>" not in html
    assert 'class="tab-upd-dot" data-upd-dot role="img" aria-label="有新版本" hidden' in html


def test_red_dots_when_cached_newer(client):
    _seed_cache(NEXT)
    html = client.get("/settings").text
    assert 'class="tab-upd-dot" data-upd-dot role="img" aria-label="有新版本">' in html
    assert 'class="nav-upd-dot" data-upd-dot role="img" aria-label="有新版本">' in html
    assert "有新版本" in html.split("data-upd-meta>")[1][:200]
    more = client.get("/more").text
    assert 'aria-label="有新版本"' in more.split("m-more-label\">设置")[1][:300]


def test_no_dots_when_cached_version_is_current(client):
    _seed_cache(__version__)
    html = client.get("/").text
    assert 'class="tab-upd-dot" data-upd-dot role="img" aria-label="有新版本" hidden' in html
