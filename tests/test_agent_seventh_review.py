"""Regressions for the seventh review of the agent file and picture tools (after be646ae).

1. What is compared with the stored record is the item sequence the chat window actually lists
   (`render.window_items`, a step-for-step projection of frontend/lib/chat/chat-history.js); a record with
   more than one top-level item list is refused on both sides.
2. Every value the tools return about an item must be equal between the stored record and the window's
   list before anything is returned as confirmed; what is shown comes from the window's list.
3. Records over 200 items: the first 200 can be listed and opened; item 201 is an explicit error.

Fixtures shared with frontend/tests/chat-history-projection.test.js: tests/fixtures/chat_history_projection.json.
The tests marked "first run on be646ae" failed there. Synthetic data only.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

import pytest

from wechat_decrypt_tool.agent_api.render import RecordError

from test_agent_fifth_review import _set_compress
from test_agent_fourth_review import (  # noqa: F401  (fixture)
    ITEM2,
    SECRET,
    SECRET_MD5,
    World,
    _put_secret_everywhere,
    history_message,
    world,
)

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "chat_history_projection.json").read_text("utf-8"))


# --------------------------------------------------------------------------- the window's list, shared with the frontend


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=[c["name"] for c in FIXTURES["cases"]])
def test_backend_projection_lists_what_the_chat_window_lists(case):
    from wechat_decrypt_tool.agent_api.render import window_items
    if case.get("backend_refuses"):
        with pytest.raises(RecordError):
            window_items(case["record"])
        return
    count, items = window_items(case["record"])
    assert count == case["count"]
    assert [{f: item[f] for f in FIXTURES["fields"]} for item in items] == case["items"]


@pytest.mark.parametrize("record", [
    '<recordinfo><datalist><dataitem datatype="8"><datatitle>a.txt</datatitle>',
    '<recordinfo><datalist><dataitem datatype="1"><recordxml><?xml version="1.0"?><recordinfo/></recordxml></dataitem></datalist></recordinfo>',
    '<recordinfo><datalist><dataitem datatype="1"><datadesc>1 < 2</datadesc></dataitem></datalist></recordinfo>',
    html.escape('<recordinfo><datalist><dataitem datatype="1"><datadesc>x</datadesc></dataitem></datalist></recordinfo>', quote=False),
    '<recordinfo><datalist><dataitem datatype="1"><datadesc>a&#1;b</datadesc></dataitem></datalist></recordinfo>',
    '<recordinfo><datalist><a:dataitem datatype="1"><datadesc>x</datadesc></a:dataitem></datalist></recordinfo>',
    # The window would expand this internal entity; the backend refuses any DTD (stricter, never looser).
    '<!DOCTYPE r [<!ENTITY x "y">]><recordinfo><datalist><dataitem datatype="1"><datadesc>&x;</datadesc></dataitem></datalist></recordinfo>',
], ids=["not well-formed", "declaration in the middle", "raw less-than", "escaped envelope", "invalid character reference",
        "unbound prefix", "DTD"])
def test_records_the_window_cannot_list_are_refused(record):
    """Checked in headless Chromium: the window lists 0 items for all but the DTD case."""

    from wechat_decrypt_tool.agent_api.render import window_items

    with pytest.raises(RecordError):
        window_items(record)


# --------------------------------------------------------------------------- 1. a second item list (first run on be646ae)


def test_a_second_sibling_list_is_never_exposed(world):
    _put_secret_everywhere(world)
    record = ('<recordinfo><datalist><dataitem datatype="1"><sourcename>Alice</sourcename><datadesc>first list</datadesc></dataitem></datalist>'
              f'<datalist>{ITEM2}</datalist></recordinfo>')
    ref = world.add(history_message(record))
    for item in (1, 2):
        result = world.call("wechat_read_file", {"ref": ref, "item": item})
        assert result.is_error and "belongs to item #2" not in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "b.txt" not in listing.text and "#2 " not in listing.text, listing.text[-400:]


# --------------------------------------------------------------------------- 2. every returned value (first run on be646ae)


def _two_item_record(sender: str, body: str) -> str:
    return (f'<recordinfo><datalist count="2"><dataitem datatype="1"><sourcename>{sender}</sourcename>'
            f'<sourcetime>2026-11-20 10:01</sourcetime><datadesc>{body}</datadesc></dataitem>{ITEM2}</datalist></recordinfo>')


def test_same_attachments_but_another_body_and_sender_are_never_emitted(world):
    """The app shows compress_content (readable only after its own unescaping); message_content holds a
    record with the same attachment metadata but another body and sender. That body and sender never appear."""

    _put_secret_everywhere(world)
    stored = history_message(_two_item_record("Mallory", "INACTIVE-BODY-NEVER-SHOWN"))
    shown = html.escape(history_message(_two_item_record("Carol", "the body the app shows")), quote=False)
    ref = world.add(stored)
    _set_compress(world, ref, shown.encode())
    listing = world.call("wechat_get_message", {"ref": ref})
    structured = json.dumps(listing.structured or {}, ensure_ascii=False)
    for text in (listing.text, structured):
        assert "INACTIVE-BODY-NEVER-SHOWN" not in text and "Mallory" not in text, text[-500:]
    assert "the body the app shows" in listing.text and "cannot be confirmed" in listing.text
    result = world.call("wechat_read_file", {"ref": ref, "item": 2})
    assert result.is_error and "cannot be confirmed" in result.text, result.text[:300]


def test_genuine_single_list_record_opens_and_lists_the_windows_values(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(_two_item_record("Carol", "hello &amp; welcome")), compressed=True)
    result = world.call("wechat_read_file", {"ref": ref, "item": 2})
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert ": hello & welcome" in listing.text and "cannot be confirmed" not in listing.text, listing.text[-400:]
    assert "Carol" not in listing.text  # not a group's history: the window shows no sender names


# --------------------------------------------------------------------------- 3. over 200 items (first run on be646ae)


def test_records_over_200_items_open_their_first_200(world):
    _put_secret_everywhere(world)
    first = (f'<dataitem datatype="8"><sourcename>Bob</sourcename><datatitle>b.txt</datatitle><datafmt>txt</datafmt>'
             f'<datasize>{len(SECRET)}</datasize><fullmd5>{SECRET_MD5}</fullmd5></dataitem>')
    rest = "".join(f'<dataitem datatype="1"><sourcename>A</sourcename><datadesc>line {i}</datadesc></dataitem>' for i in range(2, 202))
    ref = world.add(history_message(f"<recordinfo><datalist>{first}{rest}</datalist></recordinfo>"))
    opened = world.call("wechat_read_file", {"ref": ref, "item": 1})
    assert not opened.is_error and "belongs to item #2 only" in opened.text, opened.text[:300]
    beyond = world.call("wechat_read_file", {"ref": ref, "item": 201})
    assert beyond.is_error and "first 200 items" in beyond.text, beyond.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "Forwarded messages (201, the first 200 listed)" in listing.text and "#200:" in listing.text and "#201" not in listing.text


def test_sticker_md5_in_the_items_own_emojiitem_binds_like_the_window_reads_it(world):
    """Real stickers keep their md5 in dataitem/emojiitem/md5; the window reads it as the first `md5` below the
    item, the strict parse reads exactly that path, so the two agree and the sticker can be opened."""

    import hashlib
    import io

    from PIL import Image

    from wechat_decrypt_tool import media_helpers
    from wechat_decrypt_tool.agent_api.render import parse_record_document

    buffer = io.BytesIO()
    Image.new("RGB", (9, 9), (1, 120, 240)).save(buffer, format="PNG")
    png = buffer.getvalue()
    digest = hashlib.md5(png).hexdigest()
    cached = media_helpers._get_decrypted_resource_path(world.acct.dir, digest, "png")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)
    record = (f'<recordinfo><datalist><dataitem datatype="47"><sourcename>Bob</sourcename>'
              f'<emojiitem><md5>{digest}</md5><width>9</width></emojiitem><DataDesc>ignored by both</DataDesc></dataitem></datalist></recordinfo>')
    _count, strict = parse_record_document(record)
    assert strict[0]["md5"] == digest and strict[0]["desc"] == ""  # exact tag names, as the window reads them
    ref = world.add(history_message(record))
    result = world.call("wechat_get_image", {"ref": ref, "item": 1})
    assert not result.is_error and result.images, result.text[:300]
