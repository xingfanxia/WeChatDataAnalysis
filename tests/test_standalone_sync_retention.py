"""Fork: archive retention and search-index following for standalone sync (synthetic data only)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from test_standalone_sync import (  # noqa: F401  (`standalone` is a fixture)
    ACCOUNT,
    FRIEND,
    LiveAccount,
    _msg_table,
    _plain_db,
    _rows,
    standalone,
)
from wechat_decrypt_tool.chat_helpers import _iter_message_db_paths
from wechat_decrypt_tool.standalone_sync import search_index
from wechat_decrypt_tool.standalone_sync.service import StandaloneSyncService

TABLE = _msg_table(FRIEND)
ARCHIVE = "message_0_fork_archive.db"


def _all_rows(account_dir: Path) -> dict[str, list[int]]:
    """What a reader sees: the chat's rows in every message database (live + archive)."""

    out: dict[str, list[int]] = {}
    for db in _iter_message_db_paths(account_dir):
        try:
            out[db.name] = [r[0] for r in _rows(db, f'SELECT local_id FROM "{TABLE}" ORDER BY local_id')]
        except Exception:
            continue
    return out


def _synced(tmp_path, monkeypatch) -> tuple[LiveAccount, StandaloneSyncService]:
    live = LiveAccount(tmp_path, monkeypatch)
    service = StandaloneSyncService()
    service.run_now()
    return live, service


def _live_change(live: LiveAccount, *statements: str) -> None:
    _plain_db(live.plain_dir / "message_0.db", [(sql, ()) for sql in statements])
    live.write_live()


def test_deleted_rows_are_kept_in_the_archive(tmp_path, monkeypatch, standalone) -> None:
    live, service = _synced(tmp_path, monkeypatch)
    _live_change(live, f'DELETE FROM "{TABLE}" WHERE local_id IN (3, 4)')
    service.run_now()

    seen = _all_rows(live.output)
    assert 3 not in seen["message_0.db"] and 4 not in seen["message_0.db"]  # live copy mirrors WeChat
    assert seen[ARCHIVE] == [3, 4]
    assert sorted(seen["message_0.db"] + seen[ARCHIVE]) == list(range(1, 11))
    # Archived rows keep their content and their sender lookup table.
    assert _rows(live.output / ARCHIVE, f'SELECT message_content FROM "{TABLE}" WHERE local_id=3')[0][0].startswith("synthetic text 2 ")
    assert _rows(live.output / ARCHIVE, "SELECT count(*) FROM Name2Id") == [(1,)]
    retention = service.account_status(ACCOUNT)["retention"]
    assert (retention["enabled"], retention["archivedRows"], retention["droppedTables"]) == (True, 2, 0)


def test_dropped_table_and_deleted_session_are_kept(tmp_path, monkeypatch, standalone) -> None:
    live, service = _synced(tmp_path, monkeypatch)
    _live_change(live, f'DROP TABLE "{TABLE}"')
    _plain_db(live.plain_dir / "session.db", [("DELETE FROM SessionTable WHERE username=?", (FRIEND,))])
    live.write_live()
    service.run_now()

    seen = _all_rows(live.output)
    assert "message_0.db" not in seen and seen[ARCHIVE] == list(range(1, 11))
    summary = _rows(live.output / "session.db", "SELECT summary FROM SessionTable WHERE username=?".replace("?", f"'{FRIEND}'"))
    assert summary and summary[0][0].startswith("[已在微信中删除]")
    assert _rows(live.output / "session.db", "SELECT username FROM fork_retained_sessions") == [(FRIEND,)]
    status = service.account_status(ACCOUNT)["retention"]
    assert (status["droppedTables"], status["archivedRows"], status["retainedSessions"]) == (1, 10, 1)

    service.run_now()  # stays kept on later publishes
    assert _rows(live.output / "session.db", "SELECT count(*) FROM SessionTable") == [(1,)]


