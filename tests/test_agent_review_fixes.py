"""Regressions for the independent review of 5127db4 (scratch/reports/mcp-coverage-review/findings.md).

Findings 1-4 were first run against the unfixed commit to confirm they fail there.
Synthetic fixtures only.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.agent_api import file_text, local_files
from wechat_decrypt_tool.agent_api.internal_api import InternalApiError
from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool, message_ref

from tests.test_agent_coverage_tools import RECORD_FILE_MD5, RECORD_XML, CoverageApi
from tests.test_agent_tools import ALICE, GROUP

GROUP_HASH = hashlib.md5(GROUP.encode()).hexdigest()
RIGHT = b"the file this message really sent\n"
RIGHT_MD5 = hashlib.md5(RIGHT).hexdigest()


def run(name: str, args: dict[str, Any], api: Optional[Any] = None):
    api = api or CoverageApi()
    return asyncio.run(call_tool(name, args, ToolContext(api=api, caller="mcp"))), api


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), (5, 6, 7)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def account(tmp_path, monkeypatch):
    """An account dir plus a WeChat dir; the resolver maps md5 -> path like the real one."""

    from wechat_decrypt_tool import media_helpers

    account_dir = tmp_path / "output" / "wxid_self_fixture"
    account_dir.mkdir(parents=True)
    wxid = tmp_path / "xwechat_files" / "wxid_self_fixture"
    month = wxid / "msg" / "file" / "2026-11"
    month.mkdir(parents=True)
    paths: dict[str, Path] = {}
    reads: list[str] = []

    def resolve(account_dir_arg, kind, md5, username, allow_fallback_scan=True, *, prefer_cache=True):
        reads.append(md5)
        return paths.get(md5)

    monkeypatch.setattr(media_helpers, "_resolve_account_dir", lambda account: account_dir)
    monkeypatch.setattr(media_helpers, "_resolve_account_wxid_dir", lambda a: wxid)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", resolve)
    monkeypatch.setattr(file_text, "extract_cached", lambda *a, **k: file_text.extract_text(a[-2], a[-1]), raising=False)
    return {"account_dir": account_dir, "wxid": wxid, "month": month, "paths": paths, "reads": reads}


def _record_dir(wxid: Path, record: str, index: int = 2, month: str = "2026-11") -> Path:
    path = wxid / "msg" / "attach" / GROUP_HASH / month / "Rec" / record / "F" / str(index)
    path.mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------- 1. hidden messages


HIDDEN = {"opId": 9, "hiddenAt": 1764000000}


@pytest.mark.parametrize("tool", ["wechat_read_file", "wechat_get_message", "wechat_get_image", "wechat_get_message_context",
                                  "wechat_get_voice_transcript"])
def test_hidden_message_is_refused_by_every_ref_tool(account, tool):
    api = CoverageApi()
    target = api.file if tool == "wechat_read_file" else api.quote
    if tool == "wechat_get_image":
        target = next(m for m in api.messages if m["renderType"] == "image")
    if tool == "wechat_get_voice_transcript":
        target = next(m for m in api.messages if m["renderType"] == "voice")
    # What /api/chat/messages/around returns for a hidden anchor: content blanked, other fields kept.
    target.update(localHidden=HIDDEN, content="")
    account["paths"][str(api.file.get("fileMd5"))] = account["month"] / "report.txt"
    (account["month"] / "report.txt").write_text("FILE TEXT OF A HIDDEN MESSAGE")
    api.image_bytes = _png()
    result, _ = run(tool, {"ref": message_ref(GROUP, target["id"])}, api)
    assert result.is_error and "hidden" in result.text.lower(), (tool, result.text[:200])
    assert "HIDDEN MESSAGE" not in result.text and "long quoted text" not in result.text
    assert not result.images and not account["reads"]
    assert not [c for c in api.calls if c[0].startswith("/api/chat/media")]


def test_hidden_day_anchor_is_left_out_of_listings(account):
    api = CoverageApi()
    first = next(m for m in api.messages if "2026-11-25" in time.strftime("%Y-%m-%d", time.localtime(m["createTime"])))
    first.update(localHidden=HIDDEN, content="", renderType="file", title="SECRET-HIDDEN-TITLE.pdf")
    result, _ = run("wechat_get_messages", {"chat": GROUP, "since": "2026-11-25", "limit": 5}, api)
    assert not result.is_error
    assert "SECRET-HIDDEN-TITLE" not in result.text and first["id"] not in result.text


# --------------------------------------------------------------------------- 2. the right attachment


def test_file_message_refuses_a_different_file_with_the_same_name(account):
    api = CoverageApi()
    api.file["fileMd5"] = RIGHT_MD5
    other = account["month"] / "report.txt"
    other.write_bytes(b"ANOTHER CHAT'S DOCUMENT WITH THE SAME NAME\n")
    account["paths"][RIGHT_MD5] = other
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert result.is_error and "ANOTHER CHAT" not in result.text
    other.write_bytes(RIGHT)
    ok, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert not ok.is_error and "the file this message really sent" in ok.text


def _history_with(api: CoverageApi, *, size: Optional[int], md5: str = "") -> None:
    xml = RECORD_XML.replace("<datasize>40</datasize>", f"<datasize>{size}</datasize>" if size is not None else "")
    xml = xml.replace(f"<fullmd5>{RECORD_FILE_MD5}</fullmd5>", f"<fullmd5>{md5}</fullmd5>" if md5 else "")
    api.history["recordItem"] = xml


def test_forwarded_file_with_two_different_candidates_is_ambiguous(account):
    api = CoverageApi()
    _history_with(api, size=len(RIGHT))
    (_record_dir(account["wxid"], "0000000000000001") / "minutes.txt").write_bytes(RIGHT)
    (_record_dir(account["wxid"], "0000000000000002") / "minutes.txt").write_bytes(b"x" * len(RIGHT))
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": 3}, api)
    assert result.is_error and "xxxxxxxx" not in result.text and "really sent" not in result.text


def test_forwarded_file_checks_the_stored_checksum_and_size(account):
    api = CoverageApi()
    (_record_dir(account["wxid"], "0000000000000001") / "minutes.txt").write_bytes(b"y" * len(RIGHT))
    _history_with(api, size=len(RIGHT), md5=RIGHT_MD5)
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": 3}, api)
    assert result.is_error and "yyyyyyyy" not in result.text
    _history_with(api, size=None)
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.history["id"]), "item": 3}, api)
    assert result.is_error and "yyyyyyyy" not in result.text  # no size, no checksum: cannot confirm


def test_forwarded_picture_never_uses_the_stored_server_id(account):
    api = CoverageApi()
    api.image_bytes = _png()
    run("wechat_get_image", {"ref": message_ref(GROUP, api.history["id"]), "item": 2}, api)
    assert not any("server_id" in params for _path, params in api.calls)


# --------------------------------------------------------------------------- 3. memory


def test_admission_is_decided_before_any_file_bytes_are_read(account, monkeypatch):
    api = CoverageApi()
    api.file["fileMd5"] = RIGHT_MD5
    path = account["month"] / "report.txt"
    path.write_bytes(RIGHT)
    account["paths"][RIGHT_MD5] = path
    release = threading.Event()
    entered = []
    real_read = local_files.read_attachment_file

    def counting_read(*args, **kwargs):
        entered.append(time.monotonic())
        return real_read(*args, **kwargs)

    def blocked_extract(*args, **kwargs):
        release.wait(10)
        return {"ok": True, "kind": "text", "text": "done", "truncated": False, "notes": []}

    monkeypatch.setattr(local_files, "read_attachment_file", counting_read)
    monkeypatch.setattr(file_text, "extract_in_worker", blocked_extract)
    monkeypatch.setattr(file_text, "extract_cached", lambda *a, **k: blocked_extract(), raising=False)
    monkeypatch.setattr(file_text, "_CACHE", type(file_text._CACHE)(), raising=False)

    async def scenario():
        ctx = ToolContext(api=api, caller="mcp")
        ref = message_ref(GROUP, api.file["id"])
        tasks = [asyncio.create_task(call_tool("wechat_read_file", {"ref": ref, "offset": i}, ctx)) for i in range(4)]
        await asyncio.sleep(0.5)
        reads_while_busy = len(entered)
        done_early = [t for t in tasks if t.done()]
        release.set()
        results = await asyncio.gather(*tasks)
        return reads_while_busy, done_early, results

    reads_while_busy, done_early, results = asyncio.run(scenario())
    assert reads_while_busy <= 2
    assert len(done_early) >= 2 and all("being read" in t.result().text.lower() for t in done_early), [t.result().text[:80] for t in done_early]


def _xlsx_with_long_shared_string(chars: int, columns: int) -> bytes:
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    cells = "".join(f'<c r="{chr(65 + i % 26)}{"" if i < 26 else chr(65 + i // 26)}1" t="s"><v>0</v></c>' for i in range(columns))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook {s} {r}><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/sharedStrings.xml", f"<sst {s}><si><t>{'z' * chars}</t></si></sst>")
        zf.writestr("xl/worksheets/sheet1.xml", f"<worksheet {s}><sheetData><row r=\"1\">{cells}</row></sheetData></worksheet>")
    return buffer.getvalue()


def test_output_budget_holds_while_building_a_row(monkeypatch):
    import tracemalloc

    monkeypatch.setattr(file_text, "MAX_CHARS", 20_000)
    data = _xlsx_with_long_shared_string(chars=1_000_000, columns=60)  # 60M characters if every cell were kept
    tracemalloc.start()
    try:
        result = file_text.extract_text(data, "wide.xlsx")
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["ok"] and len(result["text"]) <= 20_000
    assert peak < 40 * 1024 * 1024, f"peak {peak // (1024 * 1024)} MB"


# --------------------------------------------------------------------------- 4. local tools stay offline


class _SplitApi:
    """Messages from the synthetic fake; media routes (if a tool still calls them) from the real router."""

    def __init__(self, fake: CoverageApi, app: Any):
        from wechat_decrypt_tool.agent_api.internal_api import InternalApi

        self.fake, self.real = fake, InternalApi(app)
        self.calls = fake.calls

    async def get(self, path, params=None):
        return await self.fake.get(path, params)

    async def post(self, path, *, params=None, json=None):
        return await self.fake.post(path, params=params, json=json)

    async def request(self, method, path, *, params=None, json=None):
        return await self.real.request(method, path, params=params, json=json)

    async def get_bytes(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        return await self.real.get_bytes(path, params)


@pytest.fixture
def offline(account, monkeypatch):
    """The real chat media router over an empty cache; every way out to the network is recorded."""

    from fastapi import FastAPI

    from wechat_decrypt_tool import cdn_image_service, media_helpers, safe_fetch
    from wechat_decrypt_tool.routers import chat_media

    outbound: list[str] = []

    def record(name):
        def inner(*args, **kwargs):
            outbound.append(name)
            raise RuntimeError("network attempted")
        return inner

    account_dir = account["account_dir"]
    monkeypatch.setattr(chat_media, "_resolve_account_dir", lambda account=None: account_dir)
    monkeypatch.setattr(chat_media, "_resolve_account_wxid_dir", lambda a: account["wxid"], raising=False)
    monkeypatch.setattr(chat_media, "_resolve_media_path_for_kind", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", lambda *a, **k: None)
    monkeypatch.setattr(safe_fetch, "fetch_public", record("safe_fetch"))
    monkeypatch.setattr(media_helpers, "_try_fetch_emoticon_from_remote", record("emoticon-remote"))
    monkeypatch.setattr(chat_media, "_try_fetch_emoticon_from_remote", record("emoticon-remote"), raising=False)
    monkeypatch.setattr(media_helpers, "_download_http_bytes", record("http"))
    monkeypatch.setattr(chat_media, "_download_http_bytes", record("http"), raising=False)
    monkeypatch.setattr(cdn_image_service, "is_cdn_download_enabled", lambda *a, **k: True)
    monkeypatch.setattr(cdn_image_service, "standalone_implicit_download_allowed", lambda *a, **k: True)
    monkeypatch.setattr(cdn_image_service, "download_original_image", record("wxcdn"))
    monkeypatch.setattr(chat_media, "_lookup_image_cdn_download_info", lambda *a, **k: {"fileid": "f" * 40, "aeskey": "0" * 32}, raising=False)
    app = FastAPI()
    app.include_router(chat_media.router)
    return {"app": app, "outbound": outbound}


def test_sticker_missing_locally_makes_no_outbound_request(offline):
    api = _SplitApi(CoverageApi(), offline["app"])
    sticker = api.fake.messages[0]
    sticker.update(renderType="emoji", emojiMd5="7" * 32, emojiUrl="http://vweixinf.tc.qq.com/x")
    result, _ = run("wechat_get_image", {"ref": message_ref(GROUP, sticker["id"])}, api)
    assert result.is_error and not offline["outbound"], offline["outbound"]


def test_forwarded_photo_missing_locally_makes_no_outbound_request(offline):
    api = _SplitApi(CoverageApi(), offline["app"])
    result, _ = run("wechat_get_image", {"ref": message_ref(GROUP, api.fake.history["id"]), "item": 2}, api)
    assert result.is_error and not offline["outbound"], offline["outbound"]


def test_favorite_sticker_missing_locally_makes_no_outbound_request(offline):
    api = _SplitApi(CoverageApi(), offline["app"])
    api.fake.favorites[0]["attachments"].append({"renderType": "emoji", "fullMd5": "8" * 32, "title": "s"})
    result, _ = run("wechat_get_favorite_attachment", {"favorite_id": 7, "attachment": 4}, api)
    assert result.is_error and not offline["outbound"], offline["outbound"]


# --------------------------------------------------------------------------- 5. containment of picture lookups


def test_picture_lookup_pointing_outside_the_account_is_never_read(account, monkeypatch, tmp_path):
    from wechat_decrypt_tool import media_helpers
    from wechat_decrypt_tool.agent_api import local_media
    from wechat_decrypt_tool.agent_api.registry import ToolError

    outside = tmp_path / "elsewhere.png"
    outside.write_bytes(_png())
    decoded = []
    monkeypatch.setattr(media_helpers, "_resolve_media_path_from_hardlink", lambda *a, **k: outside)  # altered metadata
    monkeypatch.setattr(media_helpers, "_read_and_maybe_decrypt_media", lambda path, **k: decoded.append(path) or (b"", "x"))
    with pytest.raises(ToolError):
        local_media.read_local_picture(None, kind="image", username=GROUP, md5s=["a" * 32])
    assert decoded == []


def test_forwarded_picture_is_read_from_this_chats_record_folder(account, monkeypatch):
    from wechat_decrypt_tool.agent_api import local_media
    from wechat_decrypt_tool.routers import chat_media

    def no_server_id(*a, **k):
        raise AssertionError("a stored server id must not be looked up")

    monkeypatch.setattr(chat_media, "_lookup_resource_md5_by_server_id", no_server_id)
    monkeypatch.setattr(chat_media, "_lookup_image_md5_by_server_id_from_messages", no_server_id)
    png = _png()
    img = account["wxid"] / "msg" / "attach" / GROUP_HASH / "2026-11" / "Rec" / "00000000000000aa" / "Img"
    img.mkdir(parents=True)
    (img / "1").write_bytes(png)
    chat_media._fast_probe_record_image_in_chat_attach.cache_clear()
    data, mime = local_media.read_local_picture(
        None, kind="image", username=GROUP, md5s=[], record=local_media.RecordHint(index=1, size=len(png)))
    assert mime == "image/png" and data == png
    # The same picture is not found for another chat: lookups stay in md5(chat)'s folder.
    from wechat_decrypt_tool.agent_api.registry import ToolError

    with pytest.raises(ToolError):
        local_media.read_local_picture(None, kind="image", username=ALICE, md5s=[],
                                       record=local_media.RecordHint(index=1, size=len(png)))


# --------------------------------------------------------------------------- 6. parsers and the worker


def test_zip_entry_count_is_checked_before_the_directory_is_built(monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i in range(30):
            zf.writestr(f"junk/{i}", "x")
        zf.writestr("word/document.xml", "<w:document/>")
    monkeypatch.setattr(file_text, "ZIP_MAX_ENTRIES", 10)
    built = []
    real = zipfile.ZipFile

    def watch(*args, **kwargs):
        built.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(file_text.zipfile, "ZipFile", watch)
    result = file_text.extract_text(buffer.getvalue(), "many.docx")
    assert not result["ok"] and "entries" in result["message"]
    assert built == []


def test_only_stored_and_deflate_entries_are_read():
    buffer = io.BytesIO()
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_BZIP2) as zf:
        zf.writestr("word/document.xml", f"<w:document {w}><w:body><w:p><w:r><w:t>bz</w:t></w:r></w:p></w:body></w:document>")
    result = file_text.extract_text(buffer.getvalue(), "bz.docx")
    assert not result["ok"] and "compression method" in result["message"]


def test_worker_reply_is_json_with_only_known_fields():
    cleaned = file_text._clean_result({"ok": True, "kind": "text", "text": "t", "notes": ["n", 3], "extra": object(),
                                       "pages": True, "sheets": 2})
    assert cleaned == {"ok": True, "kind": "text", "text": "t", "truncated": False, "notes": ["n"], "sheets": 2}
    assert file_text._clean_result(["not", "a", "dict"])["ok"] is False


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="sandbox-exec is macOS only")
def test_worker_runs_sandboxed_with_a_minimal_environment(monkeypatch, tmp_path):
    import json as _json
    import subprocess

    monkeypatch.setenv("WECHAT_TOOL_MCP_TOKEN", "service-secret-for-test")
    cmd, env = file_text.worker_command()
    assert cmd[0] == "/usr/bin/sandbox-exec" and set(env) == {"PATH", "LANG", "LC_ALL"}
    probe = (
        "import json, os, socket\n"
        "out = {'env': sorted(os.environ)}\n"
        "try:\n socket.create_connection(('1.1.1.1', 80), timeout=3); out['net'] = 'open'\n"
        "except Exception as e:\n out['net'] = type(e).__name__\n"
        f"try:\n open({str(tmp_path / 'w.txt')!r}, 'w').write('x'); out['write'] = 'open'\n"
        "except Exception as e:\n out['write'] = type(e).__name__\n"
        "try:\n open(os.path.expanduser('~/.zshrc')).read(1); out['home'] = 'open'\n"
        "except Exception as e:\n out['home'] = type(e).__name__\n"
        "import pypdf; out['pypdf'] = 'ok'\n"
        "print(json.dumps(out))\n"
    )
    code_index = cmd.index("-c") + 1
    sys_path = cmd[code_index].split(";", 1)[0] + ";" + cmd[code_index].split(";")[1]  # keep the sys.path setup
    cmd = cmd[:code_index] + [sys_path + "\n" + probe]
    out = subprocess.run(cmd, env=env, capture_output=True, timeout=60, cwd="/")
    seen = _json.loads(out.stdout.decode().strip().splitlines()[-1])
    assert "WECHAT_TOOL_MCP_TOKEN" not in seen["env"] and set(seen["env"]) <= {"PATH", "LANG", "LC_ALL", "__CF_USER_TEXT_ENCODING"}
    assert seen["net"] != "open" and seen["write"] != "open" and seen["home"] != "open" and seen["pypdf"] == "ok"
    assert not (tmp_path / "w.txt").exists()


# --------------------------------------------------------------------------- 7. disclosure


def test_assistant_gets_no_file_text_tools_unless_allowed(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from wechat_decrypt_tool.ai.agent import FILE_TEXT_TOOLS, RegistryTools, assistant_tools
    from wechat_decrypt_tool.ai.settings import SETTINGS
    from wechat_decrypt_tool.routers import ai as ai_router

    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("WECHAT_TOOL_AI_SCHEDULER", "0")
    assert SETTINGS.share_file_text() is False
    names = {t.name for t in assistant_tools()}
    assert not names & FILE_TEXT_TOOLS
    refused = asyncio.run(RegistryTools(account=None, api=CoverageApi()).call("wechat_read_file", {"ref": "x|y"}))
    assert refused.is_error and "not available" in refused.text

    app = FastAPI()
    app.include_router(ai_router.router)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/ai/settings").json()["share_file_text"] is False
        assert client.put("/api/ai/settings/share-file-text", json={"enabled": "yes"}).status_code == 400
        assert client.put("/api/ai/settings/share-file-text", json={"enabled": True}).json()["settings"]["share_file_text"] is True
        tools = {t["name"] for t in client.get("/api/ai/tools").json()["tools"]}
        assert FILE_TEXT_TOOLS <= tools
        assert client.put("/api/ai/settings/share-file-text", json={"enabled": False}).json()["settings"]["share_file_text"] is False

    # An in-process (agent) request can never change it.
    from wechat_decrypt_tool.agent_api.internal_api import InternalApi

    with pytest.raises(InternalApiError) as caught:
        asyncio.run(InternalApi(app).request("PUT", "/api/ai/settings/share-file-text", json={"enabled": True}))
    assert caught.value.status_code == 403 and SETTINGS.share_file_text() is False


def test_returned_pictures_carry_no_metadata():
    from PIL import Image

    from wechat_decrypt_tool.agent_api.tools.media import fit_image

    exif = Image.Exif()
    exif[0x8825] = {2: (30.0, 15.0, 0.0), 4: (120.0, 30.0, 0.0)}  # GPS IFD
    exif[0x010F] = "FixtureCam"
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 100, 50)).save(buffer, format="JPEG", exif=exif.tobytes())
    assert Image.open(io.BytesIO(buffer.getvalue())).getexif()
    out, mime, _size = fit_image(buffer.getvalue(), "image/jpeg", max_dimension=1280)
    image = Image.open(io.BytesIO(out))
    assert mime == "image/jpeg" and not image.getexif() and "exif" not in image.info and b"FixtureCam" not in out


def test_hidden_sheets_rows_and_columns_are_not_returned():
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook {s} {r}><sheets><sheet name="Open" sheetId="1" r:id="rId1"/>'
                                       f'<sheet name="Secret" sheetId="2" state="hidden" r:id="rId2"/>'
                                       f'<sheet name="Deep" sheetId="3" state="veryHidden" r:id="rId2"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                                                 '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", f'<worksheet {s}><cols><col min="2" max="2" hidden="1"/></cols><sheetData>'
                                                f'<row r="1"><c r="A1" t="inlineStr"><is><t>shown</t></is></c><c r="B1" t="inlineStr"><is><t>HIDDEN-COL</t></is></c>'
                                                f'<c r="C1" t="inlineStr"><is><t>also shown</t></is></c></row>'
                                                f'<row r="2" hidden="1"><c r="A2" t="inlineStr"><is><t>HIDDEN-ROW</t></is></c></row></sheetData></worksheet>')
        zf.writestr("xl/worksheets/sheet2.xml", f'<worksheet {s}><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>HIDDEN-SHEET</t></is></c></row></sheetData></worksheet>')
    result = file_text.extract_text(buffer.getvalue(), "book.xlsx")
    assert result["ok"] and "shown" in result["text"] and "also shown" in result["text"]
    assert "HIDDEN" not in result["text"] and "Secret" not in result["text"]
    assert any("hidden sheet" in n for n in result["notes"]) and any("Hidden rows (1) and columns (1)" in n for n in result["notes"])


def test_errors_carry_no_local_paths(monkeypatch, tmp_path):
    from wechat_decrypt_tool.agent_api import registry

    secret_path = str(tmp_path / "Library" / "Containers" / "a b" / "xwechat_files" / "wxid_x" / "msg" / "file")

    async def boom_os(context, arguments):
        raise OSError(62, "Too many levels of symbolic links", secret_path)

    async def boom_other(context, arguments):
        raise RuntimeError(f"cannot open {secret_path}/x.pdf")

    for handler in (boom_os, boom_other):
        spec = registry.ToolSpec(name="wechat_test_boom", title="t", description="d" * 50,
                                 input_schema={"type": "object", "properties": {}}, handler=handler)
        monkeypatch.setitem(registry._REGISTRY, "wechat_test_boom", spec)
        result = asyncio.run(call_tool("wechat_test_boom", {}, ToolContext(api=CoverageApi())))
        assert result.is_error and str(tmp_path) not in result.text and "wxid_x" not in result.text
    assert registry.redact_paths("GET /api/chat/media/image -> 404") == "GET /api/chat/media/image -> 404"


# --------------------------------------------------------------------------- small items


def test_post_id_accepts_ascii_digits_only(tmp_path):

    from fastapi import HTTPException

    from wechat_decrypt_tool.routers import sns as sns_router

    with pytest.raises(HTTPException) as caught:
        sns_router._fork_post_tids("١٢٣")  # Arabic-Indic digits pass str.isdigit()
    assert caught.value.status_code == 400
    result, api = run("wechat_get_moment_image", {"post_id": "١٢٣"})
    assert result.is_error and "Invalid post id" in result.text and not api.calls


def test_ref_table_must_equal_the_chats_own_table():
    digest = hashlib.md5(GROUP.encode()).hexdigest()
    for table in (f"Msg_{digest}_old", f"x{digest}", f"Msg_{digest}x"):
        result, api = run("wechat_get_message", {"ref": f"[[msg:{GROUP}|message_0:{table}:3]]"})
        assert result.is_error and "does not belong" in result.text, table
        assert not [c for c in api.calls if c[0] == "/api/chat/messages/around"]


def test_moments_local_only_route_makes_no_outbound_request(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from wechat_decrypt_tool import safe_fetch, sns_media
    from wechat_decrypt_tool.routers import sns as sns_router

    calls = []
    monkeypatch.setattr(safe_fetch, "fetch_public", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(sns_media, "_fetch_sns_cdn", lambda *a, **k: calls.append(2), raising=False)
    account_dir = tmp_path / "wxid_me"
    account_dir.mkdir()
    monkeypatch.setattr(sns_router, "_resolve_account_dir", lambda account=None: account_dir)
    monkeypatch.setattr(sns_router, "_resolve_account_wxid_dir", lambda a: tmp_path / "wechat")
    monkeypatch.setattr(sns_router, "_resolve_sns_cached_image_path_bounded", lambda **k: "", raising=False)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(sns_router.get_sns_media(account="wxid_me", create_time=1, post_id="1", media_id="2", md5="a" * 32))
    assert caught.value.status_code == 404 and calls == []
