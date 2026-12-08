"""结构化输出：JSON Schema → JSON 模式 → 提示词约束的逐级降级，以及校验失败时的 1 次重试。
全部用假的客户端，不发任何网络请求。"""

from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.llm import schemas as llm_schemas
from app.llm.client import (
    LLMCancelled,
    LLMError,
    LLMHTTPError,
    LLMTimeout,
    complete_json,
    complete_text,
    extract_json,
    make_client,
    strict_json_schema,
    test_connection as check_connection,
)
from app.llm.schemas import FoodEstimateList, ParsedFoodList, SchemaModel
from app.settings_store import LLMSettings

GOOD = '{"items": [{"name": "苹果", "grams": 180, "grams_estimated": true, "state": "unknown"}]}'


def _reply(content):
    message = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=42))


def _status_error(status: int, message: str = "rejected") -> LLMHTTPError:
    return LLMHTTPError(status, message)


class FakeClient:
    """按顺序返回预设的结果；结果是异常就抛出。"""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return _reply(result)


def _settings(mode="auto"):
    return LLMSettings(base_url="http://llm.test/v1", api_key="sk-test", model="m", structured_mode=mode)


def _run(client, mode="auto"):
    resolved = []
    result = complete_json(
        _settings(mode), purpose="test", system="sys", user="一个苹果", schema=ParsedFoodList,
        client=client, on_mode_resolved=resolved.append,
    )
    return result, resolved


def _format_type(call):
    return call.get("response_format", {}).get("type")


def test_json_schema_mode_is_tried_first():
    client = FakeClient(GOOD)
    result, resolved = _run(client)
    assert result.items[0].name == "苹果" and result.items[0].grams == 180
    assert _format_type(client.calls[0]) == "json_schema"
    assert client.calls[0]["response_format"]["json_schema"]["strict"] is True
    assert resolved == ["json_schema"]  # 记住可用的方式


def test_falls_back_to_json_object_then_prompt():
    client = FakeClient(_status_error(400), GOOD)
    _, resolved = _run(client)
    assert [_format_type(c) for c in client.calls] == ["json_schema", "json_object"]
    assert resolved == ["json_object"]

    client = FakeClient(
        _status_error(400),
        _status_error(422),
        "好的，结果如下：\n```json\n" + GOOD + "\n```",
    )
    result, resolved = _run(client)
    assert [_format_type(c) for c in client.calls] == ["json_schema", "json_object", None]
    assert resolved == ["prompt"]
    assert result.items[0].name == "苹果"


def test_saved_mode_skips_probing():
    client = FakeClient(GOOD)
    _, resolved = _run(client, mode="prompt")
    assert len(client.calls) == 1 and _format_type(client.calls[0]) is None
    assert resolved == []  # 与已保存的方式相同，不需要再记


def test_schema_is_always_described_in_the_prompt():
    client = FakeClient(GOOD)
    _run(client)
    system = client.calls[0]["messages"][0]["content"]
    assert system.startswith("sys") and "JSON Schema" in system and "grams_estimated" in system


def test_invalid_output_is_retried_once():
    client = FakeClient('{"items": [{"name": "苹果"}]}', GOOD)  # 第一次缺字段
    result, _ = _run(client)
    assert len(client.calls) == 2
    retry_messages = client.calls[1]["messages"]
    assert retry_messages[-1]["role"] == "user" and "无法按要求解析" in retry_messages[-1]["content"]
    assert result.items[0].grams == 180


def test_invalid_output_twice_raises_friendly_error():
    client = FakeClient("不是 JSON", "还是不是 JSON")
    with pytest.raises(LLMError, match="已重试 1 次"):
        _run(client)
    assert len(client.calls) == 2  # 最多重试 1 次


@pytest.mark.parametrize("status, text", [
    (401, "认证失败"),
    (403, "没有权限"),
    (429, "429"),
    (404, "404"),
    (500, "HTTP 500"),
])
def test_api_errors_become_friendly_messages(status, text):
    client = FakeClient(_status_error(status))
    with pytest.raises(LLMError, match=text):
        _run(client)
    assert len(client.calls) == 1  # 这类错误不降级、不重试


