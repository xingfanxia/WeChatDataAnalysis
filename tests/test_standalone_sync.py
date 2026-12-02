"""Fork: standalone sync keeps decrypted sqlite fresh from live encrypted databases.

All databases here are synthetic: plain SQLite files with WeChat's 80-byte
page reserve, encrypted page by page with the SQLCipher 4 layout used by
WeChat 4.x (AES-256-CBC, per-page random IV, HMAC-SHA512).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
from pathlib import Path
from typing import Optional

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from wechat_decrypt_tool import key_store
from wechat_decrypt_tool.sqlite_wal import _checksum
from wechat_decrypt_tool.standalone_sync import runtime
from wechat_decrypt_tool.standalone_sync.mirror import DatabaseMirror
from wechat_decrypt_tool.standalone_sync.publish import publish_mirror
from wechat_decrypt_tool.standalone_sync.service import StandaloneSyncService
from wechat_decrypt_tool.standalone_sync.sqlcipher import KeyCache, KeyMismatchError, read_committed_wal
from wechat_decrypt_tool.wechat_decrypt import (
    PAGE_SIZE,
    RESERVE_SIZE,
    SALT_SIZE,
    _compute_page_hmac,
    _derive_mac_key,
)

KEY = bytes(range(32))  # used directly as the AES key ("raw_enc_key" mode)
KEY_HEX = KEY.hex()
SALT = bytes(range(100, 116))
ACCOUNT = "wxid_fixture"
FRIEND = "wxid_fixture_friend"
GROUP = "fixture_group@chatroom"


# -- synthetic SQLCipher databases ------------------------------------------
def _empty_reserved_db(path: Path) -> None:
    """An empty SQLite file whose pages keep 80 reserved bytes, like SQLCipher."""

    page = bytearray(PAGE_SIZE)
    page[0:16] = b"SQLite format 3\x00"
    page[16:18] = struct.pack(">H", PAGE_SIZE)
    page[18:24] = bytes([1, 1, RESERVE_SIZE, 64, 32, 32])
    page[24:32] = struct.pack(">II", 1, 1)
    page[44:48] = struct.pack(">I", 4)
    page[56:60] = struct.pack(">I", 1)
    page[92:100] = struct.pack(">II", 1, 3045000)
    page[100] = 13
    page[105:107] = struct.pack(">H", PAGE_SIZE - RESERVE_SIZE)
    path.write_bytes(bytes(page))


def _plain_db(path: Path, statements: list[tuple[str, tuple]]) -> None:
    if not path.exists():
        _empty_reserved_db(path)
    conn = sqlite3.connect(str(path))
    for sql, args in statements:
        conn.execute(sql, args)
    conn.commit()
    conn.close()


def _encrypt_page(plain: bytes, pgno: int) -> bytes:
    iv = os.urandom(16)
    body = plain[SALT_SIZE if pgno == 1 else 0 : PAGE_SIZE - RESERVE_SIZE]
    encryptor = Cipher(algorithms.AES(KEY), modes.CBC(iv)).encryptor()
    page = (SALT if pgno == 1 else b"") + encryptor.update(body) + encryptor.finalize() + iv + bytes(64)
    return page[:-64] + _compute_page_hmac(_derive_mac_key(KEY, SALT), page, pgno)


class EncryptedDb:
    """Encrypts a plain file; unchanged pages keep their bytes (and IVs)."""

    def __init__(self, plain: Path) -> None:
        self.plain = plain
        self.pages: dict[int, tuple[bytes, bytes]] = {}

    def encrypted_pages(self) -> dict[int, bytes]:
        data = bytearray(self.plain.read_bytes())
        data[18:20] = b"\x02\x02"  # WeChat keeps its databases in WAL mode
        out: dict[int, bytes] = {}
        for index in range(len(data) // PAGE_SIZE):
            pgno = index + 1
            plain = bytes(data[index * PAGE_SIZE : pgno * PAGE_SIZE])
            previous = self.pages.get(pgno)
            enc = previous[1] if previous and previous[0] == plain else _encrypt_page(plain, pgno)
            self.pages[pgno] = (plain, enc)
            out[pgno] = enc
        return out

    def write_main(self, target: Path) -> dict[int, bytes]:
        pages = self.encrypted_pages()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"".join(pages[p] for p in sorted(pages)))
        return pages


def _wal(frames: list[tuple[int, bytes, int]], salt: bytes = b"\x05" * 8) -> bytes:
    header = struct.pack(">IIII", 0x377F0682, 3007000, PAGE_SIZE, 0) + salt
    state = _checksum(header, "<")
    out = bytearray(header + struct.pack(">II", *state))
    for pgno, page, commit in frames:
        frame_header = struct.pack(">II", pgno, commit) + salt
        state = _checksum(page, "<", _checksum(frame_header[:8], "<", state))
        out += frame_header + struct.pack(">II", *state) + page
    return bytes(out)


def _rows(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _msg_table(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode()).hexdigest()


def _message_statements(start: int, count: int, *, username: str = FRIEND) -> list[tuple[str, tuple]]:
    table = _msg_table(username)
    return [
        (
            f'INSERT INTO "{table}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content) '
            "VALUES (?, 1, ?, 1, ?, 2, ?)",
            (9000 + i, 1_700_000_000_000 + i, 1_700_000_000 + i, f"synthetic text {i} " + "x" * 300),
        )
        for i in range(start, start + count)
    ]


def _message_db(path: Path, count: int) -> None:
    table = _msg_table(FRIEND)
    _plain_db(
        path,
        [
            ("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)", ()),
            ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 1)", (FRIEND,)),
            (
                f'CREATE TABLE "{table}"(local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, '
                "local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, "
                "status INTEGER, message_content TEXT, compress_content TEXT, packed_info_data BLOB)",
                (),
            ),
            *_message_statements(0, count),
        ],
    )


# -- mirror ------------------------------------------------------------------
def _mirror(tmp_path: Path, source: Path) -> DatabaseMirror:
    return DatabaseMirror(source.name, source, tmp_path / "mirror", tmp_path / "tmp")


def test_full_build_then_incremental_patch_only_rewrites_changed_pages(tmp_path: Path) -> None:
    plain = tmp_path / "plain" / "message_0.db"
    plain.parent.mkdir()
    _message_db(plain, 200)
    live = tmp_path / "live" / "message_0.db"
    enc = EncryptedDb(plain)
    enc.write_main(live)
    mirror = _mirror(tmp_path, live)
    keys = KeyCache(KEY_HEX)

    first = mirror.update(keys)
    assert first.rebuilt and first.page_count == len(plain.read_bytes()) // PAGE_SIZE
    assert _rows(mirror.path, "PRAGMA quick_check") == [("ok",)]
    assert mirror.path.read_bytes()[18:20] == b"\x01\x01"  # readers never create -wal beside it
    assert mirror.is_current()

    _plain_db(plain, _message_statements(200, 3))
    enc.write_main(live)
    second = mirror.update(keys)
    assert not second.rebuilt and 0 < second.changed_pages < second.page_count // 2
    count, last = _rows(mirror.path, f'SELECT count(*), max(local_id) FROM "{_msg_table(FRIEND)}"')[0]
    assert (count, last) == (203, 203)
    assert _rows(mirror.path, "PRAGMA quick_check") == [("ok",)]

    third = mirror.update(keys)
    assert third.changed_pages == 0


def test_wal_applies_committed_frames_and_ignores_tail_and_stale_frames(tmp_path: Path) -> None:
    plain = tmp_path / "plain" / "message_0.db"
    plain.parent.mkdir()
    _message_db(plain, 50)
    live = tmp_path / "live" / "message_0.db"
    enc = EncryptedDb(plain)
    base = enc.write_main(live)
    mirror = _mirror(tmp_path, live)
    keys = KeyCache(KEY_HEX)
    mirror.update(keys)

    _plain_db(plain, _message_statements(50, 40))
    new_pages = enc.encrypted_pages()
    changed = [p for p in sorted(new_pages) if new_pages[p] != base.get(p)]
    frames = [(p, new_pages[p], 0) for p in changed]
    frames[-1] = (frames[-1][0], frames[-1][1], max(new_pages))  # commit frame
    garbage_tail = (1, _encrypt_page(bytes(PAGE_SIZE), 1), 0)  # never committed
    Path(str(live) + "-wal").write_bytes(_wal(frames + [garbage_tail]))
    assert read_committed_wal(Path(str(live) + "-wal").read_bytes()).db_size == max(new_pages)

    update = mirror.update(keys)
    assert update.wal_frames == len(frames)
    assert _rows(mirror.path, f'SELECT count(*) FROM "{_msg_table(FRIEND)}"') == [(90,)]
    assert _rows(mirror.path, "PRAGMA quick_check") == [("ok",)]

    # A recycled WAL (new header salt, old frames) contributes nothing.
    stale = _wal(frames, salt=b"\x05" * 8)
    stale = stale[:16] + b"\x09" * 8 + stale[24:]
    Path(str(live) + "-wal").write_bytes(stale)
    assert read_committed_wal(stale).committed_frames == 0


def test_wrong_key_is_reported_not_guessed(tmp_path: Path) -> None:
    plain = tmp_path / "plain.db"
    _message_db(plain, 5)
    live = tmp_path / "live" / "message_0.db"
    EncryptedDb(plain).write_main(live)
    with pytest.raises(KeyMismatchError):
        _mirror(tmp_path, live).update(KeyCache("ab" * 32))


# -- publish -------------------------------------------------------------------
def test_publish_keeps_app_tables_indexes_and_archived_moments(tmp_path: Path) -> None:
    mirror = tmp_path / "mirror_sns.db"
    _plain_db(
        mirror,
        [
            ("CREATE TABLE SnsTimeLine(tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT, pack_info_buf TEXT)", ()),
            ("INSERT INTO SnsTimeLine VALUES (2, 'u', 'kept by wechat', NULL)", ()),
        ],
    )
    output = tmp_path / "out" / "sns.db"
    output.parent.mkdir()
    _plain_db(
        output,
        [
            ("CREATE TABLE SnsTimeLine(tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT, pack_info_buf TEXT)", ()),
            ("INSERT INTO SnsTimeLine VALUES (1, 'u', 'evicted by wechat', NULL)", ()),
            ("INSERT INTO SnsTimeLine VALUES (2, 'u', 'old copy', NULL)", ()),
            ("CREATE INDEX idx_sns_timeline_user_tid ON SnsTimeLine(user_name, tid DESC)", ()),
            ("CREATE TABLE app_cache(k TEXT PRIMARY KEY, v TEXT)", ()),
            ("INSERT INTO app_cache VALUES ('a', 'b')", ()),
        ],
    )
    result = publish_mirror(mirror, output)
    assert (result.carried_objects, result.archived_rows) == (2, 1)
    assert _rows(output, "SELECT tid, content FROM SnsTimeLine ORDER BY tid") == [
        (1, "evicted by wechat"),
        (2, "kept by wechat"),
    ]
    assert _rows(output, "SELECT v FROM app_cache") == [("b",)]
    assert _rows(output, "SELECT count(*) FROM sqlite_master WHERE name='idx_sns_timeline_user_tid'") == [(1,)]
    assert not any(p.name.startswith(".sns.db") for p in output.parent.iterdir())


# -- service -----------------------------------------------------------------
class LiveAccount:
    """A fake WeChat db_storage, a key store and an old decrypted output."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, key_hex: Optional[str] = KEY_HEX) -> None:
        self.root = root
        self.storage = root / "wechat" / f"{ACCOUNT}_abcd" / "db_storage"
        self.plain_dir = root / "plain"
        self.plain_dir.mkdir(parents=True)
        self.output = root / "data" / "output" / "databases" / ACCOUNT
        monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(root / "data"))
        store = root / "data" / "output" / "account_keys.json"
        store.parent.mkdir(parents=True)
        item = {"db_key_source_db_storage_path": str(self.storage), "db_key_source_wxid_dir": str(self.storage.parent)}
        if key_hex:
            item["db_key"] = key_hex
        store.write_text(json.dumps({ACCOUNT: item}), encoding="utf-8")
        monkeypatch.setattr(key_store, "_KEY_STORE_PATH", store)
        self.enc: dict[str, EncryptedDb] = {}

        self._plain("session.db", [
            ("CREATE TABLE SessionTable(username TEXT PRIMARY KEY, type INTEGER, unread_count INTEGER, "
             "is_hidden INTEGER, summary TEXT, draft TEXT, last_timestamp INTEGER, sort_timestamp INTEGER, "
             "last_msg_locald_id INTEGER, last_msg_type INTEGER, last_msg_sub_type INTEGER, "
             "last_msg_sender TEXT, last_sender_display_name TEXT)", ()),
            ("INSERT INTO SessionTable VALUES (?, 0, 0, 0, 'synthetic', '', 1700000009, 1700000009, 10, 1, 0, '', '')",
             (FRIEND,)),
        ])
        self._plain("contact.db", [
            ("CREATE TABLE contact(username TEXT PRIMARY KEY, alias TEXT, remark TEXT, nick_name TEXT)", ()),
            ("INSERT INTO contact VALUES (?, '', '', 'Friend')", (FRIEND,)),
        ])
        _message_db(self.plain_dir / "message_0.db", 10)
        self._plain("sns.db", [
            ("CREATE TABLE SnsTimeLine(tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT, pack_info_buf TEXT)", ()),
            ("INSERT INTO SnsTimeLine VALUES (7, ?, 'synthetic post', NULL)", (FRIEND,)),
        ])
        # The old decrypted output: a plain copy plus what the app adds itself.
        self.output.mkdir(parents=True)
        for name in ("session.db", "contact.db", "message_0.db", "sns.db"):
            (self.output / name).write_bytes((self.plain_dir / name).read_bytes())
        _plain_db(self.output / "session.db", [
            ("CREATE TABLE session_last_message(username TEXT PRIMARY KEY, sort_seq INTEGER NOT NULL DEFAULT 0, "
             "local_id INTEGER NOT NULL DEFAULT 0, create_time INTEGER NOT NULL DEFAULT 0, "
             "local_type INTEGER NOT NULL DEFAULT 0, sender_username TEXT NOT NULL DEFAULT '', "
             "preview TEXT NOT NULL DEFAULT '', db_stem TEXT NOT NULL DEFAULT '', "
             "table_name TEXT NOT NULL DEFAULT '', built_at INTEGER NOT NULL DEFAULT 0)", ()),
            ("INSERT INTO session_last_message(username, local_id, preview) VALUES (?, 10, 'old preview')", (FRIEND,)),
        ])
        _plain_db(self.output / "sns.db", [("INSERT INTO SnsTimeLine VALUES (3, ?, 'archived post', NULL)", (FRIEND,))])
        self.write_live()

    def _plain(self, name: str, statements: list[tuple[str, tuple]]) -> None:
        _plain_db(self.plain_dir / name, statements)

    def write_live(self) -> None:
        folders = {"session.db": "session", "contact.db": "contact", "message_0.db": "message", "sns.db": "sns"}
        for name, folder in folders.items():
            enc = self.enc.setdefault(name, EncryptedDb(self.plain_dir / name))
            enc.write_main(self.storage / folder / name)

    def new_messages(self, start: int, count: int) -> None:
        _plain_db(self.plain_dir / "message_0.db", _message_statements(start, count))
        last = start + count
        _plain_db(self.plain_dir / "session.db", [(
            "UPDATE SessionTable SET last_timestamp=?, sort_timestamp=?, last_msg_locald_id=?, summary=? WHERE username=?",
            (1_700_000_000 + last, 1_700_000_000 + last, last, "newer", FRIEND),
        )])
        self.write_live()


