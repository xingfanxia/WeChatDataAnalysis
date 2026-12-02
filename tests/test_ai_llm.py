"""Provider wire formats against canned streams (httpx.MockTransport, no network)."""

from __future__ import annotations

import asyncio
import json

import httpx

from wechat_decrypt_tool.ai.llm import AnthropicClient, LLMError, OpenAICompatClient, ToolDef, ToolResultMessage

TOOL = ToolDef("wechat_search_messages", "search", {"type": "object", "properties": {"query": {"type": "string"}}})


def sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def anthropic_stream(blocks: list[dict], stop: str = "tool_use") -> bytes:
    events = [{"type": "message_start", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 12}}}]
    for index, block in enumerate(blocks):
        kind = block["type"]
        start = {"type": kind}
        if kind == "tool_use":
            start.update(id=block["id"], name=block["name"], input={})
        elif kind == "text":
            start["text"] = ""
        elif kind == "thinking":
            start.update(thinking="", signature="")
        else:
            start.update({k: v for k, v in block.items() if k != "type"})
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        if kind == "text":
            for part in block["parts"]:
                events.append({"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": part}})
        elif kind == "thinking":
            events.append({"type": "content_block_delta", "index": index, "delta": {"type": "signature_delta", "signature": block["signature"]}})
        elif kind == "tool_use":
            for part in block["json_parts"]:
                events.append({"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": part}})
        events.append({"type": "content_block_stop", "index": index})
    events.append({"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 30}})
    events.append({"type": "message_stop"})
    return sse(events)


def collect(client, **kwargs):
    async def go():
        return [e async for e in client.stream_turn(**kwargs)]

    return asyncio.run(go())


def test_anthropic_request_shape_and_thinking_echo():
    seen = {}
    body = anthropic_stream([
        {"type": "thinking", "signature": "sig-abc"},
        {"type": "text", "parts": ["我先", "搜一下"]},
        {"type": "tool_use", "id": "toolu_1", "name": "wechat_search_messages", "json_parts": ['{"query": "搬', '家"}']},
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = AnthropicClient(base_url="https://api.anthropic.com", api_key="sk-fake", model="claude-opus-5-5",
                             transport=httpx.MockTransport(handler))
    events = collect(client, system="sys", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)

    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["anthropic-version"] == "2026-10-21"
    assert seen["headers"]["x-api-key"] == "sk-fake"
    assert seen["headers"]["anthropic-beta"] == "server-side-fallback-2026-07-01"
    sent = seen["body"]
    assert sent["stream"] is True and sent["fallbacks"] == "default" and sent["tool_choice"] == {"type": "auto"}
    assert "temperature" not in sent and "thinking" not in sent
    assert sent["tools"][0]["name"] == "wechat_search_messages"

    assert [e.kind for e in events] == ["text", "text", "tool_call", "turn"]
    turn = events[-1].turn
    assert turn.text == "我先搜一下"
    assert turn.tool_calls[0].arguments == {"query": "搬家"}
    assert turn.stop_reason == "tool_use"
    # Thinking block echoed back unchanged, with its signature, ahead of the tool call.
    assert turn.echo[0] == {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    assert turn.echo[2]["input"] == {"query": "搬家"}

    wire = AnthropicClient._messages([
        {"role": "user", "text": "q"},
        {"role": "assistant", "turn": turn},
        {"role": "tool", "results": [ToolResultMessage("toolu_1", "wechat_search_messages", "result")], "note": "n"},
    ])
    assert wire[1]["content"] is turn.echo
    assert wire[2]["content"][0] == {"type": "tool_result", "tool_use_id": "toolu_1", "content": "result", "is_error": False}
    assert wire[2]["content"][1] == {"type": "text", "text": "n"}


def test_anthropic_fallback_boundary_drops_declined_partial():
    body = anthropic_stream([
        {"type": "thinking", "signature": "sig-declined"},
        {"type": "tool_use", "id": "toolu_declined", "name": "wechat_search_messages", "json_parts": ['{"query": "a"}']},
        {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"}},
        {"type": "tool_use", "id": "toolu_ok", "name": "wechat_search_messages", "json_parts": ['{"query": "b"}']},
    ])
    client = AnthropicClient(base_url="https://api.anthropic.com", api_key="k", model="claude-opus-5-5",
                             transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)))
    turn = collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)[-1].turn
    assert [c.id for c in turn.tool_calls] == ["toolu_ok"]
    assert [b["type"] for b in turn.echo] == ["fallback", "tool_use"]


def test_anthropic_custom_base_url_and_old_model_skip_fallbacks():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["headers"] = dict(request.headers)
        return httpx.Response(200, content=anthropic_stream([{"type": "text", "parts": ["OK"]}], stop="end_turn"))

    client = AnthropicClient(base_url="https://proxy.example.test", api_key="k", model="claude-opus-5-5", effort="low",
                             transport=httpx.MockTransport(handler))
    collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[], allow_tools=False)
    assert "fallbacks" not in seen["body"] and "anthropic-beta" not in seen["headers"]
    assert seen["body"]["output_config"] == {"effort": "low"}
    assert "tools" not in seen["body"]


def test_http_errors_are_readable_and_hide_the_key():
    def handler(request):
        return httpx.Response(401, json={"error": {"type": "authentication_error", "message": "invalid x-api-key"}})

    client = AnthropicClient(base_url="https://api.anthropic.com", api_key="sk-secret-value", model="claude-opus-5-5",
                             transport=httpx.MockTransport(handler))
    try:
        collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[], allow_tools=False)
    except LLMError as exc:
        assert "401" in str(exc) and "sk-secret-value" not in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected LLMError")


def test_openai_stream_with_tool_calls():
    seen = {}
    chunks = [
        {"model": "m1", "choices": [{"delta": {"content": "好的"}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_a", "function": {"name": "wechat_search_messages", "arguments": '{"que'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'ry": "x"}'}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=body.encode())

    client = OpenAICompatClient(base_url="https://api.example.test/v1", api_key="sk-o", model="m1",
                                transport=httpx.MockTransport(handler))
    events = collect(client, system="sys", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)
    assert seen["url"] == "https://api.example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-o"
    assert seen["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert seen["body"]["tools"][0]["function"]["name"] == "wechat_search_messages"
    turn = events[-1].turn
    assert turn.stop_reason == "tool_use"
    assert turn.tool_calls[0].id == "call_a" and turn.tool_calls[0].arguments == {"query": "x"}

    wire = OpenAICompatClient._messages("sys", [
        {"role": "assistant", "turn": turn},
        {"role": "tool", "results": [ToolResultMessage("call_a", "wechat_search_messages", "r")], "note": ""},
    ])
    assert wire[1]["tool_calls"][0]["function"]["arguments"] == '{"query": "x"}'
    assert wire[2] == {"role": "tool", "tool_call_id": "call_a", "content": "r"}


def test_invalid_tool_json_is_flagged_not_run():
    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "t", "arguments": '{"query": '}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    client = OpenAICompatClient(base_url="https://x.test/v1", api_key="k", model="m",
                                transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body.encode())))
    turn = collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)[-1].turn
    assert turn.tool_calls[0].parse_error


def test_model_without_tool_support_gets_a_clear_error():
    # Real reply from api.openai.com for a newer model on /chat/completions (2026-12-02).
    message = ("Function tools with reasoning_effort are not supported for gpt-6.2-sol in /v1/chat/completions. "
               "To use function tools, use /v1/responses or set reasoning_effort to 'none'.")
    client = OpenAICompatClient(base_url="https://api.openai.com/v1", api_key="sk-o", model="gpt-6.2-sol",
                                transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"message": message}})))
    try:
        collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)
    except LLMError as exc:
        assert "不能调用工具" in str(exc) and "HTTP 400" in str(exc) and not exc.retryable
    else:  # pragma: no cover
        raise AssertionError("expected LLMError")