def test_bad_request_in_every_mode_reports_the_error():
    client = FakeClient(*[_status_error(400)] * 3)
    with pytest.raises(LLMError, match="400"):
        _run(client)
    assert len(client.calls) == 3


def test_missing_configuration():
    with pytest.raises(LLMError, match="模型名"):
        complete_json(LLMSettings(base_url="http://x/v1", model=""), purpose="t", system="s", user="u",
                      schema=ParsedFoodList)


def test_strict_json_schema():
    schema = strict_json_schema(FoodEstimateList)
    assert schema["additionalProperties"] is False and schema["required"] == ["foods"]
    item = schema["$defs"]["FoodEstimate"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"])  # 所有属性都必填（未知用 null）
    assert "title" not in item and "title" not in item["properties"]["kcal"]

    @dataclass
    class HasTitle(SchemaModel):
        title: str

    assert "title" in strict_json_schema(HasTitle)["properties"]  # 名叫 title 的属性不能被误删


@pytest.mark.parametrize("text", [
    '{"a": 1}',
    '```json\n{"a": 1}\n```',
    '<think>先想一想 {"x": 0}</think>\n{"a": 1}',
    '结果：{"a": 1}，以上。',
])
def test_extract_json(text):
    assert extract_json(text) == {"a": 1}


@pytest.mark.parametrize("text", ["", "没有 JSON", "[1, 2]"])
def test_extract_json_rejects_non_objects(text):
    with pytest.raises(ValueError):
        extract_json(text)


# ---------- complete_text 流式接收与取消 ----------

def _chunk(content=None, *, reasoning=None, empty_choices=False):
    if empty_choices:
        return SimpleNamespace(choices=[])
    delta = SimpleNamespace(content=content, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class FakeStream:
    """可迭代的假流对象：记录读到了第几块、close 是否被调用；元素是异常时在迭代到它时抛出。"""

    def __init__(self, items):
        self.items = list(items)
        self.read_count = 0
        self.closed = False

    def __iter__(self):
        for item in self.items:
            self.read_count += 1
            if isinstance(item, Exception):
                raise item
            yield item

    def close(self):
        self.closed = True


class FakeStreamClient:
    def __init__(self, stream):
        self.stream = stream
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self.stream


def test_complete_text_streams_and_strips_think_and_none():
    stream = FakeStream([
        _chunk(None, reasoning="思考中"),
        _chunk("<think>先推理一下</think>你好，"),
        _chunk("世界！"),
        _chunk(empty_choices=True),
    ])
    client = FakeStreamClient(stream)
    text = complete_text(_settings(), purpose="report_weekly", system="sys", user="data", client=client)
    assert text == "你好，世界！"
    assert client.calls[0]["stream"] is True


def test_complete_text_cancel_mid_stream_closes_and_stops_reading():
    stream = FakeStream([_chunk("第一段"), _chunk("第二段"), _chunk("第三段")])
    client = FakeStreamClient(stream)
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        # 第 1 次是发请求前，第 2 次是第 1 块后，第 3 次是第 2 块后 → 返回 True
        return checks >= 3

    with pytest.raises(LLMCancelled, match="已停止，这次没有保存"):
        complete_text(_settings(), purpose="report_weekly", system="s", user="u", client=client, cancel=cancel)
    assert stream.closed is True
    assert stream.read_count == 2  # 第 3 块没有被读


def test_complete_text_cancel_before_request_does_not_call_client():
    stream = FakeStream([_chunk("不会读到")])
    client = FakeStreamClient(stream)
    with pytest.raises(LLMCancelled):
        complete_text(_settings(), purpose="report_weekly", system="s", user="u", client=client, cancel=lambda: True)
    assert client.calls == []
    assert stream.read_count == 0


def test_complete_text_stream_error_becomes_friendly_llm_error():
    stream = FakeStream([_chunk("一半"), LLMTimeout("timeout")])
    client = FakeStreamClient(stream)
    with pytest.raises(LLMError, match="请求超时"):
        complete_text(_settings(), purpose="report_weekly", system="s", user="u", client=client)
    assert stream.closed is True


def test_complete_text_empty_stream_raises_llm_error():
    stream = FakeStream([_chunk(None), _chunk("<think>只有思考</think>")])
    client = FakeStreamClient(stream)
    with pytest.raises(LLMError, match="空内容"):
        complete_text(_settings(), purpose="report_weekly", system="s", user="u", client=client)


# ---------- JSON Schema 黄金夹具比对 ----------

def test_all_llm_schemas_match_pydantic_fixture():
    fixture_path = Path(__file__).parent / "fixtures" / "llm_schemas.json"
    expected_all = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert len(expected_all) == 11
    for name, expected in expected_all.items():
        cls = getattr(llm_schemas, name)
        actual = strict_json_schema(cls)
        assert actual == expected, f"schema {name} 与原 Pydantic 生成结果不一致"


# ---------- httpx MockTransport 端到端测试 ----------

def test_httpx_complete_json_sends_expected_request():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": GOOD}}], "usage": {"total_tokens": 99}},
        )

    client = make_client(_settings(), transport=httpx.MockTransport(handler))
    result, resolved = _run(client)
    assert result.items[0].name == "苹果"
    assert resolved == ["json_schema"]
    assert captured["url"] == "http://llm.test/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test"
    assert captured["body"]["model"] == "m"
    assert captured["body"]["response_format"]["type"] == "json_schema"
    assert captured["body"]["response_format"]["json_schema"]["strict"] is True


@pytest.mark.parametrize("status, body, expected_msg", [
    (401, {"error": {"message": "bad key"}}, "认证失败"),
    (403, {"error": {"message": "forbidden"}}, "没有权限"),
    (404, {"error": {"message": "not found"}}, "找不到模型或接口"),
    (429, {"error": {"message": "rate limit"}}, "429"),
    (400, {"error": {"message": "bad param"}}, "bad param"),
    (502, {"error": {"message": "upstream down"}}, "HTTP 502"),
])
def test_httpx_http_status_errors(status, body, expected_msg):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    client = make_client(_settings("prompt"), transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError, match=expected_msg):
        complete_json(_settings("prompt"), purpose="t", system="s", user="u", schema=ParsedFoodList, client=client)


def test_httpx_timeout_and_connection_errors():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    c1 = make_client(_settings("prompt"), transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(LLMError, match="请求超时"):
        complete_json(_settings("prompt"), purpose="t", system="s", user="u", schema=ParsedFoodList, client=c1)

    def conn_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    c2 = make_client(_settings("prompt"), transport=httpx.MockTransport(conn_handler))
    with pytest.raises(LLMError, match="连不上 AI"):
        complete_json(_settings("prompt"), purpose="t", system="s", user="u", schema=ParsedFoodList, client=c2)


def test_httpx_streaming_sse_and_cancel():
    sse_payload = (
        ": keep-alive\n\n"
        'data: {"choices":[{"delta":{"reasoning_content":"思考"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"你好，"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"fitlog！"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        return httpx.Response(200, content=sse_payload.encode("utf-8"), headers={"content-type": "text/event-stream"})

    client = make_client(_settings(), transport=httpx.MockTransport(handler))
    text = complete_text(_settings(), purpose="report", system="s", user="u", client=client)
    assert text == "你好，fitlog！"


def test_connection_rejects_non_openai_format(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"hello": "world"})

    monkeypatch.setattr(
        "app.llm.client.make_client",
        lambda settings, timeout=30.0: make_client(settings, timeout=timeout, transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(LLMError, match="不是 OpenAI 的 chat.completions 格式"):
        check_connection(_settings())
