"""Fork: show what was revoked (synthetic data only).

A revoke rewrites a row in place into a system notice. The sync engine keeps
the old version in `fork_message_history`; these tests check that it keeps
enough of the row to display it, and that the chat API, the agent tools and
search show it as the original of the notice.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import zstandard

from test_standalone_sync import (  # noqa: F401  (`standalone` is a fixture)
    ACCOUNT,
    FRIEND,
    EncryptedDb,
    LiveAccount,
    _msg_table,
    _plain_db,
    _rows,
    standalone,
)
from wechat_decrypt_tool.standalone_sync import runtime, search_index
from wechat_decrypt_tool.standalone_sync.service import StandaloneSyncService

TABLE = _msg_table(FRIEND)
ARCHIVE = "message_0_fork_archive.db"
NOTICE = '"Friend" 撤回了一条消息'
# Same columns as a WeChat 4.x chat table.
FULL_SCHEMA = (
    f'CREATE TABLE "{TABLE}"(local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, '
    "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, "
    "download_status INTEGER, server_seq INTEGER, origin_source INTEGER, source TEXT, message_content TEXT, "
    "compress_content TEXT, packed_info_data BLOB, WCDB_CT_message_content INTEGER DEFAULT NULL, "
    "WCDB_CT_source INTEGER DEFAULT NULL)"
)
IMAGE_XML = '<msg><img md5="0123456789abcdef0123456789abcdef" length="100" /></msg>'


def _insert(local_type: int, content, *, ct: int, flag=None, sender_rowid: int = 2) -> tuple[str, tuple]:
    return (
        f'INSERT INTO "{TABLE}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, source, '
        "message_content, packed_info_data, WCDB_CT_message_content) VALUES (?, ?, ?, ?, ?, 2, ?, ?, ?, ?)",
        (7000 + ct % 1000, local_type, ct * 1000, sender_rowid, ct, "<msgsource></msgsource>", content,
         b"\x08\x01", flag),
    )


def _full_account(tmp_path: Path, monkeypatch) -> LiveAccount:
    live = LiveAccount(tmp_path, monkeypatch)
    for target in (live.plain_dir / "message_0.db", live.output / "message_0.db"):
        target.unlink()
    zipped = zstandard.ZstdCompressor().compress("compressed fixture original".encode())
    _plain_db(live.plain_dir / "message_0.db", [
        ("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)", ()),
        ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 0)", (ACCOUNT,)),
        ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 1)", (FRIEND,)),
        (FULL_SCHEMA, ()),
        _insert(1, "plain fixture text one", ct=1_700_000_001),
        _insert(1, "walrusfixture original words", ct=1_700_000_002),  # 2: revoked below
        _insert(3, IMAGE_XML, ct=1_700_000_003),  # 3: image, revoked below
        _insert(1, zipped, ct=1_700_000_004, flag=4),  # 4: zstd-compressed text, revoked below
        _insert(1, "plain fixture text five", ct=1_700_000_005, sender_rowid=1),
    ])
    (live.output / "message_0.db").write_bytes((live.plain_dir / "message_0.db").read_bytes())
    live.enc.pop("message_0.db", None)
    live.write_live()
    return live


def _revoke(live: LiveAccount, *local_ids: int) -> None:
    marks = ",".join(str(i) for i in local_ids)
    _plain_db(live.plain_dir / "message_0.db", [(
        f"UPDATE \"{TABLE}\" SET local_type = 10000, message_content = ?, WCDB_CT_message_content = NULL, "
        f"packed_info_data = NULL WHERE local_id IN ({marks})", (NOTICE,),
    )])
    live.write_live()


@pytest.fixture
def revoked(tmp_path, monkeypatch, standalone):
    live = _full_account(tmp_path, monkeypatch)
    service = StandaloneSyncService()
    service.run_now()
    _revoke(live, 2, 3, 4)
    service.run_now()
    runtime.set_active(True)
    return live, service


def test_history_keeps_every_column_needed_to_display(revoked) -> None:
    live, _service = revoked
    cols = [r[1] for r in _rows(live.output / ARCHIVE, "PRAGMA table_info(fork_message_history)")]
    for needed in ("message_content", "compress_content", "packed_info_data", "source", "WCDB_CT_message_content",
                   "WCDB_CT_source", "real_sender_id", "server_id", "create_time", "local_type"):
        assert needed in cols
    rows = _rows(live.output / ARCHIVE, "SELECT local_id, local_type, WCDB_CT_message_content, source, packed_info_data "
                                        "FROM fork_message_history ORDER BY local_id")
    assert [(r[0], r[1], r[2]) for r in rows] == [(2, 1, None), (3, 3, None), (4, 1, 4)]
    assert rows[0][3] == "<msgsource></msgsource>" and rows[0][4] == b"\x08\x01"
    # The published copy is still WeChat's current row.
    assert _rows(live.output / "message_0.db", f'SELECT local_type FROM "{TABLE}" WHERE local_id = 2') == [(10000,)]


def test_older_archive_file_gains_the_new_columns(tmp_path) -> None:
    import sqlite3

    from wechat_decrypt_tool.standalone_sync.archive import _ensure_history_table

    path = tmp_path / "old_archive.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE fork_message_history(id INTEGER PRIMARY KEY, table_name TEXT NOT NULL, local_id INTEGER "
                 "NOT NULL, server_id, local_type, message_content, changed_at INTEGER NOT NULL)")
    conn.execute("INSERT INTO fork_message_history VALUES (1, 'Msg_x', 1, 1, 1, 'kept', 1)")
    _ensure_history_table(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(fork_message_history)")]
    assert "WCDB_CT_message_content" in cols and "packed_info_data" in cols
    assert conn.execute("SELECT message_content FROM fork_message_history").fetchall() == [("kept",)]
    conn.close()


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from wechat_decrypt_tool.routers.chat import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _by_local_id(messages: list[dict]) -> dict[int, dict]:
    return {int(m["localId"]): m for m in messages if m.get("localId")}


def test_messages_api_carries_the_original_in_its_own_field(revoked) -> None:
    data = _client().get("/api/chat/messages", params={"username": FRIEND, "account": ACCOUNT, "source": "decrypted",
                                                       "limit": 20}).json()
    items = _by_local_id(data["messages"])
    text, image, compressed = items[2], items[3], items[4]
    assert text["renderType"] == "system" and text["content"] != "walrusfixture original words"  # notice stays
    assert text["revokedOriginal"]["content"] == "walrusfixture original words"
    assert text["revokedOriginal"]["renderType"] == "text" and text["revokedOriginal"]["retainedAt"] > 0
    assert compressed["revokedOriginal"]["content"] == "compressed fixture original"
    assert image["revokedOriginal"]["renderType"] == "image"
    assert image["revokedOriginal"]["mediaAvailable"] is False and "imageUrl" not in image["revokedOriginal"]
    assert image["revokedOriginal"]["content"] == "[图片]"
    assert "revokedOriginal" not in items[1] and "revokedOriginal" not in items[5]


def test_agent_tool_line_shows_the_original_with_the_citation() -> None:
    from wechat_decrypt_tool.agent_api.render import message_line

    notice = {"id": f"message_0:{TABLE}:2", "renderType": "system", "content": NOTICE, "createTime": 1_700_000_002,
              "revokedOriginal": {"renderType": "text", "content": "walrusfixture original words"}}
    line = message_line(notice, FRIEND)
    assert "[revoked; original: walrusfixture original words]" in line
    assert line.endswith(f"[[msg:{FRIEND}|message_0:{TABLE}:2]]")
    image = {**notice, "revokedOriginal": {"renderType": "image", "content": "[图片]"}}
    assert "[revoked; original: [image]]" in message_line(image, FRIEND)


def _wait_applied(service: StandaloneSyncService, after_ms: int) -> dict:
    for _ in range(100):
        status = service.account_status(ACCOUNT)["searchIndex"]
        if int(status.get("lastAppliedAt") or 0) > after_ms:
            return status
        time.sleep(0.05)
    raise AssertionError(f"search index not updated: {status}")


def test_revoked_original_is_searchable(tmp_path, monkeypatch, standalone) -> None:
    from wechat_decrypt_tool.chat_search_index import _build_worker

    monkeypatch.setattr(search_index, "_DEBOUNCE_SECONDS", 0.05)
    live = _full_account(tmp_path, monkeypatch)
    service = StandaloneSyncService()
    service.run_now()
    _build_worker(live.output, True)
    started = int(time.time() * 1000)
    _revoke(live, 2)
    service.run_now()
    _wait_applied(service, started)
    runtime.set_active(True)

    hits = _client().get("/api/chat/search", params={"q": "walrusfixture", "account": ACCOUNT}).json()["hits"]
    assert len(hits) == 1
    hit = hits[0]
    assert hit["id"] == f"message_0:{TABLE}:2" and hit["renderType"] == "system"
    assert hit["revokedOriginal"]["content"] == "walrusfixture original words"
    assert hit["matchedRevokedOriginal"] is True and "walrusfixture" in hit["snippet"]

    # A full rebuild drops the extra entries; the follower adds them back on its next pass.
    _build_worker(live.output, True)
    started = int(time.time() * 1000)
    service._index.submit(live.output, [])  # noqa: SLF001 - drive one follower pass
    _wait_applied(service, started)
    hits = _client().get("/api/chat/search", params={"q": "walrusfixture", "account": ACCOUNT}).json()["hits"]
    assert [h["id"] for h in hits] == [f"message_0:{TABLE}:2"]
