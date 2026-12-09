"""任务 064：设置里「连接」获取模型列表；添加食物抽屉里「复制前一天」挪到最下面右下角。"""

from __future__ import annotations

import httpx
import pytest

from app.llm import client as llm_client


def _transport(status=200, payload=None, text=None, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if text is not None:
            return httpx.Response(status, text=text)
        return httpx.Response(status, json=payload)
    return httpx.MockTransport(handler)


# ---------- list_models ----------

def test_list_models_filters_non_chat_and_keeps_order():
    seen: list[httpx.Request] = []
    data = {"object": "list", "data": [
        {"id": "deepseek-flash"}, {"id": "text-embedding-3-small"}, {"id": "deepseek-v4-pro"},
        {"id": "whisper-1"}, {"id": "tts-1"}, {"id": "dall-e-3"}, {"id": "bge-reranker"},
        {"id": "omni-moderation-latest"}, {"id": "qwen-vl-max"}, {"id": "deepseek-flash"},
    ]}
    models = llm_client.list_models("https://api.example.com/v1/", "sk-abc", transport=_transport(payload=data, seen=seen))
    assert models == ["deepseek-flash", "deepseek-v4-pro", "qwen-vl-max"]
    req = seen[0]
    assert str(req.url) == "https://api.example.com/v1/models"
    assert req.headers["Authorization"] == "Bearer sk-abc"


def test_list_models_errors_are_readable():
    with pytest.raises(llm_client.LLMError, match="401"):
        llm_client.list_models("https://x.test/v1", "bad", transport=_transport(401, {"error": {"message": "bad key"}}))
    with pytest.raises(llm_client.ModelListUnsupported):
        llm_client.list_models("https://x.test/v1", "k", transport=_transport(404, {"error": "not found"}))
    with pytest.raises(llm_client.ModelListUnsupported):
        llm_client.list_models("https://x.test/v1", "k", transport=_transport(200, {"data": []}))
    with pytest.raises(llm_client.ModelListUnsupported):
        llm_client.list_models("https://x.test/v1", "k", transport=_transport(200, {"data": "nope"}))
    with pytest.raises(llm_client.LLMError, match="不是 OpenAI 格式"):
        llm_client.list_models("https://x.test/v1", "k", transport=_transport(200, text="<html>hi</html>"))
    with pytest.raises(llm_client.LLMError, match="http"):
        llm_client.list_models("x.test/v1", "k")


def test_list_models_without_key_uses_placeholder():
    seen: list[httpx.Request] = []
    llm_client.list_models("http://localhost:11434/v1", "", transport=_transport(payload={"data": [{"id": "qwen3"}]}, seen=seen))
    assert seen[0].headers["Authorization"] == "Bearer not-needed"


# ---------- 设置页 ----------

def test_settings_page_has_connect_button(client):
    html = client.get("/settings").text
    assert "/settings/llm/models" in html
    assert 'id="llm-model-field"' in html
    assert 'name="model"' in html


def test_models_route_renders_select(client, monkeypatch):
    calls = []

    def fake(base_url, api_key, **kw):
        calls.append((base_url, api_key))
        return ["deepseek-flash", "deepseek-v4-pro"]

    monkeypatch.setattr(llm_client, "list_models", fake)
    # 原来的模型在列表里 → 选中它
    r = client.post("/settings/llm/models", data={"base_url": "https://api.deepseek.com/v1", "api_key": "sk-new",
                                                  "model": "deepseek-v4-pro"})
    assert r.status_code == 200
    assert '<select name="model"' in r.text
    assert '<option value="deepseek-v4-pro" selected>' in r.text
    assert "已连接，共 2 个模型" in r.text
    assert calls[-1] == ("https://api.deepseek.com/v1", "sk-new")
    # 不在列表里 → 选第一个
    r = client.post("/settings/llm/models", data={"base_url": "https://api.deepseek.com/v1", "api_key": "k",
                                                  "model": "deepseek-chat"})
    assert '<option value="deepseek-flash" selected>' in r.text


def test_models_route_falls_back_to_text_input(client, monkeypatch):
    def unsupported(base_url, api_key, **kw):
        raise llm_client.ModelListUnsupported()

    monkeypatch.setattr(llm_client, "list_models", unsupported)
    r = client.post("/settings/llm/models", data={"base_url": "https://x.test/v1", "model": "my-model"})
    assert '<input type="text" name="model" value="my-model"' in r.text
    assert "手动填写模型名" in r.text

    def broken(base_url, api_key, **kw):
        raise llm_client.LLMError("认证失败：API Key 无效或已过期（401）。")

    monkeypatch.setattr(llm_client, "list_models", broken)
    r = client.post("/settings/llm/models", data={"base_url": "https://x.test/v1", "model": ""})
    assert "notice err" in r.text and "401" in r.text
    assert '<input type="text" name="model"' in r.text


def test_models_route_real_failure_does_not_crash(client):
    r = client.post("/settings/llm/models", data={"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-x"})
    assert r.status_code == 200
    assert "notice err" in r.text


# ---------- 复制前一天 ----------

def test_copy_button_moved_to_sheet_bottom(client):
    html = client.get("/diary").text
    start = html.index('id="diary-add-sheet"')
    chrome_end = html.index("</div>", html.index('class="md-sheet-chrome"'))
    # 不再在抽屉顶部（标题区）里
    top = html[start:html.index('id="diary-add"', start)]
    assert "data-sheet-copy" not in top
    # 在添加卡片之后的底部一行里
    row = html.index('class="md-sheet-copy-row"', start)
    assert row > html.index('id="diary-add"', start) > chrome_end
    assert "data-sheet-copy" in html[row:row + 400]
