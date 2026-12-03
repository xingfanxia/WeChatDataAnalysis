"""Regressions for the sixth review of the agent file and picture tools (after 68f8c97).

1. Choosing the stored column is bounded before any decoding: no unbounded zstd, serialized sizes checked
   before conversion, rows that cannot be settled within the bounds refused.
2. The record the app displays (the /around `recordItem`) must match the strictly parsed stored record item
   by item, however the app's renderer picked it; otherwise the row is refused. (Since the page gets the
   stored record document itself, the decoy and start-tag cases below display and open the real record.)

Real /api/chat/messages/around and /raw routes over a synthetic message database where noted.
The tests marked "first run on 68f8c97" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import inspect
import struct
import tracemalloc

import pytest

from wechat_decrypt_tool.agent_api.registry import ToolContext, ToolError

from test_agent_fifth_review import GOOD, OTHER_FILE, _other_record, _put_other_file, _read, _set_compress
from test_agent_fourth_review import SECRET, World, _put_secret_everywhere, history_message, world  # noqa: F401

CHAT = "team@chatroom"
MESSAGE_ID = f"message_0:Msg_{hashlib.md5(CHAT.encode()).hexdigest()}:1"


# --------------------------------------------------------------------------- 2. what the app displays (first run on 68f8c97)


def test_escaped_record_marker_before_the_real_one_is_never_displayed_or_opened(world):
    """A compressed row: upstream's renderer unescapes the whole message, so an escaped `<recorditem>` in the
    title became the first record it found and displayed (the decoy), while the real element holds another
    record. The page now gets the real element's record (`stored_record.record_item_for_window`, the same
    strict envelope parse the tools bind with), so the decoy is neither displayed nor opened, and the real
    record's own item #2 opens."""

    _put_secret_everywhere(world)
    _put_other_file(world)
    decoy = html.escape(f"<recorditem><![CDATA[{_other_record()}]]></recorditem>", quote=False)
    stored = (f'wxid_alice:\n<msg><appmsg appid="" sdkver="0"><title>{decoy}</title><type>19</type>'
              f'<recorditem><![CDATA[{GOOD}]]></recorditem></appmsg></msg>')
    ref = world.add(stored, compressed=True)
    from wechat_decrypt_tool.agent_api.render import window_items

    chat, mid = ref[6:-2].split("|", 1)
    shown = asyncio.run(world.api.get("/api/chat/messages/around", {"username": chat, "anchor_id": mid, "before": 0, "after": 0}))
    record_item = next(m for m in shown["messages"] if m["id"] == mid)["recordItem"]
    assert record_item == GOOD
    assert window_items(record_item)[1][1]["fullmd5"] == hashlib.md5(SECRET).hexdigest()
    first = _read(world, ref, 1)
    assert first.is_error and "belongs to item #2" not in first.text and "another chat's file" not in first.text
    second = _read(world, ref, 2)
    assert not second.is_error and "belongs to item #2 only" in second.text and "another chat's file" not in second.text
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "cannot be confirmed" not in listing.text


@pytest.mark.parametrize("start_tag", ['<recorditem kind="1">', "<recorditem >", "<recorditem\n>"])
def test_record_start_tags_upstream_did_not_match_now_display_and_open(world, start_tag):
    """Upstream's renderer matched only `<recorditem>` exactly and displayed no record for these rows; the page
    now gets the element's record through the XML parser, as the strict parse reads it, so both agree."""

    _put_secret_everywhere(world)
    stored = f'<msg><appmsg><type>19</type>{start_tag}<![CDATA[{GOOD}]]></recorditem></appmsg></msg>'
    ref = world.add(stored)
    result = _read(world, ref, 2)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
def test_genuine_records_still_open(world, compressed):
    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD), compressed=compressed)
    result = _read(world, ref, 2)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "cannot be confirmed" not in listing.text


def test_compress_column_with_the_same_record_still_opens(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD))
    _set_compress(world, ref, history_message(GOOD).encode())
    result = _read(world, ref, 2)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


# --------------------------------------------------------------------------- 1. bounded selection (first run on 68f8c97)


def _forged_history_frame(declared: int) -> bytes:
    """A valid zstd frame of a chat-history message whose header declares `declared` bytes of content."""

    import zstandard

    frame = zstandard.ZstdCompressor(write_content_size=True, write_checksum=False).compress(history_message(GOOD).encode())
    fhd = frame[4]
    size_bytes = {0: 1, 1: 2, 2: 4, 3: 8}[fhd >> 6] if (fhd >> 5) & 1 else {0: 0, 1: 2, 2: 4, 3: 8}[fhd >> 6]
    assert (fhd >> 5) & 1 == 1 and fhd & 3 == 0  # single segment, no dictionary id
    return frame[:4] + bytes([(fhd & 0x3F) | (2 << 6)]) + struct.pack("<I", declared) + frame[5 + size_bytes:]


class RawApi:
    def __init__(self, row: dict) -> None:
        self.row = row

    async def get(self, path, params=None):
        assert path == "/api/chat/messages/raw"
        return {"row": self.row}


