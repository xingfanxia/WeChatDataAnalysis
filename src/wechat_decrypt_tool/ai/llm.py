"""Provider clients behind one streaming interface.

The agent loop talks to `LLMClient.stream_turn()` with provider-neutral
messages; each client converts them to its wire format and streams back
`LLMEvent`s ending in exactly one `turn` event. Tests inject a fake client.

Neutral messages:
- `{"role": "user", "text": str}`
- `{"role": "assistant", "text": str}`                (earlier conversation turns)
- `{"role": "assistant", "turn": AssistantTurn}`       (a turn of the current tool loop)
- `{"role": "tool", "results": [ToolResultMessage], "note": str}`

Wire calls use `httpx` directly (no SDK dependency in this project):
Anthropic `POST /v1/messages` (API version 2026-10-21), OpenAI-compatible
`POST /chat/completions`, and OpenAI `POST /responses` (stateless,
`store: false`), all with `stream: true`. `Provider.effective_openai_api()`
picks between the two OpenAI endpoints.
"""

from __future__ import annotations

import asyncio
import collections
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Protocol

import httpx

from ..logging_config import get_logger
from .settings import KIND_ANTHROPIC, ANTHROPIC_BASE_URL, OPENAI_API_RESPONSES, Provider, is_official_openai

logger = get_logger(__name__)

ANTHROPIC_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the server-side `fallbacks` parameter (claude-api skill).
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
MAX_OUTPUT_TOKENS = 32000
DEFAULT_TIMEOUT = httpx.Timeout(connect=15.0, read=300.0, write=30.0, pool=15.0)


class LLMError(Exception):
    """A provider failure with a message fit for the user (Chinese, no secrets)."""

    def __init__(self, message: str, *, status: int = 0, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class LLMCancelled(Exception):
    pass


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Set when the model's argument JSON could not be parsed; the tool is not run.
    parse_error: str = ""
    raw_arguments: str = ""


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    # Provider-specific payload echoed back unchanged on the next request
    # (Anthropic content blocks incl. thinking signatures; OpenAI message dict).
    echo: Any = None
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""


@dataclass
class ToolResultMessage:
    id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class LLMEvent:
    # "text" | "tool_call" | "turn"
    kind: str
    text: str = ""
    tool_id: str = ""
    tool_name: str = ""
    turn: Optional[AssistantTurn] = None


class LLMClient(Protocol):
    model: str

    def stream_turn(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDef],
        allow_tools: bool,
        cancel: Optional[asyncio.Event] = None,
    ) -> AsyncIterator[LLMEvent]: ...


def _http_error(status: int, body: str) -> LLMError:
    detail = ""
    code = ""
    try:
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("type") or "")
            code = str(err.get("code") or "")
        elif isinstance(err, str):
            detail = err
        elif isinstance(data, dict):
            detail = str(data.get("message") or data.get("detail") or "")
    except ValueError:
        detail = body[:200]
    detail = detail.strip()[:300]
    if status in (401, 403):
        head = "API Key 无效或没有权限"
    elif status == 404 or code == "model_not_found":
        head = "接口地址或模型不存在"
    elif status == 429:
        head = "请求太频繁或额度不足"
    elif status >= 500:
        head = "服务商暂时不可用"
    elif status == 400 and "function tools" in detail.lower() and "/responses" in detail.lower():
        # OpenAI's newer models refuse tools on /chat/completions (Responses only).
        head = "这个模型在 Chat Completions 接口上不能调用工具，请在 AI 设置里把这个服务商的「接口类型」改为 Responses"
    elif status == 400 and "function tools" in detail.lower():
        head = "这个模型在该接口上不能调用工具，助手用不了它，请换一个模型"
    else:
        head = "请求被服务商拒绝"
    message = f"{head}（HTTP {status}）" + (f"：{detail}" if detail else "")
    return LLMError(message, status=status, retryable=status == 429 or status >= 500)


