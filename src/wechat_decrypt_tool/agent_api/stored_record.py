"""The forwarded chat-history record as WeChat stored it, read from one stored message column.

One bounded way to get from a stored column to the record document, shared by:
- the chat page: `record_item_for_window` gives the window (`recordItem` of a chat-history message, built by
  routers/chat.py) the record document exactly as stored, instead of upstream's text extraction (which
  unescapes the whole message, removes every CDATA marker and stops at the first `</recorditem>`, so text
  could turn into markup and nested records cut the record short);
- chat exports: `chat_export_service._parse_message_for_export` gives each exported chat history the same
  `recordItem` (JSON `recordItem`, the HTML card's record), so an export lists what the window lists;
- the agent tools' binding path (`tools/messages._column_state`), which parses the same document strictly.

The document is the text of the message's single `msg/appmsg/recorditem` element, decoded once by the XML
parser (`render.record_from_message`). Bounds: the column at most RAW_XML_MAX_BYTES before decoding, zstd
only by streaming up to RAW_XML_MAX_BYTES, strict UTF-8.
"""

from __future__ import annotations

import io
from typing import Any, Optional

from .render import RecordError, record_from_message

RAW_XML_MAX_BYTES = 1024 * 1024
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
ZSTD_MAX_WINDOW = 1 << 21


def bounded_zstd_status(data: bytes) -> tuple[bytes, str]:
    """(bytes, "ok"|"too_large"|"invalid"): a zstd frame decompressed by streaming, up to `RAW_XML_MAX_BYTES`.

    `ZstdDecompressor().decompress()` allocates the content size the frame header
    declares (ignoring `max_output_size`), so a row can make it reserve any amount.
    The stream reader fills small buffers instead, and the window is capped.
    """

    try:
        import zstandard

        reader = zstandard.ZstdDecompressor(max_window_size=ZSTD_MAX_WINDOW).stream_reader(io.BytesIO(data))
        chunks: list[bytes] = []
        total = 0
        with reader:
            while True:
                chunk = reader.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > RAW_XML_MAX_BYTES:
                    return b"", "too_large"
                chunks.append(chunk)
        return b"".join(chunks), "ok"
    except Exception:
        return b"", "invalid"


def column_document(data: bytes) -> tuple[str, Optional[str]]:
    """("empty"|"too_large"|"not_a_record"|"document", record document or reason) for one column's bytes.

    A zstd frame is decompressed by streaming (`bounded_zstd_status`); the result is at most
    RAW_XML_MAX_BYTES, strict UTF-8, and must be one chat-history message (`render.record_from_message`).
    """

    if not data:
        return "empty", None
    if data.startswith(ZSTD_MAGIC):
        data, status = bounded_zstd_status(data)
        if status == "too_large":
            return "too_large", None
        if status != "ok":
            return "not_a_record", "the stored message cannot be read."
    if len(data) > RAW_XML_MAX_BYTES:
        return "too_large", None
    try:
        xml = data.decode("utf-8")
    except UnicodeDecodeError:
        return "not_a_record", "the stored message is not UTF-8 text."
    try:
        return "document", record_from_message(xml)
    except RecordError as exc:
        return "not_a_record", str(exc)


def _value_bytes(value: Any) -> tuple[Optional[bytes], str]:
    """A column as sqlite returns it (bytes or text) -> (bytes, "ok"|"empty"|"too_large"|"invalid"), size first."""

    if value is None:
        return None, "empty"
    if isinstance(value, memoryview):
        if value.nbytes > RAW_XML_MAX_BYTES:
            return None, "too_large"
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        if len(value) > RAW_XML_MAX_BYTES:
            return None, "too_large"
        return (bytes(value), "ok") if value else (None, "empty")
    if isinstance(value, str):
        if len(value) > RAW_XML_MAX_BYTES:
            return None, "too_large"
        try:
            return (value.encode("utf-8"), "ok") if value else (None, "empty")
        except UnicodeEncodeError:
            return None, "invalid"
    return None, "invalid"


def window_record_document(compress_value: Any, message_value: Any) -> Optional[str]:
    """The record document of a stored chat-history row, from the column the app shows; None if there is none.

    The app's message decoder shows `compress_content` whenever it holds anything usable, else
    `message_content`; this reads `compress_content` when it is not empty, else `message_content`, and
    gives None (the caller keeps upstream's text) when that column is over a bound or is not one
    well-formed chat-history message.
    """

    data, status = _value_bytes(compress_value)
    if status == "empty":
        data, status = _value_bytes(message_value)
    if status != "ok" or data is None:
        return None
    state, document = column_document(data)
    return document if state == "document" else None


def record_item_for_window(row: Any, render_type: str, upstream_record_item: str) -> str:
    """The `recordItem` the chat page gets for a message: for a chat history, the stored record document
    (`window_record_document` of the row's two columns); otherwise, or when there is none, upstream's.

    The routes calling this have already run upstream's decoder on the row (unbounded zstd); this read is
    bounded, but it does not make the route as a whole bounded."""

    if render_type != "chatHistory":
        return upstream_record_item
    try:
        compress_value, message_value = row["compress_content"], row["message_content"]
    except (KeyError, IndexError, TypeError):
        return upstream_record_item
    document = window_record_document(compress_value, message_value)
    return document if document is not None else upstream_record_item
