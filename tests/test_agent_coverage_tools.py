"""Agent tools added for coverage: Moments photos, file text, forwarded-history media, Favorites attachments.

Synthetic fixtures only. Covers the normal path and the refusals: crafted
refs, paths outside WeChat's file folder, symlinks, oversize files, zip bombs,
DTDs, unsupported types, worker timeouts, URLs that are not Moments CDN hosts,
and the assistant's per-conversation scope.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
import zipfile
from typing import Any, Optional

import pytest

from wechat_decrypt_tool.agent_api import file_text, local_files
from wechat_decrypt_tool.agent_api.internal_api import InternalApiError
from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool, get_tool, list_tools, message_ref

from tests.test_agent_tools import ALICE, BOB, GROUP, GROUP_TABLE, FakeApi, _msg, fake_pictures

NEW_TOOLS = {"wechat_get_moment_image", "wechat_read_file", "wechat_get_favorite_attachment"}
POST_ID = "14123456789012345678"  # above 2**63: stored signed in sns.db
REPORT = "report body: 第一行 fixture\nsecond line\n".encode("utf-8")
MINUTES = b"minutes of the forwarded file, 40 bytes!"
NOTES = b"favorite notes fixture"
FILE_MD5 = hashlib.md5(REPORT).hexdigest()
RECORD_FILE_MD5 = hashlib.md5(MINUTES).hexdigest()
FAV_FILE_MD5 = hashlib.md5(NOTES).hexdigest()
OUTSIDE_MD5 = "1" * 32
LINK_MD5 = "2" * 32
BIG_MD5 = "3" * 32
_REAL_EXTRACT_CACHED = file_text.extract_cached


# --------------------------------------------------------------------------- fixtures


def _png(size=(40, 30)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


RECORD_XML = (
    "<recordinfo><datalist count=\"4\">"
    "<dataitem datatype=\"1\"><sourcename>Alice Fixture</sourcename><sourcetime>2026-11-20 10:00</sourcetime>"
    "<datadesc>forwarded text</datadesc></dataitem>"
    "<dataitem datatype=\"2\"><sourcename>Bob Fixture</sourcename><sourcetime>2026-11-20 10:01</sourcetime>"
    f"<fullmd5>{'a' * 32}</fullmd5><thumbfullmd5>{'b' * 32}</thumbfullmd5><datasize>2048</datasize>"
    "<fromnewmsgid>77001</fromnewmsgid><cdnurlstring>http://127.0.0.1:10400/api/access/token</cdnurlstring></dataitem>"
    "<dataitem datatype=\"8\"><sourcename>Bob Fixture</sourcename><sourcetime>2026-11-20 10:02</sourcetime>"
    f"<datatitle>minutes.txt</datatitle><datafmt>txt</datafmt><datasize>40</datasize><fullmd5>{RECORD_FILE_MD5}</fullmd5></dataitem>"
    "<dataitem datatype=\"4\"><sourcename>Alice Fixture</sourcename><sourcetime>2026-11-20 10:03</sourcetime>"
    f"<duration>42</duration><thumbfullmd5>{'c' * 32}</thumbfullmd5></dataitem>"
    "</datalist></recordinfo>"
)


def _post() -> dict[str, Any]:
    return {
        "id": POST_ID,
        "username": ALICE,
        "displayName": "Alice Fixture",
        "createTime": 1764000000,
        "type": 1,
        "contentDesc": "fixture moments post",
        "media": [
            {
                "type": 2, "id": "9001",
                "url": "http://mmsns.qpic.cn/sns/fixture/0", "thumb": "http://mmsns.qpic.cn/sns/fixture/150",
                "urlAttrs": {"token": "orig-token", "key": "orig-key", "md5": "A" * 32},
                "thumbAttrs": {"token": "thumb-token", "key": "thumb-key"},
                "size": {"width": "1080", "height": "1440", "totalSize": "12345"},
            },
            {
                "type": 2, "id": "9002",
                "url": "https://evil.example.com/photo.jpg", "thumb": "http://127.0.0.1:10400/api/access/token",
                "livePhoto": {"url": "https://snsvideo.c2c.wechat.com/live", "key": "live-key"},
                "size": {"width": "1080", "height": "1440", "totalSize": "12345"},
            },
            {
                "type": 6, "id": "9003",
                "url": "https://snsvideo.c2c.wechat.com/video-body", "thumb": "https://snsvideo.c2c.wechat.com/cover",
                "videoKey": "video-key", "videoDuration": "75.4",
            },
        ],
        "likes": [], "comments": [{"nickname": "Bob Fixture", "content": "nice", "images": [{"url": "x"}]}],
    }


class _Response:
    def __init__(self, content: bytes, headers: dict[str, str]):
        self.content = content
        self.headers = headers


def stored_history_row(record: str) -> str:
    """The stored column of a chat-history message holding `record`, as WeChat writes it: the record in a
    CDATA section, or escaped once as text when it contains `]]>` (a CDATA section cannot hold that)."""

    import html as _html

    body = f"<![CDATA[{record}]]>" if "]]>" not in record else _html.escape(record, quote=False)
    return (f"{ALICE}:\n<msg><appmsg appid=\"\" sdkver=\"0\"><title>Group chat</title><type>19</type>"
            f"<recorditem>{body}</recorditem></appmsg></msg>")


class CoverageApi(FakeApi):
    def __init__(self) -> None:
        super().__init__()
        n = len(self.messages) + 1
        self.video = _msg(n, "2026-11-25 21:10", BOB, "video", content="[视频]", videoThumbMd5="9" * 32)
        self.file = _msg(n + 1, "2026-11-25 21:11", ALICE, "file", content="[文件] report.txt", title="report.txt",
                         fileSize="40", fileMd5=FILE_MD5)
        self.history = _msg(n + 2, "2026-11-25 21:12", ALICE, "chatHistory", content="chat record", title="Group chat",
                            recordItem=RECORD_XML)
        self.quote = _msg(n + 3, "2026-11-25 21:13", BOB, "quote", content="agreed", quoteTitle="Alice Fixture",
                          quoteContent="long quoted text " * 30 + "END-OF-QUOTE", quoteType="1")
        self.messages += [self.video, self.file, self.history, self.quote]
        self.media_bytes: dict[str, bytes] = {}
        self.sns_response = (_png((800, 600)), {"content-type": "image/png", "x-sns-source": "local-cache"})
        self.favorites = [
            {
                "localId": 7, "type": 8, "conversationUsername": ALICE, "title": "saved things",
                "attachments": [
                    {"renderType": "image", "typeLabel": "图片", "fullMd5": "b" * 32, "thumbMd5": "c" * 32, "title": "pic",
                     "url": "http://127.0.0.1:10400/api/keys"},
                    {"renderType": "file", "typeLabel": "文件", "fullMd5": FAV_FILE_MD5, "title": "notes.txt", "fullSize": 20},
                    {"renderType": "link", "typeLabel": "链接", "title": "a link", "url": "https://example.com/"},
                ],
            },
            *({"localId": 100 + i, "type": 1, "attachments": []} for i in range(250)),
        ]

    async def get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        p = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        if path == "/api/sns/timeline" and p.get("post_id"):
            self.calls.append((path, p))
            post = _post()
            return {"timeline": [post] if p["post_id"] == post["id"] else [], "hasMore": False}
        if path == "/api/sns/timeline":
            self.calls.append((path, p))
            return {"timeline": [_post()], "hasMore": False}
        if path == "/api/chat/messages/raw":
            self.calls.append((path, p))
            if p["message_id"] == self.video["id"]:
                # The raw route returns a zstd-compressed column as `0x<hex>`, as on real data.
                import zstandard

                xml = f'{BOB}:\n<msg><videomsg length="3145728" playlength="75" md5="x" /></msg>'.encode()
                return {"row": {"message_content": "0x" + zstandard.ZstdCompressor().compress(xml).hex()}}
            if p["message_id"] == self.history["id"]:
                return {"row": {"message_content": stored_history_row(self.history.get("recordItem") or "")}}
            raise InternalApiError(404, "not found")
        if path == "/api/favorites":
            self.calls.append((path, p))
            if p.get("local_id"):  # the route's single-row lookup
                hit = [f for f in self.favorites if f["localId"] == int(p["local_id"])]
                return {"items": hit, "total": len(hit), "hasMore": False}
            offset, limit = int(p.get("offset") or 0), int(p.get("limit") or 80)
            page = self.favorites[offset : offset + limit]
            return {"items": page, "total": len(self.favorites), "hasMore": offset + limit < len(self.favorites)}
        return await super().get(path, params)

    async def get_bytes(self, path: str, params: Optional[dict[str, Any]] = None) -> tuple[bytes, str]:
        self.calls.append((path, dict(params or {})))
        md5 = str((params or {}).get("md5") or "")
        if md5 in self.media_bytes:
            return self.media_bytes[md5], "image/png"
        if self.image_bytes and not self.media_bytes:
            return self.image_bytes, "image/png"
        raise InternalApiError(404, f"GET {path} -> 404: not found")

    async def request(self, method: str, path: str, *, params: Optional[dict[str, Any]] = None, json: Any = None):
        self.calls.append((path, dict(params or {})))
        assert path == "/api/sns/media"
        if isinstance(self.sns_response, InternalApiError):
            raise self.sns_response
        content, headers = self.sns_response
        return _Response(content, headers)


def run(name: str, args: dict[str, Any], api: Optional[FakeApi] = None, caller: str = "mcp"):
    api = api or CoverageApi()
    return asyncio.run(call_tool(name, args, ToolContext(api=api, caller=caller, pictures=fake_pictures(api)))), api


def picture_requests(api: FakeApi) -> list[dict[str, Any]]:
    return [request for kind, request in api.calls if kind == "picture"]


def media_calls(api: FakeApi) -> list[tuple[str, dict[str, Any]]]:
    return [(path, p) for path, p in api.calls if path.startswith(("/api/chat/media", "/api/sns/media"))]


@pytest.fixture
def wechat_files(tmp_path, monkeypatch):
    """A fake account with WeChat's file folder; md5 -> path lookups like the real resolver."""

    from wechat_decrypt_tool import media_helpers

    account_dir = tmp_path / "output" / "wxid_self_fixture"
    account_dir.mkdir(parents=True)
    wxid_dir = tmp_path / "xwechat_files" / "wxid_self_fixture"
    month = wxid_dir / "msg" / "file" / "2026-11"
    month.mkdir(parents=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-OUTSIDE")
    (month / "report.txt").write_bytes(REPORT)
    (month / "minutes.txt").write_bytes(MINUTES)  # the same file, also reachable by its md5

    record = wxid_dir / "msg" / "attach" / hashlib.md5(GROUP.encode()).hexdigest() / "2026-11" / "Rec" / "0123456789abcdef" / "F" / "2"
    record.mkdir(parents=True)
    (record / "minutes.txt").write_bytes(MINUTES)
    (month / "notes.txt").write_bytes(NOTES)
    (month / "link.txt").symlink_to(secret)
    (month / "big.txt").write_bytes(b"x" * (file_text.MAX_FILE_BYTES + 10))
    paths = {
        FILE_MD5: month / "report.txt",
        RECORD_FILE_MD5: month / "minutes.txt",
        FAV_FILE_MD5: month / "notes.txt",
        OUTSIDE_MD5: month / ".." / ".." / ".." / ".." / ".." / "secret.txt",  # a stored name with ..
        LINK_MD5: month / "link.txt",
        BIG_MD5: month / "big.txt",
    }
    lookups: list[tuple[str, str, Optional[str]]] = []

    def resolve(account_dir_arg, kind, md5, username, allow_fallback_scan=True, *, prefer_cache=True):
        lookups.append((kind, md5, username))
        return paths.get(md5)

    monkeypatch.setattr(media_helpers, "_resolve_account_dir", lambda account: account_dir)
    monkeypatch.setattr(media_helpers, "_resolve_account_wxid_dir", lambda a: wxid_dir)
    monkeypatch.setattr(media_helpers, "_resolve_media_path_for_kind", resolve)
    # Parse in-process here; one test below goes through the real worker process.
    monkeypatch.setattr(file_text, "extract_cached", lambda key, data, name, **kw: file_text.extract_text(data, name))
    return {"paths": paths, "lookups": lookups, "secret": secret, "month": month, "record": record, "wxid": wxid_dir,
            "account_dir": account_dir}


# --------------------------------------------------------------------------- registry contract


def test_new_tools_are_registered_read_only_and_take_no_urls_or_paths():
    names = {t.name for t in list_tools()}
    assert NEW_TOOLS <= names
    forbidden = {"url", "path", "file_path", "filepath", "dir", "directory", "filename", "emoji_url"}
    for spec in list_tools():
        props = set((spec.input_schema.get("properties") or {}).keys())
        assert not props & forbidden, (spec.name, props & forbidden)
    for name in NEW_TOOLS:
        assert get_tool(name).read_only is True
    assert get_tool("wechat_get_moment_image").open_world is True
    assert not any(get_tool(n).open_world for n in names - {"wechat_get_moment_image"})
    writers = {t.name for t in list_tools() if not t.read_only}
    assert writers == {"wechat_sync_now", "wechat_start_export"}


def test_mcp_annotation_marks_the_network_tool():
    from wechat_decrypt_tool.agent_api import mcp_server

    by_name = {t.name: t for t in mcp_server.mcp_tools()}
    assert by_name["wechat_get_moment_image"].annotations.open_world_hint is True
    assert by_name["wechat_read_file"].annotations.open_world_hint is False
    assert by_name["wechat_read_file"].annotations.read_only_hint is True


# --------------------------------------------------------------------------- refs


def test_ref_whose_message_id_names_another_chat_is_refused_before_any_read():
    api = CoverageApi()
    other_table_ref = f"[[msg:{GROUP}|message_0:Msg_{'0' * 32}:5]]"
    for name in ("wechat_get_message", "wechat_get_image", "wechat_read_file", "wechat_get_message_context"):
        result, _ = run(name, {"ref": other_table_ref}, api)
        assert result.is_error and "does not belong" in result.text, name
    assert not [c for c in api.calls if c[0] != "/api/chat/contacts/profile"]


# --------------------------------------------------------------------------- Moments photos


def test_list_moments_numbers_media_and_points_at_the_photo_tool():
    result, _ = run("wechat_list_moments", {})
    assert "#1 photo, #2 live photo, #3 video 1:15" in result.text
    assert f"(post id {POST_ID})" in result.text
    assert "comment Bob Fixture: nice [image]" in result.text
    assert "wechat_get_moment_image" in result.text


def test_moment_photo_uses_the_stored_thumbnail_like_the_grid():
    result, api = run("wechat_get_moment_image", {"post_id": POST_ID})
    assert not result.is_error, result.text
    assert len(result.images) == 1 and result.images[0].mime_type == "image/jpeg"  # always re-encoded
    assert "Photo #1 of 3" in result.text and "WeChat's cache on this computer" in result.text
    timeline = [p for path, p in api.calls if path == "/api/sns/timeline"]
    assert timeline == [{"post_id": POST_ID, "limit": 5}]
    path, params = media_calls(api)[-1]
    assert params["url"] == "https://mmsns.qpic.cn/sns/fixture/150"  # https, the thumbnail
    assert params["token"] == "thumb-token" and params["key"] == "thumb-key"
    assert params["md5"] == "a" * 32 and params["post_id"] == POST_ID and params["media_id"] == "9001"
    assert params["use_cache"] == 1 and "variant" not in params


def test_moment_original_and_local_only():
    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "original": True})
    assert not result.is_error, result.text
    _path, params = media_calls(api)[-1]
    assert params["url"] == "https://mmsns.qpic.cn/sns/fixture/0" and params["variant"] == "full"
    assert params["token"] == "orig-token" and params["key"] == "orig-key"

    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "local_only": True})
    assert not result.is_error, result.text
    _path, params = media_calls(api)[-1]
    assert not {"url", "token", "key", "variant"} & set(params)

    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "local_only": True, "original": True})
    assert result.is_error and not media_calls(api)

    api = CoverageApi()
    api.sns_response = InternalApiError(404, "GET /api/sns/media -> 404: SNS media not found.")
    result, _ = run("wechat_get_moment_image", {"post_id": POST_ID, "local_only": True}, api)
    assert result.is_error and "not cached on this computer" in result.text


