"""Fork: waiting for new messages (journal, long-poll core, agent tool). Synthetic data only."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.standalone_sync import journal
from wechat_decrypt_tool.standalone_sync.events import EventHub
from wechat_decrypt_tool.standalone_sync.waiter import wait_for_messages

ACCOUNT = "wxid_fixture"
FRIEND = "wxid_fixture_friend"
OTHER = "wxid_fixture_other"
OFFICIAL = "gh_fixture_news"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path))
    return tmp_path


def _event(username: str, start: int, count: int, *, table: str = "Msg_a", catch_up: bool = False) -> dict[str, Any]:
    return {"type": "messages", "account": ACCOUNT, "username": username, "database": "message_0.db", "table": table,
            "fromLocalId": start, "toLocalId": start + count, "count": count, "catchUp": catch_up}


async def _fetch(event: dict[str, Any], after: int) -> list[dict[str, Any]]:
    ids = range(int(event["fromLocalId"]) + 1, int(event["toLocalId"]) + 1)
    return [{"id": f"message_0:{event['table']}:{i}", "localId": i, "content": f"m{i}"} for i in ids if i > after]


def _wait(cursor: Optional[str], *, timeout: float = 2.0, limit: int = 100, usernames=None, hub=None, before=None):
    async def run():
        task = asyncio.create_task(wait_for_messages(
            account=ACCOUNT, usernames=usernames, include_official=False, cursor=cursor, timeout=timeout,
            limit=limit, fetch=_fetch, hub=hub,
        ))
        if before is not None:
            await asyncio.sleep(0.2)
            before()
        return await task

    return asyncio.run(run())


def _ids(result: dict[str, Any]) -> list[tuple[str, int]]:
    return [(m["username"], m["message"]["localId"]) for m in result["messages"]]


def test_returns_on_event_and_times_out_empty(data_dir) -> None:
    hub = EventHub()
    journal.append(ACCOUNT, [_event(FRIEND, 0, 3)])  # history before the first call is not returned

    def arrive():
        event = _event(FRIEND, 3, 2)
        journal.append(ACCOUNT, [event])
        hub.publish(event)

    started = time.monotonic()
    first = _wait(None, hub=hub, before=arrive)
    assert _ids(first) == [(FRIEND, 4), (FRIEND, 5)] and not first["timedOut"]
    assert time.monotonic() - started < 1.5  # woken by the in-process event, not by the timeout

    started = time.monotonic()
    empty = _wait(first["cursor"], timeout=0.4)
    assert empty["messages"] == [] and empty["timedOut"] and 0.35 < time.monotonic() - started < 1.5
    assert empty["cursor"] == first["cursor"]


def test_cursor_continues_without_gaps_or_repeats(data_dir) -> None:
    start = _wait(None, timeout=0.1)  # a follower: no hub, journal polling only
    journal.append(ACCOUNT, [
        _event(FRIEND, 0, 2),
        _event(OFFICIAL, 0, 5),  # official accounts are skipped by default
        _event(OTHER, 0, 1, catch_up=True),  # startup catch-up is not "new"
        _event(OTHER, 1, 3, table="Msg_b"),
    ])
    seen: list[tuple[str, int]] = []
    cursor = start["cursor"]
    for _ in range(5):
        page = _wait(cursor, timeout=0.3, limit=3)
        seen += _ids(page)
        cursor = page["cursor"]
        if page["timedOut"]:
            break
    assert seen == [(FRIEND, 1), (FRIEND, 2), (OTHER, 2), (OTHER, 3), (OTHER, 4)]

    only_friend = _wait(start["cursor"], timeout=0.3, usernames={FRIEND})
    assert _ids(only_friend) == [(FRIEND, 1), (FRIEND, 2)]


def test_cursor_from_another_journal_restarts_from_now(data_dir) -> None:
    journal.append(ACCOUNT, [_event(FRIEND, 0, 2)])
    result = _wait("deadbeef0000:1:0", timeout=0.2)
    assert result["cursorReset"] and result["messages"] == []


def test_tool_renders_citations_and_returns_cursor(data_dir) -> None:
    from wechat_decrypt_tool.agent_api.registry import MESSAGE_REF_RE, ToolContext, call_tool
    from wechat_decrypt_tool.agent_api.tools import realtime  # noqa: F401  (registers the tool)

    calls: list[tuple[str, dict]] = []

    class FakeApi:
        async def get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
            calls.append((path, dict(params or {})))
            if path == "/api/chat/contacts/profile":
                return {"found": True, "contact": {"username": FRIEND, "displayName": "Friend Fixture"}}
            assert path == "/api/standalone-sync/messages/wait"
            return {
                "status": "success", "cursor": "e:9:0", "timedOut": False, "cursorReset": False, "journal": True,
                "messages": [{"username": FRIEND, "message": {
                    "id": "message_0:Msg_a:7", "localId": 7, "createTime": 1800000000, "renderType": "text",
                    "content": "hello fixture", "senderDisplayName": "Friend Fixture",
                }}],
            }

    result = asyncio.run(call_tool(
        "wechat_wait_for_messages", {"chats": [FRIEND], "timeout_seconds": 5}, ToolContext(api=FakeApi(), caller="task")
    ))
    assert not result.is_error, result.text
    assert MESSAGE_REF_RE.search(result.text).group(0) == f"[[msg:{FRIEND}|message_0:Msg_a:7]]"
    assert "hello fixture" in result.text and 'cursor="e:9:0"' in result.text
    assert result.structured["count"] == 1 and result.structured["cursor"] == "e:9:0"
    wait_call = next(params for path, params in calls if path.endswith("/wait"))
    assert wait_call["usernames"] == FRIEND and wait_call["timeout"] == 5
