"""OpenAI 兼容接口的调用封装。

所有调用失败都转换成 LLMError（带中文说明），由页面显示，不让页面崩溃。
日志里只记录用途、模型、耗时和错误类型，不记录密钥和请求内容。
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, TypeVar

import httpx

from app.llm.schemas import SchemaModel, SchemaValidationError
from app.settings_store import LLMSettings

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 60.0
REPORT_TIMEOUT_SECONDS = 120.0
TEST_TIMEOUT_SECONDS = 30.0


class LLMError(Exception):
    """可以直接展示给用户的错误说明。"""


class LLMCancelled(LLMError):
    """用户主动停止了这次生成。"""

    def __init__(self, message: str = "已停止，这次没有保存") -> None:
        super().__init__(message)


class LLMHTTPError(Exception):
    """LLM 服务端返回了非 2xx 的 HTTP 状态码。"""

    def __init__(self, status_code: int, message: str = "") -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message or f"HTTP {status_code}")


class LLMTimeout(Exception):
    """LLM 请求或流式读取超时。"""


class LLMConnectionError(Exception):
    """无法连接到 LLM 服务或连接中途断开。"""


def friendly_error(exc: Exception) -> str:
    """把 HTTP / 网络异常翻译成用户能看懂、能据此排查的中文说明。"""
    if isinstance(exc, LLMError):
        return str(exc)
    if isinstance(exc, LLMHTTPError):
        if exc.status_code == 401:
            return "认证失败：API Key 无效或已过期（401）。"
        if exc.status_code == 403:
            return "没有权限：该 Key 无权使用此模型或接口（403）。"
        if exc.status_code == 404:
            return "找不到模型或接口（404）：请检查模型名，以及 Base URL 是否需要以 /v1 结尾。"
        if exc.status_code == 429:
            return "请求过于频繁或额度不足（429），请稍后再试或检查账户余额。"
        if exc.status_code == 400:
            return f"请求被服务拒绝（400）：{_short(exc.message)}"
        return f"服务返回错误（HTTP {exc.status_code}）：{_short(exc.message)}"
    if isinstance(exc, (LLMTimeout, httpx.TimeoutException)):
        return "请求超时：服务没有在规定时间内响应。"
    if isinstance(exc, (LLMConnectionError, httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError)):
        return "连不上 AI：请检查网络，或到『设置 → AI 模型』检查地址"
    return f"调用失败：{_short(str(exc)) or type(exc).__name__}"


def _short(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _extract_error_message(resp: httpx.Response) -> str:
    """从错误响应里尽量提取服务端给出的 message，提不出时退回文本或状态说明。"""
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or resp.reason_phrase or "").strip()
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
        if data.get("message"):
            return str(data["message"])
        if data.get("detail"):
            return str(data["detail"])
    return (resp.text or resp.reason_phrase or "").strip()


def _parse_completion_response(data: Any) -> SimpleNamespace:
    if not isinstance(data, dict):
        return SimpleNamespace(choices=[], usage=None)
    raw_choices = data.get("choices")
    choices = []
    if isinstance(raw_choices, list):
        for item in raw_choices:
            if not isinstance(item, dict):
                continue
            msg = item.get("message") if isinstance(item.get("message"), dict) else {}
            choices.append(SimpleNamespace(message=SimpleNamespace(content=msg.get("content"))))
    raw_usage = data.get("usage")
    usage = SimpleNamespace(total_tokens=raw_usage.get("total_tokens")) if isinstance(raw_usage, dict) else None
    return SimpleNamespace(choices=choices, usage=usage)


def _parse_stream_chunk(data: Any) -> SimpleNamespace:
    if not isinstance(data, dict):
        return SimpleNamespace(choices=[])
    raw_choices = data.get("choices")
    choices = []
    if isinstance(raw_choices, list):
        for item in raw_choices:
            if not isinstance(item, dict):
                continue
            delta = item.get("delta") if isinstance(item.get("delta"), dict) else {}
            choices.append(
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content=delta.get("content"),
                        reasoning_content=delta.get("reasoning_content"),
                    )
                )
            )
    return SimpleNamespace(choices=choices)


class _SSEStream:
    """基于 httpx 流式响应的 SSE 迭代器，支持中途 close() 断开连接。"""

    def __init__(self, http_client: httpx.Client, stream_cm, resp: httpx.Response) -> None:
        self._http_client = http_client
        self._stream_cm = stream_cm
        self._resp = resp
        self._closed = False

    def __iter__(self):
        try:
            for line in self._resp.iter_lines():
                if self._closed:
                    break
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                if payload == "[DONE]":
                    break
                try:
                    data = json.loads(payload)
                except ValueError:
                    continue
                yield _parse_stream_chunk(data)
        except httpx.TimeoutException as exc:
            raise LLMTimeout(str(exc)) from exc
        except httpx.RequestError as exc:
            raise LLMConnectionError(str(exc)) from exc
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._stream_cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._http_client.close()
        except Exception:  # noqa: BLE001
            pass


class LLMClient:
    """使用 httpx 直接调用 OpenAI 兼容的 /chat/completions 接口（不依赖 openai SDK）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._transport = transport
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create_completion))

    def _endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    def _headers(self, *, stream: bool) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }

    def create_completion(self, *, model: str, messages: list[dict], stream: bool = False, **extra: Any):
        body: dict[str, Any] = {"model": model, "messages": messages}
        for key, value in extra.items():
            if value is not None:
                body[key] = value
        if stream:
            body["stream"] = True
            return self._open_stream(body)

        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as http:
                resp = http.post(self._endpoint(), headers=self._headers(stream=False), json=body)
        except httpx.TimeoutException as exc:
            raise LLMTimeout(str(exc)) from exc
        except httpx.RequestError as exc:
            raise LLMConnectionError(str(exc)) from exc

        if resp.status_code >= 400:
            raise LLMHTTPError(resp.status_code, _extract_error_message(resp))
        try:
            data = resp.json()
        except ValueError:
            return SimpleNamespace(choices=[], usage=None)
        return _parse_completion_response(data)

    def _open_stream(self, body: dict[str, Any]) -> _SSEStream:
        http = httpx.Client(timeout=self.timeout, transport=self._transport)
        stream_cm = http.stream("POST", self._endpoint(), headers=self._headers(stream=True), json=body)
        try:
            resp = stream_cm.__enter__()
        except httpx.TimeoutException as exc:
            http.close()
            raise LLMTimeout(str(exc)) from exc
        except httpx.RequestError as exc:
            http.close()
            raise LLMConnectionError(str(exc)) from exc

        if resp.status_code >= 400:
            try:
                resp.read()
                msg = _extract_error_message(resp)
            finally:
                stream_cm.__exit__(None, None, None)
                http.close()
            raise LLMHTTPError(resp.status_code, msg)

        return _SSEStream(http, stream_cm, resp)