def test_moment_url_outside_the_moments_cdn_is_never_passed():
    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "index": 2})
    assert not result.is_error, result.text
    assert "Live photo (still) #2" in result.text
    _path, params = media_calls(api)[-1]
    assert not {"url", "token", "key"} & set(params)  # 127.0.0.1 thumb, evil.example.com original: local cache only
    assert params["idx"] == 1  # second item of the same size

    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "index": 2, "original": True})
    _path, params = media_calls(api)[-1]
    assert "url" not in params


def test_moment_video_returns_its_cover_with_the_video_key():
    result, api = run("wechat_get_moment_image", {"post_id": POST_ID, "index": 3})
    assert not result.is_error, result.text
    assert "Video cover #3" in result.text and "video length 1:15" in result.text
    _path, params = media_calls(api)[-1]
    assert params["url"] == "https://snsvideo.c2c.wechat.com/cover" and params["key"] == "video-key"
    assert params["media_type"] == 6


@pytest.mark.parametrize(
    "args, message",
    [
        ({"post_id": "https://mmsns.qpic.cn/x"}, "Invalid post id"),
        ({"post_id": "1 OR 1=1"}, "Invalid post id"),
        ({"post_id": "999"}, "No Moments post"),
        ({"post_id": POST_ID, "index": 4}, "3 photo/video"),
        ({"post_id": POST_ID, "url": "https://mmsns.qpic.cn/x"}, "Unknown argument"),
    ],
)
def test_moment_refusals(args, message):
    result, api = run("wechat_get_moment_image", args)
    assert result.is_error and message in result.text
    assert not media_calls(api)


