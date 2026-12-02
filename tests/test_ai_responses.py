"""OpenAI Responses client and endpoint selection against canned streams (no network)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from test_ai_fakes import ALPHA, SEARCH, FakeTools, ref, search_results

from wechat_decrypt_tool.ai.agent import run_agent
from wechat_decrypt_tool.ai.llm import (
    AnthropicClient,
    LLMError,
    OpenAICompatClient,
    OpenAIResponsesClient,
    ToolDef,
    ToolResultMessage,
    build_client,
)
from wechat_decrypt_tool.ai.prompts import user_turn
from wechat_decrypt_tool.ai.scope import Scope
from wechat_decrypt_tool.ai.settings import Provider

TOOL = ToolDef("wechat_search_messages", "search", {"type": "object", "properties": {"query": {"type": "string"}}})
BASE = "https://api.openai.com/v1"

# Output items shaped like the documented ones (reasoning with encrypted content,
# an assistant preamble with `phase`, a function call).
REASONING = {"id": "rs_1", "type": "reasoning", "summary": [], "encrypted_content": "gAAAA-opaque-reasoning"}
PREAMBLE = {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "phase": "commentary",
            "content": [{"type": "output_text", "text": "我先搜一下", "annotations": []}]}
CALL = {"id": "fc_1", "type": "function_call", "status": "completed", "call_id": "call_1",
        "name": "wechat_search_messages", "arguments": '{"query": "搬家"}'}
USAGE = {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 30,
         "output_tokens_details": {"reasoning_tokens": 12}, "total_tokens": 150}


def message(text: str, phase: str = "final_answer", msg_id: str = "msg_2") -> dict:
    return {"id": msg_id, "type": "message", "role": "assistant", "status": "completed", "phase": phase,
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode()


def response_stream(output: list[dict], *, status: str = "completed", incomplete: dict | None = None) -> bytes:
    events = [{"type": "response.created", "response": {"id": "resp_1", "model": "gpt-6.2-sol", "status": "in_progress", "output": []}}]
    for index, item in enumerate(output):
        added = dict(item, arguments="") if item["type"] == "function_call" else (
            dict(item, content=[]) if item["type"] == "message" else dict(item))
        events.append({"type": "response.output_item.added", "output_index": index, "item": added})
        if item["type"] == "message":
            text = item["content"][0].get("text", "")
            for chunk in (text[:2], text[2:]):
                if chunk:
                    events.append({"type": "response.output_text.delta", "item_id": item["id"], "output_index": index,
                                   "content_index": 0, "delta": chunk})
        if item["type"] == "function_call":
            events.append({"type": "response.function_call_arguments.delta", "item_id": item["id"], "output_index": index,
                           "delta": item["arguments"]})
            events.append({"type": "response.function_call_arguments.done", "item_id": item["id"], "output_index": index,
                           "arguments": item["arguments"]})
        events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    final = {"id": "resp_1", "model": "gpt-6.2-sol", "status": status, "output": output, "usage": USAGE,
             "incomplete_details": incomplete}
    events.append({"type": f"response.{status}", "response": final})
    return sse(events)


def collect(client, **kwargs):
    async def go():
        return [e async for e in client.stream_turn(**kwargs)]

    return asyncio.run(go())


def parse(body: bytes) -> list:
    """Run the stream parser alone (no retry loop)."""

    client = OpenAIResponsesClient(base_url=BASE, api_key="k", model="gpt-6.2-sol")

    async def go():
        return [e async for e in client._parse(httpx.Response(200, content=body), None)]

    return asyncio.run(go())


def test_request_shape_stream_events_and_verbatim_echo():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=response_stream([REASONING, PREAMBLE, CALL]),
                              headers={"content-type": "text/event-stream"})

    client = OpenAIResponsesClient(base_url=BASE, api_key="sk-o", model="gpt-6.2-sol", transport=httpx.MockTransport(handler))
    events = collect(client, system="sys", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)

    assert seen["url"] == "https://api.openai.com/v1/responses"
    assert seen["auth"] == "Bearer sk-o"
    sent = seen["body"]
    assert sent["store"] is False and sent["stream"] is True and "previous_response_id" not in sent
    assert sent["instructions"] == "sys"
    assert sent["input"] == [{"role": "user", "content": "q"}]
    assert sent["tools"] == [{"type": "function", "name": "wechat_search_messages", "description": "search",
                              "parameters": TOOL.input_schema, "strict": False}]
    assert sent["tool_choice"] == "auto"
    assert "stream_options" not in sent

    assert [e.kind for e in events] == ["text", "text", "tool_call", "turn"]
    assert events[2].tool_id == "call_1" and events[2].tool_name == "wechat_search_messages"
    turn = events[-1].turn
    assert turn.text == "我先搜一下"
    assert turn.stop_reason == "tool_use"
    assert [(c.id, c.name, c.arguments) for c in turn.tool_calls] == [("call_1", "wechat_search_messages", {"query": "搬家"})]
    assert turn.usage == {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
    assert turn.model == "gpt-6.2-sol"
    # Output items are kept verbatim (encrypted reasoning, phase) for the next request.
    assert turn.echo == [REASONING, PREAMBLE, CALL]

    wire = OpenAIResponsesClient._input([
        {"role": "user", "text": "早先的问题"},
        {"role": "assistant", "text": "早先的回答"},
        {"role": "user", "text": "q"},
        {"role": "assistant", "turn": turn},
        {"role": "tool", "results": [ToolResultMessage("call_1", "wechat_search_messages", "r")], "note": "n"},
    ])
    assert wire == [
        {"role": "user", "content": "早先的问题"},
        {"role": "assistant", "phase": "final_answer", "content": "早先的回答"},
        {"role": "user", "content": "q"},
        REASONING, PREAMBLE, CALL,
        {"type": "function_call_output", "call_id": "call_1", "output": "r"},
        {"role": "user", "content": "n"},
    ]
    assert client._body("s", [{"role": "user", "text": "q"}], [TOOL], False)["tool_choice"] == "none"
    assert "tools" not in client._body("s", [{"role": "user", "text": "q"}], [], False)


def test_agent_round_trip_is_stateless_and_append_only():
    bodies: list[dict] = []
    replies = [
        response_stream([REASONING, CALL]),
        response_stream([message(f"Alpha 下周六搬家{ref(ALPHA, 1)}")]),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=replies[len(bodies) - 1])

    client = OpenAIResponsesClient(base_url=BASE, api_key="k", model="gpt-6.2-sol", transport=httpx.MockTransport(handler))
    tools = FakeTools([SEARCH], search_results)
    events: list[dict] = []
    result = asyncio.run(run_agent(client=client, question=user_turn("谁要搬家", Scope()), history=[], scope=Scope(),
                                   tools=tools, emit=events.append))

    assert result.status == "ok" and result.rounds == 1
    assert [c["id"] for c in result.citations] == ["message_0:Msg_fake:1"]
    assert tools.calls == [("wechat_search_messages", {"query": "搬家"})]
    assert result.usage["input_tokens"] == 240 and result.usage["output_tokens"] == 60
    assert len(bodies) == 2 and all(b["store"] is False for b in bodies)
    first, second = bodies[0]["input"], bodies[1]["input"]
    # The second request repeats the first one unchanged and only appends to it.
    assert second[: len(first)] == first
    appended = second[len(first):]
    assert appended[:2] == [REASONING, CALL]
    assert appended[2]["type"] == "function_call_output" and appended[2]["call_id"] == "call_1"
    assert ref(ALPHA, 1) in appended[2]["output"]
    assert len(appended) == 3
    assert [e["type"] for e in events].count("tool_start") == 1


def test_two_messages_in_one_turn_are_separated():
    events = parse(response_stream([message("第一段", "commentary", "msg_a"), message("第二段", msg_id="msg_b")]))
    streamed = "".join(e.text for e in events if e.kind == "text")
    assert streamed == events[-1].turn.text == "第一段\n\n第二段"
    assert events[-1].turn.stop_reason == "end_turn"


def test_incomplete_refusal_and_failures():
    cut = parse(response_stream([message("一半")], status="incomplete", incomplete={"reason": "max_output_tokens"}))
    assert cut[-1].turn.stop_reason == "max_tokens" and cut[-1].turn.text == "一半"
    filtered = parse(response_stream([], status="incomplete", incomplete={"reason": "content_filter"}))
    assert filtered[-1].turn.stop_reason == "refusal"
    refusal = {"id": "msg_r", "type": "message", "role": "assistant", "status": "completed",
               "content": [{"type": "refusal", "refusal": "不能回答"}]}
    assert parse(response_stream([refusal]))[-1].turn.stop_reason == "refusal"

    failed = sse([{"type": "response.created", "response": {"model": "gpt-6.2-sol"}},
                  {"type": "response.failed", "response": {"status": "failed", "error": {"code": "invalid_prompt", "message": "bad prompt"}}}])
    with pytest.raises(LLMError, match="bad prompt") as info:
        parse(failed)
    assert not info.value.retryable
    with pytest.raises(LLMError, match="Something went wrong") as info:
        parse(sse([{"type": "error", "code": "server_error", "message": "Something went wrong", "param": None}]))
    assert info.value.retryable
    # A stream that ends without a terminal event is an error, not an empty answer.
    with pytest.raises(LLMError) as info:
        parse(sse([{"type": "response.created", "response": {"model": "gpt-6.2-sol"}}]))
    assert info.value.retryable


def test_http_errors_are_readable_and_hide_the_key():
    def respond(status, payload):
        client = OpenAIResponsesClient(base_url=BASE, api_key="sk-secret-value-123", model="gpt-6.2-sol",
                                       transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload)))
        with pytest.raises(LLMError) as info:
            collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)
        assert "sk-secret-value-123" not in str(info.value)
        return str(info.value)

    assert "API Key 无效" in respond(401, {"error": {"message": "Incorrect API key provided", "code": "invalid_api_key"}})
    assert "模型不存在" in respond(400, {"error": {"message": "The requested model does not exist.", "code": "model_not_found"}})

    # On /chat/completions the provider's own hint now points at the setting to change.
    message_text = ("Function tools with reasoning_effort are not supported for gpt-6.2-sol in /v1/chat/completions. "
                    "To use function tools, use /v1/responses or set reasoning_effort to 'none'.")
    chat = OpenAICompatClient(base_url=BASE, api_key="k", model="gpt-6.2-sol",
                              transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"message": message_text}})))
    with pytest.raises(LLMError, match="接口类型") as info:
        collect(chat, system="s", messages=[{"role": "user", "text": "q"}], tools=[TOOL], allow_tools=True)
    assert "Responses" in str(info.value) and not info.value.retryable


def provider(base_url: str, openai_api: str = "", kind: str = "openai") -> Provider:
    return Provider(id="p", name="p", kind=kind, base_url=base_url, models=["m"], default_model="m", openai_api=openai_api)


def test_endpoint_selection():
    official = build_client(provider("https://api.openai.com/v1"), "k")
    assert type(official) is OpenAIResponsesClient and official.wire == "responses"
    forced_chat = build_client(provider("https://api.openai.com/v1", "chat"), "k")
    assert type(forced_chat) is OpenAICompatClient and forced_chat.include_usage is True
    for url in ("https://api.deepseek.com/v1", "https://openrouter.ai/api/v1", "http://127.0.0.1:11434/v1",
                "https://api.openai.com.example.test/v1"):
        compat = build_client(provider(url), "k")
        assert type(compat) is OpenAICompatClient and compat.wire == "chat" and compat.include_usage is False
    assert type(build_client(provider("https://gateway.example.test/v1", "responses"), "k")) is OpenAIResponsesClient
    assert type(build_client(provider("https://api.anthropic.com", kind="anthropic"), "k")) is AnthropicClient


def test_chat_usage_requested_only_on_openai_host():
    chunks = [
        {"model": "gpt-5.5", "choices": [{"delta": {"content": "OK"}}], "usage": None},
        {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": None},
        {"model": "gpt-5.5", "choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11,
                                                     "prompt_tokens_details": {"cached_tokens": 0}}},
    ]
    body = ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
    sent: list[dict] = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=body)

    for url in ("https://api.openai.com/v1", "https://api.deepseek.com/v1"):
        client = build_client(provider(url, "chat"), "k")
        client._transport = httpx.MockTransport(handler)
        turn = collect(client, system="s", messages=[{"role": "user", "text": "q"}], tools=[], allow_tools=False)[-1].turn
        assert turn.text == "OK" and turn.stop_reason == "end_turn"
        assert turn.usage == {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}
    assert sent[0]["stream_options"] == {"include_usage": True}
    assert "stream_options" not in sent[1]
