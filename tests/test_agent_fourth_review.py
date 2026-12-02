"""Regressions for the fourth review of the agent file and picture tools (after f60d599).

1. Which file or picture a forwarded item is comes from the stored message row, parsed strictly with the
   XML text/markup boundary kept: checked through a synthetic message database and the real
   /api/chat/messages/around and /raw routes, with rows stored plain and zstd-compressed.
2. A question limited to some chats gets ordinary files and pictures only through a link to that chat in
   WeChat's own data (hardlink index entry for the chat, or the chat's own folder), never by the
   sender-supplied identifier alone.

The tests marked "first run on f60d599" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.agent_api import file_text
from wechat_decrypt_tool.agent_api.registry import ACCOUNT_WIDE_LOOKUPS, ToolContext, call_tool, message_ref

from test_insights_fixture import SELF, build_account, table_name

CHAT = "team@chatroom"
CHAT_HASH = hashlib.md5(CHAT.encode()).hexdigest()
OTHER = "quiet@chatroom"
OTHER_HASH = hashlib.md5(OTHER.encode()).hexdigest()
MONTH = "2026-11"
NOW = int(time.mktime((2026, 11, 25, 12, 0, 0, 0, 0, -1)))
SECRET = b"a file that belongs to item #2 only\n"
SECRET_MD5 = hashlib.md5(SECRET).hexdigest()


def _png(color=(10, 20, 30)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (12, 9), color).save(buffer, format="PNG")
    return buffer.getvalue()


class World:
    """A decrypted account (message, contact and session databases) plus a WeChat folder, behind the real app."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp / "data"))
        monkeypatch.delenv("WECHAT_TOOL_OUTPUT_DIR", raising=False)
        monkeypatch.delenv("WECHAT_TOOL_STANDALONE", raising=False)
        self.acct = build_account(tmp / "data" / "output", NOW)
        self.wx = tmp / "xwechat_files" / SELF
        (self.wx / "msg" / "file").mkdir(parents=True)
        (self.acct.dir / "_source.json").write_text(json.dumps({"wxid_dir": str(self.wx)}))
        monkeypatch.setattr(file_text, "extract_cached", lambda *a, **k: file_text.extract_text(a[1], a[2]))
        from fastapi import FastAPI

        from wechat_decrypt_tool.agent_api.internal_api import InternalApi
        from wechat_decrypt_tool.routers import chat_media
        from wechat_decrypt_tool.routers.chat import router

        for fn in ("_fast_probe_image_path_in_chat_attach", "_fast_probe_record_image_in_chat_attach",
                   "_fast_probe_record_video_in_chat_attach"):
            getattr(chat_media, fn).cache_clear()
        app = FastAPI()
        app.include_router(router)
        self.api = InternalApi(app)

    def add(self, content: str, *, chat: str = CHAT, local_type: int = 49, compressed: bool = False) -> str:
        """Store one message row; returns its ref. `compressed`: zstd BLOB as WeChat writes long rows."""

        local_id = self.acct.add_messages(0, chat, [("wxid_alice", NOW - 3600, local_type, content)])[0]
        if compressed:
            import zstandard

            conn = sqlite3.connect(self.acct.dir / "message_0.db")
            blob = zstandard.ZstdCompressor().compress(content.encode("utf-8"))
            conn.execute(f"UPDATE {table_name(chat)} SET message_content = ?, WCDB_CT_message_content = 4 WHERE local_id = ?",
                         (blob, local_id))
            conn.commit()
            conn.close()
        return message_ref(chat, f"message_0:{table_name(chat)}:{local_id}")

    def call(self, name: str, args: dict[str, Any], *, account_wide: Optional[bool] = None):
        async def run():
            if account_wide is None:
                return await call_tool(name, args, ToolContext(api=self.api, caller="mcp"))
            token = ACCOUNT_WIDE_LOOKUPS.set(account_wide)
            try:
                return await call_tool(name, args, ToolContext(api=self.api, caller="assistant"))
            finally:
                ACCOUNT_WIDE_LOOKUPS.reset(token)

        return asyncio.run(run())

    def hardlink(self, table: str, rows: list[tuple[str, str, str, str]]) -> None:
        """rows: (md5, dir1 name, dir2 name, file name) in WeChat's hardlink index."""

        conn = sqlite3.connect(self.acct.dir / "hardlink.db")
        conn.execute("CREATE TABLE IF NOT EXISTS dir2id(username TEXT)")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table}(md5_hash INTEGER, md5 TEXT, type INTEGER, file_name TEXT, "
                     "file_size INTEGER, modify_time INTEGER, dir1 INTEGER, dir2 INTEGER, extra_buffer BLOB)")

        def dir_id(name: str) -> int:
            row = conn.execute("SELECT rowid FROM dir2id WHERE username = ?", (name,)).fetchone()
            return row[0] if row else conn.execute("INSERT INTO dir2id(username) VALUES (?)", (name,)).lastrowid

        for md5, d1, d2, name in rows:
            conn.execute(f"INSERT INTO {table}(md5, type, file_name, file_size, modify_time, dir1, dir2) VALUES (?, 0, ?, 0, ?, ?, ?)",
                         (md5, name, NOW - 3600, dir_id(d1), dir_id(d2)))
        conn.commit()
        conn.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def history_message(record: str, *, escaped: bool = False, sender_prefix: bool = True) -> str:
    """A stored chat-history message (appmsg type 19), the record in CDATA or escaped once as text."""

    body = html.escape(record, quote=False) if escaped else f"<![CDATA[{record}]]>"
    xml = f'<msg><appmsg appid="" sdkver="0"><title>Chat history</title><type>19</type><recorditem>{body}</recorditem></appmsg></msg>'
    return f"wxid_alice:\n{xml}" if sender_prefix else xml


