"""Agent loop with a fake LLM client and fake tools (synthetic data only)."""

from __future__ import annotations

import asyncio

from test_ai_fakes import ALPHA, BETA, CONTEXT, GAMMA, LIST_SESSIONS, MOMENTS, MULTI, SEARCH, SEND, FakeClient, FakeTools, ref, search_results, step

from wechat_decrypt_tool.agent_api.registry import ToolResult
from wechat_decrypt_tool.ai.agent import AgentConfig, run_agent, tool_label
from wechat_decrypt_tool.ai.citations import RefLedger, validate_answer
from wechat_decrypt_tool.ai.prompts import HARD_RULES, ROUND_CAP_NOTE, system_prompt, user_turn
from wechat_decrypt_tool.ai.scope import Scope, ScopeSession


def run(coro):
    return asyncio.run(coro)


def collect():
    events = []
    return events, events.append


def test_tool_round_trip_and_citation_validation():
    client = FakeClient([
        step(calls=[("wechat_search_messages", {"query": "搬家"})]),
        step(text=f"Alpha 说下周六搬家{ref(ALPHA, 1)}，还有人提到{ref(ALPHA, 99)}。"),
    ])
    tools = FakeTools([SEARCH, LIST_SESSIONS], search_results)
    events, emit = collect()

    result = run(run_agent(client=client, question=user_turn("谁要搬家", Scope()), history=[], scope=Scope(),
                           tools=tools, emit=emit))

    assert result.status == "ok"
    assert result.rounds == 1
    assert tools.calls == [("wechat_search_messages", {"query": "搬家"})]
    # The tool result reached the model on the second request.
    tool_message = client.calls[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert ref(ALPHA, 1) in tool_message["results"][0].content
    # Invented ref removed, real one kept and numbered.
    assert ref(ALPHA, 99) not in result.answer
    assert ref(ALPHA, 1) in result.answer
    assert result.dropped_citations == 1
    assert [c["id"] for c in result.citations] == ["message_0:Msg_fake:1"]
    assert result.citations[0]["index"] == 1 and "下周六搬家" in result.citations[0]["snippet"]
    types = [e["type"] for e in events]
    assert types.index("tool_start") < types.index("tool_end") < types.index("citations") < types.index("final")
    tool_end = next(e for e in events if e["type"] == "tool_end")
    assert tool_end["ok"] and tool_end["refs"] == 4 and tool_end["label"] == "搜索聊天记录"
    assert next(e for e in events if e["type"] == "final")["answer"] == result.answer


def test_citation_escaped_inside_a_markdown_table_is_kept():
    from wechat_decrypt_tool.ai.citations import Ref, RefLedger, validate_answer

    ledger = RefLedger([Ref(ALPHA, "message_0:Msg_fake:1", "下周六搬家")])
    tag = ref(ALPHA, 1)
    escaped = tag.replace("|", "\\|")
    answer = validate_answer(f"| 谁 | 说了什么 |\n| --- | --- |\n| Alpha | 下周六搬家 {escaped} |", ledger)
    assert answer.dropped == 0
    assert tag in answer.text and escaped not in answer.text
    assert [c["id"] for c in answer.citations] == ["message_0:Msg_fake:1"]


def test_system_prompt_ends_with_hard_rules_and_turn_has_reminder():
    assert system_prompt().endswith(HARD_RULES)
    text = user_turn("问题", Scope([ScopeSession(ALPHA, "Alpha")]))
    assert text.startswith("问题") and "[[msg:" in text and ALPHA in text


def test_round_cap_forces_final_answer_without_tools():
    always_search = lambda call: step(calls=[("wechat_search_messages", {"query": "x"})]) if call["allow_tools"] else step(text="只能根据已有结果回答。")
    client = FakeClient([always_search] * 5)
    tools = FakeTools([SEARCH], search_results)
    events, emit = collect()

    result = run(run_agent(client=client, question="q", history=[], scope=Scope(), tools=tools, emit=emit,
                           config=AgentConfig(max_rounds=2)))

    assert result.status == "ok"
    assert result.rounds == 2
    assert len(tools.calls) == 2
    assert [c["allow_tools"] for c in client.calls] == [True, True, False]
    assert client.calls[2]["messages"][-1]["note"] == ROUND_CAP_NOTE
    assert result.answer == "只能根据已有结果回答。"


def test_tool_results_are_capped_per_round():
    long_text = "\n".join(f"line {i} {ref(ALPHA, i)}" for i in range(2000))
    client = FakeClient([step(calls=[("wechat_search_messages", {"query": "x"})]), step(text="ok")])
    tools = FakeTools([SEARCH], lambda name, args: ToolResult(text=long_text))
    run(run_agent(client=client, question="q", history=[], scope=Scope(), tools=tools, emit=lambda e: None,
                  config=AgentConfig(max_result_chars=3000, max_round_chars=3000)))
    content = client.calls[1]["messages"][-1]["results"][0].content
    assert len(content) < 3300
    assert "Result truncated" in content


def test_cancellation_stops_and_keeps_partial_text():
    cancel = asyncio.Event()

    def on_chunk(index):
        if index == 1:
            cancel.set()

    client = FakeClient([step(chunks=["第一段", "第二段", "第三段", "第四段"], delay=0.001)], on_chunk=on_chunk)
    events, emit = collect()
    result = run(run_agent(client=client, question="q", history=[], scope=Scope(), tools=FakeTools([], search_results),
                           emit=emit, cancel=cancel))
    assert result.status == "cancelled"
    assert result.answer == "第一段第二段"
    assert "第三段" not in "".join(e.get("delta", "") for e in events)


def test_cancel_before_tools_run_does_not_call_tools():
    cancel = asyncio.Event()
    cancel.set()
    tools = FakeTools([SEARCH], search_results)
    result = run(run_agent(client=FakeClient([step(calls=[("wechat_search_messages", {"query": "x"})])]), question="q",
                           history=[], scope=Scope(), tools=tools, emit=lambda e: None, cancel=cancel))
    assert result.status == "cancelled"
    assert tools.calls == []


def test_restricted_scope_is_enforced_in_code():
    scope = Scope([ScopeSession(ALPHA, "Alpha"), ScopeSession(BETA, "Beta")])
    client = FakeClient([
        step(calls=[
            ("wechat_search_messages", {"query": "搬家", "chat": GAMMA}),       # outside scope
            ("wechat_search_messages", {"query": "搬家"}),                          # ambiguous with 2 sessions
            ("wechat_search_messages", {"query": "搬家", "chat": BETA, "account": "other"}),
            ("wechat_list_moments", {}),                                           # not offered in scope
            ("wechat_stats", {"chats": [ALPHA, GAMMA]}),
        ]),
        step(text=f"Beta 群也在聊{ref(BETA, 3)}，Gamma 说{ref(GAMMA, 4)}"),
    ])
    tools = FakeTools([SEARCH, LIST_SESSIONS, MOMENTS, MULTI, SEND], search_results)
    events, emit = collect()

    result = run(run_agent(client=client, question="q", history=[], scope=scope, tools=tools, emit=emit))

    offered = client.calls[0]["tools"]
    assert set(offered) == {"wechat_search_messages", "wechat_stats"}  # no moments, no session list, no writes
    assert "account" not in offered["wechat_search_messages"]["properties"]
    # Only in-scope calls ran; the account override was dropped; list arg intersected.
    assert tools.calls == [
        ("wechat_search_messages", {"query": "搬家", "chat": BETA}),
        ("wechat_stats", {"chats": [ALPHA]}),
    ]
    results = client.calls[1]["messages"][-1]["results"]
    assert results[0].is_error and "outside" in results[0].content
    assert results[1].is_error and "one of" in results[1].content
    assert results[3].is_error and "Unknown or unavailable" in results[3].content
    # GAMMA was never returned by a tool in scope, so that citation is dropped.
    assert ref(GAMMA, 4) not in result.answer and ref(BETA, 3) in result.answer
    assert result.dropped_citations == 1


def test_single_session_scope_pins_argument_and_filters_results():
    scope = Scope([ScopeSession(ALPHA, "Alpha")])
    client = FakeClient([step(calls=[("wechat_search_messages", {"query": "地址"})]), step(text="没有找到。")])
    # A misbehaving tool that returns other conversations too.
    tools = FakeTools([SEARCH], lambda name, args: search_results(name, {}))
    run(run_agent(client=client, question="q", history=[], scope=scope, tools=tools, emit=lambda e: None))
    assert tools.calls == [("wechat_search_messages", {"query": "地址", "chat": ALPHA})]
    assert "chat" not in client.calls[0]["tools"]["wechat_search_messages"].get("required", [])
    content = client.calls[1]["messages"][-1]["results"][0].content
    assert ref(ALPHA, 1) in content and ref(BETA, 3) not in content and ref(GAMMA, 4) not in content


def test_known_refs_from_earlier_turns_stay_valid():
    from wechat_decrypt_tool.ai.citations import Ref

    client = FakeClient([step(text=f"上次提到的是这条{ref(ALPHA, 1)}")])
    result = run(run_agent(client=client, question="q", history=[{"role": "user", "text": "a"}, {"role": "assistant", "text": "b"}],
                           scope=Scope(), tools=FakeTools([], search_results), emit=lambda e: None,
                           known_refs=[Ref(ALPHA, "message_0:Msg_fake:1", "old")]))
    assert result.citations and result.dropped_citations == 0
    assert client.calls[0]["messages"][:2] == [{"role": "user", "text": "a"}, {"role": "assistant", "text": "b"}]


def test_provider_error_and_refusal_are_reported():
    from wechat_decrypt_tool.ai.llm import LLMError

    events, emit = collect()
    result = run(run_agent(client=FakeClient([LLMError("API Key 无效或没有权限（HTTP 401）")]), question="q", history=[],
                           scope=Scope(), tools=FakeTools([], search_results), emit=emit))
    assert result.status == "error" and "401" in result.error
    assert events[-1]["type"] == "error"

    result = run(run_agent(client=FakeClient([step(text="", stop="refusal")]), question="q", history=[], scope=Scope(),
                           tools=FakeTools([], search_results), emit=lambda e: None))
    assert result.status == "error" and "拒绝" in result.error


def test_validate_answer_numbers_in_order_and_dedupes():
    ledger = RefLedger()
    ledger.add_text(f"a {ref(ALPHA, 1)}\nb {ref(BETA, 3)}")
    validated = validate_answer(f"x{ref(BETA, 3)} y{ref(ALPHA, 1)} z{ref(BETA, 3)} w{ref(GAMMA, 9)}。", ledger)
    assert [c["index"] for c in validated.citations] == [1, 2]
    assert validated.citations[0]["session"] == BETA
    assert validated.dropped == 1
    assert ref(GAMMA, 9) not in validated.text


def test_tool_labels_are_derived_from_names():
    assert tool_label("wechat_search_messages") == "搜索聊天记录"
    assert tool_label("wechat_list_sessions") == "查看会话列表"
    assert tool_label("wechat_get_messages") == "读取聊天消息"
    assert tool_label("wechat_list_moments") == "查看朋友圈"
    assert tool_label("wechat_list_records") == "查看其他记录"  # the `wechat_` prefix must not match "chat"
    assert tool_label("wechat_overview") == "统计聊天数据"


def test_scope_accepts_display_names_and_checks_refs():
    scope = Scope([ScopeSession(ALPHA, "Alpha"), ScopeSession(BETA, "Beta 群")])
    client = FakeClient([
        step(calls=[
            ("wechat_search_messages", {"query": "x", "chat": "beta 群"}),          # display name -> username
            ("wechat_get_message_context", {"ref": ref(ALPHA, 1)}),                # in scope
            ("wechat_get_message_context", {"ref": ref(GAMMA, 4)}),                # outside scope
            ("wechat_get_message_context", {"ref": f"{GAMMA}|message_0:Msg_fake:4"}),
        ]),
        step(text="ok"),
    ])
    tools = FakeTools([SEARCH, CONTEXT], search_results)
    run(run_agent(client=client, question="q", history=[], scope=scope, tools=tools, emit=lambda e: None))
    assert tools.calls == [
        ("wechat_search_messages", {"query": "x", "chat": BETA}),
        ("wechat_get_message_context", {"ref": ref(ALPHA, 1)}),
    ]
    results = client.calls[1]["messages"][-1]["results"]
    assert results[2].is_error and results[3].is_error
    assert set(client.calls[0]["tools"]) == {"wechat_search_messages", "wechat_get_message_context"}


def test_snippet_for_tag_on_its_own_line_uses_line_above():
    ledger = RefLedger()
    ledger.add_text(f"[1] Some chat (group, username={BETA})\n  09:00 Someone: 周末聚餐地点定了\n  cite: {ref(BETA, 3)}")
    assert ledger.get(BETA, "message_0:Msg_fake:3").snippet == "09:00 Someone: 周末聚餐地点定了"


def test_invalid_tool_arguments_are_returned_to_the_model():
    from wechat_decrypt_tool.ai.llm import AssistantTurn, LLMEvent, ToolCall

    class BadArgsClient(FakeClient):
        async def stream_turn(self, **kwargs):
            if not self.calls:
                self.calls.append(kwargs)
                call = ToolCall("c1", "wechat_search_messages", {}, parse_error="bad json", raw_arguments='{"query": ')
                yield LLMEvent("turn", turn=AssistantTurn(text="", tool_calls=[call], stop_reason="tool_use"))
                return
            async for event in super().stream_turn(**kwargs):
                yield event

    client = BadArgsClient([step(text="done")])
    client.calls = []
    tools = FakeTools([SEARCH], search_results)
    result = run(run_agent(client=client, question="q", history=[], scope=Scope(), tools=tools, emit=lambda e: None))
    assert tools.calls == [] and result.status == "ok"
    assert "INVALID_JSON" in client.calls[1]["messages"][-1]["results"][0].content
