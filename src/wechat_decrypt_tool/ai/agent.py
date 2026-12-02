"""The assistant's tool loop.

system prompt + registry tools -> model -> tool calls -> results back -> ... ->
final answer. Every step is reported through `emit` (the SSE stream for chat,
a collector for scheduled tasks). The LLM client and the tool runner are
injected so the loop runs offline in tests.

Limits: at most `max_rounds` tool rounds (then one last call with tools off),
each tool result capped, and a per-round budget shared by parallel calls.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol

from ..agent_api.internal_api import InternalApi
from ..agent_api.registry import ACCOUNT_WIDE_LOOKUPS, ToolContext, ToolResult, ToolSpec, call_tool, list_tools
from ..logging_config import get_logger
from .citations import Ref, RefLedger, validate_answer
from .llm import LLMCancelled, LLMClient, LLMError, ToolCall, ToolDef, ToolResultMessage
from .prompts import ROUND_CAP_NOTE, system_prompt
from .scope import ExposedTool, Scope, ScopeViolation, enforce_arguments, expose_tools, filter_result_text

logger = get_logger(__name__)

Emit = Callable[[dict[str, Any]], None]


@dataclass
class AgentConfig:
    max_rounds: int = 8
    max_result_chars: int = 16_000
    max_round_chars: int = 40_000


class ToolRunner(Protocol):
    def list(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


# Tools that return the text of a file's body. The assistant gets them only when the owner allowed sending
# file text to the provider (AI settings, off by default); MCP clients are the owner's own choice.
FILE_TEXT_TOOLS = frozenset({"wechat_read_file", "wechat_get_favorite_attachment"})


def assistant_tools(share_file_text: Optional[bool] = None) -> list[ToolSpec]:
    if share_file_text is None:
        from .settings import SETTINGS

        share_file_text = SETTINGS.share_file_text()
    return [spec for spec in list_tools() if share_file_text or spec.name not in FILE_TEXT_TOOLS]


class RegistryTools:
    """The real tool set: whatever is registered in `agent_api` at call time, minus file text unless allowed."""

    def __init__(self, *, account: Optional[str], caller: str = "assistant", api: Optional[InternalApi] = None,
                 share_file_text: Optional[bool] = None):
        self.context = ToolContext(api=api or InternalApi(), account=account or None, caller=caller)
        self.share_file_text = share_file_text

    def list(self) -> list[ToolSpec]:
        return assistant_tools(self.share_file_text)

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if name not in {spec.name for spec in self.list()}:
            return ToolResult(text=f"Tool {name} is not available to the assistant.", is_error=True)
        return await call_tool(name, arguments, self.context)


@dataclass
class AgentResult:
    status: str  # "ok" | "error" | "cancelled"
    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    dropped_citations: int = 0
    rounds: int = 0
    activity: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    elapsed_ms: int = 0


# -- human-readable tool labels ------------------------------------------------

_LABEL_RULES: list[tuple[tuple[str, ...], str]] = [
    (("semantic",), "语义检索聊天记录"),
    (("search",), "搜索聊天记录"),
    (("session",), "查看会话列表"),
    (("member",), "查看群成员"),
    (("contact", "friend"), "查找联系人"),
    (("moment", "sns"), "查看朋友圈"),
    (("favorite", "favourite"), "查看收藏"),
    (("payment", "transfer", "redpacket", "red_packet"), "查看转账红包"),
    (("voice", "transcript"), "读取语音转写"),
    (("image", "media", "video", "file"), "查看图片和文件"),
    (("official",), "查看公众号"),
    (("record",), "查看其他记录"),
    (("stat", "overview", "annual", "summary", "report"), "统计聊天数据"),
    (("export",), "导出聊天记录"),
    (("message", "context", "history", "chat"), "读取聊天消息"),
]


def tool_label(spec_or_name: Any) -> str:
    raw = str(getattr(spec_or_name, "name", spec_or_name) or "").lower()
    # Every registry tool is named `wechat_...`; match on the rest.
    name = raw.removeprefix("wechat_")
    for keywords, label in _LABEL_RULES:
        if any(k in name for k in keywords):
            return label
    title = getattr(spec_or_name, "title", "") or raw
    return f"调用工具 {title}"


_QUERY_KEYS = ("query", "keyword", "keywords", "q", "text", "term")
_CHAT_KEYS = ("chat", "group", "username", "author", "sender")
_PERIOD_NAMES = {
    "today": "今天", "yesterday": "昨天", "this_week": "本周", "last_week": "上周", "this_month": "本月",
    "last_month": "上个月", "last_7_days": "最近 7 天", "last_30_days": "最近 30 天",
}
_TIME_KEYS = (("since", "until"), ("start", "end"), ("start_time", "end_time"), ("date_from", "date_to"))


def _short(value: Any, limit: int = 24) -> str:
    text = str(value if not isinstance(value, (list, tuple)) else "、".join(map(str, value)))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def tool_detail(arguments: dict[str, Any], scope: Scope) -> str:
    parts: list[str] = []
    for key in _QUERY_KEYS:
        if arguments.get(key):
            parts.append(f"“{_short(arguments[key])}”")
            break
    names = {s.username: s.name for s in scope.sessions}
    for key in _CHAT_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            # Show display names, never raw ids.
            shown = names.get(value) or ("" if value.startswith(("wxid_", "gh_")) or value.endswith("@chatroom") else value)
            if shown:
                parts.append(_short(shown, 16))
            break
    period = arguments.get("period")
    if isinstance(period, str) and period.strip():
        parts.append(_PERIOD_NAMES.get(period.strip(), _short(period, 16)))
    else:
        for start_key, end_key in _TIME_KEYS:
            if arguments.get(start_key) or arguments.get(end_key):
                parts.append(f"{_short(arguments.get(start_key) or '…', 16)} 至 {_short(arguments.get(end_key) or '现在', 16)}")
                break
    return "，".join(parts)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = limit
    omitted = text[cut:].count("\n") + 1
    return text[:cut].rstrip() + (
        f"\n[Result truncated: about {omitted} more line(s) not shown. Narrow the time range, add a keyword, "
        "or lower `limit` and page through.]"
    )


async def _run_tool(
    call: ToolCall,
    exposed: dict[str, ExposedTool],
    tools: ToolRunner,
    scope: Scope,
    limit: int,
) -> tuple[ToolResultMessage, dict[str, Any], str]:
    """Run one call. Returns the model-facing result, an activity record and the filtered text."""

    tool = exposed.get(call.name)
    label = tool_label(tool.spec if tool else call.name)
    record: dict[str, Any] = {
        "kind": "tool",
        "id": call.id,
        "name": call.name,
        "label": label,
        "detail": tool_detail(call.arguments, scope),
        "ok": False,
        "refs": 0,
    }
    if call.parse_error:
        message = json.dumps({"INVALID_JSON": call.raw_arguments[:2000], "error": call.parse_error}, ensure_ascii=False)
        record["error"] = "参数格式错误"
        return ToolResultMessage(call.id, call.name, message, True), record, ""
    if tool is None:
        record["error"] = "不可用的工具"
        available = ", ".join(sorted(exposed)) or "none"
        return ToolResultMessage(call.id, call.name, f"Unknown or unavailable tool: {call.name}. Available: {available}", True), record, ""
    try:
        arguments = enforce_arguments(tool, call.arguments, scope)
    except ScopeViolation as exc:
        record["error"] = "超出提问范围"
        return ToolResultMessage(call.id, call.name, str(exc), True), record, ""
    started = time.monotonic()
    # A restricted question may not reach files elsewhere in the account by a sender-supplied checksum.
    token = ACCOUNT_WIDE_LOOKUPS.set(not scope.restricted)
    try:
        result = await tools.call(call.name, arguments)
    finally:
        ACCOUNT_WIDE_LOOKUPS.reset(token)
    record["ms"] = int((time.monotonic() - started) * 1000)
    text, removed = filter_result_text(result.text or "", scope)
    if removed:
        record["filtered"] = removed
    text = _truncate(text, limit)
    if result.is_error:
        record["error"] = _short(result.text or "工具出错", 80)
        return ToolResultMessage(call.id, call.name, text or "Tool failed.", True), record, ""
    record["ok"] = True
    return ToolResultMessage(call.id, call.name, text or "(empty result)", False), record, text


async def run_agent(
    *,
    client: LLMClient,
    question: str,
    history: list[dict[str, Any]],
    scope: Scope,
    tools: ToolRunner,
    emit: Emit,
    cancel: Optional[asyncio.Event] = None,
    config: Optional[AgentConfig] = None,
    known_refs: Optional[list[Ref]] = None,
) -> AgentResult:
    """Run one question to a final answer. Never raises for provider/tool failures."""

    config = config or AgentConfig()
    cancel = cancel or asyncio.Event()
    started = time.monotonic()
    result = AgentResult(status="ok", model=getattr(client, "model", ""))
    ledger = RefLedger(known_refs)
    exposed_list = expose_tools(tools.list(), scope)
    exposed = {t.spec.name: t for t in exposed_list}
    tool_defs = [ToolDef(t.spec.name, t.spec.description, t.schema) for t in exposed_list]
    messages: list[dict[str, Any]] = list(history) + [{"role": "user", "text": question}]
    system = system_prompt()
    current_text = ""

    def add_usage(usage: dict[str, int]) -> None:
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "prompt_tokens", "completion_tokens"):
            if isinstance(usage.get(key), int):
                result.usage[key] = result.usage.get(key, 0) + usage[key]

    def finish(status: str, *, text: str = "", error: str = "") -> AgentResult:
        validated = validate_answer(text, ledger)
        result.status = status
        result.answer = validated.text
        result.citations = validated.citations
        result.dropped_citations = validated.dropped
        result.error = error
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        if validated.text or validated.citations:
            emit({"type": "citations", "items": validated.citations, "dropped": validated.dropped})
            emit({"type": "final", "answer": validated.text})
        if error:
            emit({"type": "error", "message": error})
        return result

    try:
        while True:
            if cancel.is_set():
                raise LLMCancelled()
            allow_tools = bool(tool_defs) and result.rounds < config.max_rounds
            emit({"type": "status", "text": "正在思考…" if result.rounds == 0 else "正在整理结果…"})
            turn = None
            current_text = ""
            async for event in client.stream_turn(
                system=system, messages=messages, tools=tool_defs, allow_tools=allow_tools, cancel=cancel
            ):
                if cancel.is_set():
                    raise LLMCancelled()
                if event.kind == "text" and event.text:
                    current_text += event.text
                    emit({"type": "text", "delta": event.text})
                elif event.kind == "turn":
                    turn = event.turn
            if turn is None:
                raise LLMError("服务商没有返回内容。")
            add_usage(turn.usage)
            result.model = turn.model or result.model
            messages.append({"role": "assistant", "turn": turn})

            if turn.stop_reason == "refusal":
                return finish("error", text=turn.text, error="模型拒绝回答这个问题，可以换个问法或换一个模型。")
            runnable = turn.tool_calls and allow_tools and turn.stop_reason not in ("max_tokens",)
            if not runnable:
                if turn.stop_reason == "max_tokens" and turn.tool_calls:
                    return finish("error", text=turn.text, error="模型输出超出长度上限，工具调用被截断。")
                if not turn.text.strip():
                    return finish("error", error="模型没有给出回答。")
                return finish("ok", text=turn.text)

            result.rounds += 1
            if turn.text.strip():
                note = {"kind": "note", "text": turn.text.strip()}
                result.activity.append(note)
                emit({"type": "note", "text": note["text"]})
            per_call = max(2_000, min(config.max_result_chars, config.max_round_chars // max(1, len(turn.tool_calls))))
            for call in turn.tool_calls:
                emit({
                    "type": "tool_start",
                    "id": call.id,
                    "name": call.name,
                    "label": tool_label(exposed[call.name].spec if call.name in exposed else call.name),
                    "detail": tool_detail(call.arguments, scope),
                })
            outcomes = await asyncio.gather(
                *[_run_tool(call, exposed, tools, scope, per_call) for call in turn.tool_calls]
            )
            if cancel.is_set():
                raise LLMCancelled()
            results: list[ToolResultMessage] = []
            for message, record, text in outcomes:
                if text:
                    record["refs"] = ledger.add_text(text)
                results.append(message)
                result.activity.append(record)
                emit({"type": "tool_end", **record})
            logger.info(
                "[ai] round=%s tools=%s ok=%s refs_known=%s",
                result.rounds,
                len(results),
                sum(1 for _, r, _ in outcomes if r.get("ok")),
                len(ledger),
            )
            note = ROUND_CAP_NOTE if result.rounds >= config.max_rounds else ""
            messages.append({"role": "tool", "results": results, "note": note})
    except LLMCancelled:
        return finish("cancelled", text=current_text)
    except asyncio.CancelledError:
        result.status = "cancelled"
        result.answer = validate_answer(current_text, ledger).text
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        raise
    except LLMError as exc:
        return finish("error", text=current_text, error=str(exc))
    except Exception as exc:  # unexpected bug: report, keep the server alive
        logger.exception("[ai] agent loop failed")
        return finish("error", text=current_text, error=f"内部错误：{type(exc).__name__}")