def test_moment_non_image_payload_is_refused():
    api = CoverageApi()
    api.sns_response = (b"<svg xmlns='http://www.w3.org/2000/svg'/>", {"content-type": "image/png", "x-sns-source": "remote"})
    result, _ = run("wechat_get_moment_image", {"post_id": POST_ID}, api)
    assert result.is_error and not result.images
    api.sns_response = (b"<html>", {"content-type": "text/html"})
    result, _ = run("wechat_get_moment_image", {"post_id": POST_ID}, api)
    assert result.is_error and not result.images


def test_timeline_route_reads_one_post_by_id_from_the_decrypted_snapshot(tmp_path):
    import sqlite3
    from unittest import mock

    from fastapi import HTTPException

    from wechat_decrypt_tool.routers import sns as sns_router

    account_dir = tmp_path / "wxid_me"
    account_dir.mkdir()
    conn = sqlite3.connect(account_dir / "sns.db")
    conn.execute("CREATE TABLE SnsTimeLine (tid INTEGER, user_name TEXT, content TEXT)")
    big = int(POST_ID)
    for tid, text in ((big - 2**64, "big id"), (42, "small id")):
        conn.execute(
            "INSERT INTO SnsTimeLine VALUES (?, ?, ?)",
            (tid, "wxid_friend", f"<TimelineObject><username>wxid_friend</username><createTime>1700000000</createTime>"
                                 f"<contentDesc>{text}</contentDesc><ContentObject><type>1</type><mediaList><media><type>6</type>"
                                 f"<id>1</id><url>https://snsvideo.c2c.wechat.com/v</url><thumb>https://snsvideo.c2c.wechat.com/t</thumb>"
                                 f"<videoDuration>12.5</videoDuration></media></mediaList></ContentObject></TimelineObject>"),
        )
    conn.commit()
    conn.close()
    with (
        mock.patch.object(sns_router, "_resolve_account_dir", return_value=account_dir),
        mock.patch.object(sns_router.WCDB_REALTIME, "ensure_connected", side_effect=AssertionError("must not open WCDB")),
    ):
        one = sns_router.list_sns_timeline(account="wxid_me", post_id=POST_ID)
        small = sns_router.list_sns_timeline(account="wxid_me", post_id="42")
        with pytest.raises(HTTPException):
            sns_router.list_sns_timeline(account="wxid_me", post_id="42 OR 1=1")
    assert [p["id"] for p in one["timeline"]] == [POST_ID] and one["source"] == "decrypted"
    assert one["timeline"][0]["media"][0]["videoDuration"] == "12.5"
    assert [p["contentDesc"] for p in small["timeline"]] == ["small id"]


