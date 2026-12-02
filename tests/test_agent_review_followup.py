"""Regressions for the review's three follow-up findings on bb7d8d3 (A: zstd metadata, B: favorite by id,
C: nested raw fields in structured output). A and B were first run against bb7d8d3 to confirm they fail.
Synthetic fixtures only."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import struct
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest import mock


from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool, message_ref

from tests.test_agent_coverage_tools import CoverageApi
from tests.test_agent_tools import BOB, GROUP, fake_pictures


def run(name: str, args: dict[str, Any], api: Optional[Any] = None):
    api = api or CoverageApi()
    return asyncio.run(call_tool(name, args, ToolContext(api=api, caller="mcp", pictures=fake_pictures(api)))), api


def _png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (20, 10), (1, 2, 3)).save(buffer, format="PNG")
    return buffer.getvalue()


# --------------------------------------------------------------------------- A. zstd frames in message rows


def _forged_frame(declared: int) -> bytes:
    """A valid zstd frame whose header declares `declared` bytes of content."""

    import zstandard

    xml = f'{BOB}:\n<msg><videomsg length="2048" playlength="9" /></msg>'.encode()
    frame = zstandard.ZstdCompressor(write_content_size=True, write_checksum=False).compress(xml)
    fhd = frame[4]
    assert (fhd >> 5) & 1 == 1 and fhd >> 6 == 0 and fhd & 3 == 0  # single segment, 1-byte size, no dictionary
    return frame[:4] + bytes([(fhd & 0x3F) | (2 << 6)]) + struct.pack("<I", declared) + frame[6:]


def test_declared_zstd_size_is_never_allocated():
    from wechat_decrypt_tool.agent_api.tools.messages import _raw_xml

    tracemalloc.start()
    try:
        out = _raw_xml("0x" + _forged_frame(600 * 1024 * 1024).hex())
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert out == "" and peak < 8 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"


def test_honest_zstd_row_still_gives_video_length_and_oversized_rows_only_lose_metadata():
    import zstandard

    from wechat_decrypt_tool.agent_api.tools import messages

    xml = f'{BOB}:\n<msg><videomsg length="3145728" playlength="75" /></msg>'.encode()
    assert "playlength" in messages._raw_xml("0x" + zstandard.ZstdCompressor().compress(xml).hex())
    big = zstandard.ZstdCompressor().compress(b"<msg>" + b" " * (messages.RAW_XML_MAX_BYTES + 10) + b"</msg>")
    assert messages._raw_xml("0x" + big.hex()) == ""  # over the cap: no metadata, no error

    api = CoverageApi()
    api.image_bytes = _png()
    real_get = api.get

    async def get(path, params=None):
        if path == "/api/chat/messages/raw":
            return {"row": {"message_content": "0x" + _forged_frame(600 * 1024 * 1024).hex()}}
        return await real_get(path, params)

    api.get = get  # type: ignore[method-assign]
    result, _ = run("wechat_get_image", {"ref": message_ref(GROUP, api.video["id"])}, api)
    assert not result.is_error and result.images and "Video cover" in result.text and " long" not in result.text


# --------------------------------------------------------------------------- B. one favorite by id


class ManyFavoritesApi(CoverageApi):
    def __init__(self, count: int, target_at: Optional[int] = None):
        super().__init__()
        base = self.favorites[0]
        self.favorites = [{"localId": 100_000 + i, "type": 1, "attachments": []} for i in range(count)]
        if target_at is not None:
            self.favorites[target_at] = {**base, "localId": 7}
        self.favorite_calls: list[dict[str, Any]] = []

    async def get(self, path, params=None):
        if path == "/api/favorites":
            p = {k: v for k, v in (params or {}).items() if v not in (None, "")}
            self.favorite_calls.append(p)
            if p.get("local_id"):
                hit = [f for f in self.favorites if f["localId"] == int(p["local_id"])]
                return {"items": hit, "total": len(hit), "hasMore": False}
            offset, limit = int(p.get("offset") or 0), int(p.get("limit") or 80)
            return {"items": self.favorites[offset: offset + limit], "total": len(self.favorites),
                    "hasMore": offset + limit < len(self.favorites)}
        return await super().get(path, params)


def test_missing_favorite_costs_one_bounded_lookup():
    api = ManyFavoritesApi(5_000)
    result, _ = run("wechat_get_favorite_attachment", {"favorite_id": 424242}, api)
    assert result.is_error and "No favorite" in result.text
    assert len(api.favorite_calls) == 1 and api.favorite_calls[0].get("local_id") == 424242


def test_favorite_beyond_the_old_search_window_is_found():
    api = ManyFavoritesApi(12_000, target_at=11_500)
    api.image_bytes = _png()
    result, _ = run("wechat_get_favorite_attachment", {"favorite_id": 7, "attachment": 1}, api)
    assert not result.is_error, result.text
    assert len(api.favorite_calls) == 1


def _seed(path: Path, rows: int) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE fav_db_item(local_id INTEGER PRIMARY KEY, server_id INTEGER, type INTEGER, update_time INTEGER,
                                 content TEXT, source_id TEXT, sync_status INTEGER, upload_status INTEGER,
                                 fromusr TEXT, realchatname TEXT);
        CREATE TABLE fav_tag_db_item(local_id INTEGER PRIMARY KEY, server_id INTEGER, name TEXT, seq INTEGER);
        CREATE TABLE fav_bind_tag_db_item(tag_local_id INTEGER, tag_server_id INTEGER, fav_local_id INTEGER,
                                          fav_server_id INTEGER, op_code INTEGER);
        """
    )
    conn.executemany(
        "INSERT INTO fav_db_item VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(i, 1000 + i, 1, 1735689600 + i, f"<favitem type=\"1\"><desc>fixture {i}</desc></favitem>", "", 3, 2, "", "")
         for i in range(1, rows + 1)],
    )
    conn.commit()
    conn.close()


