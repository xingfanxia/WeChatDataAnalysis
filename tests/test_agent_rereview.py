"""Regressions for the second security review of the agent file and picture tools (after bb7d8d3).

Forwarded attachments bound by content, every probe read descriptor-anchored, slots held until the
work ends, cancellation and the memory ceiling, the xlsx budget cut, and the imported-archive cache.
The tests above "added with the fixes" were first run against 874e204 and failed there.
Synthetic fixtures only.
"""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import io
import os
import pathlib
import threading
import time
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.agent_api import file_text, local_files
from wechat_decrypt_tool.agent_api.registry import ToolContext, ToolError, call_tool, message_ref

from tests.test_agent_coverage_tools import RECORD_XML, CoverageApi
from tests.test_agent_tools import GROUP

GROUP_HASH = hashlib.md5(GROUP.encode()).hexdigest()


def _png(color=(10, 20, 30), size=(24, 16)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def run_real(name: str, args: dict[str, Any], api: Optional[Any] = None):
    """Tool call with the real local picture reader (no injected fake)."""

    api = api or CoverageApi()
    return asyncio.run(call_tool(name, args, ToolContext(api=api, caller="mcp"))), api


@pytest.fixture
def wechat(tmp_path, monkeypatch):
    from wechat_decrypt_tool import media_helpers

    account_dir = tmp_path / "output" / "wxid_self_fixture"
    account_dir.mkdir(parents=True)
    wxid = tmp_path / "xwechat_files" / "wxid_self_fixture"
    (wxid / "msg" / "file").mkdir(parents=True)
    monkeypatch.setattr(media_helpers, "_resolve_account_dir", lambda account=None: account_dir)
    monkeypatch.setattr(media_helpers, "_resolve_account_wxid_dir", lambda a: wxid)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", lambda *a, **k: None)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_from_hardlink", lambda *a, **k: None)
    monkeypatch.setattr(file_text, "extract_cached", lambda *a, **k: file_text.extract_text(a[1], a[2]), raising=False)
    from wechat_decrypt_tool.routers import chat_media

    for fn in ("_fast_probe_image_path_in_chat_attach", "_fast_probe_record_image_in_chat_attach",
               "_fast_probe_record_video_in_chat_attach"):
        getattr(chat_media, fn).cache_clear()
    return {"account_dir": account_dir, "wxid": wxid, "tmp": tmp_path}


def _rec(wxid: Path, record: str, sub: str = "Img", month: str = "2026-11") -> Path:
    path = wxid / "msg" / "attach" / GROUP_HASH / month / "Rec" / record / sub
    path.mkdir(parents=True, exist_ok=True)
    return path


def _history(api: CoverageApi, *, full: str = "", thumb: str = "", size: Optional[int] = None) -> None:
    """Item #2 is a picture; replace its stored digests and size."""

    xml = RECORD_XML.replace(f"<fullmd5>{'a' * 32}</fullmd5>", f"<fullmd5>{full}</fullmd5>" if full else "")
    xml = xml.replace(f"<thumbfullmd5>{'b' * 32}</thumbfullmd5>", f"<thumbfullmd5>{thumb}</thumbfullmd5>" if thumb else "")
    xml = xml.replace("<datasize>2048</datasize>", f"<datasize>{size}</datasize>" if size is not None else "")
    api.history["recordItem"] = xml


# --------------------------------------------------------------------------- 1. binding to the record


def test_forwarded_picture_without_a_digest_is_not_guessed_by_position(wechat):
    png = _png()
    (_rec(wechat["wxid"], "00000000000000aa") / "1").write_bytes(png)  # same position, some other record
    api = CoverageApi()
    _history(api, size=len(png))
    result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert result.is_error and not result.images


