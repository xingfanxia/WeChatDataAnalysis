"""Fork: local edits are an overlay on the fork's views; WeChat's data is never changed (synthetic data only)."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from pathlib import Path

import pytest

from test_standalone_sync import ACCOUNT, FRIEND, LiveAccount, _msg_table, _plain_db, standalone  # noqa: F401
from wechat_decrypt_tool.standalone_sync import runtime

TABLE = _msg_table(FRIEND)
PAY = "gh_3dfda90e39d6"
SCHEMA = (
    'CREATE TABLE "{table}"(local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, '
    "sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, "
    "download_status INTEGER, server_seq INTEGER, origin_source INTEGER, source TEXT, message_content TEXT, "
    "compress_content TEXT, packed_info_data BLOB, WCDB_CT_message_content INTEGER DEFAULT NULL, "
    "WCDB_CT_source INTEGER DEFAULT NULL)"
)
TRANSFER_XML = (
    "<msg><appmsg><title>微信转账</title><type>2000</type><wcpayinfo><paysubtype>1</paysubtype>"
    "<feedesc>¥1.00</feedesc><transferid>1</transferid></wcpayinfo></appmsg></msg>"
)
T0 = 1_700_000_000
COUNT = 30


def _row(i: int, *, sender: int, local_type: int = 1, content: str = "") -> tuple[str, tuple]:
    return (
        f'INSERT INTO "{TABLE}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content) '
        "VALUES (?, ?, ?, ?, ?, 2, ?)",
        (5000 + i, local_type, (T0 + i * 60) * 1000, sender, T0 + i * 60, content or f"fixture line {i}"),
    )


@pytest.fixture
def chat(tmp_path, monkeypatch, standalone):
    """A decrypted output with one direct chat of 30 text messages plus a transfer (local_id 31)."""

    live = LiveAccount(tmp_path, monkeypatch)
    db = live.output / "message_0.db"
    db.unlink()
    _plain_db(db, [
        ("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)", ()),
        ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 0)", (ACCOUNT,)),
        ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 1)", (FRIEND,)),
        (SCHEMA.format(table=TABLE), ()),
        *[_row(i, sender=1 if i % 3 == 0 else 2) for i in range(1, COUNT + 1)],
        _row(COUNT + 1, sender=2, local_type=(2000 << 32) | 49, content=TRANSFER_XML),
        (SCHEMA.format(table=_msg_table(PAY)), ()),
        ("INSERT INTO Name2Id(user_name, is_session) VALUES (?, 1)", (PAY,)),
        (f'INSERT INTO "{_msg_table(PAY)}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, '
         "message_content) VALUES (1, 1, 1, 3, 1700000000, 2, 'pay notice fixture')", ()),
    ])
    runtime.set_active(True)
    return live


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from wechat_decrypt_tool.routers.chat import router as chat_router
    from wechat_decrypt_tool.routers.local_edits import router as edits_router

    app = FastAPI()
    app.include_router(chat_router)
    app.include_router(edits_router)
    return TestClient(app)


def mid(i: int, table: str = TABLE) -> str:
    return f"message_0:{table}:{i}"


def _messages(client, **params) -> list[dict]:
    query = {"username": FRIEND, "account": ACCOUNT, "source": "decrypted", "limit": 100, **params}
    return client.get("/api/chat/messages", params=query).json()["messages"]


def _ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def _post(client, path: str, **body) -> dict:
    return _ok(client.post(f"/api/local-edits/{path}", json={"account": ACCOUNT, "username": FRIEND, **body}))


def _mirrored_hashes(account_dir: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(account_dir.iterdir())
        if p.is_file() and p.name != "local_edits.db" and (p.suffix == ".db" or p.name.endswith(("-wal", "-shm")))
    }


def test_edit_shows_overlay_and_undo_restores(chat) -> None:
    client = _client()
    result = _post(client, "edit", messageId=mid(2), content="edited fixture text")
    assert result["op"]["kind"] == "edit" and result["item"]["edited"] is True
    item = next(m for m in _messages(client) if m["id"] == mid(2))
    assert item["content"] == "edited fixture text"
    assert item["localEdit"]["originalContent"] == "fixture line 2" and item["localEdit"]["opId"] == result["op"]["id"]

    second = _post(client, "edit", messageId=mid(2), content="edited twice")
    assert next(m for m in _messages(client) if m["id"] == mid(2))["content"] == "edited twice"
    _post(client, "undo", opId=second["op"]["id"])
    assert next(m for m in _messages(client) if m["id"] == mid(2))["content"] == "edited fixture text"
    _post(client, "undo", opId=result["op"]["id"])
    item = next(m for m in _messages(client) if m["id"] == mid(2))
    assert item["content"] == "fixture line 2" and "localEdit" not in item
    again = client.post("/api/local-edits/undo", json={"account": ACCOUNT, "opId": result["op"]["id"]})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "already_undone"


def test_hide_and_restore_keep_pages_full(chat) -> None:
    client = _client()
    for i in (30, 29, 27):
        _post(client, "hide", messageId=mid(i))
    newest = _messages(client, limit=5, order="desc")
    assert [m["localId"] for m in newest] == [31, 28, 26, 25, 24]  # 5 items despite 3 hidden among the newest
    dup = client.post("/api/local-edits/hide", json={"account": ACCOUNT, "username": FRIEND, "messageId": mid(30)})
    assert dup.status_code == 409
    _post(client, "restore", messageId=mid(29))
    assert [m["localId"] for m in _messages(client, limit=3, order="desc")] == [31, 29, 28]
    listing = _ok(client.get("/api/local-edits", params={"account": ACCOUNT, "username": FRIEND}))
    assert listing["counts"]["hide"] == 2 and {it["messageId"] for it in listing["items"]} == {mid(30), mid(27)}


def test_note_and_add_and_paging_is_consistent(chat) -> None:
    client = _client()
    _post(client, "note", messageId=mid(10), note="fixture note")
    assert next(m for m in _messages(client) if m["id"] == mid(10))["localNote"]["text"] == "fixture note"

    for i in (5, 12, 13, 20):
        _post(client, "hide", messageId=mid(i))
    added_mid = _post(client, "add", content="added in the middle", createTime=T0 + 15 * 60 + 30, isSent=True)
    added_old = _post(client, "add", content="added before all", createTime=T0 - 3600, isSent=False)
    mid_id, old_id = added_mid["item"]["messageId"], added_old["item"]["messageId"]
    assert mid_id.startswith("local:")

    pages: list[dict] = []
    while True:  # the UI pages with offset = messages already loaded
        page = client.get("/api/chat/messages", params={"username": FRIEND, "account": ACCOUNT, "source": "decrypted",
                                                         "limit": 7, "offset": len(pages), "order": "desc"}).json()
        pages.extend(page["messages"])
        if not page["hasMore"]:
            break
    ids = [m["id"] for m in pages]
    expected_real = [mid(i) for i in range(COUNT + 1, 0, -1) if i not in (5, 12, 13, 20)]
    assert len(ids) == len(set(ids)) == len(expected_real) + 2
    assert [i for i in ids if not i.startswith("local:")] == expected_real
    assert ids.index(mid_id) == ids.index(mid(16)) + 1 and ids[-1] == old_id  # in time order
    added = next(m for m in pages if m["id"] == mid_id)
    assert added["localOnly"] is True and added["isSent"] is True and added["renderType"] == "text"
    assert next(m for m in pages if m["id"] == old_id)["senderUsername"] == FRIEND

    # Context window around a local message and around a message next to hidden ones.
    around = client.get("/api/chat/messages/around", params={"username": FRIEND, "account": ACCOUNT, "anchor_id": mid_id,
                                                              "before": 2, "after": 2}).json()
    window = [m["id"] for m in around["messages"]]
    assert around["anchorId"] == mid_id and window == [mid(14), mid(15), mid_id, mid(16), mid(17)]
    assert around["messages"][around["anchorIndex"]]["id"] == mid_id
    around = client.get("/api/chat/messages/around", params={"username": FRIEND, "account": ACCOUNT, "anchor_id": mid(14),
                                                              "before": 3, "after": 3}).json()
    assert [m["id"] for m in around["messages"]] == [mid(9), mid(10), mid(11), mid(14), mid(15), mid_id, mid(16)]

    _post(client, "undo", opId=added_mid["op"]["id"])
    assert mid_id not in [m["id"] for m in _messages(client)]


def test_edit_of_a_local_addition_and_reset(chat) -> None:
    client = _client()
    added = _post(client, "add", content="typo fixtrue", createTime=T0 + 100, isSent=True)
    local_id = added["item"]["messageId"]
    _post(client, "edit", messageId=local_id, content="typo fixed")
    item = next(m for m in _messages(client) if m["id"] == local_id)
    assert item["content"] == "typo fixed" and item["localOnly"] and item["localEdit"]["originalContent"] == "typo fixtrue"
    _post(client, "edit", messageId=mid(3), content="three edited")
    _post(client, "note", messageId=mid(3), note="n")
    reset = _post(client, "reset-message", messageId=mid(3))
    assert reset["undone"] == 2
    assert next(m for m in _messages(client) if m["id"] == mid(3))["content"] == "fixture line 3"
    assert _post(client, "reset-chat")["undone"] == 2  # the addition and its edit
    assert not any(m["id"].startswith("local:") for m in _messages(client))
    assert _ok(client.get("/api/local-edits", params={"account": ACCOUNT}))["counts"]["messages"] == 0
    history = _ok(client.get("/api/local-edits", params={"account": ACCOUNT, "include_undone": True}))
    assert {op["undoneReason"] for it in history["items"] for op in it["ops"]} == {"reset_message", "reset_chat"}


def _rewrite_output_row(chat: LiveAccount, sql: str, args: tuple = ()) -> None:
    conn = sqlite3.connect(chat.output / "message_0.db")
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def test_conflict_when_the_target_row_is_replaced_or_changed(chat) -> None:
    client = _client()
    _post(client, "edit", messageId=mid(4), content="edit bound to message four")
    _post(client, "hide", messageId=mid(6))
    # WeChat reuses the slot for a different message (new server id) and revokes message six.
    _rewrite_output_row(chat, f'UPDATE "{TABLE}" SET server_id = 999999, message_content = ? WHERE local_id = 4',
                        ("a different message",))
    _rewrite_output_row(chat, f'UPDATE "{TABLE}" SET local_type = 10000, message_content = ? WHERE local_id = 6',
                        ("revoke notice fixture",))
    items = {m["id"]: m for m in _messages(client)}
    assert items[mid(4)]["content"] == "a different message" and "localEdit" not in items[mid(4)]
    assert items[mid(4)]["localConflict"]["reason"] == "replaced"
    assert mid(6) in items and items[mid(6)]["localConflict"]["reason"] == "changed"  # hide no longer applies
    listing = _ok(client.get("/api/local-edits", params={"account": ACCOUNT, "username": FRIEND}))
    assert listing["counts"]["conflicts"] == 2 and all(it["conflict"] for it in listing["items"])
    # A status-only change (e.g. read flag) is not a conflict.
    _post(client, "edit", messageId=mid(7), content="seven edited")
    _rewrite_output_row(chat, f'UPDATE "{TABLE}" SET status = 3, download_status = 1 WHERE local_id = 7')
    assert {m["id"]: m for m in _messages(client)}[mid(7)]["content"] == "seven edited"


def test_financial_records_are_refused(chat) -> None:
    client = _client()
    for path, extra in (("edit", {"content": "x"}), ("hide", {}), ("note", {"note": "x"})):
        r = client.post(f"/api/local-edits/{path}", json={"account": ACCOUNT, "username": FRIEND, "messageId": mid(31), **extra})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "financial_record", path
    r = client.post("/api/local-edits/add", json={"account": ACCOUNT, "username": FRIEND, "content": "¥100",
                                                  "createTime": T0, "isSent": True, "renderType": "transfer"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "financial_record"
    r = client.post("/api/local-edits/add", json={"account": ACCOUNT, "username": PAY, "content": "x",
                                                  "createTime": T0, "isSent": False})
    assert r.status_code == 422
    r = client.post("/api/local-edits/edit", json={"account": ACCOUNT, "username": PAY, "messageId": mid(1, _msg_table(PAY)),
                                                   "content": "x"})
    assert r.status_code == 422
    # Image / other non-text messages: no text edit, but the error says why.
    r = client.post("/api/local-edits/edit", json={"account": ACCOUNT, "username": FRIEND, "messageId": f"message_0:{TABLE}:999",
                                                   "content": "x"})
    assert r.status_code == 404
    r = client.post("/api/local-edits/edit", json={"account": ACCOUNT, "username": FRIEND,
                                                   "messageId": mid(1, _msg_table(PAY)), "content": "x"})
    assert r.status_code == 400  # a message id from another chat


def test_mirrored_databases_are_byte_identical_after_a_full_cycle(chat) -> None:
    client = _client()
    before = _mirrored_hashes(chat.output)
    ops = [
        _post(client, "edit", messageId=mid(2), content="e")["op"]["id"],
        _post(client, "hide", messageId=mid(3))["op"]["id"],
        _post(client, "note", messageId=mid(4), note="n")["op"]["id"],
        _post(client, "add", content="a", createTime=T0 + 1, isSent=True)["op"]["id"],
    ]
    _messages(client)
    for op_id in ops[:2]:
        _post(client, "undo", opId=op_id)
    _post(client, "reset-chat")
    assert _mirrored_hashes(chat.output) == before
    assert (chat.output / "local_edits.db").is_file()


def test_search_sees_the_overlay(chat) -> None:
    from wechat_decrypt_tool.chat_search_index import _build_worker

    _build_worker(chat.output, True)
    client = _client()
    _post(client, "edit", messageId=mid(8), content="zebrafixture replaced text")
    _post(client, "hide", messageId=mid(9))
    _post(client, "add", content="quokkafixture added", createTime=T0 + 500, isSent=True)

    def hits(q: str) -> list[dict]:
        return _ok(client.get("/api/chat/search", params={"q": q, "account": ACCOUNT}))["hits"]

    assert [h["id"] for h in hits("zebrafixture")] == [mid(8)]
    assert hits("zebrafixture")[0]["localEdit"]["kind"] == "edit"
    line8 = [h["id"] for h in hits("fixture line 8")]  # also matches "fixture line 28" (character search)
    assert mid(28) in line8 and mid(8) not in line8  # the WeChat text is no longer what the fork shows
    line9 = [h["id"] for h in hits("fixture line 9")]
    assert mid(29) in line9 and mid(9) not in line9  # hidden
    found = hits("quokkafixture")
    assert len(found) == 1 and found[0]["localOnly"] is True and found[0]["username"] == FRIEND


def test_exports_see_the_overlay_and_count_it(chat) -> None:
    from wechat_decrypt_tool import chat_export_service as ces
    from wechat_decrypt_tool.local_edits import export_summary

    client = _client()
    _post(client, "edit", messageId=mid(2), content="exported edit")
    _post(client, "hide", messageId=mid(3))
    _post(client, "note", messageId=mid(4), note="exported note")
    _post(client, "add", content="exported addition", createTime=T0 + 60 + 30, isSent=True)

    rows = list(ces._iter_rows_for_conversation(account_dir=chat.output, conv_username=FRIEND, start_time=None, end_time=None))
    messages = [
        ces._parse_message_for_export(row=r, conv_username=FRIEND, is_group=False, resource_conn=None, resource_chat_id=None)
        for r in rows
    ]
    ids = [m["id"] for m in messages]
    assert mid(3) not in ids and len(ids) == COUNT + 1 - 1 + 1
    addition = messages[ids.index(mid(1)) + 1]
    assert addition["localOnly"] is True and addition["content"] == "exported addition" and addition["id"].startswith("local:")
    edited = next(m for m in messages if m["id"] == mid(2))
    assert edited["content"] == "exported edit" and edited["localEdit"] == {"kind": "edit", "editedAt": edited["localEdit"]["editedAt"]}
    assert "originalContent" not in edited["localEdit"]  # exports never carry the replaced text
    assert "[已编辑·仅本应用]" in ces._format_message_line_txt(msg=edited)
    assert ces._format_message_line_txt(msg=addition).count("[本地补录·非微信消息]") == 1
    assert "备注：exported note" in ces._format_message_line_txt(msg=next(m for m in messages if m["id"] == mid(4)))
    summary = export_summary(chat.output, [FRIEND], None, None)
    assert summary == {"messages": 4, "edited": 1, "hidden": 1, "noted": 1, "added": 1, "conflicts": 0}


def test_agent_tools_see_markers_but_cannot_change_anything(chat) -> None:
    from wechat_decrypt_tool.agent_api.internal_api import InternalApi, InternalApiError
    from wechat_decrypt_tool.agent_api.registry import list_tools
    from wechat_decrypt_tool.agent_api.render import compact_item, message_line

    client = _client()
    _post(client, "edit", messageId=mid(2), content="agent visible edit")
    _post(client, "add", content="agent visible addition", createTime=T0 + 5, isSent=True)
    items = {m["id"]: m for m in _messages(client)}
    edited = items[mid(2)]
    line = message_line(edited, FRIEND)
    assert "agent visible edit [locally edited]" in line and line.endswith(f"[[msg:{FRIEND}|{mid(2)}]]")
    assert "originalContent" not in compact_item(edited).get("localEdit", {})
    added = next(m for m in items.values() if m.get("localOnly"))
    assert "[locally added]" in message_line(added, FRIEND) and f"|{added['id']}]]" in message_line(added, FRIEND)

    assert not [t.name for t in list_tools() if "edit" in t.name.lower() or "local" in t.name.lower()]
    agent_src = Path(__file__).resolve().parents[1] / "src" / "wechat_decrypt_tool"
    callers = [p for d in ("agent_api", "ai") for p in (agent_src / d).rglob("*.py") if "/api/local-edits" in p.read_text("utf-8")]
    assert callers == []  # no MCP/assistant tool calls the local-edit routes
    app = client.app

    async def attempt() -> int:
        try:
            await InternalApi(app).post("/api/local-edits/edit", json={"account": ACCOUNT, "username": FRIEND,
                                                                         "messageId": mid(5), "content": "by agent"})
        except InternalApiError as exc:
            return exc.status_code
        return 200

    assert asyncio.run(attempt()) == 403
    assert next(m for m in _messages(client) if m["id"] == mid(5))["content"] == "fixture line 5"


def test_session_list_preview_follows_the_overlay(chat) -> None:
    client = _client()

    def preview() -> str:
        sessions = _ok(client.get("/api/chat/sessions", params={"account": ACCOUNT, "source": "decrypted"}))["sessions"]
        return next(s["lastMessage"] for s in sessions if s["username"] == FRIEND)

    added = _post(client, "add", content="newest local line", createTime=T0 + 40 * 60, isSent=True)
    assert preview() == "[本地补录] newest local line"
    _post(client, "undo", opId=added["op"]["id"])
    _post(client, "edit", messageId=mid(30), content="thirty edited")  # 31 (a transfer) stays the newest
    assert "thirty edited" not in preview()
    _rewrite_output_row(chat, f'DELETE FROM "{TABLE}" WHERE local_id = 31')
    assert preview() == "thirty edited [已编辑]"
    _post(client, "hide", messageId=mid(30))
    assert preview() == "fixture line 29"


def test_semantic_snippets_follow_the_overlay(chat) -> None:
    """The semantic index stores mirrored text; hidden lines drop out and edited ones are replaced at render time."""

    from wechat_decrypt_tool.local_edits import chunk_line_filter

    client = _client()
    _post(client, "hide", messageId=mid(4))
    _post(client, "edit", messageId=mid(5), content="edited fixture text")
    ids = [mid(3), mid(4), mid(5)]
    lines = ["me: fixture line 3", "friend: fixture line 4", "friend: fixture line 5"]
    apply = chunk_line_filter(chat.output)
    out_ids, out_lines = apply(FRIEND, list(ids), list(lines))
    assert out_ids == [mid(3), mid(5)]
    assert out_lines[0] == "me: fixture line 3"
    assert out_lines[1].startswith("friend: edited fixture text") and "fixture line 5" not in out_lines[1]
    assert apply(FRIEND, [mid(4)], ["friend: fixture line 4"]) == ([], [])
    assert apply(PAY, ["message_0:x:1"], ["a: b"]) == (["message_0:x:1"], ["a: b"])  # chat without edits: untouched
