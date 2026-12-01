"""AccountSource over synthetic decrypted databases (no real data)."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

from wechat_decrypt_tool.semantic_search.source import AccountSource

SELF = "wxid_tester"
FRIEND = "wxid_friend01"


def table_of(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode()).hexdigest()


def make_shard(path: Path, rows: list[tuple[int, int, str, int, str]]) -> None:
    """rows: (local_type, sender rowid, content, create_time, server_id)."""

    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE Name2Id(user_name TEXT)")
    conn.executemany("INSERT INTO Name2Id(rowid, user_name) VALUES (?, ?)", [(1, SELF), (2, FRIEND)])
    conn.execute(
        f"CREATE TABLE {table_of(FRIEND)} (local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, "
        "local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, "
        "message_content TEXT, compress_content TEXT, packed_info_data BLOB)"
    )
    for local_type, sender, content, t, server_id in rows:
        conn.execute(
            f"INSERT INTO {table_of(FRIEND)} (server_id, local_type, sort_seq, real_sender_id, create_time, message_content) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (server_id, local_type, t * 1000, sender, t, content),
        )
    conn.commit()
    conn.close()


def make_account(root: Path) -> Path:
    account = root / SELF
    account.mkdir()
    contact = sqlite3.connect(account / "contact.db")
    contact.execute("CREATE TABLE contact(username TEXT, remark TEXT, nick_name TEXT, alias TEXT)")
    contact.execute("INSERT INTO contact VALUES (?, ?, ?, ?)", (FRIEND, "老朋友", "nick", ""))
    contact.commit()
    contact.close()
    (account / "_cache").mkdir()
    cache = sqlite3.connect(account / "_cache" / "voice_transcripts.sqlite3")
    cache.execute("CREATE TABLE transcript(server_id INTEGER, source_hash TEXT, model TEXT, language TEXT, text TEXT, updated_at REAL)")
    cache.execute("INSERT INTO transcript VALUES (900, 'h', 'm', 'zh', '我已经到楼下了', 1.0)")
    cache.commit()
    cache.close()
    make_shard(
        account / "message_0.db",
        [
            (1, 2, "周末一起去爬山吗", 1000, 100),
            (3, 2, "<msg><img /></msg>", 1010, 101),  # image: skipped
            (1, 1, "好啊 几点出发", 1020, 102),
            (10000, 2, "你撤回了一条消息", 1030, 103),  # system: skipped
            (34, 2, '<msg><voicemsg voicelength="3000" /></msg>', 1040, 900),  # voice with cached transcript
            (34, 2, '<msg><voicemsg voicelength="2000" /></msg>', 1050, 901),  # voice without transcript: skipped
        ],
    )
    return account


def test_reads_messages_with_api_ids_labels_and_transcripts(tmp_path):
    account = make_account(tmp_path)
    source = AccountSource(account)
    try:
        messages = source.read_messages(FRIEND)
        table = table_of(FRIEND)
        assert [m.msg_id for m in messages] == [f"message_0:{table}:1", f"message_0:{table}:3", f"message_0:{table}:5"]
        assert [m.label for m in messages] == ["老朋友", "我", "老朋友"]
        assert [m.text for m in messages] == ["周末一起去爬山吗", "好啊 几点出发", "[语音] 我已经到楼下了"]
        assert messages[1].sender == SELF and messages[0].sender == FRIEND
        assert source.chat_signature(FRIEND) == [["message_0", table, 6, 1050 * 1000, 6]]
        assert source.chat_signature("wxid_nobody") == []
    finally:
        source.close()


def test_follows_a_shard_swapped_by_atomic_rename(tmp_path):
    account = make_account(tmp_path)
    source = AccountSource(account)
    try:
        assert len(source.read_messages(FRIEND)) == 3
        opened = source.reopened
        # What standalone sync does: write a new copy, then os.replace over the old one.
        tmp = account / ".message_0.db.tmp"
        make_shard(tmp, [(1, 2, "周末一起去爬山吗", 1000, 100), (1, 2, "改成周日吧", 2000, 104)])
        os.replace(tmp, account / "message_0.db")
        messages = source.read_messages(FRIEND)
        assert [m.text for m in messages] == ["周末一起去爬山吗", "改成周日吧"]
        assert source.reopened == opened + 1
        assert source.chat_signature(FRIEND)[0][2:] == [2, 2000 * 1000, 2]
    finally:
        source.close()