# --------------------------------------------------------------------------- video, quote, forwarded history


def test_video_message_cover_and_length():
    api = CoverageApi()
    api.image_bytes = _png()
    ref = message_ref(GROUP, api.video["id"])
    result, _ = run("wechat_get_image", {"ref": ref}, api)
    assert not result.is_error, result.text
    assert "Video cover" in result.text and "1:15 long, 3.0 MB" in result.text
    assert picture_requests(api)[-1] == {"kind": "video_thumb", "md5s": ["9" * 32], "file_id": "", "username": GROUP}
    details, _ = run("wechat_get_message", {"ref": ref}, api)
    assert "Video: 1:15 long, 3.0 MB" in details.text


def test_message_shows_full_quote_and_numbered_forwarded_items():
    api = CoverageApi()
    quote, _ = run("wechat_get_message", {"ref": message_ref(GROUP, api.quote["id"])}, api)
    assert "END-OF-QUOTE" in quote.text and "Quoted message in full" in quote.text
    history, _ = run("wechat_get_message", {"ref": message_ref(GROUP, api.history["id"])}, api)
    text = history.text
    # As the chat window shows them: every row's sender (group history or not), a file as a file card (its
    # name and the size the card prints), media as placeholders.
    assert "#1 2026-11-20 10:00 Alice Fixture: forwarded text" in text
    assert "#2 2026-11-20 10:01 Bob Fixture: [picture]" in text
    assert "#3 2026-11-20 10:02 Bob Fixture: [file: minutes.txt, 40 B]" in text
    assert "#4 2026-11-20 10:03 Alice Fixture: [video 0:42]" in text  # as the window formats a video's length
    assert "2048" not in text and "2.00 KB" not in text  # a picture's size is not shown
    assert "item=<#>" in text
    assert "a" * 32 not in text  # identifiers stay internal