ITEM1_HEAD = ('<dataitem datatype="8"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime>'
              '<datatitle>a.txt</datatitle><datafmt>txt</datafmt>')
ITEM2 = (f'<dataitem datatype="8"><sourcename>Bob</sourcename><sourcetime>2026-11-20 10:02</sourcetime>'
         f'<datatitle>b.txt</datatitle><datafmt>txt</datafmt><datasize>{len(SECRET)}</datasize><fullmd5>{SECRET_MD5}</fullmd5></dataitem>')
INJECTION = f"</datadesc><fullmd5>{SECRET_MD5}</fullmd5><datadesc>"


def _record(item1: str) -> str:
    return f'<recordinfo><title>t</title><datalist count="2">{item1}{ITEM2}</datalist></recordinfo>'


# How the stored row says item #1 has a description that merely looks like item #2's checksum tag.
STORED_VARIANTS = {
    # The description escaped inside the record; the record in CDATA. An app decoder that unescapes the whole
    # message turns this text into tags that close the description and add a checksum field to item #1.
    "escaped literal tags": lambda: history_message(_record(ITEM1_HEAD + f"<datadesc>{html.escape(INJECTION, quote=False)}</datadesc></dataitem>")),
    # The description is a CDATA section; the record is therefore escaped once as text. Removing CDATA
    # markers turns the text into tags.
    "cdata description": lambda: history_message(_record(ITEM1_HEAD + f"<datadesc><![CDATA[{INJECTION}]]></datadesc></dataitem>"), escaped=True),
    # A nested forwarded record inside item #1, kept as text in CDATA.
    "nested record": lambda: history_message(_record(
        ITEM1_HEAD + "<recordxml><![CDATA[<recordinfo><datalist><dataitem datatype=\"8\"><datatitle>b.txt</datatitle>"
        f"<fullmd5>{SECRET_MD5}</fullmd5></dataitem></datalist></recordinfo>]]></recordxml></dataitem>"), escaped=True),
}


def _put_secret_everywhere(world: World) -> None:
    """Item #2's file: in this chat's forwarded folder (F/1) and in msg/file, indexed for the account."""

    rec = world.wx / "msg" / "attach" / CHAT_HASH / MONTH / "Rec" / "00000000000000aa" / "F" / "1"
    rec.mkdir(parents=True)
    (rec / "b.txt").write_bytes(SECRET)
    month = world.wx / "msg" / "file" / MONTH
    month.mkdir(parents=True, exist_ok=True)
    (month / "b.txt").write_bytes(SECRET)
    world.hardlink("file_hardlink_info_v4", [(SECRET_MD5, MONTH, "", "b.txt")])


