"""Fork: every export runs in standalone mode without upstream's closed export components.

Each test runs with the `wce_integrity` extension un-importable and with every
entry point into the closed integrity module / native core replaced by a
recorder that fails the test when called. Outbound network connections are
recorded the same way. Fixtures are synthetic.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.abc
import json
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from wechat_decrypt_tool import (
    chat_export_service,
    export_integrity,
    native_core_client,
    native_core_export,
    sns_export_service,
)
from wechat_decrypt_tool.routers import (
    account_archive_export,
    chat_contacts,
    chat_export,
    import_decrypted,
    record_export,
)
from wechat_decrypt_tool.standalone_export import (
    CHAT_RUNTIME_JS,
    ENCRYPTION_UNAVAILABLE_MESSAGE,
    export_css,
    page_fragment_js,
)

ACCOUNT = "wxid_fork_owner"
FRIEND = "wxid_fork_friend"
TEXT_MESSAGES = 45
PAGE_SIZE = 20


# ---------------------------------------------------------------------------
# guard: no closed module, no native core, no network
# ---------------------------------------------------------------------------


class _BlockClosedModule(importlib.abc.MetaPathFinder):
    def __init__(self, calls: list[str]):
        self.calls = calls

    def find_spec(self, fullname, path=None, target=None):  # noqa: D401 - importlib protocol
        if fullname.endswith("native.wce_integrity"):
            self.calls.append(f"import:{fullname}")
            raise ImportError("closed module blocked in fork tests")
        return None


@pytest.fixture
def closed_calls(monkeypatch):
    """Standalone mode with every closed entry point turned into a failing recorder."""
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE", "1")
    calls: list[str] = []

    def recorder(name):
        def _called(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError(f"closed export component called in standalone mode: {name}")

        return _called

    targets = [
        (export_integrity, "load_wce_integrity_native"),
        (export_integrity, "seal_export_manifest"),
        (chat_export_service, "load_wce_integrity_native"),
        (chat_export_service, "_load_wce_integrity_native"),
        (chat_export_service, "write_active_html_zip_integrity"),
        (chat_export_service, "write_zip_integrity_sidecars"),
        (chat_export_service, "encrypt_export_file_and_remove_source"),
        (sns_export_service, "prepare_html_zip_assets"),
        (sns_export_service, "protect_html_document_with_external_assets"),
        (sns_export_service, "write_active_html_zip_integrity"),
        (sns_export_service, "write_zip_integrity_sidecars"),
        (sns_export_service, "encrypt_export_file_and_remove_source"),
        (record_export, "load_wce_integrity_native"),
        (record_export, "write_protected_html_file"),
        (record_export, "write_file_integrity_sidecars"),
        (record_export, "encrypt_export_file_and_remove_source"),
        (chat_contacts, "load_wce_integrity_native"),
        (chat_contacts, "write_protected_html_file"),
        (chat_contacts, "write_file_integrity_sidecars"),
        (chat_contacts, "seal_bytes_artifact"),
        (chat_contacts, "seal_protected_html_bytes"),
        (chat_contacts, "encrypt_export_file_and_remove_source"),
        (account_archive_export, "write_zip_integrity_sidecars"),
        (account_archive_export, "encrypt_export_file_and_remove_source"),
        (native_core_export, "seal_export_manifest"),
        (native_core_export, "get_native_core_client"),
        (native_core_export, "managed_native_core_operation"),
        (native_core_client, "get_native_core_client"),
    ]
    for module, name in targets:
        monkeypatch.setattr(module, name, recorder(f"{module.__name__}.{name}"))

    finder = _BlockClosedModule(calls)
    sys.meta_path.insert(0, finder)
    sys.modules.pop("wechat_decrypt_tool.native.wce_integrity", None)

    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in {"127.0.0.1", "::1", "localhost"}:
            calls.append(f"network:{host}")
            raise OSError("outbound network blocked in fork export tests")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    try:
        yield calls
    finally:
        sys.meta_path.remove(finder)
    assert calls == []
    assert "wechat_decrypt_tool.native.wce_integrity" not in sys.modules


def test_guard_detects_a_closed_component_call(closed_calls, tmp_path, monkeypatch):
    """The guard itself: a path that still reaches the closed module must fail."""
    monkeypatch.setattr(record_export, "sealing_enabled", lambda: True)
    req = record_export.RecordExportRequest(account=ACCOUNT, dataset="payments", format="json", output_dir=str(tmp_path))
    with pytest.raises(AssertionError, match="closed export component"):
        record_export.export_records(_request(), req)
    assert closed_calls == ["wechat_decrypt_tool.routers.record_export.load_wce_integrity_native"]
    closed_calls.clear()


# ---------------------------------------------------------------------------
# synthetic account
# ---------------------------------------------------------------------------

_IMAGE_MD5 = "a" * 32
_VIDEO_MD5 = "b" * 32
_RECORD_IMAGE_MD5 = "d" * 32


def _sqlite(path: Path, statements: list[tuple[str, tuple]]) -> None:
    conn = sqlite3.connect(path)
    try:
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _record_item_xml() -> str:
    return (
        "<recordinfo><title>群聊的聊天记录</title><desc>合成记录</desc><datalist count=\"2\">"
        "<dataitem datatype=\"1\" dataid=\"1\"><sourcename>甲</sourcename><sourcetime>2025-01-01 10:00</sourcetime>"
        "<datadesc>合成记录正文一</datadesc></dataitem>"
        f"<dataitem datatype=\"2\" dataid=\"2\"><sourcename>乙</sourcename><fullmd5>{_RECORD_IMAGE_MD5}</fullmd5></dataitem>"
        "</datalist></recordinfo>"
    )


def _make_account(root: Path) -> Path:
    account_dir = root / "output" / "databases" / ACCOUNT
    account_dir.mkdir(parents=True)
    contact_cols = "username TEXT, remark TEXT, nick_name TEXT, alias TEXT, local_type INTEGER, verify_flag INTEGER, big_head_url TEXT, small_head_url TEXT"
    _sqlite(
        account_dir / "contact.db",
        [
            (f"CREATE TABLE contact ({contact_cols})", ()),
            (f"CREATE TABLE stranger ({contact_cols})", ()),
            ("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (ACCOUNT, "", "Owner", "", 1, 0, "", "")),
            ("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (FRIEND, "", "Synthetic Friend", "", 1, 0, "", "")),
        ],
    )
    _sqlite(
        account_dir / "session.db",
        [
            ("CREATE TABLE SessionTable (username TEXT, is_hidden INTEGER, sort_timestamp INTEGER)", ()),
            ("INSERT INTO SessionTable VALUES (?, ?, ?)", (FRIEND, 0, 1735689600)),
        ],
    )
    table = f"msg_{hashlib.md5(FRIEND.encode('utf-8')).hexdigest()}"
    base = 1735689600
    rows: list[tuple] = []
    for i in range(1, TEXT_MESSAGES + 1):
        rows.append((i, 100000 + i, 1, i, 1 if i % 2 == 0 else 2, base + i * 60, f"SYNMSG{i:04d}", None))
    n = TEXT_MESSAGES
    rows.append((n + 1, 200001, 3, n + 1, 2, base + (n + 1) * 60, f'<msg><img md5="{_IMAGE_MD5}" /></msg>', None))
    rows.append(
        (
            n + 2,
            200002,
            43,
            n + 2,
            2,
            base + (n + 2) * 60,
            f'<msg><videomsg md5="{_VIDEO_MD5}" cdnvideourl="missing_video_file" /></msg>',
            None,
        )
    )
    record_xml = (
        "<msg><appmsg><title>群聊的聊天记录</title><des>合成记录</des><type>19</type>"
        f"<recorditem><![CDATA[{_record_item_xml()}]]></recorditem></appmsg></msg>"
    )
    rows.append((n + 3, 200003, 49, n + 3, 2, base + (n + 3) * 60, record_xml, None))
    _sqlite(
        account_dir / "message_0.db",
        [
            ("CREATE TABLE Name2Id (rowid INTEGER PRIMARY KEY, user_name TEXT)", ()),
            ("INSERT INTO Name2Id(rowid, user_name) VALUES (1, ?)", (ACCOUNT,)),
            ("INSERT INTO Name2Id(rowid, user_name) VALUES (2, ?)", (FRIEND,)),
            (
                f"CREATE TABLE {table} (local_id INTEGER, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, "
                "real_sender_id INTEGER, create_time INTEGER, message_content TEXT, compress_content BLOB)",
                (),
            ),
            *[
                (
                    f"INSERT INTO {table} (local_id, server_id, local_type, sort_seq, real_sender_id, create_time, "
                    "message_content, compress_content) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                for row in rows
            ],
        ],
    )
    # Only the image original exists on disk; the video original is missing.
    (account_dir / "resource" / "aa").mkdir(parents=True)
    (account_dir / "resource" / "aa" / f"{_IMAGE_MD5}.jpg").write_bytes(b"\xff\xd8\xff\xe0synthetic\xff\xd9")
    return account_dir


@pytest.fixture
def synthetic_root(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path))
    _make_account(tmp_path)
    return tmp_path


def _wait(manager, export_id: str, timeout: float = 30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = manager.get_job(export_id)
        if job and job.status in {"done", "error", "cancelled"}:
            return job
        time.sleep(0.05)
    raise AssertionError("export job did not finish in time")


def _chat_job(*, export_format: str, output_mode: str = "zip", output_dir: Path | None = None):
    job = chat_export_service.CHAT_EXPORT_MANAGER.create_job(
        account=ACCOUNT,
        source="decrypted",
        scope="selected",
        usernames=[FRIEND],
        export_format=export_format,
        start_time=None,
        end_time=None,
        include_hidden=False,
        include_official=False,
        include_media=True,
        media_kinds=["image", "emoji", "video", "video_thumb", "voice", "file"],
        message_types=[],
        output_dir=str(output_dir) if output_dir is not None else None,
        allow_process_key_extract=False,
        download_remote_media=False,
        html_page_size=PAGE_SIZE,
        privacy_mode=False,
        file_name=f"fork-{export_format}",
        output_mode=output_mode,
        folder_name="fork-folder",
    )
    return _wait(chat_export_service.CHAT_EXPORT_MANAGER, job.export_id)


def _xlsx_rows(data: bytes) -> int:
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as book:
        sheet = next(n for n in book.namelist() if n.startswith("xl/worksheets/sheet"))
        return len(re.findall(r"<row[ >]", book.read(sheet).decode("utf-8")))


def _assert_unsealed_zip(names: list[str]) -> None:
    assert not [n for n in names if n.startswith(("_integrity/", "assets/_wce/"))]
    assert not [n for n in names if n.endswith((".wce", ".wce.sig", ".signature.wes"))]


# ---------------------------------------------------------------------------
# chat
# ---------------------------------------------------------------------------

TOTAL_MESSAGES = TEXT_MESSAGES + 3


@pytest.mark.parametrize("export_format", ["html", "json", "txt", "excel"])
def test_chat_export_every_format_is_written_unsealed(closed_calls, synthetic_root, export_format):
    job = _chat_job(export_format=export_format)
    assert job.status == "done", job.error
    assert job.progress.messages_exported == TOTAL_MESSAGES
    # The image original is on disk; the video original is not and is counted as missing.
    assert job.progress.media_copied >= 1
    assert job.progress.media_missing >= 1

    with zipfile.ZipFile(job.zip_path) as archive:
        names = archive.namelist()
        _assert_unsealed_zip(names)
        report = json.loads(archive.read("report.json"))
        assert any(item.get("kind") == "video" for item in report["missingMedia"])
        conv_dir = next(n for n in names if n.startswith("conversations/") and n.endswith(("/messages.html", "/messages.json", "/messages.txt", "/messages.xlsx"))).rsplit("/", 1)[0]

        if export_format == "json":
            payload = json.loads(archive.read(f"{conv_dir}/messages.json"))
            assert len(payload["messages"]) == TOTAL_MESSAGES
        elif export_format == "txt":
            text = archive.read(f"{conv_dir}/messages.txt").decode("utf-8")
            assert all(f"SYNMSG{i:04d}" in text for i in range(1, TEXT_MESSAGES + 1))
        elif export_format == "excel":
            assert _xlsx_rows(archive.read(f"{conv_dir}/messages.xlsx")) == TOTAL_MESSAGES + 1
        else:
            assert "assets/chat-export.css" in names and "assets/chat-export.js" in names
            assert archive.read("assets/chat-export.js").decode("utf-8") == CHAT_RUNTIME_JS
            page = archive.read(f"{conv_dir}/messages.html").decode("utf-8")
            index = archive.read("index.html").decode("utf-8")
            for document in (page, index):
                assert '<link id="wceStyle" rel="stylesheet" href="' in document
                assert "data-wce-sri" not in document
                assert "wceBrandAttribution" not in document
                assert "data-wce-folder-sessions" not in document
            assert '<script defer src="../../assets/chat-export.js"></script>' in page
            pages = sorted(n for n in names if n.startswith(f"{conv_dir}/pages/page-"))
            assert len(pages) == 2  # 48 messages, 20 per page: two older pages + one inline page
            older = "".join(archive.read(n).decode("utf-8") for n in pages)
            assert older.count("__WCE_FORK_PAGES__") == 4
            inline_nodes = page.count("data-wce-create-time=")
            older_nodes = older.count("data-wce-create-time=")
            assert inline_nodes + older_nodes == TOTAL_MESSAGES
            meta = json.loads(re.search(r'id="wcePageMeta">(.*?)</script>', page).group(1))
            assert meta["totalPages"] == 3 and meta["totalMessages"] == TOTAL_MESSAGES
            assert 'data-wce-chat-history="1"' in page
            media_index = json.loads(re.search(r'id="wceMediaIndex">(.*?)</script>', page).group(1))
            assert isinstance(media_index, dict)
            assert any(n.startswith("media/images/") for n in names)


def test_chat_html_folder_export_is_written_unsealed(closed_calls, synthetic_root):
    out = synthetic_root / "exports"
    job = _chat_job(export_format="html", output_mode="folder", output_dir=out)
    assert job.status == "done", job.error
    folder = out / "fork-folder"
    files = [p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()]
    assert "assets/chat-export.js" in files and "assets/chat-sessions.js" in files
    _assert_unsealed_zip(files)
    state = json.loads((folder / ".wechat-chat-export.json").read_text(encoding="utf-8"))
    assert state["config"]["htmlRuntime"] == "fork-standalone-1"
    page = next(folder.glob("conversations/*/messages.html")).read_text(encoding="utf-8")
    assert "data-wce-folder-sessions" in page and "data-wce-sri" not in page


def test_encrypted_exports_are_refused_with_a_clear_error(closed_calls, synthetic_root):
    key = base64.b64encode(b"k" * 32).decode()
    with pytest.raises(ValueError, match="独立模式不支持加密导出"):
        native_core_export.decode_export_content_key(key, enabled=True)

    app = FastAPI()
    app.include_router(chat_export.router)
    with TestClient(app) as client:
        response = client.post(
            "/api/chat/exports",
            json={"account": ACCOUNT, "usernames": [FRIEND], "format": "json", "encrypt": True, "content_key_base64": key},
        )
    assert response.status_code == 400
    assert response.json()["detail"] == ENCRYPTION_UNAVAILABLE_MESSAGE


# ---------------------------------------------------------------------------
# Moments
# ---------------------------------------------------------------------------


def _timeline_xml(text: str) -> str:
    return (
        f"<TimelineObject><username>{FRIEND}</username><createTime>1700000000</createTime>"
        f"<contentDesc>{text}</contentDesc><ContentObject><type>1</type></ContentObject></TimelineObject>"
    )


@pytest.mark.parametrize("export_format", ["html", "json", "txt", "excel"])
def test_sns_export_every_format_is_written_unsealed(closed_calls, tmp_path, export_format):
    account_dir = tmp_path / ACCOUNT
    account_dir.mkdir()
    _sqlite(
        account_dir / "sns.db",
        [
            ("CREATE TABLE SnsTimeLine (tid INTEGER, user_name TEXT, content TEXT)", ()),
            ("INSERT INTO SnsTimeLine VALUES (?, ?, ?)", (41, FRIEND, _timeline_xml("合成朋友圈一"))),
            ("INSERT INTO SnsTimeLine VALUES (?, ?, ?)", (42, FRIEND, _timeline_xml("合成朋友圈二"))),
        ],
    )
    job = sns_export_service.ExportJob(
        export_id=f"fork-sns-{export_format}",
        account=ACCOUNT,
        options={
            "scope": "selected",
            "usernames": [FRIEND],
            "format": export_format,
            "useCache": True,
            "outputDir": str(tmp_path / "out"),
            "outputMode": "zip",
        },
    )
    with (
        patch.object(sns_export_service, "sync_sns_realtime_timeline_latest", return_value={"status": "ok"}),
        patch.object(sns_export_service, "_account_display_name", return_value="Owner"),
    ):
        output = sns_export_service.SnsExportManager()._run_job(job, account_dir)
    assert job.status == "done", job.error
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        _assert_unsealed_zip(names)
        if export_format == "html":
            assert "assets/sns.css" in names
            page = archive.read(f"sns_{FRIEND}.html").decode("utf-8")
            assert '<link rel="stylesheet" href="assets/sns.css" />' in page
            assert "data-wce-protected-root" not in page and "<script" not in page
            assert page.count('class="wse-sns-post ') == 2
            assert ".wse-sns-post-list" in archive.read("assets/sns.css").decode("utf-8")
        elif export_format == "json":
            assert len(json.loads(archive.read(f"sns_{FRIEND}.json"))["posts"]) == 2
        elif export_format == "txt":
            assert "合成朋友圈二" in archive.read(f"sns_{FRIEND}.txt").decode("utf-8")
        else:
            assert _xlsx_rows(archive.read(f"sns_{FRIEND}.xlsx")) >= 3


# ---------------------------------------------------------------------------
# records, favorites, contacts
# ---------------------------------------------------------------------------


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "scheme": "http", "server": ("testserver", 80), "path": "/", "headers": []})


_RECORDS = {
    "friend-verifications": [{"userName": "wxid_v", "content": "你好 <b>", "isSender": False, "timeText": "2025-01-01"}],
    "mini-programs": [{"userName": "wx_app", "titles": ["合成小程序"], "summary": {"registerBody": "某公司"}, "lastUpdateText": "2025-01-02"}],
    "finder": [{"finderUsername": "finder_x", "description": "合成直播", "liveStatus": 2, "replayStatus": 1}],
    "payments": [{"kind": "transfer", "amountText": "¥1.00", "transferState": "received", "transferStatus": "已收款"}],
    "biz": [{"title": "合成文章", "description": "摘要", "timestamp": 1700000000, "url": "https://example.test/a"}],
}


@pytest.mark.parametrize("export_format", ["html", "json", "txt", "excel"])
@pytest.mark.parametrize("dataset", sorted(_RECORDS))
def test_record_export_every_dataset_and_format_is_written_unsealed(closed_calls, tmp_path, dataset, export_format):
    req = record_export.RecordExportRequest(
        account=ACCOUNT,
        dataset=dataset,
        username="gh_synthetic" if dataset == "biz" else "",
        subject_name="合成服务号" if dataset == "biz" else "",
        format=export_format,
        output_dir=str(tmp_path),
    )
    with patch.object(record_export, "_load_records", return_value=(list(_RECORDS[dataset]), {"account": ACCOUNT})):
        result = record_export.export_records(_request(), req)
    output = Path(result["outputPath"])
    assert result["sealStatus"] == "unsealed" and result["authoritativeSealFormat"] == "unsealed"
    assert result["integrityManifestPath"] == "" and result["nativeIntegritySignaturePath"] == ""
    assert sorted(p.name for p in tmp_path.iterdir()) == [output.name]
    data = output.read_bytes()
    if export_format == "json":
        assert len(json.loads(data)["items"]) == 1
    elif export_format == "excel":
        assert _xlsx_rows(data) == 2
    elif export_format == "html":
        document = data.decode("utf-8")
        assert "<style>" in document and "data-wce" not in document and "<script" not in document
        css_kind = "records-generic" if dataset == "friend-verifications" else "records-project"
        assert export_css(css_kind) in document
    else:
        assert data.decode("utf-8").count("[1]") == 1


@pytest.mark.parametrize("export_format", ["html", "json"])
def test_favorites_export_goes_through_the_unsealed_chat_archive(closed_calls, synthetic_root, export_format):
    favorites = [
        {"localId": 1, "serverId": 11, "type": 1, "updateTime": 1700000000, "textBlocks": ["合成收藏文本"], "attachments": []},
    ]
    req = record_export.RecordExportRequest(
        account=ACCOUNT, dataset="favorites", format=export_format, output_dir=str(synthetic_root / "fav")
    )
    with patch.object(record_export, "_load_records", return_value=(favorites, {"account": ACCOUNT})):
        result = record_export.export_records(_request(), req)
    assert result["messagesExported"] == 1
    with zipfile.ZipFile(result["outputPath"]) as archive:
        _assert_unsealed_zip(archive.namelist())


_CONTACT = {
    "username": "wxid_c",
    "displayName": "合成联系人",
    "remark": "",
    "nickname": "合成",
    "alias": "",
    "type": "friend",
    "officialAccountKind": "",
    "officialAccountType": "",
    "region": "",
    "country": "",
    "province": "",
    "city": "",
    "source": "",
    "sourceScene": "",
    "avatarLink": "",
}


@pytest.mark.parametrize("export_format", ["html", "json", "txt", "excel", "csv"])
def test_contacts_export_every_format_is_written_unsealed(closed_calls, tmp_path, export_format):
    account_dir = tmp_path / ACCOUNT
    account_dir.mkdir()
    out = tmp_path / "out"
    with (
        patch.object(chat_contacts, "_resolve_account_dir", return_value=account_dir),
        patch.object(chat_contacts, "_resolve_contacts_source_for_account", return_value="decrypted"),
        patch.object(chat_contacts, "_collect_contacts_for_account", return_value=[dict(_CONTACT)]),
    ):
        result = chat_contacts.export_chat_contacts(
            _request(), chat_contacts.ContactExportRequest(account=ACCOUNT, output_dir=str(out), format=export_format)
        )
    assert result["sealStatus"] == "unsealed" and result["count"] == 1
    output = Path(result["outputPath"])
    assert sorted(p.name for p in out.iterdir()) == [output.name]
    if export_format == "html":
        document = output.read_text(encoding="utf-8")
        assert document.count('class="contact-card"') == 1
        assert export_css("contacts") in document and "data-wce" not in document


def test_browser_contacts_export_routes_do_not_seal(closed_calls):
    app = FastAPI()
    app.include_router(chat_contacts.router)
    with TestClient(app) as client:
        style = client.get("/api/chat/contacts/export/style")
        sealed = client.post(
            "/api/chat/contacts/export/seal",
            json={"file_name": "contacts.html", "content_base64": base64.b64encode(b"<html></html>").decode()},
        )
    assert style.status_code == 200 and ".contact-grid" in style.text
    assert sealed.status_code == 200
    # The browser flow writes its own bytes when no manifest/signature file names come back.
    assert sealed.json() == {"status": "success", "sealStatus": "unsealed"}


# ---------------------------------------------------------------------------
# account archive
# ---------------------------------------------------------------------------


def test_account_archive_is_written_unsealed_and_reimports(closed_calls, tmp_path):
    account_dir = tmp_path / "data" / ACCOUNT
    account_dir.mkdir(parents=True)
    _sqlite(account_dir / "contact.db", [("CREATE TABLE contact (username TEXT)", ())])
    _sqlite(account_dir / "session.db", [("CREATE TABLE SessionTable (username TEXT)", ())])
    (account_dir / "resource").mkdir()
    (account_dir / "resource" / "x.bin").write_bytes(b"synthetic")
    job = account_archive_export.AccountArchiveExportJob(export_id="fork-archive")
    with account_archive_export._JOBS_LOCK:
        account_archive_export._JOBS[job.export_id] = job
    try:
        with patch.object(account_archive_export, "_resolve_account_dir", return_value=account_dir):
            account_archive_export._run_account_archive_export(
                job.export_id,
                {"account": ACCOUNT, "output_dir": str(tmp_path / "out"), "include_databases": True, "include_resources": True},
            )
    finally:
        with account_archive_export._JOBS_LOCK:
            account_archive_export._JOBS.pop(job.export_id, None)
    assert job.status == "done", job.error
    with zipfile.ZipFile(job.zip_path) as archive:
        names = archive.namelist()
        _assert_unsealed_zip(names)
        assert f"{ACCOUNT}/contact.db" in names and f"{ACCOUNT}/resource/x.bin" in names
    preview = import_decrypted._validate_import_archive(Path(job.zip_path))
    assert preview["integrity_present"] is False


# ---------------------------------------------------------------------------
# viewer runtime
# ---------------------------------------------------------------------------


def test_page_fragment_round_trips_through_the_runtime_registry():
    script = page_fragment_js(3, '<div data-wce-create-time="1">a</div></script> ')
    assert script.startswith("(window.__WCE_FORK_PAGES__=window.__WCE_FORK_PAGES__||{})[3]=")
    assert "</script>" not in script and " " not in script
    for hook in ("wcePageMeta", "wceMediaIndex", "__WCE_FORK_PAGES__", "data-wce-chat-history", "data-record-item-b64", "'videos'"):
        assert hook in CHAT_RUNTIME_JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_chat_runtime_is_valid_javascript(tmp_path):
    path = tmp_path / "chat-export.js"
    path.write_text(CHAT_RUNTIME_JS, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
