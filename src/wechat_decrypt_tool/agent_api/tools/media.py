"""Images (as MCP image content) and voice transcripts for messages."""

from __future__ import annotations

import io
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolImage, ToolResult, message_ref, tool
from ..render import render_content
from ..resolve import account_arg
from ._util import ACCOUNT_PROP, bool_arg, int_arg, parse_ref
from .messages import _around

DEFAULT_MAX_DIMENSION = 1280
MAX_DIMENSION = 2048
MAX_IMAGE_BYTES = 1_500_000
PASS_THROUGH_BYTES = 800_000
_MEDIA_URL_KEYS = {
    "image": ("imageUrl",),
    "video": ("videoThumbUrl",),
    "emoji": ("emojiUrl",),
}


def _local_path(url: str) -> tuple[str, dict[str, str]]:
    parts = urlsplit(url)
    if not parts.path.startswith("/api/"):
        raise ToolError("This message's media is not stored locally.")
    return parts.path, dict(parse_qsl(parts.query))


def fit_image(data: bytes, mime: str, *, max_dimension: int, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, str, tuple[int, int]]:
    """Downscale/re-encode so the longest side <= max_dimension and the bytes fit the cap."""

    from PIL import Image

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise ToolError(f"The stored media is not a readable image ({mime}).") from exc
    size = image.size
    needs_resize = max(size) > max_dimension
    animated = bool(getattr(image, "is_animated", False))
    if not needs_resize and not animated and len(data) <= PASS_THROUGH_BYTES and mime in {"image/jpeg", "image/png", "image/webp"}:
        return data, mime, size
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


@tool(
    name="wechat_get_image",
    title="View a message's image",
    description=(
        "Return the picture of an image message (or a video's thumbnail, or a sticker) as image content the "
        "model can look at. Pass the message's citation tag. Large pictures are downscaled to `max_dimension` "
        "pixels on the longest side. Fails if the original file is not on this computer."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Citation tag [[msg:<chat>|<id>]] of an image/video/sticker message."},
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
    keys = _MEDIA_URL_KEYS.get(render_type)
    if not keys:
        raise ToolError(f"That message is a {render_type} message, not an image, video or sticker.")
    url = next((str(m.get(k)) for k in keys if m.get(k)), "")
    if render_type == "emoji" and m.get("emojiMd5") and not urlsplit(url).path.startswith("/api/"):
        # Remote sticker URL: ask for the locally cached copy only (no download).
        path, params = "/api/chat/media/emoji", {"md5": m.get("emojiMd5"), "username": username, "account": account}
    elif not url:
        raise ToolError("No local media is recorded for this message.")
    else:
        path, params = _local_path(url)
    try:
        data, mime = await context.api.get_bytes(path, params)
    except InternalApiError as exc:
        if exc.status_code == 404:
            raise ToolError("The image file is not available on this computer (never downloaded or cleaned up).") from exc
        raise
    if not mime.startswith("image/"):
        raise ToolError(f"The stored media is {mime}, not an image.")
    max_dimension = int_arg(arguments, "max_dimension", DEFAULT_MAX_DIMENSION, 128, MAX_DIMENSION)
    out, out_mime, size = fit_image(data, mime, max_dimension=max_dimension)
    label = {"image": "Image", "video": "Video thumbnail", "emoji": "Sticker"}[render_type]
    return ToolResult(
        text=f"{label} from {message_ref(username, message_id)} — {size[0]}x{size[1]}, {len(out) // 1024} KB",
        structured={"ref": message_ref(username, message_id), "mime_type": out_mime, "width": size[0], "height": size[1], "bytes": len(out)},
        images=[ToolImage(data=out, mime_type=out_mime)],
    )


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
