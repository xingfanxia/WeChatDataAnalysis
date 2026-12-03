"""Regressions for the fifth review of the record-window change (after 6522c9d): hidden events are left out before
anything is paged or exported.

1. Insights exports of calls and revoke notices (JSON, CSV, XLSX) never contain a hidden message's event; an
   unreadable local-edits store produces no file.
2. Paging of the calls and revoke-notice lists (route, agent tool footer, the insights page's rule) and of the
   official-account messages (route, tool footer, the BizMessages component's rule): a first page made only of
   hidden rows followed by a visible one reaches that row exactly once and stops.
3. `wechat_annual_summary` leaves out the cards' nested message text (moments, example sentences, bubbles). It does
   forward the short strings among a card's scalars, which include the peak day's first/last text; the card route
   picks those skipping hidden messages (test_agent_record_window_review6).

Synthetic data only. The tests marked "first run on 6522c9d" failed there.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import zipfile

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fourth_review import CHAT, NOW, World, world  # noqa: F401
from test_agent_record_window_review2 import SECRET_MARK, _unreadable_store
from test_agent_record_window_review4 import _insert_hide, _mount, _safe, _text
from test_insights_fixture import table_name

HIDDEN_CHAT = "wxid_hiddenchat"
VISIBLE_CHAT = "wxid_visiblechat"


def _insights_db(world: World, *, events: list[tuple[str, int, int]]) -> sqlite3.Connection:
    """An insights index in memory: `events` are (chat, local id, ts) of one call and one revoke notice each."""

    from wechat_decrypt_tool.insights import store

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(store._SCHEMA)
    for username, name in ((HIDDEN_CHAT, f"{SECRET_MARK}-PERSON"), (VISIBLE_CHAT, "Visible Person")):
        conn.execute("INSERT INTO shard(db, tbl, username) VALUES ('message_0', ?, ?)", (table_name(username), username))
        conn.execute("INSERT INTO contact_state(username, type, display_name, first_seen, last_seen) VALUES (?, 'friend', ?, 1, 1)", (username, name))
    sid = {r["username"]: r["sid"] for r in conn.execute("SELECT sid, username FROM shard")}
    for username, local_id, ts in events:
        conn.execute("INSERT INTO call_event VALUES (?, ?, ?, 1, 'voice', 'answered', 61)", (sid[username], local_id, ts))
        conn.execute("INSERT INTO revoke_event VALUES (?, ?, ?, 1, '')", (sid[username], local_id, ts))
    conn.execute("INSERT INTO meta(key, value) VALUES ('built_at', '1')")
    conn.commit()
    return conn


def _insights_world(world: World, monkeypatch, *, hidden: int, visible: int) -> None:
    """`hidden` newest events in one chat (hidden in this app), then `visible` older ones in another."""

    from wechat_decrypt_tool.routers import insights as insights_router

    events = [(HIDDEN_CHAT, 100 + i, NOW - i) for i in range(hidden)]
    events += [(VISIBLE_CHAT, 200 + i, NOW - 1000 - i) for i in range(visible)]
    conn = _insights_db(world, events=events)
    for i in range(hidden):
        _insert_hide(world.acct.dir, username=HIDDEN_CHAT, db_stem="message_0", table=table_name(HIDDEN_CHAT), local_id=100 + i)

    class Shared:  # the route closes the connection it opened; keep the in-memory index alive
        def __getattr__(self, name):
            return getattr(conn, name)

        def close(self):
            pass

    monkeypatch.setattr(insights_router, "_open", lambda account_dir: Shared())
    _mount(world, insights_router.router)


# --------------------------------------------------------------------------- 1. exports (first run on 6522c9d)


@pytest.mark.parametrize("view", ["calls", "revokes"])
@pytest.mark.parametrize("fmt", ["json", "csv", "xlsx"])
def test_insights_exports_leave_hidden_events_out(world, monkeypatch, view, fmt):
    from wechat_decrypt_tool.insights import exports

    _insights_world(world, monkeypatch, hidden=2, visible=1)
    made = asyncio.run(world.api.post("/api/insights/export", json={"view": view, "format": fmt}))
    assert made["rows"] == 1, made
    path, _manifest = exports.export_file(made["exportId"])
    data = path.read_bytes()
    if fmt == "xlsx":
        with zipfile.ZipFile(path) as z:
            data = b"".join(z.read(n) for n in z.namelist() if n.endswith(".xml"))
    text = data.decode("utf-8", "replace")
    assert SECRET_MARK not in text and HIDDEN_CHAT not in text and "Visible Person" in text, text[:300]


def test_an_insights_export_with_an_unreadable_store_writes_no_file(world, monkeypatch):
    from wechat_decrypt_tool.insights import exports

    _insights_world(world, monkeypatch, hidden=2, visible=1)
    _unreadable_store(monkeypatch, sqlite3.OperationalError("database is locked"))
    failed = asyncio.run(_safe(world.api.post("/api/insights/export", json={"view": "calls", "format": "csv"})))
    assert isinstance(failed, InternalApiError) and "503" in str(failed)
    root = exports.export_root()
    assert not root.exists() or not any(root.iterdir())


# --------------------------------------------------------------------------- 2. paging (first run on 6522c9d)


def _pages_by_footer(world: World, tool: str, args: dict, item_re: str) -> list[str]:
    """Follow a tool's "(more: call again with offset=N)" footers; returns every listed item, in order."""

    seen, offset, offsets = [], 0, []
    for _ in range(10):
        result = world.call(tool, {**args, "offset": offset})
        assert not result.is_error, result.text[:300]
        seen += re.findall(item_re, result.text)
        more = re.search(r"call again with offset=(\d+)", result.text)
        if not more:
            return seen
        offset = int(more.group(1))
        assert offset not in offsets, f"{tool} footer repeats offset {offset}"
        offsets.append(offset)
    raise AssertionError(f"{tool} never stopped paging")


