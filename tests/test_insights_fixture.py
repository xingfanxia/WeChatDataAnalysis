"""Synthetic WeChat account for the insights tests (no real data).

`build_account(base, now)` writes `base/databases/wxid_selffixture/` with
contact.db, session.db, message_0.db, message_1.db and sns.db shaped like the
real decrypted databases (same table and column names). `rich=True` adds a
larger, randomised but seeded population for UI screenshots.
"""

from __future__ import annotations

import hashlib
import random
import sqlite3
from pathlib import Path
from typing import Optional

SELF = "wxid_selffixture"
DAY = 86400
LABELS = [(1, "同事", 1), (2, "家人", 2), (3, "大学同学", 3)]

_CONTACT_COLUMNS = (
    "id INTEGER PRIMARY KEY, username TEXT, local_type INTEGER, alias TEXT, encrypt_username TEXT, flag INTEGER, "
    "delete_flag INTEGER, verify_flag INTEGER, remark TEXT, remark_quan_pin TEXT, remark_pin_yin_initial TEXT, nick_name TEXT, "
    "pin_yin_initial TEXT, quan_pin TEXT, big_head_url TEXT, small_head_url TEXT, head_img_md5 TEXT, chat_room_notify INTEGER, "
    "is_in_chat_room INTEGER, description TEXT, extra_buffer BLOB, chat_room_type INTEGER"
)
_MSG_COLUMNS = (
    "local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, "
    "create_time INTEGER, status INTEGER, upload_status INTEGER, download_status INTEGER, server_seq INTEGER, origin_source INTEGER, "
    "source TEXT, message_content TEXT, compress_content TEXT, packed_info_data BLOB, WCDB_CT_message_content INTEGER DEFAULT NULL, "
    "WCDB_CT_source INTEGER DEFAULT NULL"
)


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def pb_int(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def pb_str(field: int, value: str) -> bytes:
    raw = value.encode("utf-8")
    return _varint((field << 3) | 2) + _varint(len(raw)) + raw


def extra_buffer(*, gender: int = 0, scene: Optional[int] = None, add_time: Optional[int] = None, labels: str = "") -> bytes:
    buf = pb_int(2, gender) + pb_str(4, "")
    if scene is not None:
        buf += pb_int(8, scene)
    buf += pb_str(30, labels)
    if add_time is not None:
        buf += pb_int(41, add_time)
    return buf


def table_name(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def call_xml(label: str, room_type: int = 1) -> str:
    return f'<voipmsg type="VoIPBubbleMsg"><VoIPBubbleMsg><msg><![CDATA[{label}]]></msg><room_type>{room_type}</room_type></VoIPBubbleMsg></voipmsg>'


def revoke_xml(text: str, when: int) -> str:
    return f'<sysmsg type="revokemsg"><revokemsg><content><![CDATA[{text}]]></content><revoketime>{when}</revoketime></revokemsg></sysmsg>'


class Account:
    """Writer for one synthetic account directory."""

    def __init__(self, account_dir: Path):
        self.dir = Path(account_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._server_id = 1000

    # -- contact.db ----------------------------------------------------------
    def contact_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.dir / "contact.db")
        conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS contact({_CONTACT_COLUMNS});
            CREATE TABLE IF NOT EXISTS stranger({_CONTACT_COLUMNS});
            CREATE TABLE IF NOT EXISTS name2id(username TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS chat_room(id INTEGER PRIMARY KEY, username TEXT, owner TEXT, ext_buffer BLOB);
            CREATE TABLE IF NOT EXISTS chatroom_member(room_id INTEGER, member_id INTEGER, CONSTRAINT room_member UNIQUE(room_id, member_id));
            CREATE TABLE IF NOT EXISTS chat_room_info_detail(room_id_ INTEGER PRIMARY KEY, username_ TEXT, announcement_ TEXT,
                announcement_editor_ TEXT, announcement_publish_time_ INTEGER, chat_room_status_ INTEGER, xml_announcement_ TEXT, ext_buffer_ BLOB);
            CREATE TABLE IF NOT EXISTS contact_label(label_id_ INTEGER PRIMARY KEY, label_name_ TEXT, sort_order_ INTEGER);
            """
        )
        return conn

    def add_contact(self, username: str, nick: str, *, remark: str = "", alias: str = "", local_type: int = 1, flag: int = 3,
                    scene: Optional[int] = None, add_time: Optional[int] = None, labels: str = "", gender: int = 0,
                    quan_pin: Optional[str] = None, table: str = "contact") -> None:
        conn = self.contact_db()
        conn.execute(
            f"INSERT INTO {table}(username, local_type, alias, flag, delete_flag, verify_flag, remark, nick_name, quan_pin, extra_buffer, is_in_chat_room) "
            "VALUES(?, ?, ?, ?, 0, 0, ?, ?, ?, ?, 1)",
            (username, local_type, alias, flag, remark, nick, quan_pin if quan_pin is not None else nick.lower(),
             extra_buffer(gender=gender, scene=scene, add_time=add_time, labels=labels)),
        )
        conn.execute("INSERT OR IGNORE INTO name2id(username) VALUES(?)", (username,))
        conn.commit()
        conn.close()

    def update_contact(self, username: str, **fields) -> None:
        conn = self.contact_db()
        if "labels" in fields or "scene" in fields:
            labels = fields.pop("labels", "")
            fields["extra_buffer"] = extra_buffer(scene=fields.pop("scene", None), labels=labels)
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE contact SET {sets} WHERE username = ?", (*fields.values(), username))
        conn.commit()
        conn.close()

    def delete_contact(self, username: str) -> None:
        conn = self.contact_db()
        conn.execute("DELETE FROM contact WHERE username = ?", (username,))
        conn.commit()
        conn.close()

    def add_group(self, username: str, name: str, members: list[str], *, owner: str = "", announcement: str = "", editor: str = "",
                  published: int = 0) -> None:
        self.add_contact(username, name, local_type=2, flag=0)
        conn = self.contact_db()
        room_id = conn.execute("INSERT INTO chat_room(username, owner) VALUES(?, ?)", (username, owner)).lastrowid
        for member in members:
            conn.execute("INSERT OR IGNORE INTO name2id(username) VALUES(?)", (member,))
            member_id = conn.execute("SELECT rowid FROM name2id WHERE username = ?", (member,)).fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO chatroom_member(room_id, member_id) VALUES(?, ?)", (room_id, member_id))
        conn.execute(
            "INSERT INTO chat_room_info_detail(room_id_, username_, announcement_, announcement_editor_, announcement_publish_time_, chat_room_status_) "
            "VALUES(?, ?, ?, ?, ?, 0)",
            (room_id, username, announcement, editor, published),
        )
        conn.commit()
        conn.close()

    def remove_member(self, group: str, member: str) -> None:
        conn = self.contact_db()
        conn.execute(
            "DELETE FROM chatroom_member WHERE room_id = (SELECT id FROM chat_room WHERE username = ?) "
            "AND member_id = (SELECT rowid FROM name2id WHERE username = ?)",
            (group, member),
        )
        conn.commit()
        conn.close()

    def set_labels(self, labels: list[tuple[int, str, int]]) -> None:
        conn = self.contact_db()
        conn.executemany("INSERT OR REPLACE INTO contact_label(label_id_, label_name_, sort_order_) VALUES(?, ?, ?)", labels)
        conn.commit()
        conn.close()

    # -- session.db ----------------------------------------------------------
    def add_sessions(self, usernames: list[str], ts: int) -> None:
        conn = sqlite3.connect(self.dir / "session.db")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS SessionTable(username TEXT PRIMARY KEY, type INTEGER, unread_count INTEGER, summary TEXT, "
            "last_timestamp INTEGER, sort_timestamp INTEGER, last_msg_sender TEXT, last_sender_display_name TEXT)"
        )
        conn.executemany("INSERT OR REPLACE INTO SessionTable(username, last_timestamp, sort_timestamp) VALUES(?, ?, ?)", [(u, ts, ts) for u in usernames])
        conn.commit()
        conn.close()

    # -- message_N.db ---------------------------------------------------------
    def message_db(self, shard: int) -> sqlite3.Connection:
        conn = sqlite3.connect(self.dir / f"message_{shard}.db")
        conn.execute("CREATE TABLE IF NOT EXISTS Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
        conn.execute("INSERT OR IGNORE INTO Name2Id(user_name, is_session) VALUES(?, 0)", (SELF,))
        return conn

    def _rowid(self, conn: sqlite3.Connection, username: str) -> int:
        conn.execute("INSERT OR IGNORE INTO Name2Id(user_name, is_session) VALUES(?, 1)", (username,))
        return int(conn.execute("SELECT rowid FROM Name2Id WHERE user_name = ?", (username,)).fetchone()[0])

    def add_messages(self, shard: int, chat: str, rows: list[tuple]) -> list[int]:
        """rows: (sender username, ts[, local_type[, content]]). Returns local ids."""

        conn = self.message_db(shard)
        table = table_name(chat)
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table}({_MSG_COLUMNS})")
        self._rowid(conn, chat)
        ids = []
        for row in rows:
            sender, ts = row[0], int(row[1])
            local_type = row[2] if len(row) > 2 else 1
            content = row[3] if len(row) > 3 else f"fixture message {ts}"
            self._server_id += 1
            cur = conn.execute(
                f"INSERT INTO {table}(server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content) VALUES(?, ?, ?, ?, ?, 2, ?)",
                (self._server_id, local_type, ts * 1000, self._rowid(conn, sender), ts, content),
            )
            ids.append(int(cur.lastrowid))
        conn.commit()
        conn.close()
        return ids

    def rewrite_message(self, shard: int, chat: str, local_id: int, *, local_type: int, content: str, sender: str) -> None:
        conn = self.message_db(shard)
        conn.execute(
            f"UPDATE {table_name(chat)} SET local_type = ?, message_content = ?, real_sender_id = ? WHERE local_id = ?",
            (local_type, content, self._rowid(conn, sender), local_id),
        )
        conn.commit()
        conn.close()

    def delete_message(self, shard: int, chat: str, local_id: int) -> None:
        conn = self.message_db(shard)
        conn.execute(f"DELETE FROM {table_name(chat)} WHERE local_id = ?", (local_id,))
        conn.commit()
        conn.close()

    def drop_chat_table(self, shard: int, chat: str) -> None:
        conn = self.message_db(shard)
        conn.execute(f"DROP TABLE IF EXISTS {table_name(chat)}")
        conn.commit()
        conn.close()

    # -- sns.db ----------------------------------------------------------------
    def sns(self, posts: list[tuple[int, str]], notes: list[tuple]) -> None:
        """posts: (tid, owner). notes: (ts, type 1 like/2 comment, feed_id, from_username, nickname, content, del_status)."""

        conn = sqlite3.connect(self.dir / "sns.db")
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS SnsTimeLine(tid INTEGER PRIMARY KEY DESC, user_name TEXT, content TEXT, pack_info_buf TEXT);"
            "CREATE TABLE IF NOT EXISTS SnsMessage_tmp3(local_id INTEGER PRIMARY KEY AUTOINCREMENT, create_time INTEGER, type INTEGER, "
            "feed_id INTEGER, is_unread INTEGER, from_username TEXT, from_nickname TEXT, to_username TEXT, to_nickname TEXT, content TEXT, "
            "serialized_comment_buf BLOB, serialized_ref_buf BLOB, comment_id INTEGER, client_id TEXT, comment64_id INTEGER, "
            "comment_flag INTEGER, del_status INTEGER, is_relative_me INTEGER);"
        )
        conn.executemany("INSERT OR REPLACE INTO SnsTimeLine(tid, user_name, content) VALUES(?, ?, '')", posts)
        conn.executemany(
            "INSERT INTO SnsMessage_tmp3(create_time, type, feed_id, from_username, from_nickname, to_username, content, del_status) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            [(ts, kind, feed, who, nick, SELF, content, deleted) for ts, kind, feed, who, nick, content, deleted in notes],
        )
        conn.commit()
        conn.close()


def build_account(base: Path, now: int) -> Account:
    """Small deterministic account. See test_insights.py for the expected numbers."""

    acct = Account(Path(base) / "databases" / SELF)
    acct.set_labels(LABELS[:2])
    acct.add_contact("wxid_alice", "Alice", remark="Alice备注", alias="alice_id", scene=14, add_time=now - 800 * DAY, labels="1", gender=2)
    acct.add_contact("wxid_bob", "Bob", scene=3, add_time=now - 600 * DAY, gender=1)
    acct.add_contact("wxid_carol", "Carol", remark="Carol备注", scene=30, add_time=now - 30 * DAY, labels="2")
    acct.add_contact("wxid_dave", "Dave", local_type=0, quan_pin="dave")  # former friend residue
    acct.add_contact("wxid_eve", "Eve", table="stranger", local_type=0, quan_pin="")
    acct.add_group("team@chatroom", "Team", [SELF, "wxid_alice", "wxid_bob", "wxid_eve"], owner=SELF,
                   announcement="fixture announcement", editor="wxid_alice", published=now - 10 * DAY)
    acct.add_group("quiet@chatroom", "Quiet", [SELF, "wxid_bob"])
    acct.add_sessions(["wxid_alice", "wxid_bob", "team@chatroom", "quiet@chatroom", "wxid_dave"], now)

    old = now - 400 * DAY
    acct.add_messages(0, "wxid_alice", [("wxid_alice", old), (SELF, old + 60), ("wxid_alice", old + 120), (SELF, old + 200, 3, "<img/>")])
    acct.add_messages(1, "wxid_alice", [
        (SELF, now - 5 * DAY), ("wxid_alice", now - 2 * DAY),
        (SELF, now - 3 * DAY, 50, call_xml("通话时长 01:05")),
        ("wxid_alice", now - 1 * DAY, 50, call_xml("对方无应答", room_type=0)),
        (SELF, now - 4 * DAY, 10000, "你已添加了Alice，现在可以开始聊天了。"),
    ])
    acct.add_messages(0, "wxid_bob", [("wxid_bob", now - 500 * DAY)])
    acct.add_messages(0, "wxid_dave", [("wxid_dave", now - 40 * DAY), (SELF, now - 39 * DAY)])
    acct.add_messages(0, "team@chatroom", [
        ("wxid_alice", now - 20 * DAY), ("wxid_alice", now - 10 * DAY), ("wxid_alice", now - 3 * DAY),
        ("wxid_bob", now - 9 * DAY), ("wxid_eve", now - 8 * DAY), ("wxid_eve", now - 2 * DAY), (SELF, now - 7 * DAY),
        ("team@chatroom", now - 6 * DAY, 10000, revoke_xml("你撤回了一条消息", now - 6 * DAY)),
        ("team@chatroom", now - 5 * DAY, 10000, revoke_xml('"Alice备注" 撤回了一条消息', now - 5 * DAY)),
    ])
    acct.add_messages(0, "quiet@chatroom", [("wxid_bob", now - 300 * DAY), ("wxid_bob", now - 299 * DAY)])
    acct.sns(
        [(101, SELF), (102, SELF), (201, "wxid_alice")],
        [
            (now - 9 * DAY, 1, 101, "wxid_alice", "Alice", "", 0),
            (now - 8 * DAY, 2, 101, "wxid_bob", "Bob", "nice", 0),
            (now - 7 * DAY, 2, 102, "wxid_alice", "Alice", "great", 0),
            (now - 6 * DAY, 1, 201, "wxid_bob", "Bob", "", 0),
            (now - 5 * DAY, 1, 999, "wxid_carol", "Carol", "", 0),
            (now - 4 * DAY, 1, 102, "wxid_bob", "Bob", "", 1),
        ],
    )
    return acct


# --------------------------------------------------------------------------- rich population (screenshots)

_SURNAMES = "林周陈许沈宋顾秦叶苏程方唐韩冯曹严华金魏陶姜谢邹喻柏窦章云潘葛范彭郎鲁韦马苗凤花俞任袁柳"
_GIVEN = ["晓", "一鸣", "思远", "雨桐", "子涵", "明哲", "若溪", "安然", "嘉禾", "清扬", "知秋", "书瑶", "景行", "沐阳", "语嫣", "亦凡", "星河", "南乔", "怀瑾", "听雨"]
_GROUPS = [
    ("周末羽毛球", 38), ("大学同学会", 126), ("产品设计交流", 412), ("小区业主二群", 487), ("家庭群", 9), ("跑步打卡", 64),
    ("读书会·第三期", 57), ("前同事聚餐", 14), ("摄影爱好者", 233), ("租房信息互助", 498), ("技术分享", 301), ("旅行搭子", 22),
    ("毕业十周年筹备", 45), ("咖啡豆拼单", 31),
]


def build_rich_account(base: Path, now: int, seed: int = 20261202) -> Account:
    rng = random.Random(seed)
    acct = Account(Path(base) / "databases" / SELF)
    acct.set_labels(LABELS)
    names: list[str] = []
    friends: list[str] = []
    for i in range(64):
        name = rng.choice(_SURNAMES) + rng.choice(_GIVEN)
        while name in names:
            name = rng.choice(_SURNAMES) + rng.choice(_GIVEN)
        names.append(name)
        username = f"wxid_fixture{i:03d}"
        friends.append(username)
        remark = name if rng.random() < 0.45 else ""
        labels = rng.choice(["", "", "", "1", "2", "3", "1,3"])
        acct.add_contact(username, name if not remark else name[:1] + "某", remark=remark, alias=f"fx_{i:03d}",
                         scene=rng.choice([14, 14, 3, 6, 15, 17, 30, 1]), add_time=now - rng.randint(20, 2600) * DAY,
                         labels=labels, gender=rng.choice([1, 2]))
    groups = []
    for j, (gname, size) in enumerate(_GROUPS):
        username = f"{9000000 + j}@chatroom"
        members = [SELF] + rng.sample(friends, min(len(friends), max(2, size // 8)))
        members += [f"wxid_member{j:02d}_{k:03d}" for k in range(max(0, size - len(members)))]
        acct.add_group(username, gname, members, owner=SELF if j % 5 == 0 else members[1],
                       announcement="本群公告：请勿发广告。" if j % 3 == 0 else "", editor=members[1], published=now - rng.randint(5, 400) * DAY)
        groups.append((username, members))
    acct.add_sessions(friends[:40] + [g for g, _ in groups], now)
    for i, username in enumerate(friends):
        if i % 9 == 4:
            continue  # never talked
        activity = rng.random()
        last_day = rng.randint(0, 40) if activity > 0.45 else rng.randint(120, 900)
        count = int(5 + activity ** 2 * 400)
        rows = []
        for _ in range(count):
            ts = now - (last_day + int(rng.expovariate(1 / 90))) * DAY - rng.randint(0, DAY)
            rows.append((SELF if rng.random() < 0.48 else username, ts, rng.choice([1, 1, 1, 1, 3, 34, 47, 49])))
        if rng.random() < 0.5:
            for _ in range(rng.randint(1, 6)):
                label = rng.choice(["通话时长 12:31", "通话时长 03:05", "对方无应答", "已取消", "对方已拒绝", "通话时长 1:02:41"])
                rows.append((rng.choice([SELF, username]), now - rng.randint(1, 300) * DAY, 50, call_xml(label, rng.choice([0, 1]))))
        if rng.random() < 0.3:
            rows.append((username, now - rng.randint(1, 200) * DAY, 10000, revoke_xml(rng.choice(["你撤回了一条消息", "对方撤回了一条消息"]), now)))
        rows.sort(key=lambda r: r[1])
        acct.add_messages(i % 2, username, rows)
    for j, (username, members) in enumerate(groups):
        if j in (7, 12):
            acct.add_messages(0, username, [(members[1], now - rng.randint(300, 700) * DAY)])
            continue
        speakers = members[: max(3, len(members) // 3)]
        weights = [1 / (k + 1) ** 1.1 for k in range(len(speakers))]
        rows = []
        for _ in range(rng.randint(80, 900)):
            sender = rng.choices(speakers, weights)[0]
            if sender == SELF and j % 4 == 1:
                sender = speakers[1]
            rows.append((sender, now - int(rng.expovariate(1 / 60)) * DAY - rng.randint(0, DAY)))
        rows.sort(key=lambda r: r[1])
        acct.add_messages(j % 2, username, rows)
    posts = [(5000 + k, SELF) for k in range(30)]
    notes = []
    for k in range(260):
        who = rng.choice(friends[:30])
        kind = 1 if rng.random() < 0.72 else 2
        notes.append((now - rng.randint(0, 500) * DAY, kind, rng.choice(posts)[0], who, "", "好看！" if kind == 2 else "", 0))
    acct.sns(posts, notes)
    return acct