def make_client(
    settings: LLMSettings,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
    *,
    transport: httpx.BaseTransport | None = None,
) -> LLMClient:
    if not settings.base_url:
        raise LLMError("尚未填写 Base URL，请先到设置页配置 AI 模型。")
    if not settings.model:
        raise LLMError("尚未填写模型名，请先到设置页配置 AI 模型。")
    return LLMClient(
        base_url=settings.base_url,
        # 本地服务（如 Ollama）不需要 Key，用占位值保持 Bearer 头格式统一
        api_key=settings.api_key or "not-needed",
        timeout=timeout,
        transport=transport,
    )


# ---------- 结构化输出 ----------

M = TypeVar("M", bound=SchemaModel)

# 从最严格到最宽松。auto 模式下逐级尝试，并记住第一个可用的方式。
MODE_ORDER = ("json_schema", "json_object", "prompt")
MAX_VALIDATION_RETRIES = 1


class _ModeUnsupported(Exception):
    """服务拒绝了这种 response_format，换下一种方式。"""


VISION_UNSUPPORTED_MESSAGE = "当前 AI 模型不支持识图，请在 设置 → AI 换一个支持图片的模型"
_VISION_ERROR_KEYWORDS = ("image", "vision", "multimodal", "image_url", "visual", "图片", "图像", "多模态")