@pytest.mark.parametrize("hidden,visible", [(2, 1), (3, 4)])
def test_insights_lists_reach_each_visible_event_once(world, monkeypatch, hidden, visible):
    _insights_world(world, monkeypatch, hidden=hidden, visible=visible)
    for path, tool in (("/api/insights/calls", "wechat_list_calls"), ("/api/insights/revokes", "wechat_list_revokes")):
        # the route, paged the way the insights page pages it (insights.vue: offset = rows loaded, hasMore from the route)
        rows, pages = [], 0
        while True:
            data = asyncio.run(world.api.get(path, {"limit": 2, "offset": len(rows)}))
            rows += data["items"]
            pages += 1
            assert pages < 10, path
            if not data["hasMore"]:
                break
        ids = [r["messageId"] for r in rows]
        assert len(ids) == visible == len(set(ids)) and all(HIDDEN_CHAT not in r["username"] for r in rows), (path, ids)
        listed = _pages_by_footer(world, tool, {"limit": 2}, r"\(username=(wxid_\w+)\)")
        assert listed == [VISIBLE_CHAT] * visible, (tool, listed)


def _biz_world(world: World, *, hidden: int, visible: int) -> str:
    from wechat_decrypt_tool.routers.biz import router

    _mount(world, router)
    gh = "gh_fixture_paging"
    table = "Msg_" + hashlib.md5(gh.encode()).hexdigest()
    conn = sqlite3.connect(world.acct.dir / "biz_message_0.db")
    conn.execute(f"CREATE TABLE {table}(local_id INTEGER PRIMARY KEY, server_id INTEGER, local_type INTEGER, create_time INTEGER, message_content TEXT)")
    for i in range(hidden + visible):
        title = f"{SECRET_MARK} article {i}" if i < hidden else f"visible article {i}"
        xml = f"<msg><appmsg><title>{title}</title><des>d</des><url>https://x.test/{i}</url></appmsg></msg>"
        conn.execute(f"INSERT INTO {table} VALUES (?, ?, 49, ?, ?)", (i + 1, 8000 + i, NOW - i, xml))
    conn.commit()
    conn.close()
    for i in range(hidden):
        _insert_hide(world.acct.dir, username=gh, db_stem="biz_message_0", table=table, local_id=i + 1)
    return gh