def test_forwarded_picture_must_match_its_stored_digest(wechat):
    other, mine = _png((1, 1, 1)), _png((200, 100, 50))
    (_rec(wechat["wxid"], "00000000000000aa") / "1").write_bytes(other)  # same position and size, wrong content
    api = CoverageApi()
    _history(api, full=hashlib.md5(mine).hexdigest(), size=len(other))
    result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert result.is_error and not result.images
    (_rec(wechat["wxid"], "00000000000000bb") / "1").write_bytes(mine)
    result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert not result.is_error and result.images


def test_account_wide_hit_that_does_not_match_the_digest_is_not_returned(wechat, monkeypatch):
    from wechat_decrypt_tool import media_helpers

    elsewhere = wechat["wxid"] / "msg" / "attach" / ("f" * 32) / "2026-11" / "Img"
    elsewhere.mkdir(parents=True)
    (elsewhere / ("c" * 32)).write_bytes(_png((9, 9, 9)))  # another chat's picture, filed under the stored md5
    monkeypatch.setattr(media_helpers, "_resolve_media_path_from_hardlink", lambda *a, **k: elsewhere / ("c" * 32))
    api = CoverageApi()
    _history(api, full="c" * 32, size=999)
    result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert result.is_error and not result.images


def test_forwarded_file_without_a_checksum_is_refused(wechat):
    data = b"minutes of the forwarded file, 40 bytes!"
    (_rec(wechat["wxid"], "00000000000000aa", sub="F/2") / "minutes.txt").write_bytes(data)
    api = CoverageApi()
    api.history["recordItem"] = RECORD_XML.replace(f"<fullmd5>{hashlib.md5(data).hexdigest()}</fullmd5>", "")
    result, _ = run_real("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": 3}, api)
    assert result.is_error and "minutes of the forwarded" not in result.text


# --------------------------------------------------------------------------- 2. the first content read


