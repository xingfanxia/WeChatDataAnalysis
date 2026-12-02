"""Images (as MCP image content) and voice transcripts for messages."""

from __future__ import annotations

import io
import re
from typing import Any, Optional

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolImage, ToolResult, message_ref, tool
from ..render import record_items_full, render_content
from ..resolve import account_arg
from ._util import ACCOUNT_PROP, bool_arg, int_arg, parse_ref
from .messages import _around, describe_video, video_meta

DEFAULT_MAX_DIMENSION = 1280
MAX_DIMENSION = 2048
MAX_IMAGE_BYTES = 1_500_000
PASS_THROUGH_BYTES = 800_000
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_FILE_ID_RE = re.compile(r"^[0-9a-fA-F]{16,512}$")  # WeChat file ids are hex
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}$")


def media_request(render_type: str, m: dict[str, Any], *, username: str, account: Optional[str]) -> tuple[str, dict[str, Any]]:
    """Fixed internal route + validated identifier params for a message's picture.

    Never uses a URL found in message data: the route is chosen from the media
    kind, and only md5 / file id / server id / username values that match their
    expected shape are passed (as query parameters, which cannot change the route).
    """

    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat in that ref.")

    def md5(key: str) -> Optional[str]:
        value = str(m.get(key) or "").strip()
        return value.lower() if _MD5_RE.match(value) else None

    def file_id(key: str) -> Optional[str]:
        value = str(m.get(key) or "").strip()
        return value if _FILE_ID_RE.match(value) else None

    def server_id() -> Optional[int]:
        value = str(m.get("serverIdStr") or m.get("serverId") or "").strip()
        return int(value) if value.isdigit() and int(value) > 0 else None

    base = {"account": account, "username": username}
    if render_type == "image":
        # Same parameters the chat UI uses: md5 when known, else file id + server id.
        image_md5 = md5("imageMd5")
        params = {**base, "md5": image_md5} if image_md5 else {**base, "file_id": file_id("imageFileId"), "server_id": server_id()}
        path = "/api/chat/media/image"
    elif render_type == "video":
        params = {**base, "md5": md5("videoThumbMd5"), "file_id": file_id("videoThumbFileId")}
        path = "/api/chat/media/video_thumb"
    elif render_type == "emoji":
        # Local copy only: no emoji_url, so the backend never downloads.
        params = {**base, "md5": md5("emojiMd5")}
        path = "/api/chat/media/emoji"
    else:
        raise ToolError(f"That message is a {render_type} message, not an image, video or sticker.")
    if not params.get("md5") and not params.get("file_id"):
        raise ToolError("No stored media identifier for this message.")
    return path, {k: v for k, v in params.items() if v not in (None, "")}


