"""Hidden messages and every agent tool that can return message content (after a11e179).

1. `wechat_wait_for_messages` (/api/standalone-sync/messages/wait) fetches through the message list route, so
   new messages pass the same hidden/edit overlay; an unreadable store fails the call.
2. Record lists that carry a hideable chat message's content filter it: /api/general/revokes (`wechat_list_records`
   revoked: a batch-revoke candidate's message, an actual revoke's stored content), official-account messages,
   insights call and revoke lists; favorites' `originalMessage`.
3. Every MCP tool that returns message text has a "a hidden synthetic message does not appear" check.

The tests marked "first run on a11e179" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fourth_review import CHAT, NOW, World, history_message, world  # noqa: F401
from test_agent_record_window_review2 import SECRET_MARK, _hide, _split, _unreadable_store
from test_insights_fixture import table_name


def _mount(world: World, *routers) -> None:
    for router in routers:
        world.api._app.include_router(router)


def _text(result) -> str:
    return result.text + json.dumps(result.structured or {}, ensure_ascii=False)


def _insert_hide(account_dir, *, username: str, db_stem: str, table: str, local_id: int, server_id: int = 0) -> None:
    from wechat_decrypt_tool.local_edits.store import insert_op

    insert_op(account_dir, kind="hide", username=username, message_id=f"{db_stem}:{table}:{local_id}", db_stem=db_stem,
              table_name=table, local_id=local_id, server_id=server_id, create_time=NOW, local_type=1, row_hash="x",
              content_hash="x", before={"row": {}}, payload={})


# --------------------------------------------------------------------------- 1. waiting for new messages


def _wait_world(world: World):
    from wechat_decrypt_tool.routers.standalone_sync import router
    from wechat_decrypt_tool.standalone_sync import journal

    _mount(world, router)
    start = world.call("wechat_wait_for_messages", {"timeout_seconds": 1})
    cursor = start.structured["cursor"]
    refs = [world.add(f"wxid_alice:\n{text}", local_type=1) for text in (f"{SECRET_MARK} hidden later", "plain one", "edited later")]
    ids = [int(r.rsplit(":", 1)[1].rstrip("]")) for r in refs]
    journal.append(world.acct.dir.name, [{"type": "messages", "username": CHAT, "database": "message_0.db", "table": table_name(CHAT),
                                         "fromLocalId": ids[0] - 1, "toLocalId": ids[-1], "count": 3}])
    return cursor, refs


def test_wait_returns_new_messages_without_the_hidden_one_and_with_edits_applied(world):
    from wechat_decrypt_tool.local_edits.service import edit_message

    cursor, refs = _wait_world(world)
    _hide(world, refs[0])
    chat, mid = _split(refs[2])
    edit_message(world.acct.dir, username=chat, message_id=mid, content="what the owner rewrote")
    result = world.call("wechat_wait_for_messages", {"cursor": cursor, "timeout_seconds": 2})
    text = _text(result)
    assert result.structured["count"] == 2 and "plain one" in text and "what the owner rewrote" in text, text[-400:]
    assert SECRET_MARK not in text and "edited later" not in text  # neither the hidden message nor the replaced text


def test_wait_fails_when_the_store_cannot_be_read(world, monkeypatch):
    cursor, refs = _wait_world(world)
    _hide(world, refs[0])
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    result = world.call("wechat_wait_for_messages", {"cursor": cursor, "timeout_seconds": 2})
    assert result.is_error and SECRET_MARK not in result.text and "plain one" not in result.text, result.text[:300]


def test_wait_without_hidden_messages_is_unchanged(world):
    cursor, _refs = _wait_world(world)
    result = world.call("wechat_wait_for_messages", {"cursor": cursor, "timeout_seconds": 2})
    assert result.structured["count"] == 3 and SECRET_MARK in result.text


# --------------------------------------------------------------------------- 2. record lists (first run on a11e179)


def _general_db(world: World, rows_batch, rows_actual) -> None:
    conn = sqlite3.connect(world.acct.dir / "general.db")
    conn.execute("CREATE TABLE revokebatchmessage(local_id INTEGER, batch_id INTEGER, msg_unique_id TEXT, session_name TEXT, "
                 "msg_local_id INTEGER, msg_create_time INTEGER)")
    conn.execute("CREATE TABLE revokemessage(to_user_name TEXT, svr_id INTEGER, message_type INTEGER, revoke_time INTEGER, "
                 "content TEXT, at_user_list TEXT)")
    conn.executemany("INSERT INTO revokebatchmessage VALUES (?, ?, ?, ?, ?, ?)", rows_batch)
    conn.executemany("INSERT INTO revokemessage VALUES (?, ?, ?, ?, ?, ?)", rows_actual)
    conn.commit()
    conn.close()


def _server_id(world: World, ref: str) -> int:
    chat, mid = _split(ref)
    return int(asyncio.run(world.api.get("/api/chat/messages/raw", {"username": chat, "message_id": mid}))["row"]["server_id"])


def test_revoke_records_of_a_hidden_message_are_not_listed(world):
    from wechat_decrypt_tool.routers.general import router

    _mount(world, router)
    hidden = world.add(f"wxid_alice:\n{SECRET_MARK} batch candidate", local_type=1)
    visible = world.add("wxid_alice:\na visible candidate", local_type=1)
    gone = world.add(f"wxid_alice:\n{SECRET_MARK} revoked later", local_type=1)
    lid = lambda ref: int(ref.rsplit(":", 1)[1].rstrip("]"))  # noqa: E731
    _general_db(world, [(1, 1, "u1", CHAT, lid(hidden), NOW), (2, 1, "u2", CHAT, lid(visible), NOW)],
                [(CHAT, _server_id(world, gone), 1, NOW, f"{SECRET_MARK} the revoked text", ""), (CHAT, 999999, 1, NOW, "another revoke", "")])
    _hide(world, hidden)
    _hide(world, gone)
    listed = asyncio.run(world.api.get("/api/general/revokes", {"limit": 50}))
    assert SECRET_MARK not in json.dumps(listed, ensure_ascii=False) and listed["total"] == 2, json.dumps(listed)[:400]
    assert any("a visible candidate" in json.dumps(i, ensure_ascii=False) for i in listed["items"])  # not vacuous
    tool = world.call("wechat_list_records", {"kind": "revoked"})
    assert not tool.is_error and SECRET_MARK not in _text(tool) and "a visible candidate" in tool.text, tool.text[-300:]


def test_official_account_messages_of_a_hidden_row_are_not_listed(world, monkeypatch):
    from wechat_decrypt_tool.routers.biz import router

    _mount(world, router)
    gh = "gh_fixture_news"
    table = "Msg_" + hashlib.md5(gh.encode()).hexdigest()
    conn = sqlite3.connect(world.acct.dir / "biz_message_0.db")
    conn.execute(f"CREATE TABLE {table}(local_id INTEGER PRIMARY KEY, server_id INTEGER, local_type INTEGER, create_time INTEGER, message_content TEXT)")
    for local_id, title in ((1, f"{SECRET_MARK} article"), (2, "a visible article")):
        xml = f"<msg><appmsg><title>{title}</title><des>d</des><url>https://x.test/{local_id}</url></appmsg></msg>"
        conn.execute(f"INSERT INTO {table} VALUES (?, ?, 49, ?, ?)", (local_id, 7000 + local_id, NOW - local_id, xml))
    conn.commit()
    conn.close()
    _insert_hide(world.acct.dir, username=gh, db_stem="biz_message_0", table=table, local_id=1)
    listed = asyncio.run(world.api.get("/api/biz/messages", {"username": gh}))
    titles = [m["title"] for m in listed["data"]]
    assert titles == ["a visible article"], titles
    tool = world.call("wechat_get_official_account_messages", {"official_account": gh})
    assert not tool.is_error and "a visible article" in tool.text and SECRET_MARK not in _text(tool), tool.text[-300:]
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    failed = asyncio.run(_safe(world.api.get("/api/biz/messages", {"username": gh})))
    assert isinstance(failed, InternalApiError) and "503" in str(failed) and SECRET_MARK not in str(failed)


def test_insights_call_and_revoke_lists_drop_hidden_messages(world, monkeypatch):
    from wechat_decrypt_tool.routers import insights as insights_router

    _mount(world, insights_router.router)
    hidden_id = f"message_0:{table_name(CHAT)}:4242"
    _insert_hide(world.acct.dir, username=CHAT, db_stem="message_0", table=table_name(CHAT), local_id=4242)
    item = lambda mid, n: {"username": CHAT, "name": n, "messageId": mid, "ts": NOW, "direction": "out", "media": "voice",  # noqa: E731
                           "status": "answered", "durationSeconds": 61, "byMe": True, "actor": ""}
    data = lambda: {"total": 2, "summary": {"calls": 2, "revokes": 2, "topContacts": []},  # noqa: E731
                    "items": [item(hidden_id, f"{SECRET_MARK}-CALL"), item(f"message_0:{table_name(CHAT)}:1", "visible")]}
    monkeypatch.setattr(insights_router, "_open", lambda account_dir: sqlite3.connect(":memory:"))
    monkeypatch.setattr(insights_router.store, "get_meta", lambda conn: {})
    monkeypatch.setattr(insights_router, "_calls", lambda *a, **k: data())
    monkeypatch.setattr(insights_router, "_revokes", lambda *a, **k: data())
    for path, tool in (("/api/insights/calls", "wechat_list_calls"), ("/api/insights/revokes", "wechat_list_revokes")):
        listed = asyncio.run(world.api.get(path, {}))
        assert [i["messageId"] for i in listed["items"]] == [f"message_0:{table_name(CHAT)}:1"], path
        result = world.call(tool, {})
        assert not result.is_error and SECRET_MARK not in _text(result), (tool, result.text[-300:])
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    failed = asyncio.run(_safe(world.api.get("/api/insights/calls", {})))
    assert isinstance(failed, InternalApiError) and "503" in str(failed)


async def _safe(awaitable):
    try:
        return await awaitable
    except InternalApiError as exc:
        return exc


def test_favorites_original_message_is_never_a_hidden_message(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace

    from test_favorites_original_message_direction import _msg_row
    from wechat_decrypt_tool.routers import favorites as favorites_router

    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path / "data"))
    account_dir = tmp_path / "wxid_me_ab12"
    storage_dir = account_dir / "db_storage"
    (storage_dir / "message").mkdir(parents=True)
    (storage_dir / "message" / "message_0.db").write_bytes(b"")
    realtime = SimpleNamespace(lock=threading.Lock(), handle=object(), db_storage_dir=str(storage_dir), native_wxid="wxid_me_ab12")

    def fake_exec_query(handle, *, kind, path, sql):
        if "sqlite_master" in sql:
            return [{"name": "MsgTable"}]
        return [_msg_row(101, 7, sender_username="friend_user", __my_rowid=5, message_content=f"{SECRET_MARK} favorited"),
                _msg_row(102, 7, sender_username="friend_user", __my_rowid=5, message_content="still visible")]

    monkeypatch.setattr(favorites_router, "WCDB_REALTIME", SimpleNamespace(ensure_connected=lambda account_dir: realtime))
    monkeypatch.setattr(favorites_router, "_wcdb_exec_query", fake_exec_query)
    monkeypatch.setattr(favorites_router, "_resolve_msg_table_name_by_map", lambda table_map, conversation: "MsgTable")
    from wechat_decrypt_tool.local_edits.store import insert_op

    row = _msg_row(101, 7, message_content=f"{SECRET_MARK} favorited")
    before = {"row": {k: {"t": "integer" if isinstance(v, int) else "text" if isinstance(v, str) else "null", "v": v}
                      for k, v in row.items()}}
    insert_op(account_dir, kind="hide", username="friend_user", message_id="message_0:MsgTable:101", db_stem="message_0",
              table_name="MsgTable", local_id=101, server_id=101, create_time=row["create_time"], local_type=1, row_hash="x",
              content_hash="x", before=before, payload={})
    items = [{"conversationUsername": "friend_user", "sourceId": 101}, {"conversationUsername": "friend_user", "sourceId": 102}]
    favorites_router._attach_original_messages(ctx=SimpleNamespace(account_dir=account_dir), items=items, base_url="http://127.0.0.1:1")
    assert items[0].get("originalMessage") is None and SECRET_MARK not in json.dumps(items, ensure_ascii=False)
    assert items[1]["originalMessage"]["content"] == "still visible"


# --------------------------------------------------------------------------- 3. every content tool


def test_message_tools_never_show_a_hidden_message(world):
    before = world.add("wxid_alice:\nthe line before", local_type=1)
    hidden = world.add(f"wxid_alice:\n{SECRET_MARK} hidden line", local_type=1)
    world.add("wxid_alice:\nthe line after", local_type=1)
    _hide(world, hidden)
    for name, args in (("wechat_get_messages", {"chat": CHAT}), ("wechat_get_messages", {"chat": CHAT, "since": "2026-11-20"}),
                       ("wechat_get_message_context", {"ref": before, "after": 5})):
        result = world.call(name, args)
        assert not result.is_error and "the line after" in result.text and SECRET_MARK not in _text(result), (name, result.text[-300:])
    refused = world.call("wechat_get_message", {"ref": hidden})
    assert refused.is_error and SECRET_MARK not in refused.text


def test_search_tool_never_shows_a_hidden_message(world):
    from test_agent_record_window_review3 import TOKEN, _indexed_world

    _indexed_world(world)
    result = world.call("wechat_search_messages", {"query": TOKEN})
    assert not result.is_error and "visible" in result.text and SECRET_MARK not in _text(result), result.text[-300:]


def test_export_tools_never_write_a_hidden_message(world):
    from wechat_decrypt_tool.agent_api.registry import ToolContext
    from wechat_decrypt_tool.agent_api.resolve import Chat
    from wechat_decrypt_tool.agent_api.tools import actions

    world.add("wxid_alice:\nexported visible line", local_type=1)
    hidden = world.add(f"wxid_alice:\n{SECRET_MARK} not exported", local_type=1)
    _hide(world, hidden)
    for fmt in ("txt", "jsonl"):
        export_id = f"{'ab' if fmt == 'txt' else 'cd'}" * 8
        task_dir = actions.export_root() / export_id
        task_dir.mkdir(parents=True)
        manifest = {"version": 1, "exportId": export_id, "status": "running", "format": fmt, "createdAt": NOW, "since": None,
                    "until": None, "chats": [], "files": [], "progress": {"done": 0, "total": 1}}
        chat = Chat(username=CHAT, name="team", kind="group")
        asyncio.run(actions._run_export(ToolContext(api=world.api, caller="mcp"), None, task_dir, manifest, [chat], None, None))
        assert manifest["status"] == "done", manifest
        read = world.call("wechat_read_export_file", {"export_id": export_id, "file": manifest["files"][0]["name"]})
        assert "exported visible line" in read.text and SECRET_MARK not in _text(read), read.text[-300:]


def test_semantic_search_route_and_tool_never_show_a_hidden_line(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_semantic_search_api import app as _app_fixture  # noqa: F401
    from wechat_decrypt_tool.agent_api.internal_api import InternalApi
    from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool
    from wechat_decrypt_tool.routers.local_edits import install_store_error_handler

    application = _app_fixture.__wrapped__(tmp_path, monkeypatch)
    install_store_error_handler(application)
    _insert_hide(tmp_path, username="alice", db_stem="message_0", table="Msg_alice", local_id=3)
    body = TestClient(application).get("/api/semantic-search/query", params={"q": "搬家公司", "mode": "semantic", "k": 3}).json()
    text = json.dumps(body, ensure_ascii=False)
    assert "叫了搬家公司" not in text and "下周六我要搬家" in text, text[:400]  # the hidden line goes, its neighbours stay
    result = asyncio.run(call_tool("wechat_semantic_search", {"query": "搬家公司", "mode": "semantic"},
                                   ToolContext(api=InternalApi(application), caller="mcp")))
    assert "叫了搬家公司" not in _text(result) and "下周六我要搬家" in result.text, result.text[-300:]
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    failed = TestClient(application).get("/api/semantic-search/query", params={"q": "搬家公司", "mode": "semantic", "k": 3})
    assert failed.status_code == 503 and "搬家" not in failed.text
