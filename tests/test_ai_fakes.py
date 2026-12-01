"""Synthetic fakes for the AI assistant tests (no network, no real chat data)."""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Callable, Optional

from wechat_decrypt_tool.agent_api.registry import ToolResult, ToolSpec
from wechat_decrypt_tool.ai.llm import AssistantTurn, LLMError, LLMEvent, ToolCall

ALPHA = "wxid_fake_alpha"
BETA = "room_fake_beta@chatroom"
GAMMA = "wxid_fake_gamma"


def ref(session: str, n: int) -> str:
    return f"[[msg:{session}|message_0:Msg_fake:{n}]]"


def step(text: str = "", calls: Optional[list[tuple[str, dict[str, Any]]]] = None, stop: Optional[str] = None,
         chunks: Optional[list[str]] = None, delay: float = 0.0) -> dict[str, Any]:
    tool_calls = [ToolCall(f"call_{i}_{name}", name, args) for i, (name, args) in enumerate(calls or [])]
    return {
        "chunks": chunks if chunks is not None else ([text] if text else []),
        "text": text if chunks is None else "".join(chunks),
        "calls": tool_calls,
        "stop": stop or ("tool_use" if tool_calls else "end_turn"),
        "delay": delay,
    }


class FakeClient:
    model = "fake-model"

    def __init__(self, script: list[Any], *, on_chunk: Optional[Callable[[int], None]] = None):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.on_chunk = on_chunk

    async def stream_turn(self, *, system, messages, tools, allow_tools, cancel=None):
        self.calls.append({
            "system": system,
            "messages": copy.copy(messages),
            "tools": {t.name: t.input_schema for t in tools},
            "allow_tools": allow_tools,
        })
        if not self.script:
            raise LLMError("script exhausted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(self.calls[-1])
        for index, chunk in enumerate(item["chunks"]):
            if item["delay"]:
                await asyncio.sleep(item["delay"])
            yield LLMEvent("text", text=chunk)
            if self.on_chunk:
                self.on_chunk(index)
        turn = AssistantTurn(text=item["text"], tool_calls=item["calls"], stop_reason=item["stop"], model=self.model,
                             usage={"input_tokens": 10, "output_tokens": 5})
        yield LLMEvent("turn", turn=turn)


async def _unused(context, arguments):  # pragma: no cover - fakes run through FakeTools.call
    return ToolResult(text="")


def spec(name: str, properties: dict[str, Any], required: Optional[list[str]] = None, read_only: bool = True) -> ToolSpec:
    return ToolSpec(
        name=name,
        title=name,
        description=f"fake {name}",
        input_schema={"type": "object", "properties": properties, "required": required or []},
        handler=_unused,
        read_only=read_only,
    )


SEARCH = spec(
    "wechat_search_messages",
    {"query": {"type": "string"}, "chat": {"type": "string"}, "account": {"type": "string"}, "limit": {"type": "integer"}},
    ["query"],
)
LIST_SESSIONS = spec("wechat_list_sessions", {"limit": {"type": "integer"}, "account": {"type": "string"}})
MOMENTS = spec("wechat_list_moments", {"limit": {"type": "integer"}})
MULTI = spec("wechat_stats", {"chats": {"type": "array", "items": {"type": "string"}}})
CONTEXT = spec("wechat_get_message_context", {"ref": {"type": "string"}, "before": {"type": "integer"}}, ["ref"])
SEND = spec("wechat_send_message", {"chat": {"type": "string"}, "text": {"type": "string"}}, read_only=False)


class FakeTools:
    def __init__(self, specs: list[ToolSpec], responder: Callable[[str, dict[str, Any]], ToolResult]):
        self.specs = specs
        self.responder = responder
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list(self) -> list[ToolSpec]:
        return self.specs

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, dict(arguments)))
        return self.responder(name, arguments)


def search_results(name: str, arguments: dict[str, Any]) -> ToolResult:
    if name == "wechat_list_sessions":
        return ToolResult(text=f"- Alpha (direct, username={ALPHA})\n- Beta (group, username={BETA})")
    if name == "wechat_get_message_context":
        return ToolResult(text=f"context of {arguments.get('ref')}\n10:00 Alpha: 上下文 {ref(ALPHA, 5)}")
    target = arguments.get("chat")
    lines = []
    if target in (None, ALPHA):
        lines.append(f"2026-11-20 10:00 Alpha: 下周六搬家 {ref(ALPHA, 1)}")
        lines.append(f"2026-11-20 10:01 Me: 需要帮忙吗 {ref(ALPHA, 2)}")
    if target in (None, BETA):
        lines.append(f"2026-11-21 09:00 Someone: 群里也聊搬家 {ref(BETA, 3)}")
    if target in (None, GAMMA):
        lines.append(f"2026-11-22 08:00 Gamma: 地址在这里 {ref(GAMMA, 4)}")
    return ToolResult(text="\n".join(lines) or "No messages.")