def test_in_place_change_is_recorded_not_resurrected(tmp_path, monkeypatch, standalone) -> None:
    live, service = _synced(tmp_path, monkeypatch)
    _live_change(live, f"UPDATE \"{TABLE}\" SET local_type=10000, message_content='revoked notice' WHERE local_id=5")
    service.run_now()

    assert _rows(live.output / "message_0.db", f'SELECT local_type, message_content FROM "{TABLE}" WHERE local_id=5') == [
        (10000, "revoked notice")
    ]
    history = _rows(live.output / ARCHIVE, "SELECT table_name, local_id, local_type, message_content FROM fork_message_history")
    assert len(history) == 1 and history[0][:3] == (TABLE, 5, 1) and history[0][3].startswith("synthetic text 4 ")
    assert ARCHIVE not in _all_rows(live.output)  # the old version is not shown in the chat
    assert service.account_status(ACCOUNT)["retention"]["historyRows"] == 1

    service.run_now()
    assert _rows(live.output / ARCHIVE, "SELECT count(*) FROM fork_message_history") == [(1,)]


def test_retention_off_mirrors_live(tmp_path, monkeypatch, standalone) -> None:
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE_RETAIN", "0")
    live, service = _synced(tmp_path, monkeypatch)
    _live_change(live, f'DELETE FROM "{TABLE}" WHERE local_id IN (3, 4)')
    _plain_db(live.plain_dir / "session.db", [("DELETE FROM SessionTable WHERE username=?", (FRIEND,))])
    live.write_live()
    service.run_now()

    assert not (live.output / ARCHIVE).exists()
    assert _all_rows(live.output) == {"message_0.db": [1, 2, 5, 6, 7, 8, 9, 10]}
    assert _rows(live.output / "session.db", "SELECT count(*) FROM SessionTable") == [(0,)]
    assert service.account_status(ACCOUNT)["retention"]["enabled"] is False


# -- search index ---------------------------------------------------------------------
def _wait_applied(service: StandaloneSyncService, after_ms: int) -> dict:
    for _ in range(100):
        status = service.account_status(ACCOUNT)["searchIndex"]
        if int(status.get("lastAppliedAt") or 0) > after_ms:
            return status
        time.sleep(0.05)
    raise AssertionError(f"search index not updated: {status}")


def _hits(account_dir: Path, word: str) -> list[tuple]:
    from wechat_decrypt_tool.chat_helpers import _to_char_token_text

    query = " ".join(f'"{t}"' for t in _to_char_token_text(word).split())
    return _rows(
        account_dir / "chat_search_index.db",
        "SELECT m.db_stem, m.local_id FROM message_fts f JOIN message_meta m ON m.rowid = f.rowid "
        f"WHERE message_fts MATCH '{query}' ORDER BY m.local_id",
    )


def test_search_index_follows_new_moved_and_rewritten_rows(tmp_path, monkeypatch, standalone) -> None:
    from wechat_decrypt_tool.chat_search_index import _build_worker, get_chat_search_index_status

    monkeypatch.setattr(search_index, "_DEBOUNCE_SECONDS", 0.05)
    live, service = _synced(tmp_path, monkeypatch)
    _build_worker(live.output, True)  # the user's existing full index
    assert get_chat_search_index_status(live.output)["index"]["ready"]
    assert _hits(live.output, "synthetic") and not _hits(live.output, "zebrafixture")

    started = int(time.time() * 1000)
    _live_change(
        live,
        f"INSERT INTO \"{TABLE}\"(server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content) "
        "VALUES (1, 1, 1800000000000, 1, 1800000000, 2, 'zebrafixture arrives')",
        f'DELETE FROM "{TABLE}" WHERE local_id = 2',
        f"UPDATE \"{TABLE}\" SET message_content='quokkafixture edited' WHERE local_id = 6",
    )
    service.run_now()
    status = _wait_applied(service, started)
    assert status["state"] == "following" and status["lastAdded"] >= 3 and status["lastRemoved"] >= 2

    assert _hits(live.output, "zebrafixture") == [("message_0", 11)]  # new row searchable
    assert _hits(live.output, "quokkafixture") == [("message_0", 6)]  # rewritten row re-indexed
    archived = [h for h in _hits(live.output, "synthetic") if h[1] == 2]
    assert archived == [("message_0_fork_archive", 2)]  # deleted row stays searchable, pointing at the archive
    assert get_chat_search_index_status(live.output)["index"]["ready"]


def test_new_rows_alone_do_not_create_an_archive(tmp_path, monkeypatch, standalone) -> None:
    live, service = _synced(tmp_path, monkeypatch)
    live.new_messages(10, 2)
    service.run_now()
    assert not (live.output / ARCHIVE).exists()
    assert service.account_status(ACCOUNT)["retention"]["archiveFiles"] == 0