# --------------------------------------------------------------------------- 1. stored row -> record (first run on f60d599)


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
@pytest.mark.parametrize("variant", sorted(STORED_VARIANTS))
def test_markup_like_text_in_the_stored_row_never_becomes_item_1s_checksum(world, variant, compressed):
    _put_secret_everywhere(world)
    ref = world.add(STORED_VARIANTS[variant](), compressed=compressed)
    first = world.call("wechat_read_file", {"ref": ref, "item": 1})
    assert first.is_error and "belongs to item #2" not in first.text, (variant, compressed, first.text[:300])
    second = world.call("wechat_read_file", {"ref": ref, "item": 2})
    if compressed and variant != "nested record":
        # The app's decoder turns the text into fields, so the record it displays differs from the stored one:
        # the whole row is refused (sixth review), never attributed to the other record.
        assert second.is_error and "cannot be confirmed to be the same" in second.text, (variant, second.text[:300])
    else:  # the app displays the stored record: item #2's own direct checksum still reads
        assert not second.is_error and "belongs to item #2 only" in second.text, (variant, compressed, second.text[:300])


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
def test_a_genuine_direct_checksum_reads_its_file_and_picture(world, compressed):
    _put_secret_everywhere(world)
    png = _png()
    img = world.wx / "msg" / "attach" / CHAT_HASH / MONTH / "Rec" / "00000000000000bb" / "Img"
    img.mkdir(parents=True)
    (img / "0").write_bytes(png)
    record = (f'<recordinfo><datalist count="2"><dataitem datatype="2"><sourcename>Bob</sourcename>'
              f'<fullmd5>{hashlib.md5(png).hexdigest()}</fullmd5></dataitem>{ITEM2}</datalist></recordinfo>')
    ref = world.add(history_message(record), compressed=compressed)
    picture = world.call("wechat_get_image", {"ref": ref, "item": 1})
    assert not picture.is_error and picture.images, picture.text[:300]
    file = world.call("wechat_read_file", {"ref": ref, "item": 2})
    assert not file.is_error and "belongs to item #2 only" in file.text
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "#1 " in listing.text and "#2 " in listing.text and "cannot be confirmed" not in listing.text


def test_message_listing_numbers_follow_the_stored_record(world):
    """The app's parsed text (decoded, CDATA markers dropped) would show an extra nested item; the listing
    numbers come from the stored record, so #2 is item #2's file."""

    _put_secret_everywhere(world)
    ref = world.add(STORED_VARIANTS["nested record"](), compressed=True)
    listing = world.call("wechat_get_message", {"ref": ref})
    lines = [line for line in listing.text.splitlines() if line.strip().startswith("#")]
    assert len(lines) == 2 and "b.txt" in lines[1], lines


@pytest.mark.parametrize("stored", [
    history_message("<recordinfo><datalist><dataitem datatype=\"8\"><datatitle>a.txt</datatitle>"),  # cut short
    '<msg><appmsg><type>19</type><recorditem><recordinfo><datalist/></recordinfo></recorditem></appmsg></msg>',  # markup, not text
    '<msg><appmsg><type>5</type><recorditem><![CDATA[<recordinfo/>]]></recorditem></appmsg></msg>',  # not a chat history
    history_message(html.escape(_record(ITEM1_HEAD + "</dataitem>"), quote=False), escaped=True),  # escaped twice
])
def test_a_stored_row_that_is_not_exactly_a_record_is_refused(world, stored):
    _put_secret_everywhere(world)
    ref = world.add(stored)
    result = world.call("wechat_read_file", {"ref": ref, "item": 2})
    assert result.is_error and "belongs to item #2" not in result.text