def _track_reads(monkeypatch) -> list[str]:
    seen: list[str] = []
    real_read_bytes, real_open = pathlib.Path.read_bytes, builtins.open

    def read_bytes(self):
        seen.append(os.path.realpath(self))
        return real_read_bytes(self)

    def tracked_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)):
            seen.append(os.path.realpath(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
    monkeypatch.setattr(builtins, "open", tracked_open)
    return seen


def test_candidate_probing_never_reads_through_a_symlink(wechat, monkeypatch):
    secret = wechat["tmp"] / "outside.png"
    secret.write_bytes(_png((7, 7, 7)))
    (_rec(wechat["wxid"], "00000000000000aa") / "1").symlink_to(secret)
    api = CoverageApi()
    _history(api, full=hashlib.md5(secret.read_bytes()).hexdigest())  # even a "matching" digest
    seen = _track_reads(monkeypatch)
    result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert result.is_error and str(secret) not in seen


def test_candidate_probing_never_reads_an_oversized_file(wechat):
    big = _rec(wechat["wxid"], "00000000000000aa") / "1"
    with open(big, "wb") as handle:
        handle.write(_png())
        handle.write(b"\0" * (60 * 1024 * 1024))
    api = CoverageApi()
    _history(api, full="d" * 32)
    tracemalloc.start()
    try:
        result, _ = run_real("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.is_error and peak < 45 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"


# --------------------------------------------------------------------------- 3. slots, cancellation, RSS


def test_cancelled_call_keeps_its_slot_until_its_thread_ends(wechat, monkeypatch):
    data = b"the file this message really sent\n"
    path = wechat["wxid"] / "msg" / "file" / "2026-11"
    path.mkdir(parents=True)
    (path / "report.txt").write_bytes(data)
    from wechat_decrypt_tool import media_helpers

    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", lambda *a, **k: path / "report.txt")
    calls = {"n": 0}
    finished = threading.Event()

    def extract(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            time.sleep(1.5)  # a stage that ignores cancellation
            finished.set()
        return {"ok": True, "kind": "text", "text": "done", "truncated": False, "notes": []}

    monkeypatch.setattr(file_text, "extract_cached", extract)

    async def scenario():
        api = CoverageApi()
        api.file["fileMd5"] = hashlib.md5(data).hexdigest()
        ctx = ToolContext(api=api, caller="mcp")  # account-wide, so the md5 lookup is allowed
        ref = message_ref(GROUP, api.file["id"])
        first = asyncio.create_task(call_tool("wechat_read_file", {"ref": ref}, ctx))
        await asyncio.sleep(0.4)
        first.cancel()
        await asyncio.sleep(0.05)
        second = await asyncio.gather(call_tool("wechat_read_file", {"ref": ref}, ctx),
                                      call_tool("wechat_read_file", {"ref": ref}, ctx))
        return [r.text for r in second], finished.is_set()

    texts, first_finished = asyncio.run(scenario())
    assert not first_finished  # the cancelled call's thread was still running
    assert sum("being read" in t for t in texts) >= 1, texts  # so only one more slot was free


def test_worker_rss_that_cannot_be_measured_counts_as_over_the_limit(monkeypatch):
    import psutil

    class Blind:
        def __init__(self, pid):
            raise psutil.AccessDenied(pid)

    monkeypatch.setattr(psutil, "Process", Blind)
    started = time.monotonic()
    result = file_text.extract_in_worker(b"x", "a.txt", selftest={"sleep_s": 4})
    assert not result["ok"] and time.monotonic() - started < 3, result


# --------------------------------------------------------------------------- regressions


def _xlsx_rows(rows: list[list[str]]) -> bytes:
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    body = "".join(
        f'<row r="{i + 1}">' + "".join(f'<c r="{chr(65 + j)}{i + 1}" t="inlineStr"><is><t>{v}</t></is></c>' for j, v in enumerate(row)) + "</row>"
        for i, row in enumerate(rows)
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook {s} {r}><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", f"<worksheet {s}><sheetData>{body}</sheetData></worksheet>")
    return buffer.getvalue()


def test_row_cut_by_the_budget_keeps_what_it_had_and_says_so(monkeypatch):
    monkeypatch.setattr(file_text, "MAX_CHARS", 120)
    result = file_text.extract_text(_xlsx_rows([["FIRST-ROW-A", "FIRST-ROW-B"], ["SECOND-" + "x" * 60, "SECOND-" + "y" * 60, "CUT"]]), "b.xlsx")
    assert result["ok"] and "FIRST-ROW-A\tFIRST-ROW-B" in result["text"] and "SECOND-xxx" in result["text"]
    assert result["truncated"] is True and any("Only the first" in n for n in result["notes"])


def test_imported_archive_picture_from_the_app_cache_without_a_wechat_folder(tmp_path, monkeypatch):
    from wechat_decrypt_tool import media_helpers
    from wechat_decrypt_tool.agent_api import local_media

    account_dir = tmp_path / "output" / "wxid_imported"
    png = _png((3, 4, 5))
    md5 = "e" * 32
    cached = media_helpers._get_decrypted_resource_path(account_dir, md5, "png")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(png)
    monkeypatch.setattr(media_helpers, "_resolve_account_dir", lambda account=None: account_dir)
    monkeypatch.setattr(media_helpers, "_resolve_account_wxid_dir", lambda a: None)
    data, mime = local_media.read_local_picture(None, kind="image", username=GROUP, md5s=[md5])
    assert data == png and mime == "image/png"


# --------------------------------------------------------------------------- added with the fixes (not run on 874e204)


@pytest.mark.parametrize("tool,item", [("wechat_get_image", 2), ("wechat_read_file", 3)])
def test_forwarded_item_of_a_hidden_message_is_refused(wechat, tool, item):
    data = b"minutes of the forwarded file, 40 bytes!"
    png = _png()
    (_rec(wechat["wxid"], "00000000000000aa", sub="F/2") / "minutes.txt").write_bytes(data)
    (_rec(wechat["wxid"], "00000000000000aa") / "1").write_bytes(png)
    api = CoverageApi()
    _history(api, full=hashlib.md5(png).hexdigest())
    api.history.update(localHidden={"opId": 9, "hiddenAt": 1764000000}, content="")
    result, _ = run_real(tool, {"ref": message_ref(GROUP, api.history["id"]), "item": item}, api)
    assert result.is_error and "hidden" in result.text.lower() and not result.images
    assert "minutes of the forwarded" not in result.text


def test_lookups_stop_at_the_deadline(wechat):
    png = _png()
    (_rec(wechat["wxid"], "00000000000000aa") / "1").write_bytes(png)
    from wechat_decrypt_tool.agent_api import local_media

    hint = local_media.RecordHint(index=1, full_md5=hashlib.md5(png).hexdigest(), month="2026-11")
    with pytest.raises(ToolError, match="too long"):
        local_media.read_local_picture(None, kind="image", username=GROUP, md5s=[], record=hint, deadline=time.monotonic() - 1)
    with pytest.raises(ToolError, match="too long"):
        local_files.read_record_file(None, username=GROUP, index=2, name="minutes.txt", size=40, md5="d" * 32,
                                     deadline=time.monotonic() - 1)


def test_cancel_kills_the_parse_worker():
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    started = time.monotonic()
    result = file_text.extract_in_worker(b"x", "a.txt", selftest={"sleep_s": 20}, cancel=cancel)
    assert not result["ok"] and "cancelled" in result["message"] and time.monotonic() - started < 4, result


def test_cancelled_tool_call_cancels_its_worker(wechat, monkeypatch):
    data = b"the file this message really sent\n"
    path = wechat["wxid"] / "msg" / "file" / "2026-11"
    path.mkdir(parents=True)
    (path / "report.txt").write_bytes(data)
    from wechat_decrypt_tool import media_helpers

    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", lambda *a, **k: path / "report.txt")
    seen: dict[str, Any] = {}

    def extract(key, data, name, *, deadline=None, cancel=None):
        seen["cancel"] = cancel
        assert cancel is not None and cancel.wait(5)  # the worker loop's view: the flag is raised
        seen["after"] = True
        return {"ok": False, "kind": "error", "message": "Reading the file was cancelled."}

    monkeypatch.setattr(file_text, "extract_cached", extract)

    async def scenario():
        api = CoverageApi()
        api.file["fileMd5"] = hashlib.md5(data).hexdigest()
        task = asyncio.create_task(call_tool("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])},
                                             ToolContext(api=api, caller="mcp")))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(50):
            if seen.get("after"):
                break
            await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert seen.get("after") is True


def test_worker_is_not_started_without_sandbox_exec_on_macos(monkeypatch):
    import subprocess

    monkeypatch.setattr(file_text.sys, "platform", "darwin")
    monkeypatch.setattr(file_text, "SANDBOX_EXEC", "/nonexistent/sandbox-exec")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started")))
    result = file_text.extract_in_worker(b"hello", "a.txt")
    assert not result["ok"] and "sandbox-exec" in result["message"]


def test_frozen_worker_gets_only_the_launch_variables(monkeypatch, tmp_path):
    app = tmp_path / "app" / "backend"
    meipass = tmp_path / "_MEI12345"
    monkeypatch.setattr(file_text.sys, "frozen", True, raising=False)
    monkeypatch.setattr(file_text.sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(file_text.sys, "executable", str(app))
    for key in list(os.environ):
        if key.startswith("_PYI_") or key == "SECRET_TOKEN":
            monkeypatch.delenv(key)
    monkeypatch.setenv("SECRET_TOKEN", "do-not-pass")
    with pytest.raises(file_text.WorkerUnavailable):
        file_text.worker_command()  # without them a one-file child would extract itself again
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", str(app))
    monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", str(meipass))
    cmd, env = file_text.worker_command()
    assert set(env) == {"PATH", "LANG", "LC_ALL", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_APPLICATION_HOME_DIR"}
    assert cmd[-2:] == [str(app), file_text.WORKER_FLAG]
    if file_text.sys.platform == "darwin":
        assert cmd[0] == "/usr/bin/sandbox-exec" and "(deny network*)" in cmd[2] and "(deny file-write*)" in cmd[2]


def test_returned_picture_carries_no_comment_exif_icc_or_xmp():
    from PIL import Image

    from wechat_decrypt_tool.agent_api.tools.media import fit_image

    exif = Image.Exif()
    exif[0x010F] = "SECRET-CAMERA"  # Make
    exif[0x8825] = {2: (37.0, 46.0, 0.0)}  # GPS latitude
    icc = b"\0\0\0\x80SECRET-ICC" + b"\0" * 114
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (120, 60, 30)).save(buffer, format="JPEG", exif=exif.tobytes(), icc_profile=icc,
                                                    comment=b"SECRET-COMMENT", xmp=b"<x:xmpmeta>SECRET-XMP</x:xmpmeta>")
    source = buffer.getvalue()
    assert all(marker in source for marker in (b"SECRET-CAMERA", b"SECRET-ICC", b"SECRET-COMMENT", b"SECRET-XMP"))
    for dimension in (2000, 16):  # as is, and resized
        out, mime, _size = fit_image(source, "image/jpeg", max_dimension=dimension)
        assert mime == "image/jpeg"
        assert not any(marker in out for marker in (b"SECRET", b"Exif\0\0", b"ICC_PROFILE", b"http://ns.adobe.com/xap"))
        reopened = Image.open(io.BytesIO(out))
        assert not {"exif", "icc_profile", "comment", "xmp"} & set(reopened.info), reopened.info.keys()
        assert reopened.getexif() == {} or len(reopened.getexif()) == 0


def test_zip_whose_directory_holds_more_entries_than_it_declares_is_refused(monkeypatch):
    import struct

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i in range(30):
            zf.writestr(f"junk/{i}", "x")
        zf.writestr("word/document.xml", "<w:document/>")
    data = bytearray(buffer.getvalue())
    at = data.rfind(b"PK\x05\x06")
    data[at + 8:at + 12] = struct.pack("<HH", 1, 1)  # the end record claims one entry
    monkeypatch.setattr(file_text, "ZIP_MAX_ENTRIES", 10)
    built = []
    real = zipfile.ZipFile

    def watch(*args, **kwargs):
        built.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(file_text.zipfile, "ZipFile", watch)
    result = file_text.extract_text(bytes(data), "many.docx")
    assert not result["ok"] and "entries" in result["message"] and built == []


def test_file_lookup_does_its_own_name_search_and_stops_at_the_deadline(wechat, monkeypatch):
    """The resolver's recursive glob cannot be stopped; the agent path searches names itself, per folder."""

    from wechat_decrypt_tool import media_helpers

    data = b"file stored under its checksum name\n"
    md5 = hashlib.md5(data).hexdigest()
    deep = wechat["wxid"] / "msg" / "file" / "2026-11" / "a" / "b"
    deep.mkdir(parents=True)
    (deep / f"x{md5}.txt").write_bytes(data)
    elsewhere = wechat["tmp"] / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / f"{md5}.txt").write_bytes(b"OUTSIDE")
    (wechat["wxid"] / "msg" / "file" / "0000-link").symlink_to(elsewhere)  # never entered
    seen = {}

    def resolve(account_dir, kind, md5, username, allow_fallback_scan=True, **k):
        seen["scan"] = allow_fallback_scan
        return None

    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", resolve)
    monkeypatch.setattr(media_helpers, "_fallback_search_media_by_md5", lambda *a, **k: (_ for _ in ()).throw(AssertionError("glob")))
    local = local_files.read_attachment_file(None, md5=md5, username=GROUP)
    assert local.data == data and seen["scan"] is False

    ticks = iter(range(1000))
    start = time.monotonic()
    monkeypatch.setattr(local_files.time, "monotonic", lambda: start + next(ticks))  # one second per folder
    with pytest.raises(ToolError, match="too long"):
        local_files.find_by_name(wechat["wxid"], [["msg", "file"]], ["*nothing-matches*"], start + 2.5)