def _detect_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _has_vision_keyword(text: str) -> bool:
    low = (text or "").lower()
    return any(keyword in low for keyword in _VISION_ERROR_KEYWORDS)


def _build_user_content(user: str, images: list[bytes] | None) -> str | list[dict[str, Any]]:
    if not images:
        return user
    parts: list[dict[str, Any]] = [{"type": "text", "text": user}]
    for raw in images:
        mime = _detect_image_mime(raw)
        b64 = base64.b64encode(raw).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return parts


def strict_json_schema(model: type[SchemaModel]) -> dict:
    """生成"严格模式"要求的 JSON Schema：
    每个对象 additionalProperties=false、所有属性都列入 required，并去掉 title / default。"""
    schema = model.model_json_schema()

    def walk(node):
        if isinstance(node, dict):
            node.pop("title", None)
            node.pop("default", None)
            props = node.get("properties")
            if isinstance(props, dict):
                node["additionalProperties"] = False
                node["required"] = list(props.keys())
                for child in props.values():  # 属性名本身可能叫 title，所以不对 props 这一层做 pop
                    walk(child)
            for key, value in node.items():
                if key != "properties":
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def extract_json(text: str) -> dict:
    """从模型输出里取出 JSON 对象：去掉思考块、Markdown 代码块，以及 JSON 前后的说明文字。"""
    text = _THINK_BLOCK.sub("", text or "").strip()
    text = _CODE_FENCE.sub("", text).strip()
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("输出里没有 JSON 对象")
        text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("输出不是 JSON 对象")
    return data


def _schema_instruction(schema: dict) -> str:
    return (
        "\n\n输出要求：只输出一个 JSON 对象，不要输出任何其他文字，不要使用 Markdown 代码块。"
        "JSON 必须符合下面的 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False)
    )


def _response_format(mode: str, model: type[SchemaModel], schema: dict) -> dict:
    if mode == "json_schema":
        return {"response_format": {
            "type": "json_schema",
            "json_schema": {"name": model.__name__, "strict": True, "schema": schema},
        }}
    if mode == "json_object":
        return {"response_format": {"type": "json_object"}}
    return {}


def _complete_with_mode(client, model_name: str, mode: str, system: str, user: str,
                        schema_model: type[M], purpose: str,
                        images: list[bytes] | None = None) -> M:
    schema = strict_json_schema(schema_model)
    # 三种方式都把格式要求写进提示词：有些服务接受 response_format 参数但并不真正遵守
    messages = [
        {"role": "system", "content": system + _schema_instruction(schema)},
        {"role": "user", "content": _build_user_content(user, images)},
    ]
    last_problem = ""
    for attempt in range(MAX_VALIDATION_RETRIES + 1):
        started = time.monotonic()
        try:
            resp = client.chat.completions.create(
                model=model_name, messages=messages, **_response_format(mode, schema_model, schema),
            )
        except LLMHTTPError as exc:
            if images and _has_vision_keyword(exc.message):
                raise LLMError(VISION_UNSUPPORTED_MESSAGE) from exc
            if exc.status_code in (400, 422) and mode != "prompt":
                raise _ModeUnsupported() from exc
            raise
        elapsed = time.monotonic() - started
        content = (resp.choices[0].message.content or "") if getattr(resp, "choices", None) else ""
        try:
            result = schema_model.model_validate(extract_json(content))
        except (ValueError, SchemaValidationError) as exc:
            last_problem = _short(str(exc), 300)
            log.warning("LLM 输出格式不符 purpose=%s mode=%s attempt=%d error=%s",
                        purpose, mode, attempt + 1, type(exc).__name__)
            messages = messages[:2] + [
                {"role": "assistant", "content": content[:4000]},
                {"role": "user", "content": "上面的输出无法按要求解析：" + last_problem
                                            + "。请重新输出，只输出符合 JSON Schema 的 JSON 对象。"},
            ]
            continue
        usage = getattr(resp, "usage", None)
        log.info("LLM 调用成功 purpose=%s model=%s mode=%s elapsed=%.1fs tokens=%s",
                 purpose, model_name, mode, elapsed, getattr(usage, "total_tokens", "?"))
        return result
    raise LLMError("模型返回的内容不符合要求的格式（已重试 1 次）。可以换一个模型，或把输入写得更明确。")


