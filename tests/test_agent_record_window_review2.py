"""Regressions for the second review of the record-window change (after 52b051a): a hide is decided for the very
row a route returns.

1. The row a route read is what the decision is about: the live sync can replace the message database file
   (os.replace) or a row can be rewritten between the route's read and the visibility check; the hidden
   content the route read is still never returned (nested-history and app-message resolvers, /around, the
   message list, and the agent tools that read through them).
2. A local-edits store that exists but cannot be read (locked, damaged) releases nothing; no store, or a store
   without its table yet, means nothing is hidden.
3. A row WeChat genuinely replaced before the route read it (the old hide no longer applies to it) is shown.

Real routes over a synthetic message database. The tests marked "first run on 52b051a" failed there.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sqlite3

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fourth_review import CHAT, ITEM2, World, _put_secret_everywhere, history_message, world  # noqa: F401
from test_insights_fixture import table_name

SECRET_MARK = "HIDDEN-SECRET"
RECORD = ('<recordinfo><datalist count="2"><dataitem datatype="1"><sourcename>Alice</sourcename>'
          f'<datadesc>{SECRET_MARK}-RECORD</datadesc></dataitem>{ITEM2}</datalist></recordinfo>')
NEW_RECORD = ('<recordinfo><datalist><dataitem datatype="1"><sourcename>Carol</sourcename>'
              '<datadesc>what WeChat stores there now</datadesc></dataitem></datalist></recordinfo>')
LINK = (f'wxid_alice:\n<msg><appmsg><title>{SECRET_MARK}-TITLE</title><des>{SECRET_MARK}-DES</des><type>5</type>'
        f'<url>https://x.test/{SECRET_MARK}</url></appmsg></msg>')
NEW_LINK = '<msg><appmsg><title>a later link</title><type>5</type><url>https://x.test/later</url></appmsg></msg>'


def _split(ref: str) -> tuple[str, str]:
    chat, mid = ref[6:-2].split("|", 1)
    return chat, mid


def _local_id(ref: str) -> int:
    return int(ref.rsplit(":", 1)[1].rstrip("]"))


def _get(world: World, path: str, params: dict):
    return asyncio.run(world.api.get(path, params))


def _try(world: World, path: str, params: dict):
    try:
        return _get(world, path, params)
    except InternalApiError as exc:
        return exc


def _server_id(world: World, ref: str) -> int:
    chat, mid = _split(ref)
    return int(_get(world, "/api/chat/messages/raw", {"username": chat, "message_id": mid})["row"]["server_id"])


def _hide(world: World, ref: str) -> None:
    from wechat_decrypt_tool.local_edits.service import hide_message

    chat, mid = _split(ref)
    hide_message(world.acct.dir, username=chat, message_id=mid)


def _rewrite(world: World, ref: str, content: str, *, how: str) -> None:
    """Change the stored row the way the sync can: rewrite it in place, or replace the whole file (os.replace)."""

    db = world.acct.dir / "message_0.db"
    target = db if how == "in place" else db.with_name("message_0.db.next")
    if how != "in place":
        shutil.copyfile(db, target)
    conn = sqlite3.connect(target)
    conn.execute(f"UPDATE {table_name(CHAT)} SET message_content = ? WHERE local_id = ?", (content, _local_id(ref)))
    conn.commit()
    conn.close()
    if how != "in place":
        os.replace(target, db)


def _race(monkeypatch, name: str, action) -> None:
    """Run `action` right after the route read its rows and before the visibility check (`local_edits.<name>`)."""

    import wechat_decrypt_tool.local_edits as local_edits

    original = getattr(local_edits, name)

    def wrapped(*args, **kwargs):
        action()
        return original(*args, **kwargs)

    monkeypatch.setattr(local_edits, name, wrapped)


def _anchor(world: World, ref: str):
    chat, mid = _split(ref)
    data = _try(world, "/api/chat/messages/around", {"username": chat, "anchor_id": mid, "before": 2, "after": 2})
    if isinstance(data, InternalApiError):
        return data
    return next(m for m in data["messages"] if m["id"] == mid)


def _no_secret(value) -> bool:
    return SECRET_MARK not in (str(value) if isinstance(value, InternalApiError) else json.dumps(value, ensure_ascii=False))


# --------------------------------------------------------------------------- 1. replaced between read and check (first run on 52b051a)


@pytest.mark.parametrize("how", ["in place", "os.replace"])
def test_nested_resolver_never_returns_the_hidden_row_it_read(world, monkeypatch, how):
    ref = world.add(history_message(RECORD))
    server_id = _server_id(world, ref)
    _hide(world, ref)
    _race(monkeypatch, "is_hidden", lambda: _rewrite(world, ref, history_message(NEW_RECORD), how=how))
    result = _try(world, "/api/chat/chat_history/resolve", {"server_id": server_id})
    assert isinstance(result, InternalApiError) and _no_secret(result), str(result)[:300]


@pytest.mark.parametrize("how", ["in place", "os.replace"])
def test_app_message_resolver_never_returns_the_hidden_row_it_read(world, monkeypatch, how):
    ref = world.add(LINK)
    server_id = _server_id(world, ref)
    _hide(world, ref)
    _race(monkeypatch, "is_hidden", lambda: _rewrite(world, ref, NEW_LINK, how=how))
    result = _try(world, "/api/chat/appmsg/resolve", {"server_id": server_id})
    assert isinstance(result, InternalApiError) and _no_secret(result), str(result)[:300]


@pytest.mark.parametrize("how", ["in place", "os.replace"])
def test_around_seals_the_hidden_row_it_read(world, monkeypatch, how):
    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    _race(monkeypatch, "overlay_window", lambda: _rewrite(world, ref, history_message(NEW_RECORD), how=how))
    anchor = _anchor(world, ref)
    assert not isinstance(anchor, InternalApiError), str(anchor)
    assert anchor["renderType"] == "localHidden" and anchor["localHidden"] and _no_secret(anchor), json.dumps(anchor)[:400]
    assert "_forkRow" not in anchor


@pytest.mark.parametrize("how", ["in place", "os.replace"])
def test_the_agent_tools_never_read_the_hidden_row_they_were_given(world, monkeypatch, how):
    """load_ref decides from the /around anchor's localHidden; the list tools from the /around window and the
    message list. Neither may carry the hidden row the route read."""

    _put_secret_everywhere(world)
    before = world.add("wxid_alice:\nan earlier visible line", local_type=1)
    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    rewrite = lambda: _rewrite(world, ref, history_message(NEW_RECORD), how=how)  # noqa: E731
    _race(monkeypatch, "overlay_window", rewrite)
    _race(monkeypatch, "overlay_list", rewrite)
    for name, args in (("wechat_get_message", {"ref": ref}), ("wechat_read_file", {"ref": ref, "item": 2}),
                       ("wechat_get_message_context", {"ref": before, "after": 3}),
                       ("wechat_get_messages", {"chat": CHAT})):
        result = world.call(name, args)
        assert SECRET_MARK not in result.text + json.dumps(result.structured or {}, ensure_ascii=False), (name, result.text[-300:])
        assert "belongs to item #2" not in result.text, name
    chat, _mid = _split(ref)
    listed = _get(world, "/api/chat/messages", {"username": chat, "limit": 50, "order": "desc"})
    assert _no_secret(listed) and "_forkRow" not in json.dumps(listed)


# --------------------------------------------------------------------------- 2. a store that cannot be read (first run on 52b051a)


def _unreadable_store(monkeypatch, error: Exception) -> None:
    from wechat_decrypt_tool.local_edits import store

    class Broken:
        def execute(self, *_a, **_k):
            raise error

    @contextlib.contextmanager
    def broken(_account_dir, *, write):
        assert not write
        yield Broken()

    monkeypatch.setattr(store, "_connect", broken)


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), sqlite3.OperationalError("disk I/O error"),
                                   sqlite3.DatabaseError("file is not a database")], ids=["locked", "io error", "damaged"])
def test_an_unreadable_store_releases_nothing(world, monkeypatch, error):
    history = world.add(history_message(RECORD))
    link = world.add(LINK)
    ids = {"history": _server_id(world, history), "link": _server_id(world, link)}
    _hide(world, history)
    _hide(world, link)
    _unreadable_store(monkeypatch, error)
    nested = _try(world, "/api/chat/chat_history/resolve", {"server_id": ids["history"]})
    card = _try(world, "/api/chat/appmsg/resolve", {"server_id": ids["link"]})
    assert isinstance(nested, InternalApiError) and isinstance(card, InternalApiError)
    for ref in (history, link):
        anchor = _anchor(world, ref)
        assert _no_secret(anchor), str(anchor)[:300]
    result = world.call("wechat_get_message", {"ref": history})
    assert result.is_error and SECRET_MARK not in result.text


def test_no_store_or_a_store_without_its_table_hides_nothing(world):
    ref = world.add(history_message(RECORD))
    server_id = _server_id(world, ref)
    store = world.acct.dir / "local_edits.db"
    assert not store.exists()
    assert _get(world, "/api/chat/chat_history/resolve", {"server_id": server_id})["recordItem"] == RECORD
    assert _anchor(world, ref)["recordItem"] == RECORD
    sqlite3.connect(store).close()  # an empty database file: no table yet
    assert _get(world, "/api/chat/chat_history/resolve", {"server_id": server_id})["recordItem"] == RECORD
    assert _anchor(world, ref)["recordItem"] == RECORD


# --------------------------------------------------------------------------- 3. a genuine replacement is shown


@pytest.mark.parametrize("how", ["in place", "os.replace"])
def test_a_row_replaced_before_it_is_read_is_shown(world, how):
    """The old hide was made on other content; the row the routes now read and return is not hidden."""

    ref = world.add(history_message(RECORD))
    link = world.add(LINK)
    ids = {"history": _server_id(world, ref), "link": _server_id(world, link)}
    _hide(world, ref)
    _hide(world, link)
    _rewrite(world, ref, history_message(NEW_RECORD), how=how)
    _rewrite(world, link, NEW_LINK, how=how)
    assert _get(world, "/api/chat/chat_history/resolve", {"server_id": ids["history"]})["recordItem"] == NEW_RECORD
    assert "later" in json.dumps(_get(world, "/api/chat/appmsg/resolve", {"server_id": ids["link"]}))
    anchor = _anchor(world, ref)
    assert anchor["recordItem"] == NEW_RECORD and anchor["localConflict"]["reason"] == "changed"
    assert "_forkRow" not in anchor


# --------------------------------------------------------------------------- 4. text not read from the checked row


def test_text_not_read_from_the_checked_row_keeps_an_active_hide(world, monkeypatch):
    """Search hits and semantic-search lines show index text, exports their own read: a hide made on a row that
    has changed since still applies to them; an unreadable row database keeps it too."""

    from types import SimpleNamespace

    from wechat_decrypt_tool.local_edits import overlay as ov
    from wechat_decrypt_tool.local_edits import rows

    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    chat, mid = _split(ref)
    _rewrite(world, ref, history_message(NEW_RECORD), how="in place")
    overlay = ov.ChatOverlay.load(world.acct.dir, chat)
    hit = {"id": mid}
    assert overlay.states_for([hit])[id(hit)].hide is not None
    stem, table, local_id = rows.parse_message_id(mid)
    exported = SimpleNamespace(db_stem=stem, table_name=table, local_id=local_id, create_time=1, sort_seq=0)
    assert list(ov._merge_export(world.acct.dir, overlay, [exported], [], lambda r: (r.create_time, r.sort_seq, r.local_id))) == []

    def unreadable(*_a, **_k):
        raise rows.RowUnreadable("locked")

    monkeypatch.setattr(ov, "_read_from", unreadable)
    hit = {"id": mid}
    assert overlay.states_for([hit])[id(hit)].hide is not None
