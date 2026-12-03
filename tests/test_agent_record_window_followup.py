"""Follow-ups to the record-window change before review (after 72b213e).

1. The private row fingerprint (`_forkRow`) never leaves in a page response: chat messages, around, both
   server-id resolvers, search, favorites' `originalMessage`.
2. The local-edits store's readers wait out a short write lock (SQLite busy timeout `store.READ_BUSY_TIMEOUT`):
   a page read while a local edit is being saved succeeds; a lock held past the wait releases nothing.

Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fourth_review import CHAT, ITEM2, World, history_message, world  # noqa: F401
from test_agent_record_window_review2 import LINK, RECORD, SECRET_MARK, _anchor, _hide, _server_id, _split, _try


def _get(world: World, path: str, params: dict):
    return asyncio.run(world.api.get(path, params))


# --------------------------------------------------------------------------- 1. private fields


def test_no_page_response_carries_the_row_fingerprint(world):
    history = world.add(history_message(RECORD))
    link = world.add(LINK)
    world.add("wxid_alice:\nfindable fixture words", local_type=1)
    hidden = world.add(history_message(RECORD))
    _hide(world, hidden)
    chat, mid = _split(history)
    responses = [
        _get(world, "/api/chat/messages", {"username": chat, "limit": 50, "order": "desc"}),
        _get(world, "/api/chat/messages", {"username": chat, "limit": 50, "order": "asc", "render_types": "chatHistory"}),
        _get(world, "/api/chat/messages/around", {"username": chat, "anchor_id": mid, "before": 5, "after": 5}),
        _get(world, "/api/chat/messages/around", {"username": chat, "anchor_id": _split(hidden)[1], "before": 5, "after": 5}),
        _get(world, "/api/chat/chat_history/resolve", {"server_id": _server_id(world, history)}),
        _get(world, "/api/chat/appmsg/resolve", {"server_id": _server_id(world, link)}),
        _try(world, "/api/chat/search", {"q": "findable", "username": chat}),
    ]
    for response in responses:
        text = str(response) if isinstance(response, InternalApiError) else json.dumps(response, ensure_ascii=False)
        assert "_forkRow" not in text, text[:300]
    assert any(m.get("renderType") == "chatHistory" for m in responses[0]["messages"])  # not vacuous


def test_favorites_original_message_carries_no_row_fingerprint(monkeypatch, tmp_path):
    """Favorites build `originalMessage` with the chat builder; the fingerprint is dropped at its last step."""

    import threading as _threading
    from types import SimpleNamespace

    from wechat_decrypt_tool.routers import favorites as favorites_router
    from test_favorites_original_message_direction import _msg_row

    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path / "data"))
    account_dir = tmp_path / "wxid_me_ab12"
    storage_dir = account_dir / "db_storage"
    (storage_dir / "message").mkdir(parents=True)
    (storage_dir / "message" / "message_0.db").write_bytes(b"")
    realtime = SimpleNamespace(lock=_threading.Lock(), handle=object(), db_storage_dir=str(storage_dir), native_wxid="wxid_me_ab12")

    def fake_exec_query(handle, *, kind, path, sql):
        if "sqlite_master" in sql:
            return [{"name": "MsgTable"}]
        return [_msg_row(101, 5, sender_username="friend_user", __my_rowid=5)]

    monkeypatch.setattr(favorites_router, "WCDB_REALTIME", SimpleNamespace(ensure_connected=lambda account_dir: realtime))
    monkeypatch.setattr(favorites_router, "_wcdb_exec_query", fake_exec_query)
    monkeypatch.setattr(favorites_router, "_resolve_msg_table_name_by_map", lambda table_map, conversation: "MsgTable")
    items = [{"conversationUsername": "friend_user", "sourceId": 101}]
    favorites_router._attach_original_messages(ctx=SimpleNamespace(account_dir=account_dir), items=items, base_url="http://127.0.0.1:1")
    original = items[0].get("originalMessage")
    assert original is not None and original.get("content") == "hello"  # the real postprocess ran
    assert "_forkRow" not in original


# --------------------------------------------------------------------------- 2. a short write lock is waited out


class _Writer:
    """Holds an exclusive lock on the local-edits store for `seconds`, as a save in progress would."""

    def __init__(self, world: World, seconds: float):
        self.path = world.acct.dir / "local_edits.db"
        self.seconds = seconds
        self.locked = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self) -> None:
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.execute("BEGIN EXCLUSIVE")
        self.locked.set()
        time.sleep(self.seconds)
        conn.execute("ROLLBACK")
        conn.close()

    def __enter__(self):
        self.thread.start()
        assert self.locked.wait(5)
        return self

    def __exit__(self, *exc):
        self.thread.join(10)


def test_a_page_read_during_a_short_save_waits_and_succeeds(world):
    from wechat_decrypt_tool.local_edits import store

    assert store.READ_BUSY_TIMEOUT >= 1
    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    with _Writer(world, 0.5):
        started = time.monotonic()
        anchor = _anchor(world, ref)
        waited = time.monotonic() - started
    assert not isinstance(anchor, InternalApiError), str(anchor)
    assert anchor["renderType"] == "localHidden" and SECRET_MARK not in json.dumps(anchor) and waited >= 0.3


def test_a_lock_held_past_the_wait_releases_nothing(world, monkeypatch):
    from wechat_decrypt_tool.local_edits import store

    history = world.add(history_message(RECORD))
    link = world.add(LINK)
    ids = {"history": _server_id(world, history), "link": _server_id(world, link)}
    _hide(world, history)
    _hide(world, link)
    monkeypatch.setattr(store, "READ_BUSY_TIMEOUT", 0.2)
    with _Writer(world, 2.0):
        anchor = _anchor(world, history)
        nested = _try(world, "/api/chat/chat_history/resolve", {"server_id": ids["history"]})
        card = _try(world, "/api/chat/appmsg/resolve", {"server_id": ids["link"]})
    assert isinstance(anchor, InternalApiError) and "503" in str(anchor), str(anchor)[:200]
    assert isinstance(nested, InternalApiError) and isinstance(card, InternalApiError)
    for result in (anchor, nested, card):
        assert SECRET_MARK not in str(result)
