"""Images (as MCP image content) and voice transcripts for messages."""

from __future__ import annotations

import asyncio
import io
import re
from typing import Any, Optional

from ..registry import ToolContext, ToolError, ToolImage, ToolResult, account_wide_lookups, message_ref, tool
from ..render import render_content
from ..resolve import account_arg
from ._util import ACCOUNT_PROP, bool_arg, int_arg
from .messages import MAX_FORWARDED_ITEMS, describe_video, load_ref, stored_forwarded_items, video_meta

DEFAULT_MAX_DIMENSION = 1280
MAX_DIMENSION = 2048
MAX_IMAGE_BYTES = 1_500_000
_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}\Z")
_FILE_ID_RE = re.compile(r"^[0-9a-fA-F]{16,512}\Z")  # WeChat file ids are hex
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}\Z")


def picture_request(render_type: str, m: dict[str, Any], *, username: str) -> dict[str, Any]:
    """What to look for on this computer for a message's picture: kind, md5s, file id (all validated by shape).

    Never a URL or a server id from message data (see `local_media`).
    """

    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat in that ref.")

    def md5(key: str) -> list[str]:
        value = str(m.get(key) or "").strip().lower()
        return [value] if _MD5_RE.match(value) else []

    def file_id(key: str) -> str:
        value = str(m.get(key) or "").strip()
        return value if _FILE_ID_RE.match(value) else ""

    if render_type == "image":
        request = {"kind": "image", "md5s": md5("imageMd5"), "file_id": file_id("imageFileId")}
    elif render_type == "video":
        request = {"kind": "video_thumb", "md5s": md5("videoThumbMd5"), "file_id": file_id("videoThumbFileId")}
    elif render_type == "emoji":
        request = {"kind": "emoji", "md5s": md5("emojiMd5"), "file_id": ""}
    else:
        raise ToolError(f"That message is a {render_type} message, not an image, video or sticker.")
    if not request["md5s"] and not request["file_id"]:
        raise ToolError("No stored media identifier for this message.")
    return {**request, "username": username}


def fit_image(data: bytes, mime: str, *, max_dimension: int, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, str, tuple[int, int]]:
    """Downscale/re-encode so the longest side <= max_dimension and the bytes fit the cap.

    Only raster formats are decoded (`safe_fetch.RASTER_MIME`: PNG, JPEG, GIF,
    WebP, BMP, ICO), so PIL never hands the bytes to a plugin such as EPS
    (Ghostscript); images over `safe_fetch.MAX_IMAGE_PIXELS` are refused. The
    result is always a JPEG of a new image built from the decoded pixels alone:
    comments, EXIF (including GPS position), ICC, XMP and text chunks of the
    source never reach the caller.
    """

    from PIL import Image, ImageOps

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
    # Always re-encode: the original bytes can carry EXIF (camera, time, GPS position) and other metadata.
    # Orientation is applied first, then nothing but pixels is written.
    if animated:
        image.seek(0)  # first frame of an animated sticker
    image = ImageOps.exif_transpose(image)
    if image.mode not in {"RGB", "L"}:
        background = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    if needs_resize:
        image.thumbnail((max_dimension, max_dimension))
    # A new image made from the pixel values alone: its `info` is empty, so the encoder has no comment,
    # EXIF, ICC profile or XMP of the source to write (Pillow's JPEG writer copies those from `info`).
    image = Image.frombytes(image.mode, image.size, image.tobytes())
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
    """The message a ref names, through the common checks in `messages.load_ref` (chat, hidden)."""

    username, message_id, messages, index = await load_ref(context, ref, account)
    return username, message_id, messages[index]


_ASCII_DIGITS = re.compile(r"^[0-9]{1,20}\Z")


def _int(value: Any) -> int:
    text = str(value or "").strip()
    return int(text) if _ASCII_DIGITS.match(text) else 0


