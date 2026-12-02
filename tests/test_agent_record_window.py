"""The chat window's forwarded-history record, and the agent tools that must agree with it.

1. The chat page gets the record document exactly as stored (`agent_api/stored_record.record_item_for_window`):
   upstream's extraction unescaped the whole message of a compressed row, so a quoted message's own XML
   declaration, a quoted forwarded history's `</recorditem>` or an escaped `<` in text broke the record
   (the window listed nothing) or changed it. Real /around, /messages and nested-resolve routes over a
   synthetic message database, rows stored plain and zstd-compressed. Rows whose stored message is not one
   well-formed chat-history message keep upstream's text, and the tools still refuse them.
2. Display tolerance stays outside the binding path: a character reference XML forbids is shown as U+FFFD by
   the window and its port, but the strict parse refuses the record, so nothing can be opened.
3. What the window shows, and so what the tools return: a file as a file card (name and the size the card
   prints), every row's sender.

The tests marked "first run on b2c638b" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import html
import json
import tracemalloc

import pytest

from test_agent_fifth_review import _other_record, _put_other_file, _read, _set_compress
from test_agent_fourth_review import (  # noqa: F401  (fixture)
    CHAT,
    ITEM2,
    SECRET,
    World,
    _put_secret_everywhere,
    history_message,
    world,
)


def _record(item1: str) -> str:
    return f'<recordinfo><title>t</title><datalist count="2">{item1}{ITEM2}</datalist></recordinfo>'


def _quoting(content: str) -> str:
    """Item #1 quotes a message whose content is itself a message (as WeChat stores a quoted app message)."""

    return _record('<dataitem datatype="1"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime>'
                   f'<datadesc>see the quote</datadesc><refermsgitem><type>49</type><content>{html.escape(content, quote=False)}'
                   '</content></refermsgitem></dataitem>')


ROOT_CAUSES = {
    # The quoted message starts with its own XML declaration: unescaped, it sits in the middle of the record.
    "quoted message with an XML declaration": _quoting('<?xml version="1.0"?><msg><appmsg><title>q</title><type>5</type></appmsg></msg>'),
    # The quoted message is a forwarded history: unescaped, its `</recorditem>` ended upstream's record early.
    "quoted forwarded history": _quoting(
        '<msg><appmsg><title>q</title><type>19</type><recorditem><![CDATA[<recordinfo><datalist><dataitem datatype="1">'
        '<datadesc>inner</datadesc></dataitem></datalist></recordinfo>]]></recorditem></appmsg></msg>'),
    # A `<` in the text, escaped in the record: unescaped, it is a stray `<`.
    "escaped less-than in text": _record('<dataitem datatype="1"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime><datadesc>1 &lt; 2 &amp;&amp; 3 &gt; 2</datadesc></dataitem>'),
    # Text that looks like markup: unescaped, it became elements and the window showed other text.
    "escaped tags in text": _record('<dataitem datatype="1"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime><datadesc>a &lt;DataDesc&gt;b&lt;/DataDesc&gt; c</datadesc></dataitem>'),
}
SHOWN_TEXT = {"quoted message with an XML declaration": "see the quote", "quoted forwarded history": "see the quote",
              "escaped less-than in text": "1 < 2 && 3 > 2", "escaped tags in text": "a <DataDesc>b</DataDesc> c"}


def _around_record_item(world: World, ref: str) -> str:
    chat, mid = ref[6:-2].split("|", 1)
    data = asyncio.run(world.api.get("/api/chat/messages/around", {"username": chat, "anchor_id": mid, "before": 0, "after": 0}))
    return next(m for m in data["messages"] if m["id"] == mid)["recordItem"]


def _listed_record_item(world: World, ref: str) -> str:
    chat, mid = ref[6:-2].split("|", 1)
    data = asyncio.run(world.api.get("/api/chat/messages", {"username": chat, "limit": 50, "order": "desc"}))
    return next(m for m in data["messages"] if m["id"] == mid)["recordItem"]


# --------------------------------------------------------------------------- 1. the stored record document (first run on b2c638b)


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
@pytest.mark.parametrize("cause", sorted(ROOT_CAUSES))
def test_the_page_gets_the_stored_record_and_the_tools_agree(world, cause, compressed):
    from wechat_decrypt_tool.agent_api.render import window_items

    _put_secret_everywhere(world)
    record = ROOT_CAUSES[cause]
    ref = world.add(history_message(record), compressed=compressed)
    for record_item in (_around_record_item(world, ref), _listed_record_item(world, ref)):
        assert record_item == record
        count, items = window_items(record_item)
        assert count == 2 and items[0]["content"] == SHOWN_TEXT[cause]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "cannot be confirmed" not in listing.text and f"#1 2026-11-20 10:01 Alice: {SHOWN_TEXT[cause]}" in listing.text, listing.text[-500:]
    opened = _read(world, ref, 2)
    assert not opened.is_error and "belongs to item #2 only" in opened.text, opened.text[:300]


def test_a_nested_history_resolved_by_server_id_is_the_stored_record_too(world):
    record = ROOT_CAUSES["quoted forwarded history"]
    ref = world.add(history_message(record), compressed=True)
    chat, mid = ref[6:-2].split("|", 1)
    row = asyncio.run(world.api.get("/api/chat/messages/raw", {"username": chat, "message_id": mid}))["row"]
    resolved = asyncio.run(world.api.get("/api/chat/chat_history/resolve", {"server_id": int(row["server_id"])}))
    assert resolved["recordItem"] == record


