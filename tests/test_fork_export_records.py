"""Forwarded chat histories in chat exports: the record the export writes is the one the chat window lists.

1. The UI exports (HTML, JSON, TXT) take a chat history's `recordItem` from the stored message with the chat
   page's own reading (`agent_api/stored_record.record_item_for_window`), not upstream's text extraction,
   which unescaped the whole compressed message and stopped at the first `</recorditem>`: a quoted message's
   XML declaration and a nested history's quoted forwarded message broke the record or cut it short, so the
   HTML viewer listed nothing or too little and the media of the later items was never collected.
2. What may not come with it: a message hidden in this app is not exported, and a forwarded item that points
   (by server id) at a hidden message does not bring that message's picture into the export; a hidden
   forwarded history is not exported at all, nor its media.
3. The agent export tool (`wechat_start_export`) reads through the chat routes and lists the same items; its
   files carry no internal fields.

Real export jobs and tools over a synthetic message database, the record row zstd-compressed as WeChat
stores long rows. The tests marked "first run on dbacc54" failed there. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import re
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest

from test_agent_fourth_review import CHAT, World, history_message, world  # noqa: F401  (fixture)
from test_agent_record_window_review1 import _hide, _server_id

HIDDEN_MARK = "HIDDEN-EXPORT-SECRET"
IMG_VISIBLE = "1a" * 16
IMG_HIDDEN_SOURCE = "2b" * 16
IMG_HIDDEN_HISTORY = "3c" * 16
FILE_MD5 = "4d" * 16

QUOTED_DECLARATION = '<?xml version="1.0"?><msg><appmsg><title>q</title><type>5</type></appmsg></msg>'
QUOTED_HISTORY = ('<msg><appmsg><title>q</title><type>19</type><recorditem><![CDATA[<recordinfo><datalist>'
                  '<dataitem datatype="1"><datadesc>inner</datadesc></dataitem></datalist></recordinfo>]]></recorditem>'
                  '</appmsg></msg>')


def _record(hidden_server_id: int) -> str:
    """Five items: a quote of a message with an XML declaration, a nested history whose item quotes a forwarded
    history (an escaped `</recorditem>`), a picture known only by its source message's server id, a picture
    with its checksum, a file."""

    return (
        '<recordinfo><title>t</title><datalist count="5">'
        '<dataitem datatype="1"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime>'
        '<datadesc>see the quote</datadesc><refermsgitem><type>49</type>'
        f'<content>{html.escape(QUOTED_DECLARATION, quote=False)}</content></refermsgitem></dataitem>'
        '<dataitem datatype="17"><sourcename>Bob</sourcename><sourcetime>2026-11-20 10:02</sourcetime>'
        '<datatitle>nested history</datatitle><datadesc>Carol: inner line</datadesc><recordxml><recordinfo>'
        '<datalist count="1"><dataitem datatype="1"><sourcename>Carol</sourcename><datadesc>inner line</datadesc>'
        f'<refermsgitem><type>49</type><content>{html.escape(QUOTED_HISTORY, quote=False)}</content></refermsgitem>'
        '</dataitem></datalist></recordinfo></recordxml></dataitem>'
        '<dataitem datatype="2"><sourcename>Dave</sourcename><sourcetime>2026-11-20 10:03</sourcetime>'
        f'<fromnewmsgid>{hidden_server_id}</fromnewmsgid></dataitem>'
        '<dataitem datatype="2"><sourcename>Erin</sourcename><sourcetime>2026-11-20 10:04</sourcetime>'
        f'<datafmt>jpg</datafmt><fullmd5>{IMG_VISIBLE}</fullmd5></dataitem>'
        '<dataitem datatype="8"><sourcename>Frank</sourcename><sourcetime>2026-11-20 10:05</sourcetime>'
        f'<datatitle>report.pdf</datatitle><datafmt>pdf</datafmt><datasize>2048</datasize><fullmd5>{FILE_MD5}</fullmd5>'
        '</dataitem></datalist></recordinfo>'
    )


HIDDEN_HISTORY = (
    '<recordinfo><datalist count="2"><dataitem datatype="1"><sourcename>Alice</sourcename>'
    f'<datadesc>{HIDDEN_MARK}</datadesc></dataitem><dataitem datatype="2"><sourcename>Bob</sourcename>'
    f'<fullmd5>{IMG_HIDDEN_HISTORY}</fullmd5></dataitem></datalist></recordinfo>'
)


def _put_picture(world: World, md5: str) -> None:
    folder = world.acct.dir / "resource" / md5[:2]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{md5}.jpg").write_bytes(b"\xff\xd8\xff\xe0synthetic\xff\xd9")


def _resource_entry(world: World, server_id: int, md5: str) -> None:
    """message_resource.db: the picture of the message with `server_id` (what the export looks up by server id)."""

    conn = sqlite3.connect(world.acct.dir / "message_resource.db")
    conn.execute("CREATE TABLE IF NOT EXISTS MessageResourceInfo(message_id INTEGER PRIMARY KEY, message_svr_id INTEGER, "
                 "message_local_id INTEGER, message_create_time INTEGER, chat_id INTEGER, message_local_type INTEGER, "
                 "packed_info BLOB)")
    conn.execute("INSERT INTO MessageResourceInfo(message_svr_id, message_local_id, message_create_time, chat_id, "
                 "message_local_type, packed_info) VALUES (?, 0, 0, 0, 3, ?)", (server_id, f"\x12\x20{md5}".encode()))
    conn.commit()
    conn.close()


@pytest.fixture
def scene(world):
    """The chat holds: a hidden picture message, a visible forwarded history (compressed) that points at it,
    and a hidden forwarded history."""

    source = world.add(f'<msg><img md5="{IMG_HIDDEN_SOURCE}" length="10"/></msg>', local_type=3)
    hidden_server_id = _server_id(world, source)
    _resource_entry(world, hidden_server_id, IMG_HIDDEN_SOURCE)
    record = _record(hidden_server_id)
    history = world.add(history_message(record), compressed=True)
    hidden_history = world.add(history_message(HIDDEN_HISTORY), compressed=True)
    for md5 in (IMG_VISIBLE, IMG_HIDDEN_SOURCE, IMG_HIDDEN_HISTORY):
        _put_picture(world, md5)
    _hide(world, source)
    _hide(world, hidden_history)
    return world, record, history, hidden_server_id


def _export(world: World, fmt: str):
    from wechat_decrypt_tool import chat_export_service

    manager = chat_export_service.CHAT_EXPORT_MANAGER
    job = manager.create_job(
        account=world.acct.dir.name, source="decrypted", scope="selected", usernames=[CHAT], export_format=fmt,
        start_time=None, end_time=None, include_hidden=False, include_official=False, include_media=True,
        media_kinds=["image", "emoji", "video", "video_thumb", "voice", "file"], message_types=[], output_dir=None,
        allow_process_key_extract=False, download_remote_media=False, privacy_mode=False, file_name=f"records-{fmt}",
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        job = manager.get_job(job.export_id)
        if job and job.status in {"done", "error", "cancelled"}:
            break
        time.sleep(0.05)
    assert job.status == "done", job.error
    with zipfile.ZipFile(job.zip_path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _all_text(files: dict[str, bytes]) -> str:
    return "\n".join(data.decode("utf-8", "replace") for data in files.values())


def _listed(record_xml: str) -> list[str]:
    """The senders of the items the chat window lists for this record (its Python port)."""

    from wechat_decrypt_tool.agent_api.render import window_items

    count, items = window_items(record_xml)
    assert count == len(items)
    return [item["sourcename"] for item in items]


SENDERS = ["Alice", "Bob", "Dave", "Erin", "Frank"]


@pytest.fixture(autouse=True)
def _no_sync_wait(monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE_SYNC", "0")


# --------------------------------------------------------------------------- 1 + 2. UI exports (first run on dbacc54)


def test_html_export_has_the_whole_record_and_only_visible_media(scene):
    world, record, _history, hidden_server_id = scene
    files = _export(world, "html")
    page = next(data.decode("utf-8") for name, data in files.items() if name.endswith("/messages.html"))
    cards = re.findall(r'data-record-item-b64="([^"]*)"', page)
    assert len(cards) == 1  # the hidden history is not exported
    exported = base64.b64decode(cards[0]).decode("utf-8")
    assert exported == record
    assert _listed(exported) == SENDERS
    # The media of the whole record is collected; the hidden message's picture is not, even though an item
    # points at it by server id, and the hidden history's picture is not.
    names = set(files)
    assert f"media/images/{IMG_VISIBLE}.jpg" in names
    assert not any(IMG_HIDDEN_SOURCE in name or IMG_HIDDEN_HISTORY in name for name in names)
    media_index = json.loads(re.search(r'<script[^>]*id="wceMediaIndex"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert str(hidden_server_id) not in (media_index.get("serverMd5") or {})
    assert HIDDEN_MARK not in _all_text(files)


def test_json_export_has_the_whole_record(scene):
    world, record, _history, _sid = scene
    files = _export(world, "json")
    data = json.loads(next(blob for name, blob in files.items() if name.endswith("/messages.json")))
    histories = [m for m in data["messages"] if m.get("renderType") == "chatHistory"]
    assert [m["recordItem"] for m in histories] == [record]
    assert _listed(histories[0]["recordItem"]) == SENDERS
    text = _all_text(files)
    assert HIDDEN_MARK not in text and IMG_HIDDEN_SOURCE not in text and "_forkRow" not in text


def test_txt_export_leaves_hidden_messages_out(scene):
    """TXT prints a chat history as its card (title and summary), as upstream does; never a hidden one."""

    world, _record_xml, _history, _sid = scene
    files = _export(world, "txt")
    text = next(blob.decode("utf-8") for name, blob in files.items() if name.endswith("/messages.txt"))
    assert text.count("[聊天记录]") == 1
    assert HIDDEN_MARK not in _all_text(files)


# --------------------------------------------------------------------------- 3. the agent export tool


def test_agent_export_lists_the_whole_record_and_no_internal_fields(scene):
    from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool

    world, _record_xml, _history, _sid = scene

    async def run(fmt: str) -> str:
        ctx = ToolContext(api=world.api, caller="mcp")
        started = await call_tool("wechat_start_export", {"chats": [CHAT], "format": fmt}, ctx)
        assert not started.is_error, started.text
        export_id = started.structured["export_id"]
        for _ in range(500):
            status = await call_tool("wechat_export_status", {"export_id": export_id}, ctx)
            if status.structured["status"] != "running":
                break
            await asyncio.sleep(0.01)
        assert status.structured["status"] == "done", status.text
        name = status.structured["files"][0]["name"]
        read = await call_tool("wechat_read_export_file", {"export_id": export_id, "file": name, "max_chars": 200000}, ctx)
        assert not read.is_error
        return read.text

    txt = asyncio.run(run("txt"))
    assert "[forwarded chat history: Chat history, 5 messages] Alice: see the quote | Bob: [chat history: nested history]" in txt
    jsonl = asyncio.run(run("jsonl"))
    for text in (txt, jsonl):
        assert HIDDEN_MARK not in text and "_forkRow" not in text and "recordItem" not in text


def test_hidden_server_ids_read_the_store_once_and_an_unreadable_store_hides_everything(world):
    from wechat_decrypt_tool.local_edits import HiddenServerIds

    source = world.add('<msg><img md5="00"/></msg>', local_type=3)
    sid = _server_id(world, source)
    ids = HiddenServerIds(world.acct.dir)
    assert sid not in ids  # nothing hidden yet; the set is now read
    _hide(world, source)
    assert sid not in ids and sid in HiddenServerIds(world.acct.dir)  # one export, one reading
    store = world.acct.dir / "local_edits.db"
    store.unlink()
    store.mkdir()  # a store that cannot be read
    assert 1 in HiddenServerIds(world.acct.dir) and sid in HiddenServerIds(world.acct.dir)
