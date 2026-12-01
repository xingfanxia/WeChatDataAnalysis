"""Activity index: build, incremental refresh, snapshots and queries over a synthetic account."""

from __future__ import annotations

import sqlite3
import time

import pytest
from test_insights_fixture import DAY, SELF, build_account, call_xml, revoke_xml

from wechat_decrypt_tool.insights import queries, records, store
from wechat_decrypt_tool.insights.builder import refresh_account
from wechat_decrypt_tool.insights.scan import classify_call, parse_revoke
from wechat_decrypt_tool.insights.snapshot import parse_label_ids

NOW = int(time.time())


@pytest.fixture
def acct(tmp_path):
    return build_account(tmp_path, NOW)


def chat(account_dir, username):
    conn = store.connect_reader(account_dir)
    try:
        row = conn.execute("SELECT * FROM chat WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def reader(account_dir):
    conn = store.connect_reader(account_dir)
    assert conn is not None
    return conn


# --------------------------------------------------------------------------- parsing


def test_call_classification():
    assert classify_call(call_xml("通话时长 01:05")) == ("voice", "answered", 65)
    assert classify_call(call_xml("通話時長 1:02:03", room_type=0)) == ("video", "answered", 3723)
    assert classify_call(call_xml("通话中断 00:09")) == ("voice", "answered", 9)
    assert classify_call(call_xml("已在其他裝置接聽"))[1] == "answered_elsewhere"
    assert classify_call(call_xml("已在其它设备拒绝"))[1] == "declined"
    assert classify_call(call_xml("对方已取消"))[1] == "cancelled"
    assert classify_call(call_xml("對方無回應"))[1] == "missed"
    assert classify_call(call_xml("对方忙线中"))[1] == "busy"
    assert classify_call("<voipmsg/>") == ("unknown", "other", 0)


def test_revoke_parsing():
    assert parse_revoke(revoke_xml("你撤回了一条消息", 1)) == (True, "")
    assert parse_revoke(revoke_xml('"小明" 撤回了一条消息', 1)) == (False, "小明")
    assert parse_revoke(revoke_xml("对方撤回了一条消息", 1)) == (False, "")
    assert parse_revoke("<sysmsg>joined</sysmsg>") is None


def test_label_ids_from_extra_buffer():
    from test_insights_fixture import extra_buffer

    assert parse_label_ids(extra_buffer(scene=14, add_time=1_700_000_000, labels="1,3")) == [1, 3]
    assert parse_label_ids(extra_buffer(scene=14)) == []
    assert parse_label_ids(b"\xff\xff") == []
    assert parse_label_ids(None) == []


# --------------------------------------------------------------------------- build


def test_full_build_counts_match_the_fixture(acct):
    stats = refresh_account(acct.dir, now=NOW)
    assert stats["unmapped_tables"] == 0 and stats["shards"] == 6
    alice = chat(acct.dir, "wxid_alice")  # spread over message_0 and message_1
    assert (alice["total"], alice["sent"], alice["received"], alice["system"]) == (8, 4, 4, 1)
    assert alice["first_ts"] == NOW - 400 * DAY and alice["last_ts"] == NOW - DAY and alice["last_sent_ts"] == NOW - 3 * DAY
    assert alice["calls"] == 2
    team = chat(acct.dir, "team@chatroom")
    assert (team["total"], team["sent"], team["system"], team["revokes"]) == (7, 1, 2, 2)
    conn = reader(acct.dir)
    calls = conn.execute("SELECT outgoing, media, status, duration FROM call_event ORDER BY ts").fetchall()
    assert [tuple(c) for c in calls] == [(1, "voice", "answered", 65), (0, "video", "missed", 0)]
    revokes = conn.execute("SELECT by_me, actor FROM revoke_event ORDER BY ts").fetchall()
    assert [tuple(r) for r in revokes] == [(1, ""), (0, "Alice备注")]
    senders = dict(conn.execute("SELECT sender, SUM(n) FROM agg_sender GROUP BY sender").fetchall())
    assert senders == {"wxid_alice": 3, "wxid_bob": 3, "wxid_eve": 2, SELF: 1}  # bob: 1 in team + 2 in quiet
    conn.close()


def test_incremental_refresh_scans_only_changed_shards(acct):
    refresh_account(acct.dir, now=NOW)
    again = refresh_account(acct.dir, now=NOW)
    assert again["scanned"] == 1  # only the shard with rows inside the settle window is re-read
    acct.add_messages(0, "wxid_bob", [(SELF, NOW - 60)])
    stats = refresh_account(acct.dir, now=NOW)
    assert stats["scanned"] == 2 and stats["chats_updated"] == 2
    bob = chat(acct.dir, "wxid_bob")
    assert (bob["total"], bob["sent"], bob["last_sent_ts"]) == (2, 1, NOW - 60)


def test_recent_rows_rewritten_in_place_are_recounted(acct):
    """A revoke turns a recent message into a system notice with the same local_id."""

    refresh_account(acct.dir, now=NOW)
    [local_id] = acct.add_messages(1, "wxid_alice", [(SELF, NOW - 30)])
    refresh_account(acct.dir, now=NOW)
    assert chat(acct.dir, "wxid_alice")["sent"] == 5
    acct.rewrite_message(1, "wxid_alice", local_id, local_type=10000, content=revoke_xml("你撤回了一条消息", NOW), sender="wxid_alice")
    refresh_account(acct.dir, now=NOW + 10)
    alice = chat(acct.dir, "wxid_alice")
    assert (alice["total"], alice["sent"], alice["system"], alice["revokes"]) == (8, 4, 2, 1)


def test_rows_fold_after_the_settle_window(acct):
    refresh_account(acct.dir, now=NOW)
    conn = reader(acct.dir)
    shard = conn.execute("SELECT folded_max, fresh_rows, seen_max FROM shard WHERE username = 'wxid_alice' AND db = 'message_1'").fetchone()
    conn.close()
    # Folding stops at the first row inside the window in local_id order: the -1d call and
    # the notice inserted after it stay in the fresh tail.
    assert shard["fresh_rows"] == 2 and shard["folded_max"] == shard["seen_max"] - 2
    refresh_account(acct.dir, now=NOW + 3 * DAY)
    conn = reader(acct.dir)
    shard = conn.execute("SELECT folded_max, fresh_rows, seen_max FROM shard WHERE username = 'wxid_alice' AND db = 'message_1'").fetchone()
    conn.close()
    assert shard["fresh_rows"] == 0 and shard["folded_max"] == shard["seen_max"]
    assert chat(acct.dir, "wxid_alice")["total"] == 8


def test_deleted_rows_rebuild_the_shard_and_dropped_tables_disappear(acct):
    refresh_account(acct.dir, now=NOW)
    acct.delete_message(0, "wxid_alice", 1)
    stats = refresh_account(acct.dir, now=NOW)
    assert stats["rebuilt"] == 1
    alice = chat(acct.dir, "wxid_alice")
    assert (alice["total"], alice["received"]) == (7, 3)
    acct.drop_chat_table(0, "wxid_dave")
    stats = refresh_account(acct.dir, now=NOW)
    assert stats["dropped"] == 1 and chat(acct.dir, "wxid_dave") is None


def test_full_rebuild_equals_incremental(acct):
    refresh_account(acct.dir, now=NOW)
    acct.add_messages(1, "team@chatroom", [("wxid_bob", NOW - 100), (SELF, NOW - 50)])
    refresh_account(acct.dir, now=NOW)
    conn = reader(acct.dir)
    before = [tuple(r) for r in conn.execute("SELECT * FROM chat ORDER BY username")]
    conn.close()
    refresh_account(acct.dir, now=NOW, full=True)
    conn = reader(acct.dir)
    after = [tuple(r) for r in conn.execute("SELECT * FROM chat ORDER BY username")]
    conn.close()
    assert before == after


# --------------------------------------------------------------------------- snapshots


def test_snapshot_baseline_then_changes(acct):
    stats = refresh_account(acct.dir, now=NOW)
    assert stats["snapshot"]["baseline"] == 1 and stats["snapshot"]["changes"] == 0
    acct.update_contact("wxid_bob", remark="Bob新备注")
    acct.update_contact("wxid_alice", labels="1,2", scene=14)
    acct.update_contact("wxid_carol", local_type=0)  # WeChat's own "no longer a friend" marker
    acct.delete_contact("wxid_dave")
    acct.add_contact("wxid_frank", "Frank", scene=6, add_time=NOW - DAY)
    acct.remove_member("quiet@chatroom", SELF)
    stats = refresh_account(acct.dir, now=NOW + 60)
    assert stats["snapshot"]["baseline"] == 0
    conn = reader(acct.dir)
    total, items = queries.list_changes(conn, limit=50)
    got = {(i["username"], i["change"], i["field"]) for i in items}
    assert got == {
        ("wxid_bob", "renamed", "remark"),
        ("wxid_alice", "labels", "labels"),
        ("wxid_carol", "type", "type"),
        ("wxid_dave", "disappeared", "type"),
        ("wxid_frank", "appeared", "type"),
        ("quiet@chatroom", "membership", "in_group"),
    }
    labels = next(i for i in items if i["change"] == "labels")
    assert (labels["old"], labels["new"]) == ("同事", "同事、家人")
    gone = conn.execute("SELECT present, missing_since FROM contact_state WHERE username = 'wxid_dave'").fetchone()
    assert gone["present"] == 0 and gone["missing_since"] == NOW + 60
    _, only = queries.list_changes(conn, change="disappeared")
    assert [i["username"] for i in only] == ["wxid_dave"] and only[0]["present"] is False
    conn.close()
    # Unchanged contact.db: no new snapshot run.
    assert refresh_account(acct.dir, now=NOW + 120)["snapshot"] is None


# --------------------------------------------------------------------------- queries


@pytest.fixture
def built(acct):
    refresh_account(acct.dir, now=NOW)
    conn = reader(acct.dir)
    yield acct, conn
    conn.close()


def names(rows):
    return [r["username"] for r in rows]


def test_contact_filters(built):
    _, conn = built
    total, rows = queries.find_contacts(conn, kind="friend", sort="name", order="asc")
    assert total == 3 and set(names(rows)) == {"wxid_alice", "wxid_bob", "wxid_carol"}
    assert set(names(queries.find_contacts(conn, inactive_days=365)[1])) == {"wxid_bob", "wxid_carol"}
    assert names(queries.find_contacts(conn, never=True)[1]) == ["wxid_carol"]
    assert names(queries.find_contacts(conn, has_remark=False)[1]) == ["wxid_bob"]
    assert names(queries.find_contacts(conn, label=1)[1]) == ["wxid_alice"]
    assert names(queries.find_contacts(conn, source_scene=30)[1]) == ["wxid_carol"]
    assert names(queries.find_contacts(conn, min_common=2)[1]) == ["wxid_bob"]
    assert names(queries.find_contacts(conn, added_after=NOW - 60 * DAY)[1]) == ["wxid_carol"]
    assert names(queries.find_contacts(conn, kind="former")[1]) == ["wxid_dave"]
    assert names(queries.find_contacts(conn, q="alice_id")[1]) == ["wxid_alice"]
    top = queries.find_contacts(conn, sort="messages", limit=1)[1][0]
    assert top["username"] == "wxid_alice" and top["labels"] == [{"id": 1, "name": "同事"}] and top["commonGroups"] == 1
    assert top["daysSinceLast"] == 1 and top["source"]


def test_group_filters_and_flags(built):
    _, conn = built
    total, rows = queries.find_groups(conn, sort="members")
    assert total == 2 and names(rows) == ["team@chatroom", "quiet@chatroom"]
    quiet = rows[1]
    assert quiet["dead"] and quiet["neverSpoke"] and quiet["memberCount"] == 2 and quiet["inGroup"] is True
    team = rows[0]
    assert team["isOwner"] and not team["dead"] and team["myShare"] == round(1 / 7, 4)
    assert names(queries.find_groups(conn, never_spoke=True)[1]) == ["quiet@chatroom"]
    assert names(queries.find_groups(conn, dead_days=180)[1]) == ["quiet@chatroom"]
    assert names(queries.find_groups(conn, silent_days=5)[1]) == ["team@chatroom", "quiet@chatroom"]
    assert names(queries.find_groups(conn, owner_only=True)[1]) == ["team@chatroom"]


def test_ranking_compares_with_previous_period(built):
    _, conn = built
    data = queries.rank_contacts(conn, since=NOW - 29 * DAY, until=NOW, kind="all")
    assert [(i["username"], i["periodTotal"], i["previousTotal"]) for i in data["items"]] == [("team@chatroom", 7, 0), ("wxid_alice", 4, 0)]
    assert data["period"]["days"] == 30 and data["previous"]["days"] == 30
    friend = queries.rank_contacts(conn, since=NOW - 29 * DAY, until=NOW, kind="friend")
    assert names(friend["items"]) == ["wxid_alice"] and friend["items"][0]["periodSent"] == 2
    year = queries.rank_contacts(conn, since=NOW - 420 * DAY, until=NOW - 380 * DAY, kind="friend")
    assert year["items"][0]["username"] == "wxid_alice" and year["items"][0]["periodTotal"] == 4
    quiet_after = queries.rank_contacts(conn, since=NOW - 399 * DAY, until=NOW - 390 * DAY, kind="friend")
    assert quiet_after["items"] == [] and [(d["username"], d["previousRank"], d["periodTotal"]) for d in quiet_after["dropped"]] == [("wxid_alice", 1, 0)]


def test_speakers_calls_revokes_moments(built):
    acct, conn = built
    allt = records.group_speakers(conn, acct.dir, "team@chatroom")
    # Ties are broken by the most recent message (mine at -7d, Bob's at -9d).
    assert [(i["username"], i["messages"]) for i in allt["items"]] == [("wxid_alice", 3), ("wxid_eve", 2), (SELF, 1), ("wxid_bob", 1)]
    assert allt["members"] == 4 and allt["silentMembers"] == 0
    eve = next(i for i in allt["items"] if i["username"] == "wxid_eve")
    assert eve["name"] == "Eve" and next(i for i in allt["items"] if i["isMe"])["name"] == "我"
    recent = records.group_speakers(conn, acct.dir, "team@chatroom", since=NOW - int(6.5 * DAY), include_silent=True)
    assert [(i["username"], i["messages"]) for i in recent["items"][:2]] == [("wxid_eve", 1), ("wxid_alice", 1)]
    assert recent["speakers"] == 2 and recent["silentMembers"] == 2 and recent["total"] == 4

    calls = records.list_calls(conn, acct.dir)
    assert calls["summary"]["calls"] == 2 and calls["summary"]["durationSeconds"] == 65 and calls["summary"]["byStatus"] == {"answered": 1, "missed": 1}
    assert [c["status"] for c in records.list_calls(conn, acct.dir, direction="in")["items"]] == ["missed"]
    assert records.list_calls(conn, acct.dir, usernames=["wxid_bob"])["total"] == 0

    rev = records.list_revokes(conn, acct.dir)
    assert rev["summary"] == {**rev["summary"], "revokes": 2, "byMe": 1, "byOthers": 1}
    assert [i["actor"] for i in records.list_revokes(conn, acct.dir, by="others")["items"]] == ["Alice备注"]

    mine = records.moments_interactions(conn, acct.dir, scope="mine")
    assert mine["summary"]["likes"] == 1 and mine["summary"]["comments"] == 2 and mine["summary"]["myPosts"] == 2
    assert {(i["username"], i["likes"], i["comments"]) for i in mine["items"]} == {("wxid_alice", 1, 1), ("wxid_bob", 0, 1)}
    every = records.moments_interactions(conn, acct.dir, scope="all", mode="recent")
    assert every["total"] == 5 and every["items"][0]["onMyPost"] is None  # feed 999 is not cached locally
    others = records.moments_interactions(conn, acct.dir, scope="others", mode="recent")
    assert [(i["username"], i["kind"]) for i in others["items"]] == [("wxid_bob", "like")]

    ann = records.group_announcement(conn, acct.dir, "team@chatroom")
    assert ann["announcement"] == "fixture announcement" and ann["editorName"] == "Alice备注"


def test_labels_sources_and_chat_detail(built):
    _, conn = built
    assert queries.list_labels(conn) == [{"id": 1, "name": "同事", "count": 1}, {"id": 2, "name": "家人", "count": 1}]
    sources = {s["scene"]: s["count"] for s in queries.list_sources(conn)}
    assert sources == {14: 1, 3: 1, 30: 1}
    detail = queries.chat_detail(conn, "wxid_alice")
    assert sum(m["total"] for m in detail["months"]) == 8
    by_type = {t["type"]: t["total"] for t in detail["types"]}
    assert by_type == {1: 5, 3: 1, 50: 2, 10000: 1}


def test_source_databases_are_opened_read_only(acct, monkeypatch):
    opened = []
    real_connect = sqlite3.connect

    def spy(target, *args, **kwargs):
        opened.append((str(target), kwargs.get("uri", False)))
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy)
    refresh_account(acct.dir, now=NOW, snapshot=False)
    message_opens = [(t, uri) for t, uri in opened if "message_" in t]
    assert message_opens and all(uri and t.endswith("?mode=ro") for t, uri in message_opens)