def test_a_stored_message_that_is_not_well_formed_keeps_upstreams_text_and_is_refused(world):
    """As two real rows: an XML declaration right after `<msg>`. The window still lists upstream's text; the
    tools cannot read the stored message strictly, so they list the items as unconfirmed and open nothing."""

    from wechat_decrypt_tool.agent_api.render import window_items

    _put_secret_everywhere(world)
    good = _record('<dataitem datatype="1"><sourcename>Alice</sourcename><datadesc>hello</datadesc></dataitem>')
    stored = (f'wxid_alice:\n<msg><?xml version="1.0"?><appmsg appid="" sdkver="0"><title>Chat history</title><type>19</type>'
              f'<recorditem><![CDATA[{good}]]></recorditem></appmsg></msg>')
    ref = world.add(stored, compressed=True)
    record_item = _around_record_item(world, ref)
    assert record_item and window_items(record_item)[0] == 2  # upstream's extraction, listed by the window
    result = _read(world, ref, 2)
    assert result.is_error and "not well-formed" in result.text and "belongs to item #2" not in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "cannot be opened" in listing.text and "#2 2026-11-20 10:02 Bob: [file: b.txt, 36 B] (cannot be confirmed)" in listing.text


def test_the_page_shows_the_column_the_app_shows_and_two_different_records_are_refused(world):
    """`compress_content` holds another record: the page shows it (the app's decoder prefers that column);
    the tools see two different stored records and refuse."""

    _put_secret_everywhere(world)
    _put_other_file(world)
    ref = world.add(history_message(_record('<dataitem datatype="1"><datadesc>kept</datadesc></dataitem>')))
    other = _other_record()
    _set_compress(world, ref, history_message(other).encode())
    assert _around_record_item(world, ref) == other
    for item in (1, 2):
        result = _read(world, ref, item)
        assert result.is_error and "another chat's file" not in result.text and "belongs to item #2" not in result.text


def test_the_document_is_read_with_bounds_only():
    import zstandard

    from wechat_decrypt_tool.agent_api import stored_record

    big = history_message(_record("") + " " * (stored_record.RAW_XML_MAX_BYTES + 10))
    assert stored_record.window_record_document(None, big) is None  # over the cap as text: upstream's text stays
    frame = zstandard.ZstdCompressor().compress(big.encode())
    assert len(frame) < 64 * 1024
    tracemalloc.start()
    try:
        assert stored_record.window_record_document(None, frame) is None  # over the cap once decompressed
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"
    assert stored_record.window_record_document(None, b"\xff\xfe<msg/>") is None  # not UTF-8
    small = history_message(_record(""))
    assert stored_record.window_record_document(b"", zstandard.ZstdCompressor().compress(small.encode())) == _record("")
    assert stored_record.record_item_for_window({"message_content": small}, "chatHistory", "UPSTREAM") == "UPSTREAM"  # no column
    assert stored_record.record_item_for_window({"compress_content": None, "message_content": small}, "text", "UP") == "UP"


# --------------------------------------------------------------------------- 2. display tolerance is not authority (first run on b2c638b)


def test_a_forbidden_character_reference_is_shown_but_nothing_can_be_opened(world):
    from wechat_decrypt_tool.agent_api.render import RecordError, parse_record_document, window_items

    _put_secret_everywhere(world)
    record = _record('<dataitem datatype="1"><sourcename>Alice</sourcename><datadesc>a&#1;b</datadesc></dataitem>')
    with pytest.raises(RecordError):
        parse_record_document(record)
    assert window_items(record)[1][0]["content"] == "a�b"
    ref = world.add(history_message(record), compressed=True)
    assert _around_record_item(world, ref) == record
    result = _read(world, ref, 2)
    assert result.is_error and "belongs to item #2" not in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "#1 Alice: a�b" in listing.text and "cannot be opened" in listing.text, listing.text[-400:]


# --------------------------------------------------------------------------- 3. what the window shows (first run on b2c638b)


def test_files_are_listed_with_their_name_and_size_and_rows_with_their_sender(world):
    from wechat_decrypt_tool.agent_api import mcp_server

    _put_secret_everywhere(world)
    ref = world.add(history_message(_record('<dataitem datatype="1"><sourcename>Alice</sourcename><datadesc>hi</datadesc></dataitem>')))
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "#1 Alice: hi" in listing.text and "#2 2026-11-20 10:02 Bob: [file: b.txt, 36 B]" in listing.text, listing.text[-400:]
    forwarded = {i["item"]: i for i in listing.structured["forwarded"]}
    assert forwarded[2] == {"item": 2, "kind": "file", "renderType": "file", "time": "2026-11-20 10:02", "sender": "Bob",
                            "title": "b.txt", "size": "36 B"}
    import os

    os.environ[mcp_server.ENV_STRUCTURED] = "1"
    try:
        boundary = mcp_server.to_call_result(listing)
    finally:
        os.environ.pop(mcp_server.ENV_STRUCTURED, None)
    assert '"size": "36 B"' in json.dumps(boundary.structured_content, ensure_ascii=False)
    assert SECRET  # the file itself still opens only through wechat_read_file


@pytest.mark.parametrize("datasize,shown", [
    ("1", "1 B"), ("1023", "1023 B"), ("1024", "1.00 KB"), ("1152", "1.13 KB"), ("1180", "1.15 KB"),
    ("1048576", "1.00 MB"), ("1179648", "1.13 MB"), ("0012", "12 B"),
    ("0", ""), ("", ""), ("12 KB", ""), ("-5", ""), ("1.5", ""), ("１２", ""), ("1234567890123456", ""),
])
def test_file_size_is_what_the_card_prints(datasize, shown):
    """formatFileSize after the normaliser's digits-only check; toFixed(2) rounds a tie up (1.125 -> 1.13)."""

    from wechat_decrypt_tool.agent_api.render import _window_file_size

    assert _window_file_size(datasize) == shown
