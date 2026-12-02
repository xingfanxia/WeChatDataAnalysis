"""Agent tools against a synthetic, in-memory stand-in for the backend API."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import time
from datetime import datetime
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.agent_api import registry
from wechat_decrypt_tool.agent_api.registry import MESSAGE_REF_RE, ToolContext, call_tool, list_tools
from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

GROUP = "1000001@chatroom"
ALICE = "wxid_alice_fixture"
BOB = "wxid_bob_fixture"
SELF = "wxid_self_fixture"
# Real message ids name the chat's own table: Msg_<md5(chat username)>.
GROUP_TABLE = "Msg_" + hashlib.md5(GROUP.encode("utf-8")).hexdigest()


def _ts(text: str) -> int:
    return int(time.mktime(datetime.strptime(text, "%Y-%m-%d %H:%M").timetuple()))


def _msg(i: int, when: str, sender: str, render_type: str = "text", **fields: Any) -> dict[str, Any]:
    names = {ALICE: "Alice Fixture", BOB: "Bob Fixture", SELF: "Self"}
    item = {
        "id": f"message_0:{GROUP_TABLE}:{i}",
        "localId": i,
        "serverId": 9000 + i,
        "serverIdStr": str(9000 + i),
        "createTime": _ts(when),
        "senderUsername": sender,
        "senderDisplayName": names[sender],
        "isSent": sender == SELF,
        "renderType": render_type,
        "content": fields.pop("content", f"message {i}"),
    }
    item.update(fields)
    return item


def _messages() -> list[dict[str, Any]]:
    out = []
    i = 1
    for day in ("2026-11-20", "2026-11-21", "2026-11-25"):
        for hour in range(9, 21):
            sender = (ALICE, BOB, SELF)[i % 3]
            out.append(_msg(i, f"{day} {hour:02d}:00", sender, content=f"fixture line {i} about dinner" if i % 7 == 0 else f"fixture line {i}"))
            i += 1
    out.append(_msg(i, "2026-11-25 21:00", ALICE, "quote", content="sounds good", quoteTitle="Bob Fixture", quoteContent="dinner at seven?", quoteType="1"))
    i += 1
    out.append(_msg(i, "2026-11-25 21:05", BOB, "image", imageMd5="0123456789abcdef0123456789abcdef",
                    imageUrl="http://127.0.0.1/api/get_keys?account=x"))
    i += 1
    out.append(_msg(i, "2026-11-25 21:06", BOB, "voice", content="[语音]", voiceLength="4200", voiceTranscript="see you there"))
    i += 1
    out.append(_msg(i, "2026-11-25 21:07", ALICE, "file", content="[文件] plan.pdf", title="plan.pdf", fileSize="2048000"))
    i += 1
    out.append(_msg(i, "2026-11-25 21:08", SELF, "transfer", content="", amount="¥20.00", transferStatus="已收款"))
    i += 1
    out.append(_msg(i, "2026-11-25 21:09", BOB, "location", content="", locationPoiname="Fixture Cafe", locationLabel="1 Example Road", locationLat=1.5, locationLng=2.5))
    return out


class FakeApi:
    """Implements the subset of /api routes the tools call, with the real paging semantics."""

    def __init__(self) -> None:
        self.messages = _messages()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.search_status = "success"
        self.posted: list[tuple[str, Any]] = []
        self.image_bytes = b""

    def _index(self, anchor_id: str) -> int:
        for i, m in enumerate(self.messages):
            if m["id"] == anchor_id:
                return i
        raise InternalApiError(404, "anchor not found")

    async def get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        p = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        self.calls.append((path, p))
        if path == "/api/chat/sessions":
            return {
                "account": SELF,
                "total": 3,
                "sessions": [
                    {"username": GROUP, "name": "Fixture Dinner Club", "isGroup": True, "lastMessage": "x", "lastMessageTime": "21:09", "unreadCount": 2},
                    {"username": ALICE, "name": "Alice Fixture", "isGroup": False, "lastMessage": "y", "lastMessageTime": "昨天"},
                    {"username": "wxid_alice_other", "name": "Alice Other", "isGroup": False, "lastMessage": "z", "lastMessageTime": "11-01"},
                ],
            }
        if path == "/api/chat/contacts":
            kw = str(p.get("keyword") or "").lower()
            contacts = [
                {"username": ALICE, "displayName": "Alice Fixture", "remark": "Alice Fixture", "nickname": "ally", "alias": "alice_id"},
                {"username": "wxid_alice_other", "displayName": "Alice Other", "remark": "", "nickname": "Alice Other", "alias": ""},
                {"username": BOB, "displayName": "Bob Fixture", "remark": "Bob Fixture", "nickname": "bobby", "alias": ""},
                {"username": GROUP, "displayName": "Fixture Dinner Club", "remark": "", "nickname": "Fixture Dinner Club", "alias": ""},
            ]
            hits = [c for c in contacts if not kw or any(kw in str(v).lower() for v in c.values())]
            return {"contacts": hits, "counts": {"friends": 3, "groups": 1, "officials": 0}}
        if path == "/api/chat/contacts/profile":
            username = p["username"]
            known = {ALICE: "Alice Fixture", BOB: "Bob Fixture", GROUP: "Fixture Dinner Club"}
            if username not in known:
                return {"found": False, "contact": {}}
            return {"found": True, "contact": {"username": username, "displayName": known[username], "remark": known[username]}}
        if path == "/api/chat/contacts/group_members":
            members = [{"username": u, "displayName": n} for u, n in ((ALICE, "Alice Fixture"), (BOB, "Bob Fixture"), (SELF, "Self"))]
            offset, limit = int(p.get("offset") or 0), int(p.get("limit") or 40)
            page = members[offset : offset + limit]
            return {"members": page, "hasMore": offset + limit < len(members), "nextOffset": offset + len(page)}
        if path == "/api/chat/messages":
            limit, offset = int(p.get("limit") or 50), int(p.get("offset") or 0)
            newest_first = list(reversed(self.messages))
            page = newest_first[offset : offset + limit]
            if p.get("order") != "desc":
                page = list(reversed(page))
            return {"messages": page, "hasMore": offset + limit < len(self.messages)}
        if path == "/api/chat/messages/around":
            idx = self._index(p["anchor_id"])
            before, after = int(p.get("before") or 0), int(p.get("after") or 0)
            lo = max(0, idx - before)
            chunk = self.messages[lo : idx + after + 1]
            return {"messages": chunk, "anchorIndex": idx - lo, "anchorId": p["anchor_id"]}
        if path == "/api/chat/messages/anchor":
            if p["kind"] == "first":
                return {"status": "success", "anchorId": self.messages[0]["id"], "createTime": self.messages[0]["createTime"]}
            day = p["date"]
            for m in self.messages:
                if time.strftime("%Y-%m-%d", time.localtime(m["createTime"])) == day:
                    return {"status": "success", "anchorId": m["id"], "createTime": m["createTime"]}
            return {"status": "empty", "anchorId": ""}
        if path == "/api/chat/messages/daily_counts":
            counts: dict[str, int] = {}
            for m in self.messages:
                lt = time.localtime(m["createTime"])
                if lt.tm_year == int(p["year"]) and lt.tm_mon == int(p["month"]):
                    key = time.strftime("%Y-%m-%d", lt)
                    counts[key] = counts.get(key, 0) + 1
            return {"counts": counts}
        if path == "/api/chat/search":
            if self.search_status == "index_building":
                return {"status": "index_building", "hits": [], "index": {"build": {"totalConversations": 10, "completedConversations": 3}}}
            q = str(p["q"]).lower()
            hits = [
                {**m, "username": GROUP, "conversationName": "Fixture Dinner Club"}
                for m in reversed(self.messages)
                if q in str(m.get("content") or "").lower() and (not p.get("sender") or m["senderUsername"] == p["sender"])
            ]
            offset, limit = int(p.get("offset") or 0), int(p.get("limit") or 50)
            return {
                "status": "success",
                "hits": hits[offset : offset + limit],
                "total": len(hits),
                "hasMore": offset + limit < len(hits),
                "index": {"ready": True, "upToDate": True, "meta": {"built_at": str(int(time.time())), "message_count": "42"}},
            }
        if path == "/api/sns/timeline":
            posts = [
                {"id": "p2", "username": ALICE, "displayName": "Alice Fixture", "createTime": _ts("2026-11-25 10:00"), "contentDesc": "fixture post two", "media": [{"type": 2}], "likes": ["Bob Fixture"], "comments": [{"nickname": "Bob Fixture", "content": "nice"}], "type": 1},
                {"id": "p1", "username": ALICE, "displayName": "Alice Fixture", "createTime": _ts("2026-11-01 10:00"), "contentDesc": "fixture post one", "media": [], "likes": [], "comments": [], "type": 2},
            ]
            return {"timeline": posts, "hasMore": False}
        raise InternalApiError(404, f"GET {path} -> 404: not in fake")

    async def post(self, path: str, *, params: Optional[dict[str, Any]] = None, json: Any = None) -> Any:
        self.posted.append((path, json))
        if path == "/api/chat/media/voice/transcription/cache_lookup":
            return {"items": {}}
        raise InternalApiError(404, f"POST {path} -> 404: not in fake")

    async def get_bytes(self, path: str, params: Optional[dict[str, Any]] = None) -> tuple[bytes, str]:
        self.calls.append((path, dict(params or {})))
        return self.image_bytes, "image/png"


def fake_pictures(api: "FakeApi"):
    """Stands in for `local_media.read_local_picture`: records the request, serves `api.image_bytes`."""

    def read(account, **request):
        api.calls.append(("picture", dict(request)))
        if not api.image_bytes:
            raise registry.ToolError("The picture is not on this computer (never downloaded or cleaned up).")
        return api.image_bytes, "image/png"

    return read


def _run(name: str, args: dict[str, Any], api: Optional[FakeApi] = None):
    api = api or FakeApi()
    return asyncio.run(call_tool(name, args, ToolContext(api=api, caller="task", pictures=fake_pictures(api)))), api


# --------------------------------------------------------------------------- registry contract


def test_tool_set_is_named_described_and_bounded():
    tools = list_tools()
    names = [t.name for t in tools]
    assert len(names) >= 20
    assert all(n.startswith("wechat_") for n in names)
    for spec in tools:
        assert len(spec.description) > 40, spec.name
        assert spec.input_schema.get("type") == "object"
        for prop in (spec.input_schema.get("properties") or {}).values():
            if prop.get("type") == "integer" and "limit" in str(prop):
                assert "maximum" in prop
    writers = {t.name for t in tools if not t.read_only}
    assert writers == {"wechat_sync_now", "wechat_start_export"}
    assert not any("delete" in n or "remove" in n for n in names)


# --------------------------------------------------------------------------- time parsing


def test_time_expressions():
    from wechat_decrypt_tool.agent_api.timeparse import parse_time, period_range

    now = datetime(2026, 11, 26, 15, 30)  # a Thursday
    assert parse_time("2026-11-25", now=now) == _ts("2026-11-25 00:00")
    assert parse_time("2026-11-25", end=True, now=now) == _ts("2026-11-26 00:00") - 1
    assert parse_time("2026-11-25 14:30", now=now) == _ts("2026-11-25 14:30")
    assert parse_time("3d", now=now) == _ts("2026-11-23 15:30")
    assert parse_time("yesterday", now=now) == _ts("2026-11-25 00:00")
    assert parse_time("昨天", end=True, now=now) == _ts("2026-11-26 00:00") - 1
    start, end = period_range("last_week", now=now)
    assert (start, end) == (_ts("2026-11-16 00:00"), _ts("2026-11-23 00:00"))
    assert period_range("上周", now=now) == (start, end)
    assert parse_time("2026-11", now=now) == _ts("2026-11-01 00:00")
    with pytest.raises(registry.ToolError):
        parse_time("next blue moon", now=now)


# --------------------------------------------------------------------------- rendering


def test_every_message_line_has_a_citation_and_readable_placeholders():
    result, _ = _run("wechat_get_messages", {"chat": "Fixture Dinner Club", "limit": 6})
    assert not result.is_error, result.text
    lines = [l for l in result.text.splitlines() if l[:2].isdigit()]
    assert len(lines) == 6
    for line in lines:
        assert MESSAGE_REF_RE.search(line), line
    text = result.text
    assert 'replying to Bob Fixture: "dinner at seven?"' in text
    assert "[image]" in text
    assert '[voice 4s] transcript: "see you there"' in text
    assert "[file: plan.pdf, 2.0 MB]" in text
    assert "[transfer ¥20.00, 已收款]" in text
    assert "[location: Fixture Cafe, 1 Example Road (1.5, 2.5)]" in text
    assert "Me: [transfer" in text
    assert result.structured["count"] == 6
    assert all("senderAvatar" not in m for m in result.structured["messages"])


# --------------------------------------------------------------------------- resolution


def test_ambiguous_name_returns_candidates():
    result, _ = _run("wechat_get_messages", {"chat": "alice"})
    assert result.is_error
    assert "ambiguous" in result.text
    assert ALICE in result.text and "wxid_alice_other" in result.text


def test_exact_remark_and_username_resolve():
    result, _ = _run("wechat_get_messages", {"chat": "Alice Fixture", "limit": 1})
    assert not result.is_error and ALICE in result.text
    result, _ = _run("wechat_get_contact", {"chat": GROUP})
    assert not result.is_error and "Members: 3" in result.text


# --------------------------------------------------------------------------- paging


def test_latest_then_cursor_pages_backwards_without_overlap():
    api = FakeApi()
    first, _ = _run("wechat_get_messages", {"chat": GROUP, "limit": 10}, api)
    cursor = first.structured["next_cursor"]
    assert cursor and cursor.startswith("b:")
    second, _ = _run("wechat_get_messages", {"chat": GROUP, "limit": 10, "cursor": cursor}, api)
    ids1 = [m["id"] for m in first.structured["messages"]]
    ids2 = [m["id"] for m in second.structured["messages"]]
    assert not set(ids1) & set(ids2)
    all_ids = [m["id"] for m in api.messages]
    assert all_ids.index(ids2[-1]) + 1 == all_ids.index(ids1[0])  # contiguous, oldest first


def test_since_reads_forward_within_range():
    result, _ = _run("wechat_get_messages", {"chat": GROUP, "since": "2026-11-21 12:00", "until": "2026-11-21 15:59", "limit": 50})
    times = [m["createTime"] for m in result.structured["messages"]]
    assert times == sorted(times)
    assert len(times) == 4  # 12:00, 13:00, 14:00, 15:00
    assert result.structured["has_more"] is False


def test_since_paging_continues_with_cursor():
    api = FakeApi()
    first, _ = _run("wechat_get_messages", {"chat": GROUP, "since": "2026-11-20", "limit": 5}, api)
    assert first.structured["next_cursor"].startswith("a:")
    second, _ = _run("wechat_get_messages", {"chat": GROUP, "since": "2026-11-20", "limit": 5, "cursor": first.structured["next_cursor"]}, api)
    assert second.structured["messages"][0]["createTime"] > first.structured["messages"][-1]["createTime"]


def test_until_only_returns_latest_before_until():
    result, _ = _run("wechat_get_messages", {"chat": GROUP, "until": "2026-11-21 10:30", "limit": 3})
    times = [m["createTime"] for m in result.structured["messages"]]
    assert times[-1] == _ts("2026-11-21 10:00")
    assert len(times) == 3


def test_sender_and_type_filters():
    result, _ = _run("wechat_get_messages", {"chat": GROUP, "sender": "Bob Fixture", "limit": 5})
    assert {m["senderUsername"] for m in result.structured["messages"]} == {BOB}
    result, _ = _run("wechat_get_messages", {"chat": GROUP, "types": ["image"], "limit": 5})
    assert [m["renderType"] for m in result.structured["messages"]] == ["image"]


def test_limit_is_capped():
    result, api = _run("wechat_get_messages", {"chat": GROUP, "limit": 10_000})
    assert result.structured["count"] <= 200


# --------------------------------------------------------------------------- search, context


def test_search_reports_index_building_instead_of_empty():
    api = FakeApi()
    api.search_status = "index_building"
    result, _ = _run("wechat_search_messages", {"query": "dinner"}, api)
    assert not result.is_error
    assert "being built" in result.text and "3/10" in result.text


def test_search_hits_are_cited_and_paged():
    result, _ = _run("wechat_search_messages", {"query": "dinner", "limit": 2})
    hit_lines = [l for l in result.text.splitlines() if MESSAGE_REF_RE.search(l)]
    assert len(hit_lines) == 2
    assert "[Fixture Dinner Club]" in hit_lines[0]
    assert "offset=2" in result.text


def test_context_marks_the_anchor():
    api = FakeApi()
    ref = registry.message_ref(GROUP, api.messages[10]["id"])
    result, _ = _run("wechat_get_message_context", {"ref": ref, "before": 2, "after": 2}, api)
    marked = [l for l in result.text.splitlines() if l.startswith("▶")]
    assert len(marked) == 1 and api.messages[10]["id"] in marked[0]
    assert result.structured["anchor_index"] == 2


# --------------------------------------------------------------------------- media


def test_image_is_downscaled_to_mcp_image_content():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (3000, 1500), (200, 10, 10)).save(buffer, format="PNG")
    api = FakeApi()
    api.image_bytes = buffer.getvalue()
    image_msg = next(m for m in api.messages if m["renderType"] == "image")
    result, _ = _run("wechat_get_image", {"ref": registry.message_ref(GROUP, image_msg["id"]), "max_dimension": 600}, api)
    assert not result.is_error, result.text
    assert len(result.images) == 1
    out = Image.open(io.BytesIO(result.images[0].data))
    assert max(out.size) == 600
    assert result.images[0].mime_type == "image/jpeg"


def test_voice_transcript_from_message():
    api = FakeApi()
    voice = next(m for m in api.messages if m["renderType"] == "voice")
    result, _ = _run("wechat_get_voice_transcript", {"ref": registry.message_ref(GROUP, voice["id"])}, api)
    assert "see you there" in result.text


# --------------------------------------------------------------------------- moments, sync


def test_moments_render_likes_and_comments_and_time_filter():
    result, _ = _run("wechat_list_moments", {"since": "2026-11-20"})
    assert "fixture post two" in result.text and "fixture post one" not in result.text
    assert "likes (1): Bob Fixture" in result.text
    assert "comment Bob Fixture: nice" in result.text


def test_sync_tolerates_missing_route():
    result, _ = _run("wechat_sync_now", {})
    assert result.is_error and "not available" in result.text


# --------------------------------------------------------------------------- export


def test_export_writes_only_inside_its_task_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    from wechat_decrypt_tool.agent_api.tools import actions

    api = FakeApi()

    async def scenario():
        ctx = ToolContext(api=api, caller="task")
        started = await call_tool("wechat_start_export", {"chats": [GROUP], "format": "txt"}, ctx)
        assert not started.is_error, started.text
        export_id = started.structured["export_id"]
        for _ in range(100):
            status = await call_tool("wechat_export_status", {"export_id": export_id}, ctx)
            if status.structured["status"] != "running":
                break
            await asyncio.sleep(0.01)
        read = await call_tool("wechat_read_export_file", {"export_id": export_id, "file": "chat-01.txt", "max_chars": 1000}, ctx)
        escape = await call_tool("wechat_read_export_file", {"export_id": export_id, "file": "../task.json"}, ctx)
        bad_id = await call_tool("wechat_export_status", {"export_id": "../../etc"}, ctx)
        return export_id, status, read, escape, bad_id

    export_id, status, read, escape, bad_id = asyncio.run(scenario())
    assert status.structured["status"] == "done"
    task_dir = tmp_path / "agent_exports" / export_id
    assert sorted(p.name for p in task_dir.iterdir()) == ["chat-01.txt", "task.json"]
    assert all((p.stat().st_mode & 0o077) == 0 for p in task_dir.iterdir())
    assert status.structured["files"][0]["messages"] == len(api.messages)
    assert MESSAGE_REF_RE.search(read.text)
    assert escape.is_error and bad_id.is_error
    assert not any(path.startswith("/api/account/archive_export") for path, _ in api.calls)
    assert actions.export_root() == tmp_path / "agent_exports"


def test_export_refuses_symlinked_file(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    from wechat_decrypt_tool.agent_api.tools import actions

    task_dir = tmp_path / "agent_exports" / "0123456789abcdef"
    task_dir.mkdir(parents=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("not for agents")
    (task_dir / "chat-01.txt").symlink_to(secret)
    (task_dir / "task.json").write_text(json.dumps({"exportId": "0123456789abcdef", "status": "done", "files": [{"name": "chat-01.txt"}]}))
    result = asyncio.run(
        call_tool("wechat_read_export_file", {"export_id": "0123456789abcdef", "file": "chat-01.txt"}, ToolContext(api=FakeApi()))
    )
    assert result.is_error and "not for agents" not in result.text
    with pytest.raises(registry.ToolError):
        actions.safe_export_file(task_dir, "chat-01.txt")


def test_picture_is_looked_up_by_identifiers_not_message_urls():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), (1, 2, 3)).save(buffer, format="PNG")
    api = FakeApi()
    api.image_bytes = buffer.getvalue()
    image = next(m for m in api.messages if m["renderType"] == "image")
    result, _ = _run("wechat_get_image", {"ref": registry.message_ref(GROUP, image["id"])}, api)
    assert not result.is_error, result.text
    kind, request = api.calls[-1]
    assert kind == "picture"  # read from files on this computer, not through a media route
    # A task call that did not state an unrestricted scope gets this chat's folders only.
    assert request == {"kind": "image", "md5s": ["0123456789abcdef0123456789abcdef"], "file_id": "", "username": GROUP,
                       "in_chat_only": True}
    assert not any(path.startswith("/api/chat/media") for path, _ in api.calls)

    # A crafted message with no valid identifier and an internal URL is refused without any lookup.
    api2 = FakeApi()
    crafted = next(m for m in api2.messages if m["renderType"] == "image")
    crafted.pop("imageMd5")
    crafted["imageFileId"] = "../../api/access/token"
    crafted["emojiUrl"] = "/api/access/token"
    result, _ = _run("wechat_get_image", {"ref": registry.message_ref(GROUP, crafted["id"])}, api2)
    assert result.is_error
    assert not [c for c in api2.calls if c[0] == "picture"]

    from wechat_decrypt_tool.agent_api.tools.media import picture_request

    request = picture_request("emoji", {"emojiMd5": "A" * 32, "emojiUrl": "/api/get_keys"}, username=GROUP)
    assert request == {"kind": "emoji", "md5s": ["a" * 32], "file_id": "", "username": GROUP}
    with pytest.raises(registry.ToolError):
        picture_request("image", {"imageMd5": "0" * 32}, username="../api")