def record_picture_request(kind: str, r: dict[str, Any], *, username: str, index: int, month: str = "",
                           in_chat_only: bool = False) -> dict[str, Any]:
    """What to look for on this computer for a picture inside a forwarded chat history.

    The item's position and the digests WeChat stored for it (`local_media.RecordHint`):
    a picture is returned only when its decoded bytes hash to the digest for
    that kind of file (`fullmd5` original, `thumbfullmd5` thumbnail or video
    cover, a sticker's own md5), so it is this item's own content. Never the
    stored server id or a URL.
    """

    from ..local_media import RecordHint

    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat in that ref.")

    def digest(key: str) -> str:
        value = str(r.get(key) or "").lower()
        return value if _MD5_RE.match(value) else ""

    hint = RecordHint(index=index, full_md5=digest("fullmd5"), thumb_md5=digest("thumbfullmd5"), month=month,
                      in_chat_only=in_chat_only)
    if kind == "image":
        return {"kind": "image", "md5s": [], "record": hint, "username": username}
    if kind == "video":
        return {"kind": "video_thumb", "md5s": [], "record": hint, "username": username}
    if kind == "sticker":
        sticker = [v for v in (digest("md5"), digest("fullmd5")) if v]
        if not sticker:
            raise ToolError("No stored identifier for this sticker.")
        return {"kind": "emoji", "md5s": sticker[:1], "record": hint, "username": username}
    raise ToolError(f"Item is a {kind} item, not a picture, video or sticker.")


async def forwarded_items(context: ToolContext, username: str, message_id: str, m: dict[str, Any],
                          account: Optional[str]) -> list[dict[str, str]]:
    """The items of a forwarded chat history for choosing a file or picture: from the stored row only
    (after it was checked against what the chat window lists)."""

    _count, stored, _listed = await stored_forwarded_items(context, username, str(m.get("id") or message_id), account,
                                                           str(m.get("recordItem") or ""))
    return stored


def forwarded_item_number(arguments: dict[str, Any]) -> int:
    """`item`, 0 when absent; past MAX_FORWARDED_ITEMS an explicit error rather than a clamped number."""

    number = int_arg(arguments, "item", 0, 0, 10**9)
    if number > MAX_FORWARDED_ITEMS:
        raise ToolError(f"Only the first {MAX_FORWARDED_ITEMS} items of a forwarded chat history can be opened.")
    return number


async def read_picture(context: ToolContext, account: Optional[str], request: dict[str, Any]) -> tuple[bytes, str]:
    """A picture from files on this computer (never the network); ToolError when it is not here."""

    return await asyncio.to_thread(context.read_picture, account, **request)


@tool(
    name="wechat_get_image",
    title="View a message's image",
    description=(
        "Return the picture of an image message (or a video's cover, or a sticker) as image content the "
        "model can look at. Pass the message's citation tag. For a forwarded chat history, add `item`: the "
        "number (#) of a picture, video or sticker inside it, as wechat_get_message lists them. For a video "
        "the text also gives its length and size when WeChat stored them. Large pictures are downscaled to "
        "`max_dimension` pixels on the longest side and re-encoded without metadata (no EXIF/location). Reads "
        "files on this computer only, never the network; says so when the picture is not here. A forwarded "
        "item is returned only when it matches the checksum WeChat stored for it."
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
    item_number = forwarded_item_number(arguments)
    video: dict[str, Any] = {}
    if item_number:
        if render_type != "chatHistory":
            raise ToolError("`item` is only for forwarded chat-history messages.")
        records = await forwarded_items(context, username, message_id, m, account)
        if item_number > len(records):
            raise ToolError(f"That forwarded chat history has {len(records)} items.")
        r = records[item_number - 1]
        kind = str(r.get("kind") or "")
        from ..local_files import month_of

        request = record_picture_request(kind, r, username=username, index=item_number - 1, month=month_of(m.get("createTime")),
                                         in_chat_only=not account_wide_lookups(context))
        data, mime = await read_picture(context, account, request)
        if kind == "video" and _int(r.get("duration")):
            video = {"seconds": _int(r.get("duration"))}
        label = {"image": "Picture", "video": "Video cover", "sticker": "Sticker"}[kind] + f" of item #{item_number} in"
    else:
        request = picture_request(render_type, m, username=username)
        if not account_wide_lookups(context):  # the identifiers are the sender's: scoped questions need this chat's folder
            request["in_chat_only"] = True
        data, mime = await read_picture(context, account, request)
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