def test_forwarded_picture_is_located_like_the_history_window():
    api = CoverageApi()
    api.image_bytes = _png()
    ref = message_ref(GROUP, api.history["id"])
    result, _ = run("wechat_get_image", {"ref": ref, "item": 2}, api)
    assert not result.is_error, result.text
    from wechat_decrypt_tool.agent_api.local_media import RecordHint

    request = picture_requests(api)[-1]
    # Content-bound: the digests WeChat stored for item 2 travel with it; no bare md5 lookup, no size.
    hint = request["record"]
    assert request == {"kind": "image", "md5s": [], "username": GROUP, "record": hint}
    assert isinstance(hint, RecordHint) and (hint.index, hint.full_md5, hint.thumb_md5) == (1, "a" * 32, "b" * 32)
    assert "server_id" not in str(request) and "api/access" not in str(request)  # no stored server id, no URL

    video, _ = run("wechat_get_image", {"ref": ref, "item": 4}, api)
    assert not video.is_error and "video: 0:42 long" in video.text
    assert picture_requests(api)[-1]["kind"] == "video_thumb"

    for args, message in (({"ref": ref, "item": 1}, "not a picture"), ({"ref": ref, "item": 9}, "has 4 items"),
                          ({"ref": message_ref(GROUP, api.file["id"]), "item": 1}, "only for forwarded")):
        bad, _ = run("wechat_get_image", args, api)
        assert bad.is_error and message in bad.text


# --------------------------------------------------------------------------- file text


def test_read_file_returns_text_of_the_resolved_file(wechat_files):
    api = CoverageApi()
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert not result.is_error, result.text
    assert "report body: 第一行 fixture" in result.text and "read as text" in result.text
    assert "--- file content" in result.text and "--- end of file content ---" in result.text
    assert wechat_files["lookups"][-1] == ("file", FILE_MD5, GROUP)
    assert str(wechat_files["month"]) not in result.text  # no local paths in output


def test_read_file_pages_with_offset(wechat_files):
    long_text = "".join(f"line {i:05d}\n" for i in range(3000))  # 33,000 characters
    (wechat_files["month"] / "report.txt").write_text(long_text)
    api = CoverageApi()
    api.file["fileMd5"] = hashlib.md5(long_text.encode()).hexdigest()
    wechat_files["paths"][api.file["fileMd5"]] = wechat_files["month"] / "report.txt"
    ref = message_ref(GROUP, api.file["id"])
    first, _ = run("wechat_read_file", {"ref": ref, "max_chars": 1000}, api)
    assert "line 00000" in first.text and "offset=1000" in first.text
    second, _ = run("wechat_read_file", {"ref": ref, "max_chars": 1000, "offset": 1000}, api)
    assert "line 00091" in second.text and "line 00000" not in second.text


def test_read_file_inside_forwarded_history(wechat_files):
    api = CoverageApi()
    ref = message_ref(GROUP, api.history["id"])
    result, _ = run("wechat_read_file", {"ref": ref, "item": 3}, api)
    assert not result.is_error and "minutes of the forwarded file, 40 bytes!" in result.text  # Rec/<record>/F/<index>/<name>
    assert not wechat_files["lookups"]
    wrong, _ = run("wechat_read_file", {"ref": ref, "item": 2}, api)
    assert wrong.is_error and "not a file" in wrong.text

    (wechat_files["record"] / "minutes.txt").unlink()  # not under Rec: the md5 lookup, verified the same way
    fallback, _ = run("wechat_read_file", {"ref": ref, "item": 3}, api)
    assert not fallback.is_error and "minutes of the forwarded file" in fallback.text
    assert wechat_files["lookups"][-1] == ("file", RECORD_FILE_MD5, GROUP)


def test_forwarded_file_name_and_symlink_refusals(wechat_files):
    api = CoverageApi()
    ref = message_ref(GROUP, api.history["id"])
    record = wechat_files["record"]
    (record / "minutes.txt").unlink()
    (record / "minutes.txt").symlink_to(wechat_files["secret"])
    api.history["recordItem"] = RECORD_XML.replace("<datasize>40</datasize>", "<datasize>18</datasize>")
    linked, _ = run("wechat_read_file", {"ref": ref, "item": 3}, api)
    assert "TOP-SECRET-OUTSIDE" not in linked.text  # the symlink is never followed
    api.history["recordItem"] = RECORD_XML.replace("<datatitle>minutes.txt</datatitle>", "<datatitle>../../../../secret.txt</datatitle>")
    sneaky, _ = run("wechat_read_file", {"ref": ref, "item": 3}, api)
    assert sneaky.is_error and "TOP-SECRET-OUTSIDE" not in sneaky.text
    with pytest.raises(Exception) as caught:
        local_files.read_record_file(None, username=GROUP, index=2, name="../secret.txt", size=18)
    assert "no usable file name" in str(caught.value)

    # A record directory that is a symlink out of the chat's folder is never entered.
    outside = wechat_files["secret"].parent / "elsewhere"
    (outside / "F" / "2").mkdir(parents=True)
    (outside / "F" / "2" / "minutes.txt").write_bytes(b"OUTSIDE-RECORD")
    (record.parent.parent.parent / "ffffffffffffffff").symlink_to(outside)
    (record / "minutes.txt").unlink()
    with pytest.raises(Exception) as caught:
        local_files.read_record_file(None, username=GROUP, index=2, name="minutes.txt", size=len(b"OUTSIDE-RECORD"),
                                     md5=hashlib.md5(b"OUTSIDE-RECORD").hexdigest(), month_hint="2026-11")
    assert "not on this computer" in str(caught.value)


