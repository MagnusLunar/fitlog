"""设置里的功能介绍页。"""

import re


GROUPS = (
    "记录饮食",
    "食物库",
    "饮水与钠",
    "体重与体成分",
    "运动",
    "目标与计划",
    "回顾与 AI",
    "数据与更新",
    "计算方法",
)


def test_settings_has_guide_link(client):
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert 'href="/settings/guide"' in resp.text
    assert "功能介绍" in resp.text


def test_settings_guide_renders_all_groups_collapsed(client):
    resp = client.get("/settings/guide")
    assert resp.status_code == 200
    html = resp.text
    assert "功能介绍" in html
    assert 'href="/settings#settings-data"' in html
    for title in GROUPS:
        assert f'<span class="sg-title">{title}</span>' in html
    assert "<details class=\"sg-card\" open" not in html


def test_settings_guide_internal_links_are_reachable(client):
    html = client.get("/settings/guide").text
    # 提取页面内容区（.sg-wrap）里的所有站内链接
    body = html.split('<div class="sg-wrap">', 1)[1]
    hrefs = set(re.findall(r'href="(/[^"#?]+)', body))
    assert hrefs, "功能介绍页应包含站内引导链接"
    for path in sorted(hrefs):
        resp = client.get(path)
        assert resp.status_code in (200, 303), f"{path} 返回了 {resp.status_code}"
        if resp.status_code == 303:
            assert resp.headers.get("location") != "/welcome", f"{path} 被重定向到了同意门"