def _select(row: dict):
    """The new path's column selection and parsing alone (no /around rendering), under tracemalloc."""

    from wechat_decrypt_tool.agent_api.tools import messages

    kwargs = {"displayed_record": GOOD} if "displayed_record" in inspect.signature(messages.stored_forwarded_items).parameters else {}
    tracemalloc.start()
    try:
        try:
            outcome = asyncio.run(messages.stored_forwarded_items(ToolContext(api=RawApi(row), caller="mcp"), CHAT, MESSAGE_ID, None, **kwargs))
        except ToolError as exc:
            outcome = exc
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return outcome, peak


@pytest.mark.parametrize("column", ["compress_content", "message_content"])
def test_a_huge_declared_zstd_frame_in_either_column_is_never_allocated(column):
    """The frame header declares 600 MB; streaming decodes only what the frame holds, within the cap."""

    row = {"compress_content": None, "message_content": history_message(GOOD)}
    row[column] = "0x" + _forged_history_frame(600 * 1024 * 1024).hex()
    outcome, peak = _select(row)
    assert peak < 16 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"
    stored = outcome[1] if isinstance(outcome, tuple) else outcome
    assert isinstance(outcome, ToolError) or [i["fullmd5"] for i in stored] == ["", hashlib.md5(SECRET).hexdigest()]


@pytest.mark.parametrize("column", ["compress_content", "message_content"])
def test_a_column_that_decodes_past_the_cap_refuses_the_row(column):
    import zstandard

    big = history_message(GOOD).replace("</msg>", " " * (2 * 1024 * 1024) + "</msg>").encode()
    row = {"compress_content": None, "message_content": history_message(GOOD)}
    row[column] = "0x" + zstandard.ZstdCompressor().compress(big).hex()  # small frame, 2 MiB of content
    outcome, peak = _select(row)
    assert isinstance(outcome, ToolError) and "too large" in str(outcome), outcome
    assert peak < 8 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"


def test_oversized_hex_column_is_refused_before_conversion():
    row = {"compress_content": None, "message_content": "0x" + "ab" * (3 * 1024 * 1024)}  # 3 MiB of bytes, 6M hex digits
    outcome, peak = _select(row)
    assert isinstance(outcome, ToolError) and peak < 1024 * 1024, (outcome, f"peak {peak // 1024} KB")


def test_hex_column_within_the_cap_is_converted_without_a_regex_blowup():
    row = {"compress_content": None, "message_content": "0x" + "ab" * (1024 * 1024 - 8)}  # just under the cap
    outcome, peak = _select(row)
    assert isinstance(outcome, ToolError) and peak < 8 * 1024 * 1024, (outcome, f"peak {peak // 1024} KB")


def test_oversized_text_column_is_refused():
    row = {"compress_content": None, "message_content": history_message(GOOD) + " " * (2 * 1024 * 1024)}
    outcome, _peak = _select(row)
    assert isinstance(outcome, ToolError)


def test_ordinary_rows_select_within_the_bounds():
    import zstandard

    plain, _ = _select({"compress_content": None, "message_content": history_message(GOOD)})
    packed, _ = _select({"compress_content": None,
                         "message_content": "0x" + zstandard.ZstdCompressor().compress(history_message(GOOD).encode()).hex()})
    for outcome in (plain, packed):
        stored = outcome[1] if isinstance(outcome, tuple) else outcome
        assert isinstance(stored, list) and len(stored) == 2 and stored[1]["title"] == "b.txt", outcome
    assert SECRET and OTHER_FILE  # fixtures used above


# --------------------------------------------------------------------------- the video-metadata helper (first run on ba80bfd)


def _peak(fn):
    tracemalloc.start()
    try:
        out = fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return out, peak


def test_video_metadata_helper_bounds_hex_before_converting():
    from wechat_decrypt_tool.agent_api.tools.messages import _raw_xml

    huge = "0x" + "ab" * (3 * 1024 * 1024)  # 6M hex digits, over the cap
    out, peak = _peak(lambda: _raw_xml(huge))
    assert out == "" and peak < 1024 * 1024, f"peak {peak // 1024} KB"
    within = "0x" + "ab" * (1024 * 1024 - 8)  # just under the cap, not a zstd frame
    out, peak = _peak(lambda: _raw_xml(within))
    assert peak < 8 * 1024 * 1024, f"peak {peak // 1024} KB"


def test_video_metadata_helper_never_allocates_a_declared_frame_size():
    from wechat_decrypt_tool.agent_api.tools.messages import _raw_xml

    frame = "0x" + _forged_history_frame(600 * 1024 * 1024).hex()
    out, peak = _peak(lambda: _raw_xml(frame))
    assert out == "" and peak < 16 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"  # content != declared: no metadata
    import zstandard

    xml = '<msg><videomsg length="2048" playlength="9" /></msg>'.encode()
    bare = zstandard.ZstdCompressor().compress(xml).hex()  # bare hex, no 0x: still accepted
    assert 'playlength="9"' in _raw_xml(bare) and _raw_xml("0x" + "zz") == "" and _raw_xml("0xabc") == ""
