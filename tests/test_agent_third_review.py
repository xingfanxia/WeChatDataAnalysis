"""Regressions for the third review of the agent file and picture tools (after 3065b36).

1. A call cancelled while its job still waits for a pool thread gives its admission slot back.
2. Forwarded-history items are read from a structured parse of the record: only the selected
   top-level item's own child elements count; nested records, descriptions and CDATA never do.
3. ZIP64 is refused at the real end-of-central-directory position, however long the comment.

The tests for 1 and 2 were first run against 3065b36 and failed there. Synthetic fixtures only.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import html
import io
import struct
import threading
import zipfile

import pytest

from wechat_decrypt_tool.agent_api import file_text
from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool, message_ref

from tests.test_agent_coverage_tools import CoverageApi
from tests.test_agent_rereview import _rec, wechat  # noqa: F401  (fixture)
from tests.test_agent_tools import GROUP

GROUP_HASH = hashlib.md5(GROUP.encode()).hexdigest()


@pytest.fixture(autouse=True)
def fresh_slots(monkeypatch):
    """Each test starts with all admission slots free (a leak in one test must not hang the next)."""

    monkeypatch.setattr(file_text, "_SLOTS", threading.BoundedSemaphore(file_text.MAX_PARALLEL_WORKERS))


# --------------------------------------------------------------------------- 1. slots of calls cancelled in the queue


def test_call_cancelled_while_queued_for_a_thread_gives_its_slot_back(wechat, monkeypatch):  # noqa: F811
    data = b"the file this message really sent\n"
    path = wechat["wxid"] / "msg" / "file" / "2026-11"
    path.mkdir(parents=True)
    (path / "report.txt").write_bytes(data)
    from wechat_decrypt_tool import media_helpers

    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", lambda *a, **k: path / "report.txt")

    async def scenario():
        loop = asyncio.get_running_loop()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        loop.set_default_executor(pool)
        gate = threading.Event()
        blocker = loop.run_in_executor(None, gate.wait)  # the only pool thread is busy
        api = CoverageApi()
        api.file["fileMd5"] = hashlib.md5(data).hexdigest()
        ctx = ToolContext(api=api, caller="mcp")
        ref = message_ref(GROUP, api.file["id"])
        for _ in range(file_text.MAX_PARALLEL_WORKERS):  # each takes a slot, then waits for the pool
            task = asyncio.create_task(call_tool("wechat_read_file", {"ref": ref}, ctx))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        gate.set()
        await blocker
        results = [await call_tool("wechat_read_file", {"ref": ref}, ctx) for _ in range(2)]
        return [r.text for r in results]

    texts = asyncio.run(scenario())
    assert not any("being read" in t for t in texts), texts
    assert all("the file this message really sent" in t for t in texts), texts
    # Exactly once: every slot is free again, none released twice (BoundedSemaphore would raise).
    held = [file_text.admit() for _ in range(file_text.MAX_PARALLEL_WORKERS)]
    with pytest.raises(Exception):
        file_text.admit()
    for slot in held:
        slot.release()


# --------------------------------------------------------------------------- 2. structured record parse

SECRET = b"a file that belongs to item #2 only\n"
SECRET_MD5 = hashlib.md5(SECRET).hexdigest()
ITEM2 = (f'<dataitem datatype="8"><sourcename>Bob</sourcename><sourcetime>2026-11-20 10:02</sourcetime>'
         f'<datatitle>b.txt</datatitle><datafmt>txt</datafmt><datasize>{len(SECRET)}</datasize><fullmd5>{SECRET_MD5}</fullmd5></dataitem>')
HEAD = '<dataitem datatype="8"><sourcename>Alice</sourcename><sourcetime>2026-11-20 10:01</sourcetime><datatitle>a.txt</datatitle><datafmt>txt</datafmt>'
INJECTED_ITEM1 = {
    # the item's own description, escaped text that turns into a tag once the whole payload is unescaped
    "escaped description": HEAD + f"<datadesc>see &lt;fullmd5&gt;{SECRET_MD5}&lt;/fullmd5&gt;</datadesc></dataitem>",
    # a CDATA section: text, not elements
    "cdata description": HEAD + f"<datadesc><![CDATA[<fullmd5>{SECRET_MD5}</fullmd5>]]></datadesc></dataitem>",
    # a nested forwarded record inside item #1: its items are not item #1's fields
    "nested record": HEAD + "<recordxml><recordinfo><datalist count=\"1\"><dataitem datatype=\"8\"><datatitle>b.txt</datatitle>"
                            f"<fullmd5>{SECRET_MD5}</fullmd5></dataitem></datalist></recordinfo></recordxml></dataitem>",
}


def _record(item1: str) -> str:
    return f'<recordinfo><datalist count="2">{item1}{ITEM2}</datalist></recordinfo>'


@pytest.fixture
def secret_on_disk(wechat, monkeypatch):  # noqa: F811
    """WeChat's index maps item #2's checksum to its file; any lookup by that checksum finds it."""

    from wechat_decrypt_tool import media_helpers

    month = wechat["wxid"] / "msg" / "file" / "2026-11"
    month.mkdir(parents=True)
    (month / "b.txt").write_bytes(SECRET)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind",
                        lambda account_dir, kind, md5, username, *a, **k: month / "b.txt" if md5 == SECRET_MD5 else None)
    return wechat


def _read(api, item):
    return asyncio.run(call_tool("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": item},
                                 ToolContext(api=api, caller="mcp")))


@pytest.mark.parametrize("variant", sorted(INJECTED_ITEM1))
def test_checksum_injected_into_item_1_is_not_item_1s(secret_on_disk, variant):
    api = CoverageApi()
    api.history["recordItem"] = _record(INJECTED_ITEM1[variant])
    first = _read(api, 1)
    assert first.is_error and "belongs to item #2" not in first.text, (variant, first.text[:200])
    second = _read(api, 2)
    if variant == "nested record":
        # The chat window takes item #1's checksum from the nested record (no direct field: first descendant),
        # so it does not list what the stored record says: the whole record is refused (seventh review).
        assert second.is_error and "cannot be confirmed" in second.text, (variant, second.text[:200])
    else:  # item #2's own checksum still reads its file
        assert not second.is_error and "belongs to item #2 only" in second.text, (variant, second.text[:200])


def test_checksum_injected_into_a_picture_items_description_is_not_used(wechat, monkeypatch):  # noqa: F811
    from PIL import Image

    from wechat_decrypt_tool import media_helpers

    buffer = io.BytesIO()
    Image.new("RGB", (12, 9), (200, 10, 10)).save(buffer, format="PNG")
    png = buffer.getvalue()
    digest = hashlib.md5(png).hexdigest()
    cached = media_helpers._get_decrypted_resource_path(wechat["account_dir"], digest, "png")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)  # some other chat's picture, in the app's cache under its checksum
    api = CoverageApi()
    api.history["recordItem"] = ('<recordinfo><datalist count="1"><dataitem datatype="2"><sourcename>Bob</sourcename>'
                                 f'<datadesc><![CDATA[<fullmd5>{digest}</fullmd5>]]></datadesc></dataitem></datalist></recordinfo>')
    result = asyncio.run(call_tool("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 1},
                                   ToolContext(api=api, caller="mcp")))
    assert result.is_error and not result.images, result.text[:200]


@pytest.mark.parametrize("payload", [
    "<recordinfo><datalist><dataitem datatype=\"8\"><datatitle>a.txt</datatitle>",  # not well-formed
    "<!DOCTYPE r [<!ENTITY x \"y\">]><recordinfo><datalist/></recordinfo>",  # a DTD
    "<notarecord><datalist><dataitem datatype=\"8\"/></datalist></notarecord>",  # not a record
    "<recordinfo>" + "<a>" * 200 + "</a>" * 200 + "</recordinfo>",  # too deep
])
def test_a_record_that_does_not_parse_is_refused_not_regex_searched(secret_on_disk, payload):
    api = CoverageApi()
    api.history["recordItem"] = payload
    result = _read(api, 1)
    assert result.is_error and "belongs to item #2" not in result.text
    message = asyncio.run(call_tool("wechat_get_message", {"ref": message_ref(GROUP, api.history["id"])},
                                    ToolContext(api=api, caller="mcp")))
    # Listed only as the chat window lists them, and never as openable.
    assert "#1 " not in message.text or "cannot be confirmed" in message.text


def test_items_and_fields_come_from_the_top_level_items_only():
    from wechat_decrypt_tool.agent_api.render import RecordError, parse_record_document, record_items_full

    # Binding (strict, stored): top-level items only, direct fields only.
    _count, strict = parse_record_document(_record(INJECTED_ITEM1["nested record"]))
    assert [i["title"] for i in strict] == ["a.txt", "b.txt"] and strict[0]["fullmd5"] == ""
    # Display (the chat window): the same two items, but item #1's checksum is the nested record's
    # (no direct field: the window takes the first descendant), so the two disagree and binding refuses.
    shown = record_items_full(_record(INJECTED_ITEM1["nested record"]))
    assert [i["title"] for i in shown] == ["a.txt", "b.txt"] and shown[0]["fullmd5"] == SECRET_MD5
    # The record escaped as text is not XML to the chat window: nothing is listed.
    with pytest.raises(RecordError):
        record_items_full(html.escape(_record(INJECTED_ITEM1["escaped description"]), quote=False))


def test_submission_failure_gives_the_slot_back_once(monkeypatch):
    from wechat_decrypt_tool.agent_api.tools import files as files_tool

    async def refuse(*a, **k):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(files_tool.asyncio, "to_thread", refuse)
    for _ in range(3):  # more than the number of slots
        with pytest.raises(RuntimeError):
            asyncio.run(files_tool.extract_attachment(lambda deadline: None))
    held = [file_text.admit() for _ in range(file_text.MAX_PARALLEL_WORKERS)]
    for slot in held:
        slot.release()
        slot.release()  # a second release is a no-op, never an over-release


def test_running_job_keeps_its_slot_until_it_ends_then_gives_it_back_once(monkeypatch):
    from wechat_decrypt_tool.agent_api.tools import files as files_tool

    started, finish = threading.Event(), threading.Event()

    def locate(deadline):
        started.set()
        finish.wait(5)
        raise file_text.Refused("stop")  # any failure inside the job

    async def scenario():
        task = asyncio.create_task(files_tool.extract_attachment(locate))
        for _ in range(300):
            if started.is_set() or task.done():
                break
            await asyncio.sleep(0.01)
        assert started.is_set(), "the job never started"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        busy = []
        for _ in range(file_text.MAX_PARALLEL_WORKERS):
            try:
                busy.append(file_text.admit())
            except Exception:
                busy.append(None)
        finish.set()
        await asyncio.sleep(0.2)
        return busy

    busy = asyncio.run(scenario())
    assert busy.count(None) == 1  # the running job still held its slot after the cancel
    for slot in busy:
        if slot:
            slot.release()
    held = [file_text.admit() for _ in range(file_text.MAX_PARALLEL_WORKERS)]  # and gave it back when it ended
    for slot in held:
        slot.release()


# --------------------------------------------------------------------------- 2b. scope: in-chat lookups only


def _scoped(api, account_wide: bool):
    from wechat_decrypt_tool.agent_api.registry import ACCOUNT_WIDE_LOOKUPS

    async def run(name, args):
        token = ACCOUNT_WIDE_LOOKUPS.set(account_wide)
        try:
            return await call_tool(name, args, ToolContext(api=api, caller="assistant"))
        finally:
            ACCOUNT_WIDE_LOOKUPS.reset(token)
    return run


def test_restricted_question_does_not_use_account_wide_hits_for_a_forwarded_file(secret_on_disk):
    api = CoverageApi()
    api.history["recordItem"] = _record(HEAD + "<datasize>1</datasize></dataitem>")
    args = {"ref": message_ref(GROUP, api.history["id"]), "item": 2}  # b.txt: found only through the md5 lookup
    restricted = asyncio.run(_scoped(api, False)("wechat_read_file", args))
    assert restricted.is_error and "does not look for it elsewhere" in restricted.text
    unrestricted = asyncio.run(_scoped(api, True)("wechat_read_file", args))
    assert not unrestricted.is_error and "belongs to item #2 only" in unrestricted.text
    mcp = asyncio.run(call_tool("wechat_read_file", args, ToolContext(api=api, caller="mcp")))
    assert not mcp.is_error
    unset = asyncio.run(call_tool("wechat_read_file", args, ToolContext(api=api, caller="assistant")))
    assert unset.is_error  # an assistant call that did not say it is account-wide gets in-chat lookups only


def test_restricted_question_reads_a_forwarded_file_from_this_chats_record_folder(secret_on_disk):
    (_rec(secret_on_disk["wxid"], "00000000000000aa", sub="F/1") / "b.txt").write_bytes(SECRET)
    api = CoverageApi()
    api.history["recordItem"] = _record(HEAD + "</dataitem>")
    result = asyncio.run(_scoped(api, False)("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}))
    assert not result.is_error and "belongs to item #2 only" in result.text


def test_restricted_question_does_not_use_account_wide_hits_for_a_forwarded_picture(wechat, monkeypatch):  # noqa: F811
    from PIL import Image

    from wechat_decrypt_tool import media_helpers

    buffer = io.BytesIO()
    Image.new("RGB", (12, 9), (10, 200, 10)).save(buffer, format="PNG")
    png = buffer.getvalue()
    digest = hashlib.md5(png).hexdigest()
    cached = media_helpers._get_decrypted_resource_path(wechat["account_dir"], digest, "png")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(png)
    api = CoverageApi()
    api.history["recordItem"] = ('<recordinfo><datalist count="1"><dataitem datatype="2"><sourcename>Bob</sourcename>'
                                 f'<fullmd5>{digest}</fullmd5></dataitem></datalist></recordinfo>')
    args = {"ref": message_ref(GROUP, api.history["id"]), "item": 1}
    restricted = asyncio.run(_scoped(api, False)("wechat_get_image", args))
    assert restricted.is_error and not restricted.images and "does not look elsewhere" in restricted.text
    unrestricted = asyncio.run(_scoped(api, True)("wechat_get_image", args))
    assert not unrestricted.is_error and unrestricted.images
    (_rec(wechat["wxid"], "00000000000000aa") / "0").write_bytes(png)  # now in this chat's own folder
    from wechat_decrypt_tool.routers import chat_media

    chat_media._fast_probe_image_path_in_chat_attach.cache_clear()
    in_chat = asyncio.run(_scoped(api, False)("wechat_get_image", args))
    assert not in_chat.is_error and in_chat.images


def test_assistant_marks_each_call_with_its_scope():
    from wechat_decrypt_tool.agent_api.registry import ACCOUNT_WIDE_LOOKUPS, ToolResult, ToolSpec
    from wechat_decrypt_tool.ai.agent import _run_tool
    from wechat_decrypt_tool.ai.llm import ToolCall
    from wechat_decrypt_tool.ai.scope import Scope, ScopeSession, expose_tools

    seen = []

    async def handler(context, arguments):
        return ToolResult(text="ok")

    spec = ToolSpec(name="t", title="t", description="t", handler=handler,
                    input_schema={"type": "object", "properties": {"ref": {"type": "string"}}})

    class Runner:
        def list(self):
            return [spec]

        async def call(self, name, arguments):
            seen.append(ACCOUNT_WIDE_LOOKUPS.get())
            return ToolResult(text="ok")

    for scope in (Scope([ScopeSession(GROUP)]), Scope()):
        exposed = {t.spec.name: t for t in expose_tools([spec], scope)}
        call = ToolCall(id="1", name="t", arguments={"ref": message_ref(GROUP, "message_0:Msg_x:1")})
        asyncio.run(_run_tool(call, exposed, Runner(), scope, 10_000))
    assert seen == [False, True] and ACCOUNT_WIDE_LOOKUPS.get() is None


# --------------------------------------------------------------------------- 2c. which digest a found file must match


def test_digest_kind_uses_the_real_file_stem():
    from wechat_decrypt_tool.agent_api.local_media import _digest_for, _stem

    assert _stem("a.b_t.jpg.dat") == "a.b_t" and _stem("0_t") == "0_t" and _stem("x.y.z") == "x.y.z"
    assert _digest_for("image", True, "f00.1_t.dat", "full") == "thumb"  # a multi-dot thumbnail
    assert _digest_for("image", True, "f00_t.1.dat", "thumb") == "full"  # `_t` not at the end of the stem
    assert _digest_for("image", True, "abc.dat", "thumb") == "full"
    assert _digest_for("image", False, "abc_t.png", "full") == "full"  # the app's cache: the digest it is filed under
    assert _digest_for("video_thumb", True, "abc.jpg", "thumb") == "thumb"
    assert _digest_for("emoji", True, "abc_t.dat", "full") == "full"


# --------------------------------------------------------------------------- 3. ZIP64 behind a long comment


def _zip64_behind_comment() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    plain = buffer.getvalue()
    eocd = plain.rfind(b"PK\x05\x06")
    _sig, _d, _cd, n_disk, n_total, cd_size, cd_offset, _c = struct.unpack("<IHHHHIIH", plain[eocd:eocd + 22])
    body = plain[:eocd]
    zip64_at = len(body)
    record = struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n_disk, n_total, cd_size, cd_offset)
    locator = struct.pack("<IIQI", 0x07064B50, 0, zip64_at, 1)
    comment = b"C" * 65535  # pushes the ZIP64 records out of the last 64 KiB
    end = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, n_disk, n_total, cd_size, cd_offset, len(comment))
    return body + record + locator + end + comment


def test_zip64_locator_behind_a_long_comment_is_refused_before_zipfile(monkeypatch):
    data = _zip64_behind_comment()
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["word/document.xml"]  # Python follows the locator
    built = []
    real = zipfile.ZipFile
    monkeypatch.setattr(file_text.zipfile, "ZipFile", lambda *a, **k: built.append(1) or real(*a, **k))
    result = file_text.extract_text(data, "letter.docx")
    assert not result["ok"] and "ZIP64" in result["message"] and built == []


# --------------------------------------------------------------------------- not merge conditions: structured output


def test_mcp_scrub_keeps_empty_lists_nulls_and_long_strings():
    from wechat_decrypt_tool.agent_api.render import scrub_structured

    long_text = "transcript " * 1000
    value = {"messages": [], "since": None, "text": long_text, "recordItem": "<recordinfo/>", "count": 0,
             "nested": [{"rawXml": "<x/>", "keep": {}, "localEdit": {"originalContent": "old", "at": 1}}]}
    assert scrub_structured(value) == {"messages": [], "since": None, "text": long_text, "count": 0,
                                       "nested": [{"keep": {}, "localEdit": {"at": 1}}]}


def test_display_follows_the_chat_windows_normalisation_only():
    """The display projection repairs only what chat-history.js repairs (bare `&`, control characters,
    `&#x20;`); a repeated XML declaration or a raw `a < b` is a parse error there, so nothing is listed."""

    from wechat_decrypt_tool.agent_api.render import RecordError, record_items_full

    ok = ('<recordinfo><datalist><dataitem datatype="1"><sourcename>A&B\x01</sourcename>'
          '<datadesc>see https://x.test/?a=1&b=2 &nbsp;ok&#x20;<![CDATA[raw & <kept>]]></datadesc></dataitem></datalist></recordinfo>')
    item = record_items_full(ok)[0]
    # chat-history.js escapes a bare `&` everywhere, CDATA included, so the window shows "&amp;" there.
    assert item["sender"] == "A&B" and "?a=1&b=2" in item["desc"] and "&nbsp;ok raw &amp; <kept>" in item["desc"]

    payload = (
        '<recordinfo><datalist count="2">'
        '<dataitem datatype="1"><sourcename>A&B\x01</sourcename><datadesc>see https://x.test/?a=1&b=2 and 1 < 2 &nbsp;ok '
        f'&lt;fullmd5&gt;{SECRET_MD5}&lt;/fullmd5&gt; <![CDATA[raw & <kept>]]></datadesc>'
        '<recordxml><?xml version="1.0"?><recordinfo><datalist><dataitem datatype="8">'
        f'<fullmd5>{SECRET_MD5}</fullmd5></dataitem></datalist></recordinfo></recordxml></dataitem>'
        + ITEM2 + '</datalist></recordinfo>'
    )
    with pytest.raises(RecordError):
        record_items_full(payload)