def complete_json(
    settings: LLMSettings,
    *,
    purpose: str,
    system: str,
    user: str,
    schema: type[M],
    images: list[bytes] | None = None,
    client=None,
    on_mode_resolved: Callable[[str], None] | None = None,
) -> M:
    """让 LLM 按 schema 返回结构化数据，并按字段类型校验。

    结构化输出方式：优先 response_format 的 JSON Schema；服务不支持（返回 400 / 422）时
    自动降级为 JSON 模式，再不行就只靠提示词约束。输出解析或校验失败时最多重试 1 次。
    on_mode_resolved 在发现可用方式与当前配置不同时被调用，用来把结果记下来，下次不再试探。
    失败一律抛 LLMError。
    """
    try:
        client = client or make_client(settings)
        start = MODE_ORDER.index(settings.structured_mode) if settings.structured_mode in MODE_ORDER else 0
        last_exc: Exception | None = None
        for mode in MODE_ORDER[start:]:
            try:
                result = _complete_with_mode(
                    client, settings.model, mode, system, user, schema, purpose, images=images,
                )
            except _ModeUnsupported as exc:
                last_exc = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
                log.info("LLM 不支持结构化输出方式 %s，降级 purpose=%s", mode, purpose)
                continue
            if mode != settings.structured_mode and on_mode_resolved is not None:
                on_mode_resolved(mode)
            return result
        raise last_exc or LLMError("无法得到结构化输出")
    except LLMError:
        raise
    except Exception as exc:  # noqa: BLE001  任何失败都要变成友好提示
        log.warning("LLM 调用失败 purpose=%s model=%s error=%s", purpose, settings.model, type(exc).__name__)
        if images and (
            (isinstance(exc, LLMHTTPError) and exc.status_code in (400, 422))
            or _has_vision_keyword(str(exc))
        ):
            raise LLMError(VISION_UNSUPPORTED_MESSAGE) from exc
        raise LLMError(friendly_error(exc)) from exc


def _close_stream(stream) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def complete_text(
    settings: LLMSettings,
    *,
    purpose: str,
    system: str,
    user: str,
    client=None,
    cancel: Callable[[], bool] | None = None,
) -> str:
    """让 LLM 写一段文字（分析报告），使用流式接收以便中途停止。失败一律抛 LLMError。"""
    started = time.monotonic()
    stream = None
    parts: list[str] = []
    try:
        if cancel is not None and cancel():
            raise LLMCancelled()
        client = client or make_client(settings, timeout=REPORT_TIMEOUT_SECONDS)
        stream = client.chat.completions.create(
            model=settings.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=True,
        )
        for chunk in stream:
            choices = getattr(chunk, "choices", None)
            if choices:
                delta = getattr(choices[0], "delta", None)
                piece = getattr(delta, "content", None)
                if piece:
                    parts.append(piece)
            if cancel is not None and cancel():
                _close_stream(stream)
                raise LLMCancelled()
    except LLMCancelled:
        log.info("LLM 调用已停止 purpose=%s model=%s elapsed=%.1fs",
                 purpose, settings.model, time.monotonic() - started)
        raise
    except LLMError:
        raise
    except Exception as exc:  # noqa: BLE001
        _close_stream(stream)
        log.warning("LLM 调用失败 purpose=%s model=%s error=%s", purpose, settings.model, type(exc).__name__)
        raise LLMError(friendly_error(exc)) from exc
    content = _THINK_BLOCK.sub("", "".join(parts)).strip()
    if not content:
        log.warning("LLM 返回了空内容 purpose=%s model=%s", purpose, settings.model)
        raise LLMError("模型返回了空内容，请重试或换一个模型。")
    log.info("LLM 调用成功 purpose=%s model=%s elapsed=%.1fs tokens=?",
             purpose, settings.model, time.monotonic() - started)
    return content