async def _iter_sse(response: httpx.Response, cancel: Optional[asyncio.Event]) -> AsyncIterator[tuple[str, str]]:
    """Yield `(event, data)` pairs from a text/event-stream response."""

    event = ""
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if cancel is not None and cancel.is_set():
            raise LLMCancelled()
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event, data_lines = "", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value
        elif name == "data":
            data_lines.append(value)
    if data_lines:
        yield event, "\n".join(data_lines)


def _parse_arguments(raw: str) -> tuple[dict[str, Any], str]:
    raw = raw.strip()
    if not raw:
        return {}, ""
    try:
        value = json.loads(raw)
    except ValueError as exc:
        return {}, f"参数不是有效的 JSON：{exc}"
    if not isinstance(value, dict):
        return {}, "参数必须是 JSON 对象"
    return value, ""


class _BaseHttpClient:
    def __init__(self, *, base_url: str, api_key: str, model: str, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": DEFAULT_TIMEOUT}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def _post_stream(
        self, url: str, headers: dict[str, str], body: dict[str, Any], cancel: Optional[asyncio.Event], parse
    ) -> AsyncIterator[LLMEvent]:
        """POST with up to two retries for 429/5xx/connection errors before any output."""

        attempt = 0
        while True:
            emitted = False
            try:
                async with self._client() as client:
                    async with client.stream("POST", url, headers=headers, json=body) as response:
                        if response.status_code >= 400:
                            raw = (await response.aread()).decode("utf-8", "replace")
                            raise _http_error(response.status_code, raw)
                        async for event in parse(response, cancel):
                            emitted = True
                            yield event
                return
            except LLMError as exc:
                if not exc.retryable or emitted or attempt >= 2:
                    raise
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
                if emitted or attempt >= 2:
                    raise LLMError(f"连接服务商失败：{type(exc).__name__}", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"连接服务商失败：{type(exc).__name__}") from exc
            attempt += 1
            await asyncio.sleep(1.5 * attempt)