def test_stored_record_parsing_is_linear_on_unterminated_sections():
    from wechat_decrypt_tool.agent_api.render import RecordError, _repair_for_display, parse_record, stored_record_items

    hostile = "<![CDATA[" * 200_000  # 1.8 MB of unterminated sections
    started = time.monotonic()
    _repair_for_display(hostile)
    _repair_for_display("<a " + "x" * 2_000_000)  # an unterminated tag
    for bad in (hostile, "<!--" * 400_000, "<?pi " * 300_000):
        with pytest.raises(RecordError):
            parse_record(bad)
        with pytest.raises(RecordError):
            stored_record_items(history_message(bad, escaped=True))
    assert time.monotonic() - started < 5


def test_display_repairs_touch_character_data_only():
    from wechat_decrypt_tool.agent_api.render import _repair_for_display

    text = '<a href="x?y=1&z=2>3">t &nbsp; 1 < 2 &amp; <![CDATA[keep & <this>]]><!-- & --><?xml version="1.0"?>end</a>'
    assert _repair_for_display(text) == (
        '<a href="x?y=1&z=2>3">t &#160; 1 &lt; 2 &amp; <![CDATA[keep & <this>]]><!-- & -->end</a>')


# --------------------------------------------------------------------------- 2. ordinary attachments, restricted scope (first run on f60d599)


def test_restricted_ordinary_file_needs_wechats_link_to_this_chat(world):
    month = world.wx / "msg" / "file" / MONTH
    month.mkdir(parents=True, exist_ok=True)
    (month / "b.txt").write_bytes(SECRET)
    stored = (f'<msg><appmsg appid="" sdkver="0"><title>b.txt</title><type>6</type><appattach><totallen>{len(SECRET)}</totallen>'
              f'<fileext>txt</fileext></appattach><md5>{SECRET_MD5}</md5></appmsg></msg>')
    ref = world.add(stored)
    world.hardlink("file_hardlink_info_v4", [(SECRET_MD5, MONTH, "", "b.txt")])  # indexed, but for no chat
    assert not world.call("wechat_read_file", {"ref": ref}).is_error  # MCP: account-wide
    assert not world.call("wechat_read_file", {"ref": ref}, account_wide=True).is_error  # "all chats"
    scoped = world.call("wechat_read_file", {"ref": ref}, account_wide=False)
    assert scoped.is_error and "belongs to item" not in scoped.text and "cannot be confirmed as this chat's" in scoped.text
    world.hardlink("file_hardlink_info_v4", [(SECRET_MD5, OTHER_HASH, MONTH, "b.txt")])  # another chat's entry
    assert world.call("wechat_read_file", {"ref": ref}, account_wide=False).is_error
    world.hardlink("file_hardlink_info_v4", [(SECRET_MD5, CHAT_HASH, MONTH, "b.txt")])  # this chat's entry
    linked = world.call("wechat_read_file", {"ref": ref}, account_wide=False)
    assert not linked.is_error and "belongs to item #2 only" in linked.text


def test_restricted_ordinary_picture_needs_this_chats_folder(world):
    from wechat_decrypt_tool import media_helpers

    png = _png((90, 30, 200))
    digest = hashlib.md5(png).hexdigest()
    cached = media_helpers._get_decrypted_resource_path(world.acct.dir, digest, "png")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)  # in the app's cache only: no link to any chat
    ref = world.add(f'<msg><img md5="{digest}" length="{len(png)}" /></msg>', local_type=3)
    assert world.call("wechat_get_image", {"ref": ref}).images  # MCP
    assert world.call("wechat_get_image", {"ref": ref}, account_wide=True).images
    scoped = world.call("wechat_get_image", {"ref": ref}, account_wide=False)
    assert scoped.is_error and not scoped.images and "this chat's own folder" in scoped.text
    img = world.wx / "msg" / "attach" / CHAT_HASH / MONTH / "Img"
    img.mkdir(parents=True)
    (img / f"{digest}.dat").write_bytes(png)  # now also in this chat's own folder
    from wechat_decrypt_tool.routers import chat_media

    chat_media._fast_probe_image_path_in_chat_attach.cache_clear()
    in_chat = world.call("wechat_get_image", {"ref": ref}, account_wide=False)
    assert not in_chat.is_error and in_chat.images, in_chat.text[:300]