def test_symlinked_ancestor_or_root_folder_is_never_followed(wechat_files, tmp_path):
    """msg/file itself, or a month folder below it, replaced by a symlink: refused, nothing read."""

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "report.txt").write_bytes(REPORT)  # even the right bytes are not read through a link
    month = wechat_files["month"]
    real_month = month.with_name("2026-11-real")
    month.rename(real_month)
    month.symlink_to(elsewhere)
    api = CoverageApi()
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert result.is_error and "symbolic link" in result.text and "report body" not in result.text
    month.unlink()
    file_root = month.parent
    file_root.rename(file_root.with_name("file-real"))
    file_root.symlink_to(elsewhere.parent)
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert result.is_error and "report body" not in result.text
    assert str(tmp_path) not in result.text  # no local paths in errors


@pytest.mark.parametrize(
    "md5, message",
    [
        (OUTSIDE_MD5, "outside WeChat's folder"),
        (LINK_MD5, "symbolic link"),
        (BIG_MD5, "not read"),
        ("4" * 32, "not on this computer"),
        ("not-an-md5", "no file checksum"),
    ],
)
def test_read_file_refusals(wechat_files, md5, message):
    api = CoverageApi()
    api.file["fileMd5"] = md5
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert result.is_error and message in result.text
    assert "TOP-SECRET-OUTSIDE" not in result.text


def test_read_file_refuses_other_message_types_and_extra_arguments(wechat_files):
    api = CoverageApi()
    image = next(m for m in api.messages if m["renderType"] == "image")
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, image["id"])}, api)
    assert result.is_error and "not a file" in result.text
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"]), "path": "/etc/passwd"}, api)
    assert result.is_error and "Unknown argument" in result.text
    assert not wechat_files["lookups"]


def test_read_file_through_the_worker_process(wechat_files, monkeypatch):
    monkeypatch.setattr(file_text, "extract_cached", _REAL_EXTRACT_CACHED)
    monkeypatch.setattr(file_text, "_CACHE", type(file_text._CACHE)())
    api = CoverageApi()
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert not result.is_error, result.text
    assert "report body" in result.text


def test_file_on_disk_that_does_not_match_the_message_checksum_is_refused(wechat_files):
    api = CoverageApi()
    (wechat_files["month"] / "report.txt").write_bytes(b"same name, other content")
    result, _ = run("wechat_read_file", {"ref": message_ref(GROUP, api.file["id"])}, api)
    assert result.is_error and "checksum differs" in result.text and "other content" not in result.text


# --------------------------------------------------------------------------- favorites


def test_favorites_listing_numbers_attachments():
    result, _ = run("wechat_list_favorites", {})
    first = next(line for line in result.text.splitlines() if "(favorite id 7)" in line)
    assert "saved things" in first  # the favorite's own title survives its attachments
    assert "#1 picture: pic" in result.text and "#2 file: notes.txt (20 B)" in result.text and "#3 链接: a link" in result.text
    assert "wechat_get_favorite_attachment" in result.text


def test_favorite_picture_and_file(wechat_files):
    api = CoverageApi()
    api.image_bytes = _png((50, 50))
    picture, _ = run("wechat_get_favorite_attachment", {"favorite_id": 7, "attachment": 1}, api)
    assert not picture.is_error, picture.text
    assert picture.images and "(picture)" in picture.text
    request = picture_requests(api)[-1]
    assert request == {"kind": "image", "md5s": ["b" * 32, "c" * 32], "username": ALICE}
    assert "api/keys" not in str(request)

    note, _ = run("wechat_get_favorite_attachment", {"favorite_id": 7, "attachment": 2}, api)
    assert not note.is_error and "favorite notes fixture" in note.text
    assert wechat_files["lookups"][-1] == ("file", FAV_FILE_MD5, ALICE)

    link, _ = run("wechat_get_favorite_attachment", {"favorite_id": 7, "attachment": 3}, api)
    assert link.is_error and "only pictures" in link.text

    deep, _ = run("wechat_get_favorite_attachment", {"favorite_id": 349, "attachment": 1}, api)
    assert deep.is_error and "no attachments" in deep.text  # found by id, wherever it sits in the list

    missing, _ = run("wechat_get_favorite_attachment", {"favorite_id": 99999}, api)
    assert missing.is_error and "No favorite" in missing.text


# --------------------------------------------------------------------------- the assistant's scope


def test_assistant_offers_the_new_tools_and_keeps_scope():
    from wechat_decrypt_tool.ai.scope import Scope, ScopeSession, ScopeViolation, enforce_arguments, expose_tools

    unrestricted = {t.spec.name for t in expose_tools(list_tools(), Scope())}
    assert NEW_TOOLS <= unrestricted
    scope = Scope([ScopeSession(GROUP, "Fixture Dinner Club")])
    restricted = {t.spec.name: t for t in expose_tools(list_tools(), scope)}
    assert "wechat_read_file" in restricted and "wechat_get_image" in restricted
    assert "wechat_get_moment_image" not in restricted and "wechat_get_favorite_attachment" not in restricted
    with pytest.raises(ScopeViolation):
        enforce_arguments(restricted["wechat_read_file"], {"ref": f"[[msg:{ALICE}|message_0:Msg_x:1]]"}, scope)
    allowed = enforce_arguments(restricted["wechat_read_file"], {"ref": f"[[msg:{GROUP}|message_0:{GROUP_TABLE}:1]]", "item": 2}, scope)
    assert allowed["item"] == 2