class AnthropicClient(_BaseHttpClient):
    """Claude Messages API, streamed. Thinking blocks are echoed back unchanged."""

    def __init__(self, *, base_url: str, api_key: str, model: str, effort: str = "", refusal_fallback: bool = True,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        super().__init__(base_url=base_url or ANTHROPIC_BASE_URL, api_key=api_key, model=model, transport=transport)
        self.effort = effort
        self.refusal_fallback = refusal_fallback

    def _headers(self, betas: list[str]) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
            "x-api-key": self.api_key,
        }
        if betas:
            headers["anthropic-beta"] = ",".join(betas)
        return headers

    @staticmethod
    def _messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = []
        for message in messages:
            role = message["role"]
            if role == "user":
                wire.append({"role": "user", "content": message["text"]})
            elif role == "assistant" and message.get("turn") is not None:
                turn: AssistantTurn = message["turn"]
                blocks = turn.echo if isinstance(turn.echo, list) else []
                if not blocks:
                    blocks = [{"type": "text", "text": turn.text or "…"}]
                wire.append({"role": "assistant", "content": blocks})
            elif role == "assistant":
                wire.append({"role": "assistant", "content": message.get("text") or "…"})
            elif role == "tool":
                content: list[dict[str, Any]] = [
                    {"type": "tool_result", "tool_use_id": r.id, "content": r.content, "is_error": bool(r.is_error)}
                    for r in message["results"]
                ]
                if message.get("note"):
                    content.append({"type": "text", "text": message["note"]})
                wire.append({"role": "user", "content": content})
        return wire

    def _body(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef], allow_tools: bool) -> tuple[dict[str, Any], list[str]]:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "stream": True,
            "system": system,
            "messages": self._messages(messages),
            # Auto-places a cache breakpoint on the last cacheable block, so each
            # tool round re-reads the growing prefix from cache.
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]
            body["tool_choice"] = {"type": "auto" if allow_tools else "none"}
        if self.effort:
            body["output_config"] = {"effort": self.effort}
        betas: list[str] = []
        if self.refusal_fallback and self.model in FALLBACK_MODELS and self.base_url == ANTHROPIC_BASE_URL:
            body["fallbacks"] = "default"
            betas.append(FALLBACK_BETA)
        return body, betas

    async def _parse(self, response: httpx.Response, cancel: Optional[asyncio.Event]) -> AsyncIterator[LLMEvent]:
        blocks: dict[int, dict[str, Any]] = {}
        partial_json: dict[int, str] = {}
        stop_reason = ""
        usage: dict[str, int] = {}
        model = self.model
        async for event, data in _iter_sse(response, cancel):
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            kind = payload.get("type") or event
            if kind == "message_start":
                message = payload.get("message") or {}
                model = str(message.get("model") or model)
                for key, value in (message.get("usage") or {}).items():
                    if isinstance(value, int):
                        usage[key] = value
            elif kind == "content_block_start":
                index = int(payload.get("index", len(blocks)))
                block = dict(payload.get("content_block") or {})
                if block.get("type") == "tool_use":
                    block["input"] = {}
                    partial_json[index] = ""
                    yield LLMEvent("tool_call", tool_id=str(block.get("id") or ""), tool_name=str(block.get("name") or ""))
                elif block.get("type") == "text":
                    block["text"] = str(block.get("text") or "")
                    if block["text"]:
                        yield LLMEvent("text", text=block["text"])
                elif block.get("type") == "thinking":
                    block.setdefault("thinking", "")
                    block.setdefault("signature", "")
                blocks[index] = block
            elif kind == "content_block_delta":
                index = int(payload.get("index", 0))
                delta = payload.get("delta") or {}
                block = blocks.setdefault(index, {"type": "text", "text": ""})
                delta_type = delta.get("type")
                if delta_type == "text_delta":
                    text = str(delta.get("text") or "")
                    block["text"] = str(block.get("text") or "") + text
                    if text:
                        yield LLMEvent("text", text=text)
                elif delta_type == "thinking_delta":
                    block["thinking"] = str(block.get("thinking") or "") + str(delta.get("thinking") or "")
                elif delta_type == "signature_delta":
                    block["signature"] = str(block.get("signature") or "") + str(delta.get("signature") or "")
                elif delta_type == "input_json_delta":
                    partial_json[index] = partial_json.get(index, "") + str(delta.get("partial_json") or "")
            elif kind == "message_delta":
                delta = payload.get("delta") or {}
                stop_reason = str(delta.get("stop_reason") or stop_reason)
                for key, value in (payload.get("usage") or {}).items():
                    if isinstance(value, int):
                        usage[key] = value
            elif kind == "error":
                err = payload.get("error") or {}
                message = str(err.get("message") or err.get("type") or "未知错误")[:300]
                retryable = str(err.get("type") or "") in {"overloaded_error", "api_error", "rate_limit_error"}
                raise LLMError(f"服务商返回错误：{message}", retryable=retryable)

        ordered = [blocks[i] for i in sorted(blocks)]
        tool_calls: list[ToolCall] = []
        for index in sorted(blocks):
            block = blocks[index]
            if block.get("type") == "tool_use":
                raw = partial_json.get(index, "")
                arguments, error = _parse_arguments(raw)
                block["input"] = arguments
                tool_calls.append(ToolCall(str(block.get("id")), str(block.get("name")), arguments, error, raw))
        echo = ordered
        # A mid-stream refusal fallback leaves a `fallback` block at the boundary:
        # the declined partial's thinking/tool_use blocks are not echoed and its
        # tool calls are not run (claude-api skill, refusal fallbacks).
        fallback_at = max((i for i, b in enumerate(ordered) if b.get("type") == "fallback"), default=-1)
        if fallback_at >= 0:
            dropped_ids = {
                str(b.get("id")) for b in ordered[:fallback_at] if b.get("type") == "tool_use"
            }
            echo = [
                b for i, b in enumerate(ordered)
                if i >= fallback_at or b.get("type") not in {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}
            ]
            tool_calls = [c for c in tool_calls if c.id not in dropped_ids]
        text = "".join(str(b.get("text") or "") for b in ordered if b.get("type") == "text")
        yield LLMEvent(
            "turn",
            turn=AssistantTurn(text=text, tool_calls=tool_calls, stop_reason=stop_reason or "end_turn", echo=echo, usage=usage, model=model),
        )

    async def stream_turn(self, *, system, messages, tools, allow_tools, cancel=None) -> AsyncIterator[LLMEvent]:
        body, betas = self._body(system, messages, tools, allow_tools)
        async for event in self._post_stream(f"{self.base_url}/v1/messages", self._headers(betas), body, cancel, self._parse):
            yield event

    async def list_models(self) -> list[str]:
        async with self._client() as client:
            response = await client.get(f"{self.base_url}/v1/models", headers=self._headers([]), params={"limit": 100})
        if response.status_code >= 400:
            raise _http_error(response.status_code, response.text)
        return [str(item.get("id")) for item in (response.json().get("data") or []) if item.get("id")]


