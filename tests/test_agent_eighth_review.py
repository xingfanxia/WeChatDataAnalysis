"""Regressions for the eighth review of the agent file and picture tools (after 6b2d4a1).

1. What an agent gets about a forwarded item is what the chat window shows for it
   (`render.window_presentation`: ChatHistoryFloatingWindows.vue after the record normaliser), in the listing,
   the preview, the fallback and the structured output; the raw fields stay private for binding.
2. Records the browser would list differently are refused: a parsererror element (the window lists nothing)
   and any XML namespace (the browser matches qualified names; a default-namespaced first list followed by a
   plain one is two lists there).

The tests marked "first run on 6b2d4a1" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import html
import json
from pathlib import Path

import pytest

from wechat_decrypt_tool.agent_api.render import RecordError

from test_agent_fifth_review import _set_compress
from test_agent_fourth_review import ITEM2, SECRET_MD5, World, _put_secret_everywhere, history_message, world  # noqa: F401

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "chat_history_projection.json").read_text("utf-8"))


@pytest.mark.parametrize("case", [c for c in FIXTURES["cases"] if not c.get("backend_refuses")], ids=lambda c: c["name"])
def test_backend_presentation_is_what_the_window_shows(case):
    from wechat_decrypt_tool.agent_api.render import window_presentation, window_record

    _count, items, chat_room = window_record(case["record"])
    assert [window_presentation(item, chat_room) for item in items] == case["public"]


# --------------------------------------------------------------------------- 1. only what the window shows (first run on 6b2d4a1)

TITLED = ('<recordinfo><datalist count="2"><dataitem datatype="1"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime>'
          '<datatitle>Shown title</datatitle><datadesc>UNSHOWN-DESCRIPTION</datadesc></dataitem>' + ITEM2 + '</datalist></recordinfo>')


def _all_text(result) -> str:
    from wechat_decrypt_tool.agent_api import mcp_server

    structured = json.dumps(result.structured or {}, ensure_ascii=False)
    import os

    os.environ[mcp_server.ENV_STRUCTURED] = "1"
    try:
        boundary = mcp_server.to_call_result(result)
    finally:
        os.environ.pop(mcp_server.ENV_STRUCTURED, None)
    return result.text + structured + json.dumps(boundary.structured_content or {}, ensure_ascii=False)


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
def test_a_text_items_unshown_description_never_reaches_the_agent(world, compressed):
    _put_secret_everywhere(world)
    ref = world.add(history_message(TITLED), compressed=compressed)
    listing = world.call("wechat_get_message", {"ref": ref})
    everything = _all_text(listing)
    assert "UNSHOWN-DESCRIPTION" not in everything and "Shown title" in listing.text, listing.text[-500:]
    assert "cannot be confirmed" not in listing.text  # the confirmed path
    shown = next(i for i in listing.structured["forwarded"] if i["item"] == 1)
    assert shown["text"] == "Shown title" and "desc" not in shown and "dataType" not in shown


def test_unshown_description_stays_out_of_the_fallback_listing_and_previews(world):
    from wechat_decrypt_tool.agent_api.render import render_content

    _put_secret_everywhere(world)
    ref = world.add(history_message(TITLED))
    _set_compress(world, ref, html.escape(history_message(TITLED.replace("Shown title", "Other title")), quote=False).encode())
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "cannot be confirmed" in listing.text and "Other title" in listing.text  # the fallback path, as shown
    assert "UNSHOWN-DESCRIPTION" not in _all_text(listing)
    assert "UNSHOWN-DESCRIPTION" not in render_content({"renderType": "chatHistory", "title": "t", "recordItem": TITLED})


# --------------------------------------------------------------------------- 2. shapes the browser lists differently (first run on 6b2d4a1)

PARSERERROR = f'<recordinfo><parsererror/><datalist>{ITEM2}</datalist></recordinfo>'
MIXED_NAMESPACE = ('<recordinfo><datalist xmlns="urn:x"><dataitem datatype="1"><datadesc>first</datadesc></dataitem></datalist>'
                   f'<datalist>{ITEM2}</datalist></recordinfo>')
PREFIXED = f'<recordinfo xmlns:w="urn:w"><datalist>{ITEM2.replace("<datatitle>", "<w:x/><datatitle>")}</datalist></recordinfo>'


@pytest.mark.parametrize("record", [PARSERERROR, MIXED_NAMESPACE, PREFIXED], ids=["parsererror", "mixed namespace lists", "prefixed element"])
def test_records_the_browser_lists_differently_are_refused(world, record):
    """Chromium lists nothing for the parsererror record and only "first" for the mixed-namespace one."""

    _put_secret_everywhere(world)
    ref = world.add(history_message(record))
    for item in (1, 2):
        result = world.call("wechat_read_file", {"ref": ref, "item": item})
        assert result.is_error and "belongs to item #2" not in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "b.txt" not in listing.text and "[file" not in listing.text, listing.text[-400:]


@pytest.mark.parametrize("record", [PARSERERROR, MIXED_NAMESPACE, PREFIXED], ids=["parsererror", "mixed namespace lists", "prefixed element"])
def test_both_backend_parses_refuse_those_shapes(record):
    from wechat_decrypt_tool.agent_api.render import parse_record_document, window_items

    with pytest.raises(RecordError):
        parse_record_document(record)
    with pytest.raises(RecordError):
        window_items(record)


def test_the_genuine_single_list_record_still_opens(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(TITLED))
    result = world.call("wechat_read_file", {"ref": ref, "item": 2})
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]
    assert SECRET_MD5
