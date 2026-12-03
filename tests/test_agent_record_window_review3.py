"""Regressions for the third review of the record-window change (after 729cdf4): visibility that cannot be
decided never releases content.

1. Keyword search never returns the index's hits unless the hidden-message filter finished: an unreadable
   local-edits store is an error (503) for the search route and `wechat_search_messages`, not the raw hits.
2. A local-edits store entry that exists but is not a usable file (a directory, a dangling link) is
   unreadable, not absent.
3. Every other entry into the overlay fails closed the same way (systematic check): the message list, the
   context window, the session list, a local message's anchor, semantic-search lines, exports.

Real routes and tools over a synthetic message database with a built keyword index. The tests marked "first
run on 729cdf4" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fourth_review import CHAT, NOW, World, history_message, world  # noqa: F401
from test_agent_record_window_review2 import (LINK, RECORD, SECRET_MARK, _anchor, _hide, _server_id, _split, _try,
                                              _unreadable_store)

TOKEN = "zebrafindable"


def _search(world: World):
    return _try(world, "/api/chat/search", {"q": TOKEN, "username": CHAT, "limit": 50})


def _indexed_world(world: World) -> tuple[str, str]:
    """One hidden and one visible message with the same word, and a built keyword index."""

    from wechat_decrypt_tool.chat_search_index import _build_worker

    hidden = world.add(f"wxid_alice:\n{SECRET_MARK} {TOKEN} one", local_type=1)
    visible = world.add(f"wxid_alice:\nvisible {TOKEN} two", local_type=1)
    _build_worker(world.acct.dir, True)
    _hide(world, hidden)
    return hidden, visible


def _no_secret(value) -> bool:
    return SECRET_MARK not in (str(value) if isinstance(value, InternalApiError) else json.dumps(value, ensure_ascii=False))


# --------------------------------------------------------------------------- 1. keyword search (first run on 729cdf4)


def test_search_drops_the_hidden_hit_when_the_store_is_readable(world):
    hidden, visible = _indexed_world(world)
    found = _search(world)
    assert not isinstance(found, InternalApiError), str(found)
    ids = [h["id"] for h in found["hits"]]
    assert _split(visible)[1] in ids and _split(hidden)[1] not in ids and _no_secret(found)  # not vacuous


@pytest.mark.parametrize("error", ["locked", "damaged"])
def test_search_returns_no_index_hits_when_visibility_cannot_be_read(world, monkeypatch, error):
    import sqlite3

    _indexed_world(world)
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked") if error == "locked"
                      else sqlite3.DatabaseError("file is not a database"))
    found = _search(world)
    assert isinstance(found, InternalApiError) and "503" in str(found) and _no_secret(found), str(found)[:300]
    result = world.call("wechat_search_messages", {"query": TOKEN})
    assert result.is_error and SECRET_MARK not in result.text + json.dumps(result.structured or {}), result.text[:300]


def test_hits_of_a_search_that_did_not_succeed_are_filtered_too(world):
    """A response that carries hits under another status still goes through the hidden filter."""

    from wechat_decrypt_tool.local_edits.overlay import overlay_search

    hidden, visible = _indexed_world(world)
    response = {"status": "index_building", "hits": [{"id": _split(hidden)[1], "username": CHAT, "content": SECRET_MARK},
                                                    {"id": _split(visible)[1], "username": CHAT, "content": "visible"}]}
    out = overlay_search(world.acct.dir, response, q="", username=CHAT, sender=None, session_type=None, start_time=None,
                         end_time=None, render_types=None, offset=0)
    assert [h["id"] for h in out["hits"]] == [_split(visible)[1]]


# --------------------------------------------------------------------------- 2. an unusable store entry (first run on 729cdf4)


@pytest.mark.parametrize("entry", ["directory", "dangling link"])
def test_an_unusable_store_entry_is_unreadable_not_absent(world, entry):
    ref = world.add(history_message(RECORD))
    link = world.add(LINK)
    store = world.acct.dir / "local_edits.db"
    if entry == "directory":
        store.mkdir()
    else:
        os.symlink(world.acct.dir / "missing-local-edits.db", store)
    anchor = _anchor(world, ref)
    assert isinstance(anchor, InternalApiError) and "503" in str(anchor) and _no_secret(anchor), str(anchor)[:200]
    for path, sid in (("/api/chat/chat_history/resolve", _server_id(world, ref)), ("/api/chat/appmsg/resolve", _server_id(world, link))):
        result = _try(world, path, {"server_id": sid})
        assert isinstance(result, InternalApiError) and _no_secret(result), (path, str(result)[:200])
    listed = _try(world, "/api/chat/messages", {"username": CHAT, "limit": 20, "order": "desc"})
    assert isinstance(listed, InternalApiError) and "503" in str(listed)


# --------------------------------------------------------------------------- 3. every overlay entry fails closed


def test_every_route_entry_releases_nothing_when_the_store_cannot_be_read(world, monkeypatch):
    import sqlite3

    from wechat_decrypt_tool.local_edits.service import add_message

    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    chat, _mid = _split(ref)
    added = add_message(world.acct.dir, username=chat, content="a local note to self", create_time=NOW - 1800, is_sent=True)
    local_id = f"local:{added['op']['id']}"
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    for path, params in (
        ("/api/chat/messages", {"username": chat, "limit": 20, "order": "desc"}),
        ("/api/chat/messages", {"username": chat, "limit": 20, "order": "asc", "render_types": "chatHistory"}),
        ("/api/chat/messages/around", {"username": chat, "anchor_id": _mid, "before": 3, "after": 3}),
        ("/api/chat/messages/around", {"username": chat, "anchor_id": local_id, "before": 3, "after": 3}),
    ):
        result = _try(world, path, params)
        assert isinstance(result, InternalApiError) and "503" in str(result) and _no_secret(result), (path, params, str(result)[:200])
    for name, args in (("wechat_get_messages", {"chat": CHAT}), ("wechat_get_message_context", {"ref": ref})):
        tool = world.call(name, args)
        assert tool.is_error and SECRET_MARK not in tool.text, (name, tool.text[:200])
    # /api/chat/sessions: its last step (the synthetic session database lacks columns the route needs, so the
    # preview step is called as the route calls it)
    from wechat_decrypt_tool.local_edits import StoreUnreadable, overlay_session_previews

    with pytest.raises(StoreUnreadable):
        overlay_session_previews(world.acct.dir, [{"username": chat, "lastMessage": "x"}])


def test_semantic_search_lines_fail_closed(world, monkeypatch):
    import sqlite3

    from wechat_decrypt_tool.local_edits import StoreUnreadable, chunk_line_filter

    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    chat, mid = _split(ref)
    keep = chunk_line_filter(world.acct.dir)
    assert keep(chat, [mid, "message_0:x:1"], [f"Alice: {SECRET_MARK}"]) == ([], [])  # ids and lines cannot be paired
    assert keep(chat, [mid], [f"Alice: {SECRET_MARK}"]) == ([], [])
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    with pytest.raises(StoreUnreadable):
        chunk_line_filter(world.acct.dir)(chat, [mid], [f"Alice: {SECRET_MARK}"])


def test_exports_fail_closed(world, monkeypatch):
    import sqlite3

    from wechat_decrypt_tool import chat_export_service as ces
    from wechat_decrypt_tool.local_edits import StoreUnreadable

    ref = world.add(f"wxid_alice:\n{SECRET_MARK} exported?", local_type=1)
    _hide(world, ref)
    rows = list(ces._iter_rows_for_conversation(account_dir=world.acct.dir, conv_username=CHAT, start_time=None, end_time=None))
    assert rows and all(SECRET_MARK not in str(getattr(r, "raw_text", "")) for r in rows)
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    with pytest.raises(StoreUnreadable):
        list(ces._iter_rows_for_conversation(account_dir=world.acct.dir, conv_username=CHAT, start_time=None, end_time=None))