class OpenAICompatClient(_BaseHttpClient):
    """Any `/chat/completions` endpoint with function tools, streamed."""

    wire = "chat"

    def __init__(self, *, base_url: str, api_key: str, model: str, include_usage: bool = False,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        super().__init__(base_url=base_url, api_key=api_key, model=model, transport=transport)
        # `stream_options.include_usage` adds a final usage chunk. Only sent where it
        # is known to be accepted (OpenAI's own host); compatible services vary.
        self.include_usage = include_usage

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for message in messages:
            role = message["role"]
            if role == "user":
                wire.append({"role": "user", "content": message["text"]})
            elif role == "assistant" and message.get("turn") is not None:
                turn: AssistantTurn = message["turn"]
                item: dict[str, Any] = {"role": "assistant", "content": turn.text or None}
                if turn.tool_calls:
                    item["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.raw_arguments or json.dumps(call.arguments, ensure_ascii=False)},
                        }
                        for call in turn.tool_calls
                    ]
                wire.append(item)
            elif role == "assistant":
                wire.append({"role": "assistant", "content": message.get("text") or "…"})
            elif role == "tool":
                for result in message["results"]:
                    wire.append({"role": "tool", "tool_call_id": result.id, "content": result.content})
                if message.get("note"):
                    wire.append({"role": "user", "content": message["note"]})
        return wire

    async def _parse(self, response: httpx.Response, cancel: Optional[asyncio.Event]) -> AsyncIterator[LLMEvent]:
        text_parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        stop_reason = ""
        usage: dict[str, int] = {}
        model = self.model
        async for _event, data in _iter_sse(response, cancel):
            if data.strip() == "[DONE]":
                break
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            if isinstance(payload.get("error"), (dict, str)):
                err = payload["error"]
                message = err.get("message") if isinstance(err, dict) else err
                raise LLMError(f"服务商返回错误：{str(message)[:300]}")
            model = str(payload.get("model") or model)
            if isinstance(payload.get("usage"), dict):
                usage = {k: v for k, v in payload["usage"].items() if isinstance(v, int)}
            for choice in payload.get("choices") or []:
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if isinstance(content, str) and content:
                    text_parts.append(content)
                    yield LLMEvent("text", text=content)
                for tool_delta in delta.get("tool_calls") or []:
                    index = int(tool_delta.get("index", len(calls)))
                    slot = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if tool_delta.get("id"):
                        slot["id"] = str(tool_delta["id"])
                    function = tool_delta.get("function") or {}
                    if function.get("name"):
                        first = not slot["name"]
                        slot["name"] += str(function["name"])
                        if first:
                            yield LLMEvent("tool_call", tool_id=slot["id"], tool_name=slot["name"])
                    if function.get("arguments"):
                        slot["arguments"] += str(function["arguments"])
                if choice.get("finish_reason"):
                    stop_reason = str(choice["finish_reason"])
        tool_calls: list[ToolCall] = []
        for index in sorted(calls):
            slot = calls[index]
            arguments, error = _parse_arguments(slot["arguments"])
            call_id = slot["id"] or f"call_{index}_{int(time.time() * 1000)}"
            tool_calls.append(ToolCall(call_id, slot["name"], arguments, error, slot["arguments"]))
        mapped = {"tool_calls": "tool_use", "stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}
        yield LLMEvent(
            "turn",
            turn=AssistantTurn(
                text="".join(text_parts),
                tool_calls=tool_calls,
                stop_reason=mapped.get(stop_reason, stop_reason or "end_turn"),
                usage=usage,
                model=model,
            ),
        )

    async def stream_turn(self, *, system, messages, tools, allow_tools, cancel=None) -> AsyncIterator[LLMEvent]:
        body: dict[str, Any] = {
            "model": self.model,
            "stream": True,
            "messages": self._messages(system, messages),
        }
        if tools:
            body["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in tools
            ]
            body["tool_choice"] = "auto" if allow_tools else "none"
        if self.include_usage:
            body["stream_options"] = {"include_usage": True}
        async for event in self._post_stream(f"{self.base_url}/chat/completions", self._headers(), body, cancel, self._parse):
            yield event

    async def list_models(self) -> list[str]:
        async with self._client() as client:
            response = await client.get(f"{self.base_url}/models", headers=self._headers())
        if response.status_code >= 400:
            raise _http_error(response.status_code, response.text)
        data = response.json()
        items = data.get("data") if isinstance(data, dict) else data
        return [str(item.get("id")) for item in (items or []) if isinstance(item, dict) and item.get("id")]


_RETRYABLE_CODES = {"server_error", "rate_limit_exceeded"}


class OpenAIResponsesClient(OpenAICompatClient):
    """OpenAI `POST /responses` with function tools, streamed, stateless (`store: false`).

    Nothing is kept on the server between requests. Each tool round re-sends the
    whole turn: earlier answers as plain messages, then this question's output
    items echoed back unchanged and in their original order (reasoning items carry
    their `encrypted_content`, messages their `phase`), then a
    `function_call_output` per call. The prefix is never edited, only appended
    to, so the provider can keep reasoning across tool calls.
    """

    wire = "responses"

    @staticmethod
    def _input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for message in messages:
            role = message["role"]
            if role == "user":
                items.append({"role": "user", "content": message["text"]})
            elif role == "assistant" and message.get("turn") is not None:
                turn: AssistantTurn = message["turn"]
                items.extend(turn.echo if isinstance(turn.echo, list) else [])
            elif role == "assistant":
                items.append({"role": "assistant", "phase": "final_answer", "content": message.get("text") or "…"})
            elif role == "tool":
                for result in message["results"]:
                    items.append({"type": "function_call_output", "call_id": result.id, "output": result.content})
                if message.get("note"):
                    items.append({"role": "user", "content": message["note"]})
        return items

    def _body(self, system: str, messages: list[dict[str, Any]], tools: list[ToolDef], allow_tools: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "instructions": system,
            "input": self._input(messages),
            "stream": True,
            # Stateless: reasoning items then come back with `encrypted_content`.
            "store": False,
        }
        if tools:
            # `strict: false` keeps the registry schemas as written (optional
            # parameters stay optional), the same as on /chat/completions.
            body["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.input_schema, "strict": False}
                for t in tools
            ]
            body["tool_choice"] = "auto" if allow_tools else "none"
        return body

    @staticmethod
    def _failure(err: Any) -> LLMError:
        err = err if isinstance(err, dict) else {}
        message = str(err.get("message") or err.get("code") or "未知错误")[:300]
        return LLMError(f"服务商返回错误：{message}", retryable=str(err.get("code") or "") in _RETRYABLE_CODES)

    async def _parse(self, response: httpx.Response, cancel: Optional[asyncio.Event]) -> AsyncIterator[LLMEvent]:
        items: dict[int, dict[str, Any]] = {}
        final: Optional[dict[str, Any]] = None
        model = self.model
        text_index: Optional[int] = None
        async for event, data in _iter_sse(response, cancel):
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            kind = payload.get("type") or event
            if kind in ("response.created", "response.in_progress"):
                model = str((payload.get("response") or {}).get("model") or model)
            elif kind in ("response.output_item.added", "response.output_item.done"):
                index = int(payload.get("output_index", len(items)))
                item = dict(payload.get("item") or {})
                items[index] = item
                if kind == "response.output_item.added" and item.get("type") == "function_call":
                    yield LLMEvent("tool_call", tool_id=str(item.get("call_id") or ""), tool_name=str(item.get("name") or ""))
            elif kind == "response.output_text.delta":
                delta = str(payload.get("delta") or "")
                if delta:
                    index = payload.get("output_index")
                    if text_index is not None and index != text_index:
                        yield LLMEvent("text", text="\n\n")  # a second message item in the same turn
                    text_index = index
                    yield LLMEvent("text", text=delta)
            elif kind in ("response.completed", "response.incomplete"):
                final = payload.get("response") or {}
            elif kind == "response.failed":
                raise self._failure((payload.get("response") or {}).get("error"))
            elif kind == "error":
                raise self._failure(payload.get("error") if isinstance(payload.get("error"), dict) else payload)
        if final is None:
            raise LLMError("服务商的回复中途中断了。", retryable=True)

        output = [dict(item) for item in final.get("output") or []] or [items[i] for i in sorted(items)]
        model = str(final.get("model") or model)
        texts: list[str] = []
        refused = False
        tool_calls: list[ToolCall] = []
        for item in output:
            if item.get("type") == "message":
                parts = [p for p in item.get("content") or [] if isinstance(p, dict)]
                text = "".join(str(p.get("text") or "") for p in parts if p.get("type") == "output_text")
                if text:
                    texts.append(text)
                refused = refused or any(p.get("type") == "refusal" for p in parts)
            elif item.get("type") == "function_call":
                raw = str(item.get("arguments") or "")
                arguments, error = _parse_arguments(raw)
                tool_calls.append(ToolCall(str(item.get("call_id") or ""), str(item.get("name") or ""), arguments, error, raw))
        if final.get("status") == "incomplete":
            reason = str((final.get("incomplete_details") or {}).get("reason") or "")
            stop_reason = "refusal" if reason == "content_filter" else "max_tokens"
        elif refused:
            stop_reason = "refusal"
        else:
            stop_reason = "tool_use" if tool_calls else "end_turn"
        usage = {k: v for k, v in (final.get("usage") or {}).items() if isinstance(v, int)}
        logger.info("[ai] responses turn status=%s items=%s", final.get("status"),
                    dict(collections.Counter(str(i.get("type")) for i in output)))
        yield LLMEvent(
            "turn",
            turn=AssistantTurn(text="\n\n".join(texts), tool_calls=tool_calls, stop_reason=stop_reason, echo=output,
                               usage=usage, model=model),
        )

    async def stream_turn(self, *, system, messages, tools, allow_tools, cancel=None) -> AsyncIterator[LLMEvent]:
        body = self._body(system, messages, tools, allow_tools)
        async for event in self._post_stream(f"{self.base_url}/responses", self._headers(), body, cancel, self._parse):
            yield event


def build_client(provider: Provider, api_key: str, model: Optional[str] = None) -> AnthropicClient | OpenAICompatClient:
    chosen = provider.model_or_default(model)
    if not chosen:
        raise LLMError(f"服务商「{provider.name}」还没有可用的模型，请在 AI 设置里添加模型。")
    if provider.kind == KIND_ANTHROPIC:
        return AnthropicClient(
            base_url=provider.base_url,
            api_key=api_key,
            model=chosen,
            effort=provider.effort,
            refusal_fallback=provider.refusal_fallback,
        )
    if provider.effective_openai_api() == OPENAI_API_RESPONSES:
        return OpenAIResponsesClient(base_url=provider.base_url, api_key=api_key, model=chosen)
    return OpenAICompatClient(base_url=provider.base_url, api_key=api_key, model=chosen,
                              include_usage=is_official_openai(provider.base_url))