def test_route_reads_one_favorite_row_by_id(tmp_path):
    from fastapi import Request

    from wechat_decrypt_tool.routers import favorites as favorites_router

    db = tmp_path / "favorite.db"
    _seed(db, 3_000)

    class _Source:
        def __init__(self):
            self.conn = sqlite3.connect(str(db))
            self.conn.row_factory = sqlite3.Row

        def __enter__(self):
            return self.conn

        def __exit__(self, *exc):
            self.conn.close()

    ctx = SimpleNamespace(name="wxid_test", account_dir=tmp_path, db_key_present=False, db_storage_path="", wxid_dir="")
    request = Request({"type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
                       "path": "/api/favorites", "headers": []})
    real_parse = favorites_router._parse_favorite_row
    parsed = []

    def counting_parse(*args, **kwargs):
        parsed.append(1)
        return real_parse(*args, **kwargs)

    with (
        mock.patch.object(favorites_router, "resolve_chat_account_context", return_value=ctx),
        mock.patch.object(favorites_router, "_open_db_source", side_effect=lambda *a, **k: _Source()),
        mock.patch.object(favorites_router, "_source_meta", return_value={}),
        mock.patch.object(favorites_router, "_resolve_general_contacts", return_value={}),
        mock.patch.object(favorites_router, "_attach_original_messages", lambda **k: None),
        mock.patch.object(favorites_router, "_parse_favorite_row", side_effect=counting_parse),
    ):
        missing = favorites_router.list_favorites(request=request, account="wxid_test", q="", kind="all", tag_id=0,
                                                  source="decrypted", limit=1, offset=0, local_id=999_999)
        assert missing["items"] == [] and missing["total"] == 0 and parsed == []
        found = favorites_router.list_favorites(request=request, account="wxid_test", q="", kind="all", tag_id=0,
                                                source="decrypted", limit=1, offset=0, local_id=2_999)
    assert [i["localId"] for i in found["items"]] == [2_999] and len(parsed) == 1


# --------------------------------------------------------------------------- C. nested raw fields


RAW_RECORD = "<recordinfo><datalist><dataitem datatype=\"1\"><datadesc>NESTED-RAW-XML</datadesc></dataitem></datalist></recordinfo>"


def test_structured_favorites_carry_no_nested_raw_xml(monkeypatch):
    from wechat_decrypt_tool.agent_api import mcp_server

    api = CoverageApi()
    api.favorites[0]["originalMessage"] = {
        "renderType": "chatHistory", "title": "chat record", "recordItem": RAW_RECORD, "_rawText": RAW_RECORD,
        "senderAvatar": "http://127.0.0.1/api/chat/avatar", "nested": [{"recordItem": RAW_RECORD}],
    }
    result, _ = run("wechat_list_favorites", {}, api)
    monkeypatch.setenv(mcp_server.ENV_STRUCTURED, "1")
    structured = mcp_server.to_call_result(result).structured_content
    text = json.dumps(structured, ensure_ascii=False)
    assert "NESTED-RAW-XML" not in text and "recordItem" not in text and "_rawText" not in text
    assert "senderAvatar" not in text
    assert "chat record" in text  # the rest of the nested message is kept


def test_compact_item_drops_raw_fields_at_every_depth():
    from wechat_decrypt_tool.agent_api.render import compact_item

    item = {"a": {"b": [{"recordItem": RAW_RECORD, "keep": 1}], "_rawText": "x"}, "recordItem": RAW_RECORD, "ok": "y"}
    assert compact_item(item) == {"a": {"b": [{"keep": 1}]}, "ok": "y"}
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(50):
        node["n"] = {}
        node = node["n"]
    node["recordItem"] = RAW_RECORD
    assert "recordinfo" not in json.dumps(compact_item(deep))


def test_mcp_boundary_scrubs_every_tools_structured_output(monkeypatch):
    """Tools that pass API rows through without compact_item are scrubbed at the MCP boundary too."""

    from wechat_decrypt_tool.agent_api import mcp_server
    from wechat_decrypt_tool.agent_api.registry import ToolResult

    monkeypatch.setenv(mcp_server.ENV_STRUCTURED, "1")
    raw = ToolResult(text="t", structured={"authors": [{"username": "u", "avatar": "http://x", "last": {"recordItem": RAW_RECORD}}],
                                           "result": {"rawXml": RAW_RECORD, "status": "ok"}})
    structured = mcp_server.to_call_result(raw).structured_content
    text = json.dumps(structured)
    assert "NESTED-RAW-XML" not in text and "avatar" not in text
    # Only the named raw/presentation fields go; what is left stays as it was (here an empty object).
    assert structured == {"authors": [{"username": "u", "last": {}}], "result": {"status": "ok"}}