def test_connection(settings: LLMSettings) -> str:
    """发一个极小的请求验证配置。成功返回说明文字，失败抛 LLMError。"""
    started = time.monotonic()
    try:
        client = make_client(settings, timeout=TEST_TIMEOUT_SECONDS)
        resp = client.chat.completions.create(
            model=settings.model,
            messages=[{"role": "user", "content": "只回复两个字母：ok"}],
        )
    except Exception as exc:  # noqa: BLE001  任何失败都要变成友好提示
        log.warning("LLM 测试连接失败 model=%s error=%s", settings.model, type(exc).__name__)
        raise LLMError(friendly_error(exc)) from exc

    elapsed = time.monotonic() - started
    if not getattr(resp, "choices", None):
        log.warning("LLM 测试连接：响应里没有 choices model=%s", settings.model)
        raise LLMError("服务有响应，但格式不是 OpenAI 的 chat.completions 格式，请检查 Base URL。")
    reply = _short((resp.choices[0].message.content or "").strip(), 40)
    log.info("LLM 测试连接成功 model=%s elapsed=%.1fs", settings.model, elapsed)
    return f"连接成功（{elapsed:.1f} 秒），模型回复：{reply or '（空）'}"


# ---------- 模型列表（设置页「连接」按钮） ----------

# 这些是向量、语音、画图、重排、审核类模型，不能拿来对话，不放进下拉菜单
_NON_CHAT_MODEL = re.compile(
    r"embed|rerank|tts|whisper|transcri|speech|audio|dall-?e|image-gen|gpt-image|moderation|bge-|stable-diffusion|flux",
    re.IGNORECASE,
)


class ModelListUnsupported(LLMError):
    """服务没有提供模型列表接口（或返回的不是列表），只能手动填模型名。"""

    def __init__(self) -> None:
        super().__init__("没有拿到模型列表：先检查 Base URL（很多服务要以 /v1 结尾）；有的服务不提供列表，可以手动填写模型名。")


def list_models(base_url: str, api_key: str, *, transport: httpx.BaseTransport | None = None) -> list[str]:
    """GET {base_url}/models，返回能用来对话的模型 ID（按服务商给的顺序，去重）。

    连不上 / 密钥不对抛 LLMError（可直接展示）；服务没有这个接口抛 ModelListUnsupported。
    """
    base_url = base_url.strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise LLMError("Base URL 必须以 http:// 或 https:// 开头")
    headers = {"Authorization": f"Bearer {api_key or 'not-needed'}", "Accept": "application/json"}
    try:
        with httpx.Client(timeout=TEST_TIMEOUT_SECONDS, transport=transport) as http:
            resp = http.get(f"{base_url}/models", headers=headers)
    except httpx.TimeoutException as exc:
        raise LLMError(friendly_error(LLMTimeout(str(exc)))) from exc
    except httpx.RequestError as exc:
        raise LLMError("连不上这个地址：请检查 Base URL 和网络。") from exc
    if resp.status_code in (404, 405, 501):
        raise ModelListUnsupported()
    if resp.status_code >= 400:
        raise LLMError(friendly_error(LLMHTTPError(resp.status_code, _extract_error_message(resp))))
    try:
        data = resp.json()
    except ValueError:
        raise LLMError("服务有响应，但不是 OpenAI 格式的接口，请检查 Base URL（很多服务要以 /v1 结尾）。") from None
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ModelListUnsupported()
    ids: list[str] = []
    for item in items:
        mid = item.get("id") if isinstance(item, dict) else item if isinstance(item, str) else None
        if isinstance(mid, str) and mid.strip() and not _NON_CHAT_MODEL.search(mid) and mid.strip() not in ids:
            ids.append(mid.strip())
    if not ids:
        raise ModelListUnsupported()
    log.info("获取模型列表成功 count=%d", len(ids))
    return ids