def fit_image(data: bytes, mime: str, *, max_dimension: int, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, str, tuple[int, int]]:
    """Downscale/re-encode so the longest side <= max_dimension and the bytes fit the cap.

    Only raster formats are decoded (`safe_fetch.RASTER_MIME`: PNG, JPEG, GIF,
    WebP, BMP, ICO), so PIL never hands the bytes to a plugin such as EPS
    (Ghostscript); images over `safe_fetch.MAX_IMAGE_PIXELS` are refused.
    """

    from PIL import Image

    from ...safe_fetch import MAX_IMAGE_PIXELS, RASTER_MIME

    try:
        image = Image.open(io.BytesIO(data), formats=list(RASTER_MIME))
        if image.size[0] <= 0 or image.size[1] <= 0 or image.size[0] * image.size[1] > MAX_IMAGE_PIXELS:
            raise ValueError("image dimensions out of range")
        image.load()
    except Exception as exc:
        raise ToolError(f"The stored media is not a readable image ({mime}).") from exc
    size = image.size
    needs_resize = max(size) > max_dimension
    animated = bool(getattr(image, "is_animated", False))
    decoded = RASTER_MIME.get(str(image.format or "").upper(), "")
    if not needs_resize and not animated and len(data) <= PASS_THROUGH_BYTES and decoded in {"image/jpeg", "image/png", "image/webp"}:
        return data, decoded, size
    if animated:
        image.seek(0)  # first frame of an animated sticker
    if image.mode not in {"RGB", "L"}:
        background = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    if needs_resize:
        image.thumbnail((max_dimension, max_dimension))
    quality = 85
    while True:
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
        out = buffer.getvalue()
        if len(out) <= max_bytes or quality <= 40:
            return out, "image/jpeg", image.size
        quality -= 15
        if quality <= 55:
            image.thumbnail((max(320, image.size[0] * 3 // 4), max(320, image.size[1] * 3 // 4)))


async def _load_message(context: ToolContext, ref: Any, account: Optional[str]) -> tuple[str, str, dict[str, Any]]:
    username, message_id = parse_ref(ref)
    messages, index = await _around(context, username, account, message_id, 0, 0)
    if index < 0:
        raise ToolError("Message not found for that ref.")
    return username, message_id, messages[index]


def _digits(value: Any, limit: int = 20) -> Optional[str]:
    text = str(value or "").strip()
    return text if text.isdigit() and 0 < len(text) <= limit and int(text) > 0 else None


def record_media_requests(kind: str, r: dict[str, Any], *, username: str, message_id: str,
                          index: int, account: Optional[str]) -> list[tuple[str, dict[str, Any]]]:
    """Candidate (route, params) for a picture inside a forwarded chat history, tried in order.

    Same parameters the chat UI's forwarded-history window uses: the md5s and
    sizes WeChat stored in the item, its position, and the chat's attachment
    folder (the md5 in the message id's table name). Values are validated by
    shape; no URL from the item is ever used.
    """

    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat in that ref.")
    table = str(message_id).split(":", 2)[1] if str(message_id).count(":") >= 2 else ""
    attach = re.search(r"([0-9a-f]{32})", table.lower())
    base = {
        "account": account,
        "username": username,
        "server_id": _digits(r.get("fromnewmsgid")),
        "src_create_time": _digits(r.get("srcMsgCreateTime"), 12),
        "file_size": _digits(r.get("size"), 12),
        "record_index": str(index),
        "record_attach": attach.group(1) if attach else None,
    }
    md5s = [v for v in (r.get("fullmd5"), r.get("thumbfullmd5"), r.get("md5")) if _MD5_RE.match(str(v or ""))]
    if kind == "image":
        return [("/api/chat/media/image", {**base, "md5": md5s[0] if md5s else None})]
    if kind == "video":
        candidates = [("/api/chat/media/video_thumb", {**base, "md5": md5}) for md5 in dict.fromkeys(md5s[:2])]
        return candidates or [("/api/chat/media/video_thumb", base)]
    if kind == "sticker":
        if not md5s:
            raise ToolError("No stored identifier for this sticker.")
        sticker_md5 = next((v for v in (r.get("md5"), r.get("fullmd5")) if _MD5_RE.match(str(v or ""))), md5s[0])
        return [("/api/chat/media/emoji", {"account": account, "username": username, "md5": sticker_md5})]
    raise ToolError(f"Item is a {kind} item, not a picture, video or sticker.")


async def _fetch_first(context: ToolContext, candidates: list[tuple[str, dict[str, Any]]]) -> tuple[bytes, str]:
    last: Optional[InternalApiError] = None
    for path, params in candidates:
        clean = {k: v for k, v in params.items() if v not in (None, "")}
        if not (clean.get("md5") or clean.get("file_id") or clean.get("server_id") or clean.get("record_attach")):
            continue
        try:
            return await context.api.get_bytes(path, clean)
        except InternalApiError as exc:
            if exc.status_code not in {400, 404}:
                raise
            last = exc
    raise ToolError("The picture is not available on this computer (never downloaded or cleaned up).") from last


@tool(
    name="wechat_get_image",
    title="View a message's image",
    description=(
        "Return the picture of an image message (or a video's cover, or a sticker) as image content the "
        "model can look at. Pass the message's citation tag. For a forwarded chat history, add `item`: the "
        "number (#) of a picture, video or sticker inside it, as wechat_get_message lists them. For a video "
        "the text also gives its length and size when WeChat stored them. Large pictures are downscaled to "
        "`max_dimension` pixels on the longest side. Reads files on this computer only; fails if the file "
        "is not there."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Citation tag [[msg:<chat>|<id>]] of an image/video/sticker message or a forwarded chat history."},
            "item": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Forwarded chat history only: the item number (#) from wechat_get_message."},
            "max_dimension": {"type": "integer", "minimum": 128, "maximum": MAX_DIMENSION, "default": DEFAULT_MAX_DIMENSION},
            "account": ACCOUNT_PROP,
        },
        "required": ["ref"],
    },
)
async def get_image(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    username, message_id, m = await _load_message(context, arguments.get("ref"), account)
    render_type = str(m.get("renderType") or "")
    ref = message_ref(username, message_id)
    item_number = int_arg(arguments, "item", 0, 0, 200)
    video: dict[str, Any] = {}
    if item_number:
        if render_type != "chatHistory":
            raise ToolError("`item` is only for forwarded chat-history messages.")
        records = record_items_full(str(m.get("recordItem") or ""))
        if item_number > len(records):
            raise ToolError(f"That forwarded chat history has {len(records)} items.")
        r = records[item_number - 1]
        kind = str(r.get("kind") or "")
        candidates = record_media_requests(kind, r, username=username, message_id=str(m.get("id") or message_id),
                                           index=item_number - 1, account=account)
        data, mime = await _fetch_first(context, candidates)
        if kind == "video" and _digits(r.get("duration"), 6):
            video = {"seconds": int(r["duration"])}
        label = {"image": "Picture", "video": "Video cover", "sticker": "Sticker"}[kind] + f" of item #{item_number} in"
    else:
        path, params = media_request(render_type, m, username=username, account=account)
        try:
            data, mime = await context.api.get_bytes(path, params)
        except InternalApiError as exc:
            if exc.status_code == 404:
                raise ToolError("The image file is not available on this computer (never downloaded or cleaned up).") from exc
            raise
        if render_type == "video":
            video = await video_meta(context, username, str(m.get("id") or message_id), account)
        label = {"image": "Image", "video": "Video cover", "emoji": "Sticker"}[render_type] + " from"
    if not mime.startswith("image/"):
        raise ToolError(f"The stored media is {mime}, not an image.")
    max_dimension = int_arg(arguments, "max_dimension", DEFAULT_MAX_DIMENSION, 128, MAX_DIMENSION)
    out, out_mime, size = fit_image(data, mime, max_dimension=max_dimension)
    text = f"{label} {ref} — {size[0]}x{size[1]}, {len(out) // 1024} KB"
    if video:
        text += f"; video: {describe_video(video) or 'length unknown'}"
    structured = {"ref": ref, "mime_type": out_mime, "width": size[0], "height": size[1], "bytes": len(out)}
    if item_number:
        structured["item"] = item_number
    if video:
        structured["video"] = video
    return ToolResult(text=text, structured=structured, images=[ToolImage(data=out, mime_type=out_mime)])


@tool(
    name="wechat_get_voice_transcript",
    title="Voice message transcript",
    description=(
        "Return the text of a voice message. Uses the stored transcript when one exists; with "
        "`transcribe=true` it runs local speech recognition if the transcript is missing (needs the local "
        "voice model set up in the app; can take several seconds)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Citation tag of a voice message."},
            "transcribe": {"type": "boolean", "default": False, "description": "Run local recognition when no transcript is stored."},
            "account": ACCOUNT_PROP,
        },
        "required": ["ref"],
    },
)
async def get_voice_transcript(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    username, message_id, m = await _load_message(context, arguments.get("ref"), account)
    if str(m.get("renderType") or "") != "voice":
        raise ToolError(f"That message is a {m.get('renderType')} message, not a voice message.")
    ref = message_ref(username, message_id)
    transcript = str(m.get("voiceTranscript") or "").strip()
    server_id = str(m.get("serverIdStr") or m.get("serverId") or "").strip()
    if not transcript and server_id:
        cached = await context.api.post(
            "/api/chat/media/voice/transcription/cache_lookup", json={"server_ids": [server_id], "account": account}
        )
        entry = dict((cached.get("items") or {}).get(server_id) or {})
        transcript = str(entry.get("text") or "").strip()
    if transcript:
        return ToolResult(text=f"{ref} {render_content({**m, 'voiceTranscript': transcript})}", structured={"ref": ref, "text": transcript, "source": "stored"})
    if not bool_arg(arguments, "transcribe", False):
        return ToolResult(
            text=f"{ref} has no stored transcript. Call again with transcribe=true to run local speech recognition.",
            structured={"ref": ref, "text": None},
        )
    status = await context.api.get("/api/chat/media/voice/transcription/status")
    if not status.get("available"):
        return ToolResult(
            text="Local voice transcription is not set up (enable it in the app: 设置 → 语音转文字).",
            structured={"ref": ref, "text": None, "available": False},
            is_error=True,
        )
    if not server_id or server_id == "0":
        raise ToolError("This voice message has no server id, so it cannot be transcribed.")
    result = await context.api.post("/api/chat/media/voice/transcription", json={"server_id": int(server_id), "account": account})
    text = str(result.get("text") or "").strip()
    return ToolResult(
        text=f"{ref} [voice] transcript: \"{text}\"" if text else f"{ref}: recognition returned no text.",
        structured={"ref": ref, "text": text, "source": "transcribed"},
    )