def test_assistant_in_scope_ref_naming_another_chats_table_is_refused(wechat_files):
    """The scope checks the chat in the ref; the tool checks the message really is that chat's."""

    from wechat_decrypt_tool.ai.agent import RegistryTools

    api = CoverageApi()
    tools = RegistryTools(account=None, api=api, share_file_text=True)
    tools.context = ToolContext(api=api, caller="assistant")
    alice_table = "Msg_" + __import__("hashlib").md5(ALICE.encode()).hexdigest()
    result = asyncio.run(tools.call("wechat_read_file", {"ref": f"[[msg:{GROUP}|message_0:{alice_table}:3]]"}))
    assert result.is_error and "does not belong" in result.text
    assert not wechat_files["lookups"]


# --------------------------------------------------------------------------- extraction (pure)


def _make_pdf(texts: list[str]) -> bytes:
    objects: dict[int, bytes] = {}
    page_ids = [4 + 2 * i for i in range(len(texts))]
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(texts)} >>".encode()
    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for pid, text in zip(page_ids, texts):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects[pid] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                        f"/Contents {pid + 1} 0 R >>").encode()
        objects[pid + 1] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for oid in sorted(objects):
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + objects[oid] + b"\nendobj\n"
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for oid in range(1, size):
        out += f"{offsets[oid]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _zip(parts: dict[str, bytes | str], compression=zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return buffer.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(body: str) -> bytes:
    return _zip({"[Content_Types].xml": "<Types/>", "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>"})


def test_plain_text_encodings_and_binary():
    assert file_text.extract_text("中文 utf8".encode("utf-8"), "a.txt")["text"] == "中文 utf8"
    gbk = file_text.extract_text("会议纪要，第二季度".encode("gbk"), "a.csv")
    assert gbk["ok"] and gbk["text"] == "会议纪要，第二季度" and gbk["encoding"] == "gb18030"
    assert file_text.extract_text("bom".encode("utf-16"), "a.md")["text"] == "bom"
    binary = file_text.extract_text(b"\x00\x01\x02binary", "a.txt")
    assert not binary["ok"] and "binary" in binary["message"]
    page = file_text.extract_text(b"<html><script>alert(1)</script><p>visible</p></html>", "a.html")
    assert page["text"] == "visible" and "alert" not in page["text"]


def test_pdf_text_pages_and_limits(monkeypatch):
    pdf = _make_pdf(["Hello fixture page one", "Second page text", "Third page"])
    result = file_text.extract_text(pdf, "doc.pdf")
    assert result["ok"] and result["kind"] == "pdf" and result["pages"] == 3
    assert "Hello fixture page one" in result["text"] and "--- page 2 ---\nSecond page text" in result["text"]
    monkeypatch.setattr(file_text, "PDF_MAX_PAGES", 2)
    limited = file_text.extract_text(pdf, "renamed.bin")  # detected by content, not the name
    assert limited["pages_read"] == 2 and "Third page" not in limited["text"]
    assert any("pages 1-2 of 3" in n for n in limited["notes"])


def test_pdf_password_protected():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_make_pdf(["secret page"]))))
    writer.encrypt(user_password="pw", owner_password="owner")
    buffer = io.BytesIO()
    writer.write(buffer)
    result = file_text.extract_text(buffer.getvalue(), "locked.pdf")
    assert not result["ok"] and "password" in result["message"]


def test_pdf_does_not_call_external_programs(monkeypatch):
    import subprocess

    def refuse(*args, **kwargs):
        raise AssertionError("no external program may run")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    assert file_text.extract_text(_make_pdf(["ok"]), "a.pdf")["ok"]
    import pypdf

    assert pypdf.get_configuration().jbig2dec_binary is None


def test_docx_xlsx_pptx():
    docx = _docx("<w:p><w:r><w:t>第一段 fixture</w:t></w:r></w:p><w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t></w:r></w:p>")
    result = file_text.extract_text(docx, "report.docx")
    assert result["ok"] and result["kind"] == "docx" and result["text"] == "第一段 fixture\na\tb"

    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    xlsx = _zip({
        "xl/workbook.xml": f'<workbook {s} {r}><sheets><sheet name="Budget" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                      '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                                      '<Relationship Id="rId9" Target="https://evil.example.com/x" TargetMode="External"/></Relationships>',
        "xl/sharedStrings.xml": f"<sst {s}><si><t>Item</t></si><si><t>Cost</t></si><si><r><t>Lu</t></r><r><t>nch</t></r></si></sst>",
        "xl/worksheets/sheet1.xml": f'<worksheet {s}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                                    f'<row r="2"><c r="A2" t="s"><v>2</v></c><c r="C2"><v>12.5</v></c></row>'
                                    f'<row r="3"><c r="A3" t="inlineStr"><is><t>Inline</t></is></c><c r="B3" t="b"><v>1</v></c></row>'
                                    f"</sheetData></worksheet>",
    })
    result = file_text.extract_text(xlsx, "budget.xlsx")
    assert result["ok"] and result["kind"] == "xlsx"
    assert result["text"] == "## Sheet: Budget\nItem\tCost\nLunch\t\t12.5\nInline\tTRUE"

    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    p = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
    pptx = _zip({
        "ppt/presentation.xml": f'<p:presentation {p} {r}><p:sldIdLst><p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                          '<Relationship Id="rId2" Target="slides/slide1.xml"/><Relationship Id="rId3" Target="slides/slide2.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f"<p:sld {p} {a}><a:p><a:r><a:t>Slide one title</a:t></a:r></a:p></p:sld>",
        "ppt/slides/slide2.xml": f"<p:sld {p} {a}><a:p><a:r><a:t>Shown first</a:t></a:r></a:p></p:sld>",
    })
    result = file_text.extract_text(pptx, "deck.pptx")
    assert result["ok"] and result["text"] == "--- slide 1 ---\nShown first\n\n--- slide 2 ---\nSlide one title"