@pytest.fixture
def standalone(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("WECHAT_TOOL_STANDALONE", raising=False)
    monkeypatch.delenv("WECHAT_TOOL_STANDALONE_SYNC", raising=False)
    yield
    runtime.set_active(False)


def test_service_catches_up_and_emits_incremental_message_events(tmp_path, monkeypatch, standalone) -> None:
    live = LiveAccount(tmp_path, monkeypatch)
    service = StandaloneSyncService()
    events: list[dict] = []
    service.subscribe(events.append, account=ACCOUNT)

    service.run_now()
    status = service.account_status(ACCOUNT)
    assert status["healthy"] and status["databasesSynced"] == 4 and status["keyValid"] is True
    assert _rows(live.output / "sns.db", "SELECT tid FROM SnsTimeLine ORDER BY tid") == [(3,), (7,)]
    assert _rows(live.output / "session.db", "SELECT preview FROM session_last_message") == [("old preview",)]
    events.clear()

    live.new_messages(10, 2)
    service.run_now()
    messages = [e for e in events if e["type"] == "messages"]
    assert [(e["username"], e["fromLocalId"], e["toLocalId"], e["count"]) for e in messages] == [(FRIEND, 10, 12, 2)]
    assert [e["usernames"] for e in events if e["type"] == "sessions"] == [[FRIEND]]
    assert _rows(live.output / "message_0.db", f'SELECT max(local_id) FROM "{_msg_table(FRIEND)}"') == [(12,)]
    local_id, preview = _rows(live.output / "session.db", "SELECT local_id, preview FROM session_last_message")[0]
    assert local_id == 12 and preview != "old preview"
    assert service.account_status(ACCOUNT)["lastRun"]["newMessages"] == 2

    events.clear()
    service.run_now()
    assert events == []


@pytest.mark.parametrize(
    ("key_hex", "code"),
    [(None, "missing_key"), ("zz" * 32, "invalid_key_format"), ("ab" * 32, "key_mismatch")],
)
def test_bad_key_is_a_status_error_and_is_not_retried_on_every_event(
    tmp_path, monkeypatch, standalone, key_hex, code
) -> None:
    LiveAccount(tmp_path, monkeypatch, key_hex=key_hex)
    calls = []
    from wechat_decrypt_tool.standalone_sync import sqlcipher

    real = sqlcipher._resolve_page1_key_material
    monkeypatch.setattr(sqlcipher, "_resolve_page1_key_material", lambda *a: calls.append(1) or real(*a))
    service = StandaloneSyncService()
    runtime.set_active(True)
    service.run_now()
    for _ in range(3):
        service._run_cycle("watch", [])
    status = service.account_status(ACCOUNT)
    assert status["lastErrorCode"] == code and not status["healthy"]
    assert service.health_reason(ACCOUNT)
    assert len(calls) <= 1


# -- read paths in standalone mode -------------------------------------------------
def test_standalone_reads_use_synced_sqlite_and_never_touch_native(tmp_path, monkeypatch, standalone) -> None:
    from wechat_decrypt_tool import native_core_realtime, wcdb_realtime
    from wechat_decrypt_tool.account_source_policy import account_prefers_decrypted_snapshot
    from wechat_decrypt_tool.source_fallback import build_source_fallback_meta
    from wechat_decrypt_tool.standalone_sync import STANDALONE_SYNC

    live = LiveAccount(tmp_path, monkeypatch)

    def explode(*_a, **_k):
        raise AssertionError("native core used in standalone mode")

    monkeypatch.setattr(native_core_realtime, "open_account", explode)
    monkeypatch.setattr(wcdb_realtime, "resolve_native_core_library", explode)
    monkeypatch.setattr(wcdb_realtime, "resolve_native_core_broker", explode)
    runtime.set_active(True)

    assert account_prefers_decrypted_snapshot(live.output)
    with pytest.raises(wcdb_realtime.WCDBRealtimeError):
        wcdb_realtime.WCDB_REALTIME.ensure_connected(live.output)
    status = wcdb_realtime.WCDB_REALTIME.get_status(live.output)
    assert status["standalone"] and not status["dll_present"]

    monkeypatch.setattr(STANDALONE_SYNC, "health_reason", lambda account=None: "")
    meta = build_source_fallback_meta(requested_source="realtime", active_source="decrypted",
                                      reason="Native core open account failed", account=ACCOUNT)
    assert meta["sourceFallback"] is False and meta["sourceFallbackMessage"] == ""
    monkeypatch.setattr(STANDALONE_SYNC, "health_reason", lambda account=None: "key gone")
    meta = build_source_fallback_meta(requested_source="auto", active_source="decrypted", account=ACCOUNT)
    assert meta["sourceFallback"] is True and "key gone" in meta["sourceFallbackMessage"]


def test_status_and_run_routes(tmp_path, monkeypatch, standalone) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from wechat_decrypt_tool.routers import standalone_sync as route

    LiveAccount(tmp_path, monkeypatch)
    service = StandaloneSyncService()
    monkeypatch.setattr(route, "STANDALONE_SYNC", service)
    app = FastAPI()
    app.include_router(route.router)
    client = TestClient(app)

    ran = client.post("/api/standalone-sync/run").json()
    assert ran["finished"] and ran["accounts"][0]["databasesSynced"] == 4
    status = client.get(f"/api/standalone-sync/status?account={ACCOUNT}").json()
    account = status["accounts"][0]
    assert account["healthy"] and account["lagSeconds"] == 0.0 and account["lastSuccessAt"] > 0
    assert "db_key" not in json.dumps(status)


def test_sse_range_filter_matches_only_the_event_rows() -> None:
    from wechat_decrypt_tool.routers.chat_realtime_sse import _message_in_range

    event = {"database": "message_0.db", "table": _msg_table(FRIEND), "fromLocalId": 10, "toLocalId": 12}
    table = _msg_table(FRIEND)
    assert _message_in_range({"id": f"message_0:{table}:11", "localId": 11}, event)
    assert not _message_in_range({"id": f"message_0:{table}:10", "localId": 10}, event)
    assert not _message_in_range({"id": f"message_1:{table}:11", "localId": 11}, event)


def test_second_backend_on_the_same_data_dir_follows_then_takes_over(tmp_path, monkeypatch, standalone) -> None:
    live = LiveAccount(tmp_path, monkeypatch)
    leader, follower = StandaloneSyncService(), StandaloneSyncService()
    leader.run_now()
    follower.run_now()
    assert follower.account_status(ACCOUNT)["state"] == "follower"

    leader.stop()
    live.new_messages(10, 1)
    events: list[dict] = []
    follower.subscribe(events.append, types={"messages"})
    follower.run_now()
    assert follower.account_status(ACCOUNT)["state"] == "idle"
    assert [(e["fromLocalId"], e["toLocalId"]) for e in events] == [(10, 11)]
    assert _rows(live.output / "message_0.db", "PRAGMA quick_check") == [("ok",)]
    follower.stop()


def test_failed_publish_is_retried_on_the_next_cycle(tmp_path, monkeypatch, standalone) -> None:
    from wechat_decrypt_tool.standalone_sync import account as account_module
    from wechat_decrypt_tool.standalone_sync.publish import OutputBusyError

    live = LiveAccount(tmp_path, monkeypatch)
    sync = StandaloneSyncService()
    sync.run_now()
    live.new_messages(10, 1)
    real = account_module.publish_mirror

    def busy_once(mirror, output, **kwargs):
        if output.name == "message_0.db":
            raise OutputBusyError("held by a writer")
        return real(mirror, output, **kwargs)

    monkeypatch.setattr(account_module, "publish_mirror", busy_once)
    sync.run_now()
    assert sync.account_status(ACCOUNT)["lastErrorCode"] == "output_busy"
    assert _rows(live.output / "message_0.db", f'SELECT max(local_id) FROM "{_msg_table(FRIEND)}"') == [(10,)]

    monkeypatch.setattr(account_module, "publish_mirror", real)
    restarted = StandaloneSyncService()  # also survives a restart in between
    sync.stop()
    restarted.run_now()
    assert _rows(live.output / "message_0.db", f'SELECT max(local_id) FROM "{_msg_table(FRIEND)}"') == [(11,)]
    assert restarted.account_status(ACCOUNT)["healthy"]
    restarted.stop()


def test_standalone_sse_turns_sync_events_into_message_frames(tmp_path, monkeypatch, standalone) -> None:
    import asyncio

    from wechat_decrypt_tool.routers import chat_realtime_sse as sse
    from wechat_decrypt_tool.standalone_sync import STANDALONE_SYNC

    table = _msg_table(FRIEND)

    async def fake_page(_request, *, account, username, limit, offset, source="realtime"):
        assert (account, username, source) == (ACCOUNT, FRIEND, "decrypted")
        return {"source": "decrypted", "messages": [
            {"id": f"message_0:{table}:12", "localId": 12, "isSent": False},
            {"id": f"message_0:{table}:11", "localId": 11, "isSent": True},
            {"id": f"message_0:{table}:10", "localId": 10, "isSent": False},
        ]}

    monkeypatch.setattr(sse, "_message_page", fake_page)
    monkeypatch.setattr(sse, "_conversation_metadata", lambda *_a, **_k: {"conversationId": FRIEND})

    class Request:
        async def is_disconnected(self) -> bool:
            return False

    async def scenario():
        stream = sse._standalone_message_events(
            Request(), account_dir=tmp_path / ACCOUNT, username=None, include_sent=False, interval_ms=5
        )
        ready = await stream.__anext__()
        STANDALONE_SYNC.events.publish({"type": "messages", "account": ACCOUNT, "username": FRIEND, "catchUp": True,
                                        "database": "message_0.db", "table": table, "fromLocalId": 0, "toLocalId": 9})
        STANDALONE_SYNC.events.publish({"type": "messages", "account": ACCOUNT, "username": FRIEND, "count": 2,
                                        "database": "message_0.db", "table": table, "fromLocalId": 10, "toLocalId": 12})
        frame = await asyncio.wait_for(stream.__anext__(), 5)
        await stream.aclose()
        return ready, frame

    ready, frame = asyncio.run(scenario())
    assert json.loads(ready.split("data: ", 1)[1])["source"] == "standalone_sync"
    payload = json.loads(frame.split("data: ", 1)[1])
    # 11 was sent by the account owner (filtered like the native stream), 10 predates the event.
    assert (payload["type"], payload["username"], payload["message"]["localId"]) == ("message", FRIEND, 12)


def test_realtime_status_before_first_cycle_reports_available(tmp_path, monkeypatch, standalone) -> None:
    live = LiveAccount(tmp_path, monkeypatch)
    payload = StandaloneSyncService().realtime_status(live.output)
    assert payload["available"] is True and payload["realtime"]["sync"]["state"] == "starting"


def test_disabled_backend_never_syncs_even_when_asked(tmp_path, monkeypatch, standalone) -> None:
    # WECHAT_TOOL_STANDALONE_SYNC=0: exports and the Moments page ask for a sync first;
    # this backend must not run a cycle inline and write the output databases.
    import wechat_decrypt_tool.standalone_sync as sync_pkg
    from wechat_decrypt_tool.routers.sns import sync_sns_realtime_timeline_latest

    live = LiveAccount(tmp_path, monkeypatch)
    live.new_messages(10, 2)  # the live databases are ahead of the output
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE_SYNC", "0")
    service = StandaloneSyncService()
    service.start()
    monkeypatch.setattr(sync_pkg, "STANDALONE_SYNC", service)
    before = {p.name: p.read_bytes() for p in live.output.glob("*.db")}
    cycles: list[str] = []
    monkeypatch.setattr(service, "_run_cycle", lambda trigger, requests: cycles.append(trigger))
    try:
        assert service.disabled
        assert service.run_now(ACCOUNT, wait=True, timeout=1.0) is True
        result = sync_sns_realtime_timeline_latest(account=ACCOUNT, force=1)
    finally:
        service.stop()
    assert cycles == []
    assert result["status"] == "noop" and result["reason"] == "standalone_sync_disabled"
    assert {p.name: p.read_bytes() for p in live.output.glob("*.db")} == before