@pytest.mark.parametrize("hidden,visible", [(2, 1), (3, 4)])
def test_official_account_messages_reach_each_visible_article_once(world, hidden, visible):
    gh = _biz_world(world, hidden=hidden, visible=visible)
    # the route, paged the way BizMessages.vue pages it (offset += scanned, hasMore from the route)
    titles, offset = [], 0
    for _ in range(10):
        data = asyncio.run(world.api.get("/api/biz/messages", {"username": gh, "limit": 2, "offset": offset}))
        titles += [m["title"] for m in data["data"]]
        offset += int(data.get("scanned") or 2)
        if not data["hasMore"]:
            break
    assert titles == [f"visible article {i}" for i in range(hidden, hidden + visible)], titles
    listed = _pages_by_footer(world, "wechat_get_official_account_messages", {"official_account": gh, "limit": 2},
                              r"(visible article \d+|" + SECRET_MARK + r" article \d+)")
    assert listed == [f"visible article {i}" for i in range(hidden, hidden + visible)], listed


def test_official_account_pages_advance_over_rows_that_show_nothing(world):
    """A page of rows the route cannot parse shows no article but still moves the next offset (`scanned`)."""

    gh = _biz_world(world, hidden=0, visible=1)
    table = "Msg_" + hashlib.md5(gh.encode()).hexdigest()
    conn = sqlite3.connect(world.acct.dir / "biz_message_0.db")
    for i in range(2):
        conn.execute(f"INSERT INTO {table} VALUES (?, ?, 49, ?, ?)", (100 + i, 9000 + i, NOW + 10 + i, ""))
    conn.commit()
    conn.close()
    listed = _pages_by_footer(world, "wechat_get_official_account_messages", {"official_account": gh, "limit": 2}, r"visible article \d+")
    assert listed == ["visible article 0"], listed


# --------------------------------------------------------------------------- 3. annual summary


def test_annual_summary_leaves_out_nested_message_text(world):
    """Cards keep message text in nested data (card 1's first/last/latest moments, card 6's example sentences and
    bubble messages, card 7's night moment); the tool forwards narratives, top-level numbers and short strings,
    and the scalars of topContact/topGroup/peakDay/topKind, so none of that nested text reaches the agent. peakDay's
    firstText/lastText are such scalars: message text, picked by the card route without hidden messages."""

    from fastapi import APIRouter

    router = APIRouter()
    quote = {"content": f"{SECRET_MARK} quoted message", "direction": "sent"}

    @router.get("/api/wrapped/annual/meta")
    def meta(year: int = 2026, account: str = ""):
        return {"year": 2026, "availableYears": [2026], "cards": [{"id": 1, "title": "t1"}, {"id": 6, "title": "t6"}, {"id": 7, "title": "t7"}]}

    @router.get("/api/wrapped/annual/cards/{card_id}")
    def card(card_id: int, year: int = 2026, account: str = ""):
        data = {
            1: {"totalMessages": 12, "earliestSent": quote, "latestSent": quote, "yearFirstSent": quote, "nightCompanion": {"latestMoment": quote}},
            6: {"year": 2026, "topKeyword": {"word": "ok", "count": 3}, "keywords": [{"word": "ok"}], "examples": [quote], "bubbleMessages": [quote]},
            7: {"snapshot": {"latestMoment": quote}},
        }[card_id]
        return {"title": f"card {card_id}", "narrative": "你今年发了 12 条消息", "data": data}

    _mount(world, router)
    result = world.call("wechat_annual_summary", {"year": 2026})
    assert not result.is_error and "totalMessages=12" in result.text and SECRET_MARK not in _text(result), result.text[-400:]