def test_xml_with_a_dtd_is_refused_without_expanding_entities():
    laughs = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        ']>' f"<w:document {W}><w:body><w:p><w:r><w:t>&lol2;</w:t></w:r></w:p></w:body></w:document>"
    )
    result = file_text.extract_text(_zip({"word/document.xml": laughs}), "bomb.docx")
    assert not result["ok"] and "document type or entity declaration" in result["message"]
    utf16 = ('<?xml version="1.0" encoding="UTF-16"?>' + laughs.split("?>", 1)[1]).encode("utf-16")
    result = file_text.extract_text(_zip({"word/document.xml": utf16}), "bomb16.docx")
    assert not result["ok"] and "document type or entity declaration" in result["message"]
    external = f'<!DOCTYPE x [<!ENTITY ext SYSTEM "file:///etc/passwd">]><w:document {W}><w:body><w:p><w:r><w:t>&ext;</w:t></w:r></w:p></w:body></w:document>'
    result = file_text.extract_text(_zip({"word/document.xml": external}), "ext.docx")
    assert not result["ok"] and "root:" not in str(result)


def test_zip_bombs_are_refused(monkeypatch):
    bomb = _zip({"word/document.xml": f"<w:document {W}><w:body>" + " " * (3 * 1024 * 1024) + "</w:body></w:document>"})
    assert len(bomb) < 100_000
    result = file_text.extract_text(bomb, "bomb.docx")
    assert not result["ok"] and "zip bomb" in result["message"]

    monkeypatch.setattr(file_text, "ZIP_MAX_ENTRIES", 5)
    many = _zip({**{f"junk/{i}.xml": "<x/>" for i in range(10)}, "word/document.xml": f"<w:document {W}/>"})
    result = file_text.extract_text(many, "many.docx")
    assert not result["ok"] and "entries" in result["message"]

    monkeypatch.setattr(file_text, "ZIP_MAX_ENTRIES", 5000)
    monkeypatch.setattr(file_text, "ZIP_MAX_TOTAL_BYTES", 1000)
    big = _zip({"word/document.xml": f"<w:document {W}><w:body><w:p><w:r><w:t>{'x' * 5000}</w:t></w:r></w:p></w:body></w:document>"},
               compression=zipfile.ZIP_STORED)
    result = file_text.extract_text(big, "big.docx")
    assert not result["ok"] and "expands" in result["message"]


@pytest.mark.parametrize(
    "data, name, message",
    [
        (_zip({"a.txt": "x"}), "archive.zip", "zip archive"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "old.doc", "old binary Office"),
        (b"\xff\xd8\xff\xe0" + b"\x00" * 100, "photo.jpg", "cannot be read as text"),
        (b"MZ" + b"\x00" * 100, "setup.exe", "cannot be read as text"),
        (b"x" * (file_text.MAX_FILE_BYTES + 1), "huge.txt", "larger than"),
    ],
)
def test_unsupported_types_get_a_clear_answer(data, name, message):
    result = file_text.extract_text(data, name)
    assert not result["ok"] and message in result["message"]


def test_plain_text_input_and_output_caps(monkeypatch):
    monkeypatch.setattr(file_text, "MAX_TEXT_INPUT_BYTES", 1000)
    monkeypatch.setattr(file_text, "MAX_CHARS", 500)
    result = file_text.extract_text(b"y" * 5000, "a.log")
    assert result["ok"] and len(result["text"]) == 500 and result["truncated"]
    assert any("Only the first 1000 bytes" in n for n in result["notes"])


def test_worker_timeout_crash_and_memory_ceiling_are_enforced():
    started = time.monotonic()
    slow = file_text.extract_in_worker(b"x", "a.txt", deadline=time.monotonic() + 1.5, selftest={"sleep_s": 60})
    assert not slow["ok"] and "longer than" in slow["message"] and time.monotonic() - started < 10
    crashed = file_text.extract_in_worker(b"x", "a.txt", selftest={"exit": True})
    assert not crashed["ok"] and "stopped unexpectedly" in crashed["message"]
    hog = file_text.extract_in_worker(b"x", "a.txt", memory_limit=256 * 1024 * 1024, selftest={"allocate_mb": 1024})
    assert not hog["ok"] and "too much memory" in hog["message"]
    fine = file_text.extract_in_worker(b"x", "a.txt", selftest={"allocate_mb": 64})
    assert fine["ok"] and fine["text"] == "x"


def test_worker_extracts_and_caches(monkeypatch):
    calls = []
    real = file_text.extract_in_worker

    def counting(data, name, **kwargs):
        calls.append(name)
        return real(data, name, **kwargs)

    monkeypatch.setattr(file_text, "extract_in_worker", counting)
    monkeypatch.setattr(file_text, "_CACHE", type(file_text._CACHE)())
    key = ("dev", "ino", 3, 1)
    first = file_text.extract_cached(key, _docx("<w:p><w:r><w:t>worker docx</w:t></w:r></w:p>"), "w.docx")
    second = file_text.extract_cached(key, b"ignored", "w.docx")
    assert first["ok"] and first["text"] == "worker docx" and second is first
    assert calls == ["w.docx"]
