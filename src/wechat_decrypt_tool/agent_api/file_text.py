"""Text of document files from chats and Favorites, for agent tools (fork).

Only formats whose text can be read reliably are handled: plain-text files
(by extension), PDF (pypdf), Word `.docx`, Excel `.xlsx` and PowerPoint
`.pptx`. Anything else gets a clear "not supported" result.

Resource limits:
- admission (`admit`) happens before the caller reads any file byte: at most
  `MAX_PARALLEL_WORKERS` calls hold file bytes or a parser at once, and any
  further call is told to retry instead of queueing;
- untrusted bytes are parsed in a fresh child process (`extract_in_worker`):
  started with a minimal environment (no variable of the service is passed),
  under `sandbox-exec` on macOS (no network, no file writes, no process
  creation, reads limited to Python and system libraries), with a CPU-time
  limit, a resident-memory ceiling enforced by the parent (macOS refuses
  `RLIMIT_AS`/`RLIMIT_DATA` for a Python process, so the parent samples the
  child's RSS and kills it), and a deadline that runs from the call's start;
- the reply is JSON with a size cap, never pickle;
- output budgets hold while text is built (each shared string, cell, row, page
  and paragraph is cut to what is left of `MAX_CHARS`), not after.

Content: nothing in a file is executed or followed (no macros, scripts, links,
embedded files or external programs; pypdf's `jbig2dec` hook is off). XML is
parsed with expat; any document type declaration or entity declaration aborts
the parse, whatever the document's encoding, so no entity is ever expanded.
Zip containers: the end-of-central-directory record is checked (entry count,
directory size, no ZIP64) before any directory object is built; then the
declared sizes, compression ratio and method (stored or deflate only), and every
read is capped again. Excel hidden sheets, rows and columns are left out.

This module imports only the standard library at module level: the worker
imports it first, and pypdf is loaded only for a PDF.
"""

from __future__ import annotations

import codecs
import html
import io
import json
import os
import posixpath
import re
import struct
import subprocess
import sys
import threading
import time
import zipfile
from collections import OrderedDict
from typing import Any, Callable, Optional
from xml.parsers import expat

MAX_FILE_BYTES = 30 * 1024 * 1024      # larger files are not read at all
MAX_TEXT_INPUT_BYTES = 8 * 1024 * 1024  # plain-text files: only this prefix is decoded
MAX_CHARS = 500_000                     # extracted characters kept; the tool pages through them
MAX_SHARED_STRING_CHARS = 4_000         # one Excel shared string, as stored for lookups
MAX_SHARED_STRINGS_TOTAL = 4_000_000    # all Excel shared strings kept for lookups
PDF_MAX_PAGES = 200
PDF_STREAM_MAX_BYTES = 32 * 1024 * 1024
ZIP_MAX_ENTRIES = 5_000
ZIP_MAX_DIRECTORY_BYTES = 4 * 1024 * 1024
ZIP_MAX_TOTAL_BYTES = 256 * 1024 * 1024  # declared uncompressed size of all entries
ZIP_MAX_ENTRY_BYTES = 32 * 1024 * 1024   # one entry, declared and actually read
ZIP_MAX_READ_BYTES = 96 * 1024 * 1024    # all entries actually read
ZIP_MAX_RATIO = 200                      # declared size / compressed size, for entries over 1 MB
XLSX_MAX_SHEETS = 30
XLSX_MAX_ROWS = 5_000
XLSX_MAX_COLUMNS = 200
PPTX_MAX_SLIDES = 500
WORKER_TIMEOUT_SECONDS = 45.0
WORKER_CPU_SECONDS = 60
WORKER_MEMORY_BYTES = 768 * 1024 * 1024
WORKER_POLL_SECONDS = 0.05
MAX_REPLY_BYTES = 8 * 1024 * 1024
MAX_PARALLEL_WORKERS = 2
WORKER_FLAG = "--wda-file-text-worker"

TEXT_EXTENSIONS = frozenset(
    """
    txt text md markdown csv tsv json jsonl ndjson log xml yaml yml ini cfg conf toml srt vtt lrc
    py js mjs cjs ts tsx jsx java kt c h cc cpp hpp cs go rs rb php swift sh bash zsh sql css scss
    tex bib properties
    """.split()
)
HTML_EXTENSIONS = frozenset({"html", "htm", "xhtml"})
SUPPORTED_HINT = "plain text, PDF, Word (.docx), Excel (.xlsx) and PowerPoint (.pptx)"
BUSY = "Two files are already being read; try again in a moment."

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_NS_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class Refused(Exception):
    """The file is refused (unsafe or over a limit); the message is shown to the agent."""


class _Full(Exception):
    """The output budget is used up; stop parsing."""


class Busy(Exception):
    pass


# --------------------------------------------------------------------------- admission


_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL_WORKERS)


class _Slot:
    """One admission; `release` gives it back exactly once, whichever thread calls it first."""

    def __init__(self) -> None:
        self._held = True
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if not self._held:
                return
            self._held = False
        _SLOTS.release()


def admit() -> _Slot:
    """Take a slot before reading any file byte, or fail at once (no queue). Raises ToolError-compatible Busy."""

    if not _SLOTS.acquire(blocking=False):
        from .registry import ToolError

        raise ToolError(BUSY)
    return _Slot()


# --------------------------------------------------------------------------- budgets


class _Text:
    """Text built under a character budget: each piece is cut to what is left, and `full` says when to stop."""

    def __init__(self, limit: int):
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.full = False

    def room(self) -> int:
        return max(0, self.limit - self.size)

    def add(self, piece: str) -> bool:
        if self.full:
            return False
        room = self.limit - self.size
        if len(piece) >= room:
            piece = piece[:room]
            self.full = True
        self.parts.append(piece)
        self.size += len(piece)
        return not self.full

    def text(self) -> str:
        return "".join(self.parts)


def _ok(kind: str, out: _Text, notes: list[str], **extra: Any) -> dict[str, Any]:
    if out.full:
        notes = notes + [f"Only the first {MAX_CHARS} characters of the text are kept."]
    return {"ok": True, "kind": kind, "text": out.text().strip(), "truncated": out.full, "notes": notes, **extra}


def _not_ok(kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "kind": kind, "message": message}


def extension(name: str) -> str:
    base = str(name or "").strip().rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


# --------------------------------------------------------------------------- XML (expat, no DTD)


def _refuse_dtd(*_args: Any) -> None:
    raise Refused("The document contains an XML document type or entity declaration; refusing to parse it.")


def _refuse_namespace(*_args: Any) -> None:
    raise Refused("The document declares an XML namespace; refusing to parse it.")


def _qualified(name: str) -> str:
    uri, sep, local = name.rpartition("\x01")
    return f"{{{uri}}}{local}" if sep else name


def parse_xml(data: bytes, *, start: Optional[Callable[[str, dict[str, str]], None]] = None,
              end: Optional[Callable[[str], None]] = None, chars: Optional[Callable[[str], None]] = None,
              encoding: Optional[str] = None, refuse_namespaces: bool = False) -> None:
    """Stream XML events through expat. Any DOCTYPE or entity declaration (in any encoding) raises Refused.

    `encoding` overrides what the document declares (for text the caller already decoded, e.g. "UTF-8").
    `refuse_namespaces`: any namespace declaration raises Refused (and an undeclared prefix is already an
    error), so every element and attribute name is a plain local name.
    """

    parser = expat.ParserCreate(encoding=encoding, namespace_separator="\x01")
    parser.StartDoctypeDeclHandler = _refuse_dtd
    parser.EntityDeclHandler = _refuse_dtd
    parser.UnparsedEntityDeclHandler = _refuse_dtd
    parser.ExternalEntityRefHandler = lambda *a: _refuse_dtd()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    if refuse_namespaces:
        parser.StartNamespaceDeclHandler = _refuse_namespace
    parser.buffer_text = True
    if start is not None:
        parser.StartElementHandler = lambda name, attrs: start(_qualified(name), {_qualified(k): v for k, v in attrs.items()})
    if end is not None:
        parser.EndElementHandler = lambda name: end(_qualified(name))
    if chars is not None:
        parser.CharacterDataHandler = chars
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise Refused("A part of the document is not well-formed XML.") from exc


class _Collect:
    """Text inside elements named `tag` (by default all of it), joined."""

    def __init__(self, tag: str):
        self.tag, self.depth, self.buf = tag, 0, []

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if name == self.tag:
            self.depth += 1

    def end(self, name: str) -> None:
        if name == self.tag:
            self.depth -= 1

    def chars(self, text: str) -> None:
        if self.depth > 0:
            self.buf.append(text)


# --------------------------------------------------------------------------- detection


def _zip_directory_check(data: bytes) -> None:
    """Read the end-of-central-directory record before any directory object is built."""

    tail = data[-(65536 + 22):]
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        raise Refused("The file is a damaged zip container.")
    _sig, _disk, _cd_disk, disk_entries, total_entries, cd_size, cd_offset, _comment = struct.unpack("<IHHHHIIH", tail[at:at + 22])
    if 0xFFFF in (disk_entries, total_entries) or 0xFFFFFFFF in (cd_size, cd_offset) or b"PK\x06\x06" in tail:
        raise Refused("ZIP64 containers are not read.")
    if total_entries > ZIP_MAX_ENTRIES:
        raise Refused(f"The file has more than {ZIP_MAX_ENTRIES} entries; refusing to read it.")
    if cd_size > ZIP_MAX_DIRECTORY_BYTES:
        raise Refused("The zip directory is too large; refusing to read it.")
    eocd = len(data) - len(tail) + at
    # Python consults a ZIP64 locator only at exactly 20 bytes before this end record (zipfile._EndRecData64)
    # and then uses the ZIP64 directory instead; a long comment can push that locator outside `tail`.
    if eocd >= 20 and data[eocd - 20:eocd - 16] == b"PK\x06\x07":
        raise Refused("ZIP64 containers are not read.")
    # Python builds one object per directory record it finds in these bytes, whatever the end record
    # declares; count them the same way first (zipfile._EndRecData/_RealGetContents layout).
    if eocd - cd_size < 0:
        raise Refused("The zip directory is damaged; refusing to read it.")
    directory = data[eocd - cd_size:eocd]
    count = offset = 0
    while offset + 46 <= len(directory):
        if directory[offset:offset + 4] != b"PK\x01\x02":
            raise Refused("The zip directory is damaged; refusing to read it.")
        name_len, extra_len, comment_len = struct.unpack("<HHH", directory[offset + 28:offset + 34])
        offset += 46 + name_len + extra_len + comment_len
        count += 1
        if count > ZIP_MAX_ENTRIES:
            raise Refused(f"The file has more than {ZIP_MAX_ENTRIES} entries; refusing to read it.")


def detect_kind(data: bytes, name: str) -> str:
    """pdf | docx | xlsx | pptx | text | html | zip | ole | unknown — by content first, then extension."""

    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        try:
            _zip_directory_check(data)
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except (Refused, zipfile.BadZipFile, ValueError, OSError, struct.error):
            return "zip-refused" if extension(name) in {"docx", "xlsx", "pptx", "docm", "xlsm", "pptm"} else "zip"
        if "word/document.xml" in names:
            return "docx"
        if "xl/workbook.xml" in names:
            return "xlsx"
        if "ppt/presentation.xml" in names:
            return "pptx"
        return "zip"
    if data[:8] == _OLE_MAGIC:
        return "ole"
    ext = extension(name)
    if ext in HTML_EXTENSIONS:
        return "html"
    if ext in TEXT_EXTENSIONS:
        return "text"
    return "unknown"


# --------------------------------------------------------------------------- plain text


def decode_text(data: bytes) -> tuple[str, str]:
    """(text, encoding). Raises Refused for bytes that are not text."""

    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace"), "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace"), "utf-16"
    if b"\x00" in data[:65536]:
        raise Refused("The file contains binary data, not text.")
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError as exc:
        if exc.start >= len(data) - 4:  # a multi-byte character cut at the end of a prefix
            return data[: exc.start].decode("utf-8"), "utf-8"
    try:
        return data.decode("gb18030"), "gb18030"
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace"), "utf-8 (undecodable bytes replaced)"


def _looks_binary(text: str) -> bool:
    sample = text[:20000]
    if not sample:
        return False
    control = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\t\n\r\f")
    return control / len(sample) > 0.05


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1\s*>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])\s*>", "\n", text)
    text = re.sub(r"(?s)<[^>]*>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text)


def _extract_plain(data: bytes, kind: str) -> dict[str, Any]:
    notes: list[str] = []
    if len(data) > MAX_TEXT_INPUT_BYTES:
        data = data[:MAX_TEXT_INPUT_BYTES]
        notes.append(f"Only the first {MAX_TEXT_INPUT_BYTES} bytes of the file are read.")
    text, encoding = decode_text(data)
    if _looks_binary(text):
        raise Refused("The file contains binary data, not text.")
    if kind == "html":
        text = _strip_html(text)
        notes.append("HTML markup removed; scripts and links are not followed.")
    out = _Text(MAX_CHARS)
    out.add(text)
    return _ok(kind, out, notes, encoding=encoding)


# --------------------------------------------------------------------------- PDF


def _extract_pdf(data: bytes) -> dict[str, Any]:
    import logging

    import pypdf

    logging.getLogger("pypdf").setLevel(logging.ERROR)
    # Never call an external decoder; lower pypdf's own decompression limits.
    pypdf.overwrite_configuration(
        jbig2dec_binary=None,
        disable_legacy_handling=True,
        maximum_declared_stream_length=PDF_STREAM_MAX_BYTES,
        zlib_maximum_output_length=PDF_STREAM_MAX_BYTES,
        lzw_maximum_output_length=PDF_STREAM_MAX_BYTES,
        run_length_maximum_output_length=PDF_STREAM_MAX_BYTES,
        brotli_maximum_output_length=PDF_STREAM_MAX_BYTES,
        array_based_stream_maximum_output_length=PDF_STREAM_MAX_BYTES,
        image_maximum_buffer_size=PDF_STREAM_MAX_BYTES,
    )
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")
            except Exception:
                opened = 0
            if not opened:
                return _not_ok("pdf", "The PDF is password-protected; its text cannot be read.")
        total = len(reader.pages)
    except Exception as exc:
        return _not_ok("pdf", f"The PDF could not be opened ({type(exc).__name__}).")
    notes: list[str] = []
    out = _Text(MAX_CHARS)
    read = unreadable = 0
    had_text = False
    for index in range(min(total, PDF_MAX_PAGES)):
        try:
            page_text = (reader.pages[index].extract_text() or "").strip()
        except Exception:
            page_text = ""
            unreadable += 1
        read += 1
        had_text = had_text or bool(page_text)
        # Each page is cut to the remaining budget before it is kept; the page object is dropped.
        if not out.add(f"{'' if index == 0 else chr(10) * 2}--- page {index + 1} ---\n" + page_text[: out.room() + 1]):
            break
    if read < total:
        notes.append(f"Text of pages 1-{read} of {total}.")
    if unreadable:
        notes.append(f"{unreadable} page(s) could not be read.")
    if not had_text:
        notes.append("No text layer found (a scanned or image-only PDF); the pictures are not read.")
    return _ok("pdf", out, notes, pages=total, pages_read=read)


# --------------------------------------------------------------------------- Office Open XML


class _Zip:
    """A zip container checked against size, count and method limits; entries are read with a byte budget."""

    def __init__(self, data: bytes):
        _zip_directory_check(data)
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(data))
            infos = self.zf.infolist()
        except (zipfile.BadZipFile, ValueError, OSError) as exc:
            raise Refused("The file is a damaged zip container.") from exc
        if len(infos) > ZIP_MAX_ENTRIES:
            raise Refused(f"The file has more than {ZIP_MAX_ENTRIES} entries; refusing to read it.")
        if sum(i.file_size for i in infos) > ZIP_MAX_TOTAL_BYTES:
            raise Refused("The file expands to more than 256 MB; refusing to read it.")
        for info in infos:
            if info.flag_bits & 0x1:
                raise Refused("The document is encrypted; its text cannot be read.")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise Refused("The document uses an unsupported compression method; refusing to read it.")
            if info.file_size > 1024 * 1024 and info.file_size > ZIP_MAX_RATIO * max(1, info.compress_size):
                raise Refused("The file is compressed suspiciously well (a possible zip bomb); refusing to read it.")
        self.infos = {i.filename: i for i in infos}
        self.read_budget = ZIP_MAX_READ_BYTES

    def has(self, name: str) -> bool:
        return name in self.infos

    def read(self, name: str) -> bytes:
        info = self.infos.get(name)
        if info is None:
            raise Refused("A part of the document is missing.")
        if info.file_size > ZIP_MAX_ENTRY_BYTES:
            raise Refused(f"A part of the document is larger than {ZIP_MAX_ENTRY_BYTES // (1024 * 1024)} MB; refusing to read it.")
        chunks: list[bytes] = []
        total = 0
        with self.zf.open(info) as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                self.read_budget -= len(chunk)
                if total > ZIP_MAX_ENTRY_BYTES or self.read_budget < 0:
                    raise Refused("The document expands beyond the size limit; refusing to read it.")
                chunks.append(chunk)
        return b"".join(chunks)


def _rels(z: _Zip, rels_name: str, base_dir: str) -> dict[str, str]:
    """Relationship id -> entry name inside the container (external targets are dropped)."""

    if not z.has(rels_name):
        return {}
    out: dict[str, str] = {}

    def start(name: str, attrs: dict[str, str]) -> None:
        if name != f"{_NS_PKG_REL}Relationship" or str(attrs.get("TargetMode") or "").lower() == "external":
            return
        target = str(attrs.get("Target") or "")
        entry = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(base_dir, target))
        if z.has(entry):
            out[str(attrs.get("Id") or "")] = entry

    parse_xml(z.read(rels_name), start=start)
    return out


def _extract_docx(z: _Zip) -> dict[str, Any]:
    out = _Text(MAX_CHARS)
    state = {"in_t": False}

    def start(name: str, attrs: dict[str, str]) -> None:
        if name == f"{_NS_W}t":
            state["in_t"] = True
        elif name == f"{_NS_W}tab":
            out.add("\t")
        elif name in (f"{_NS_W}br", f"{_NS_W}cr"):
            out.add("\n")

    def end(name: str) -> None:
        if name == f"{_NS_W}t":
            state["in_t"] = False
        elif name == f"{_NS_W}p":
            out.add("\n")
        if out.full:
            raise _Full

    def chars(text: str) -> None:
        if state["in_t"] and not out.add(text):
            raise _Full

    try:
        parse_xml(z.read("word/document.xml"), start=start, end=end, chars=chars)
    except _Full:
        pass
    notes = ["Text of the document body; headers, footers, comments and embedded objects are not included."]
    result = _ok("docx", out, notes)
    result["text"] = re.sub(r"\n{3,}", "\n\n", result["text"])
    return result


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Za-z]{1,3}", ref or "")
    if not letters:
        return -1
    index = 0
    for ch in letters.group(0).upper():
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _shared_strings(z: _Zip, notes: list[str]) -> list[str]:
    strings: list[str] = []
    state = {"si": False, "t": 0, "buf": [], "len": 0, "total": 0, "clipped": False}

    def start(name: str, attrs: dict[str, str]) -> None:
        if name == f"{_NS_S}si":
            state.update(si=True, buf=[], len=0)
        elif name == f"{_NS_S}t" and state["si"]:
            state["t"] += 1

    def end(name: str) -> None:
        if name == f"{_NS_S}t" and state["si"]:
            state["t"] -= 1
        elif name == f"{_NS_S}si":
            value = "".join(state["buf"])
            state["si"] = False
            room = MAX_SHARED_STRINGS_TOTAL - state["total"]
            if room <= 0:
                state["clipped"] = True
                value = ""
            value = value[: min(MAX_SHARED_STRING_CHARS, max(0, room))]
            state["total"] += len(value)
            strings.append(value)

    def chars(text: str) -> None:
        # Each shared string is kept only up to its cap, while it is being read.
        if state["si"] and state["t"] > 0 and state["len"] < MAX_SHARED_STRING_CHARS:
            piece = text[: MAX_SHARED_STRING_CHARS - state["len"]]
            state["buf"].append(piece)
            state["len"] += len(piece)

    if z.has("xl/sharedStrings.xml"):
        parse_xml(z.read("xl/sharedStrings.xml"), start=start, end=end, chars=chars)
    if state["clipped"]:
        notes.append("Some repeated cell texts are left out (the workbook's shared text table is over the size limit).")
    return strings


def _extract_xlsx(z: _Zip) -> dict[str, Any]:
    notes = ["Cell values as stored (dates are spreadsheet serial numbers; formulas show their last saved result)."]
    shared = _shared_strings(z, notes)
    rels = _rels(z, "xl/_rels/workbook.xml.rels", "xl")
    sheets: list[tuple[str, str]] = []
    hidden_sheets = 0

    def workbook_start(name: str, attrs: dict[str, str]) -> None:
        nonlocal hidden_sheets
        if name != f"{_NS_S}sheet":
            return
        if str(attrs.get("state") or "visible").lower() != "visible":
            hidden_sheets += 1  # hidden / veryHidden sheets are not returned
            return
        target = rels.get(str(attrs.get(f"{_NS_R}id") or ""))
        if target:
            sheets.append((str(attrs.get("name") or "sheet"), target))

    parse_xml(z.read("xl/workbook.xml"), start=workbook_start)
    if hidden_sheets:
        notes.append(f"{hidden_sheets} hidden sheet(s) are not shown.")
    if len(sheets) > XLSX_MAX_SHEETS:
        notes.append(f"Only the first {XLSX_MAX_SHEETS} of {len(sheets)} sheets.")
    out = _Text(MAX_CHARS)
    hidden_rows = hidden_cols = 0
    for number, (sheet_name, target) in enumerate(sheets[:XLSX_MAX_SHEETS]):
        if not out.add(f"{'' if number == 0 else chr(10) * 2}## Sheet: {sheet_name}\n"):
            break
        st: dict[str, Any] = {"row_hidden": False, "rows": 0, "cell": None, "value": [], "in_v": False, "in_t": 0,
                              "line": [], "line_len": 0, "hidden_cols": set(), "clipped_rows": False}

        def start(name: str, attrs: dict[str, str]) -> None:
            nonlocal hidden_rows, hidden_cols
            if name == f"{_NS_S}col" and str(attrs.get("hidden") or "") in {"1", "true"}:
                try:
                    lo, hi = int(attrs.get("min") or 0), int(attrs.get("max") or 0)
                except ValueError:
                    lo = hi = 0
                for col in range(max(1, lo), min(hi, XLSX_MAX_COLUMNS) + 1):
                    st["hidden_cols"].add(col - 1)
                hidden_cols += max(0, min(hi, XLSX_MAX_COLUMNS) - max(1, lo) + 1)
            elif name == f"{_NS_S}row":
                st["row_hidden"] = str(attrs.get("hidden") or "") in {"1", "true"}
                if st["row_hidden"]:
                    hidden_rows += 1
                st.update(line=[], line_len=0)
            elif name == f"{_NS_S}c":
                st["cell"] = (_column_index(str(attrs.get("r") or "")), str(attrs.get("t") or ""))
                st["value"] = []
            elif name == f"{_NS_S}v":
                st["in_v"] = True
            elif name == f"{_NS_S}t" and st["cell"] is not None:
                st["in_t"] += 1

        def end(name: str) -> None:
            if name == f"{_NS_S}v":
                st["in_v"] = False
            elif name == f"{_NS_S}t" and st["cell"] is not None:
                st["in_t"] -= 1
            elif name == f"{_NS_S}c" and st["cell"] is not None:
                col, kind = st["cell"]
                st["cell"] = None
                if st["row_hidden"] or col < 0 or col >= XLSX_MAX_COLUMNS or col in st["hidden_cols"]:
                    return
                raw = "".join(st["value"])
                if kind == "s":
                    try:
                        value = shared[int(raw)]
                    except (ValueError, IndexError):
                        value = ""
                elif kind == "b":
                    value = "TRUE" if raw == "1" else "FALSE"
                else:
                    value = raw
                if value:
                    # The row is built under the budget too: a cell never adds more than what is left.
                    room = out.room() - st["line_len"]
                    if room <= 0:
                        flush_cut_row()
                        raise _Full
                    value = value.replace("\t", " ").replace("\n", " ⏎ ")[:room]
                    st["line"].append((col, value))
                    st["line_len"] += len(value) + 1
            elif name == f"{_NS_S}row":
                if st["line"] and not st["row_hidden"]:
                    cells = dict(st["line"])
                    width = max(cells) + 1
                    line = "\t".join(cells.get(i, "") for i in range(width) if i not in st["hidden_cols"])
                    st["rows"] += 1
                    if not out.add(line + "\n"):
                        raise _Full
                    if st["rows"] >= XLSX_MAX_ROWS:
                        st["clipped_rows"] = True
                        raise _Full
                st.update(line=[], line_len=0, row_hidden=False)

        def chars(text: str) -> None:
            if st["cell"] is not None and (st["in_v"] or st["in_t"] > 0):
                room = out.room() + 1 - sum(len(v) for v in st["value"])
                if room > 0:
                    st["value"].append(text[:room])

        def flush_cut_row() -> None:
            """Keep what the row had when the budget ran out, and mark the text as cut."""

            if st["line"] and not st["row_hidden"]:
                cells = dict(st["line"])
                out.add("\t".join(cells.get(i, "") for i in range(max(cells) + 1) if i not in st["hidden_cols"]))
            out.full = True

        try:
            parse_xml(z.read(target), start=start, end=end, chars=chars)
        except _Full:
            if st["clipped_rows"]:
                notes.append(f"Sheet {sheet_name!r}: only the first {XLSX_MAX_ROWS} non-empty rows.")
            if out.full:
                break
    if hidden_rows or hidden_cols:
        notes.append(f"Hidden rows ({hidden_rows}) and columns ({hidden_cols}) are not shown.")
    result = _ok("xlsx", out, notes, sheets=len(sheets))
    result["text"] = result["text"].rstrip()
    return result


def _extract_pptx(z: _Zip) -> dict[str, Any]:
    rels = _rels(z, "ppt/_rels/presentation.xml.rels", "ppt")
    ordered: list[str] = []

    def pres_start(name: str, attrs: dict[str, str]) -> None:
        if name == f"{_NS_P}sldId":
            target = rels.get(str(attrs.get(f"{_NS_R}id") or ""))
            if target and target not in ordered:
                ordered.append(target)

    parse_xml(z.read("ppt/presentation.xml"), start=pres_start)
    if not ordered:
        numbered = []
        for entry in z.infos:
            match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", entry)
            if match:
                numbered.append((int(match.group(1)), entry))
        ordered = [entry for _n, entry in sorted(numbered)]
    notes = ["Text on the slides; speaker notes, charts and pictures are not included."]
    if len(ordered) > PPTX_MAX_SLIDES:
        notes.append(f"Only the first {PPTX_MAX_SLIDES} of {len(ordered)} slides.")
    out = _Text(MAX_CHARS)
    for number, entry in enumerate(ordered[:PPTX_MAX_SLIDES], start=1):
        if not out.add(f"{'' if number == 1 else chr(10) * 2}--- slide {number} ---"):
            break
        state = {"in_t": 0, "line": [], "line_len": 0}

        def start(name: str, attrs: dict[str, str]) -> None:
            if name == f"{_NS_A}t":
                state["in_t"] += 1
            elif name == f"{_NS_A}p":
                state.update(line=[], line_len=0)

        def end(name: str) -> None:
            if name == f"{_NS_A}t":
                state["in_t"] -= 1
            elif name == f"{_NS_A}p":
                line = "".join(state["line"]).strip()
                if line and not out.add("\n" + line):
                    raise _Full

        def chars(text: str) -> None:
            if state["in_t"] > 0:
                room = out.room() - state["line_len"]
                if room > 0:
                    state["line"].append(text[:room])
                    state["line_len"] += min(len(text), room)

        try:
            parse_xml(z.read(entry), start=start, end=end, chars=chars)
        except _Full:
            break
    return _ok("pptx", out, notes, slides=len(ordered))


# --------------------------------------------------------------------------- entry points


def extract_text(data: bytes, name: str) -> dict[str, Any]:
    """Extract text in this process. Untrusted files go through `extract_in_worker`."""

    if len(data) > MAX_FILE_BYTES:
        return _not_ok("too_large", f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB; it is not read.")
    kind = detect_kind(data, name)
    try:
        if kind == "pdf":
            return _extract_pdf(data)
        if kind in {"docx", "xlsx", "pptx"}:
            z = _Zip(data)
            return {"docx": _extract_docx, "xlsx": _extract_xlsx, "pptx": _extract_pptx}[kind](z)
        if kind in {"text", "html"}:
            return _extract_plain(data, kind)
        if kind == "zip-refused":
            _Zip(data)  # raises the specific reason
    except Refused as exc:
        return _not_ok(kind, str(exc))
    ext = extension(name)
    if kind == "ole":
        return _not_ok("unsupported", f"This is an old binary Office file (.{ext or 'doc/xls/ppt'}); only {SUPPORTED_HINT} files can be read.")
    if kind in {"zip", "zip-refused"}:
        return _not_ok("unsupported", f"This is a zip archive{f' (.{ext})' if ext else ''}; archives are not opened. Only {SUPPORTED_HINT} files can be read.")
    return _not_ok("unsupported", f"Files of this type{f' (.{ext})' if ext else ''} cannot be read as text; only {SUPPORTED_HINT} files can be.")


# --------------------------------------------------------------------------- the worker process


def _limit_cpu(seconds: int) -> None:
    try:
        import resource

        _soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
        limit = seconds if hard == resource.RLIM_INFINITY else min(seconds, hard)
        resource.setrlimit(resource.RLIMIT_CPU, (limit, hard))
    except Exception:  # not available on this platform
        pass


def _clean_result(value: Any) -> dict[str, Any]:
    """Keep only the expected fields and types of a worker reply."""

    if not isinstance(value, dict):
        return _not_ok("error", "The file reader returned an invalid reply.")
    out: dict[str, Any] = {"ok": bool(value.get("ok") is True), "kind": str(value.get("kind") or "")[:20]}
    if out["ok"]:
        out["text"] = str(value.get("text") or "")[:MAX_CHARS]
        out["truncated"] = bool(value.get("truncated") is True)
        out["notes"] = [str(n)[:300] for n in (value.get("notes") or [])[:20] if isinstance(n, str)]
        for key in ("pages", "pages_read", "sheets", "slides"):
            if isinstance(value.get(key), int) and not isinstance(value.get(key), bool):
                out[key] = int(value[key])
        if isinstance(value.get("encoding"), str):
            out["encoding"] = value["encoding"][:40]
    else:
        out["message"] = str(value.get("message") or "The file could not be read.")[:500]
    return out


def worker_main() -> int:
    """Child entry: one header line (JSON) and the file bytes on stdin; one JSON reply on stdout."""

    _limit_cpu(WORKER_CPU_SECONDS)
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline(65536).decode("utf-8") or "{}")
    size = int(header.get("size") or 0)
    if not 0 <= size <= MAX_FILE_BYTES:
        result = _not_ok("error", "Invalid input size.")
    else:
        data = stdin.read(size)
        # Self-test hooks (the parent's tests): use memory, take time, or die, to check the parent's limits.
        selftest = header.get("selftest") if isinstance(header.get("selftest"), dict) else {}
        hog = [bytearray(1024 * 1024) for _ in range(min(int(selftest.get("allocate_mb") or 0), 8192))]
        if selftest.get("sleep_s"):
            time.sleep(min(float(selftest["sleep_s"]), 600))
        if selftest.get("exit"):
            os._exit(3)
        try:
            result = extract_text(data, str(header.get("name") or ""))
        except BaseException as exc:  # report, never hang the parent
            result = _not_ok("error", f"The file could not be read ({type(exc).__name__}).")
        del hog
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=True).encode("ascii"))
    sys.stdout.buffer.flush()
    return 0


def _package_parent() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _pypdf_parent() -> Optional[str]:
    import importlib.util

    spec = importlib.util.find_spec("pypdf")
    return os.path.dirname(os.path.dirname(spec.origin)) if spec and spec.origin else None


def _sandbox_profile(read_roots: list[str]) -> str:
    def lit(path: str) -> str:
        return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'

    system = ["/System", "/usr/lib", "/usr/share", "/private/var/db/dyld", "/opt/homebrew", "/usr/local", "/dev"]
    allowed = " ".join(f"(subpath {lit(p)})" for p in dict.fromkeys(system + read_roots) if p)
    return (
        "(version 1)(allow default)"
        "(deny network*)"
        "(deny file-write*)(allow file-write-data (literal \"/dev/null\"))"
        "(deny process-fork)"
        f"(deny file-read*)(allow file-read* (literal \"/\") {allowed})(allow file-read-metadata)"
    )


# PyInstaller (6.18.0, bootloader/src/pyi_main.c): a process started from the same executable with these
# three variables inherited is a "subprocess" of the running app: it reuses the app's already extracted
# directory (_PYI_APPLICATION_HOME_DIR) and runs Python in place - no extraction, no fork. Without them a
# one-file binary is a new top-level instance that must extract itself and fork, which the sandbox forbids.
FROZEN_LAUNCH_VARIABLES = ("_PYI_ARCHIVE_FILE", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"


class WorkerUnavailable(Exception):
    """The worker cannot be started safely here; the message is shown to the agent."""


def worker_command() -> tuple[list[str], dict[str, str]]:
    """The child's command line and its minimal environment (nothing else from the service's environment)."""

    env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}
    if getattr(sys, "frozen", False):
        # The first two are set by every PyInstaller main process; the third only by one-file builds.
        if not (os.environ.get("_PYI_ARCHIVE_FILE") and os.environ.get("_PYI_PARENT_PROCESS_LEVEL")):
            raise WorkerUnavailable("The packaged app's runtime information is missing, so files cannot be read safely here.")
        env.update({k: os.environ[k] for k in FROZEN_LAUNCH_VARIABLES if os.environ.get(k)})
        cmd = [sys.executable, WORKER_FLAG]
        meipass = str(getattr(sys, "_MEIPASS", "") or "")
        roots = [os.path.dirname(os.path.realpath(sys.executable))] + ([os.path.realpath(meipass)] if meipass else [])
    else:
        paths = [p for p in (_package_parent(), _pypdf_parent()) if p]
        code = (
            "import sys; sys.path[:0] = " + json.dumps(paths) + "; "
            "from wechat_decrypt_tool.agent_api.file_text import worker_main; raise SystemExit(worker_main())"
        )
        cmd = [sys.executable, "-I", "-B", "-c", code]
        roots = [os.path.realpath(sys.base_prefix), os.path.realpath(sys.prefix),
                 os.path.dirname(os.path.realpath(sys.executable))] + [os.path.realpath(p) for p in paths]
    if sys.platform == "darwin":
        if not os.path.exists(SANDBOX_EXEC):
            raise WorkerUnavailable("macOS sandbox-exec is not available, so files are not parsed (no unsandboxed fallback).")
        cmd = [SANDBOX_EXEC, "-p", _sandbox_profile([r for r in roots if r])] + cmd
    return cmd, env


def _rss(pid: int) -> Optional[int]:
    """Resident memory of the child, or None when it cannot be measured (treated as over the limit)."""

    try:
        import psutil

        return int(psutil.Process(pid).memory_info().rss)
    except Exception:
        return None


def extract_in_worker(data: bytes, name: str, *, deadline: Optional[float] = None,
                      memory_limit: Optional[int] = None, selftest: Optional[dict[str, Any]] = None,
                      cancel: Optional[threading.Event] = None) -> dict[str, Any]:
    """Run `extract_text` in a sandboxed child; kill it at the deadline, the memory ceiling or on `cancel`. Blocking."""

    if len(data) > MAX_FILE_BYTES:
        return _not_ok("too_large", f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB; it is not read.")
    deadline = deadline if deadline is not None else time.monotonic() + WORKER_TIMEOUT_SECONDS
    limit = memory_limit or WORKER_MEMORY_BYTES
    try:
        import psutil  # noqa: F401  (the memory ceiling needs it; no ceiling, no parse)

        cmd, env = worker_command()
    except ImportError:
        return _not_ok("error", "The memory monitor (psutil) is not available, so files are not parsed.")
    except WorkerUnavailable as exc:
        return _not_ok("error", str(exc))
    header = json.dumps({"name": str(name or "")[:255], "size": len(data), "selftest": selftest or {}}).encode() + b"\n"
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, close_fds=True, start_new_session=True, cwd="/")
    except OSError as exc:
        return _not_ok("error", f"The file reader could not start ({type(exc).__name__}).")

    def feed() -> None:
        try:
            proc.stdin.write(header)
            proc.stdin.write(data)
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    writer = threading.Thread(target=feed, name="file-text-feed", daemon=True)
    writer.start()
    reply = bytearray()
    outcome: Optional[dict[str, Any]] = None
    try:
        import selectors

        os.set_blocking(proc.stdout.fileno(), False)
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if cancel is not None and cancel.is_set():
                    outcome = _not_ok("error", "Reading the file was cancelled.")
                    break
                if time.monotonic() >= deadline:
                    outcome = _not_ok("error", f"Reading the file took longer than {int(WORKER_TIMEOUT_SECONDS)} seconds; stopped.")
                    break
                if proc.returncode is None:  # once reaped, its pid may belong to someone else
                    rss = _rss(proc.pid)
                    if rss is None and proc.poll() is None:
                        outcome = _not_ok("error", "The file reader's memory could not be measured; stopped.")
                        break
                    if rss is not None and rss > limit:
                        outcome = _not_ok("error", "Reading the file needed too much memory; stopped.")
                        break
                if not sel.select(timeout=WORKER_POLL_SECONDS):
                    continue
                try:
                    chunk = os.read(proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    break
                reply += chunk
                if len(reply) > MAX_REPLY_BYTES:
                    outcome = _not_ok("error", "The file reader's reply was too large; stopped.")
                    break
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for stream in (proc.stdout,):
            try:
                stream.close()
            except OSError:
                pass
        writer.join(timeout=5)
    if outcome is not None:
        return outcome
    if not reply:
        return _not_ok("error", "The file reader stopped unexpectedly (the file may be malformed or too complex).")
    try:
        return _clean_result(json.loads(bytes(reply).decode("ascii")))
    except (UnicodeDecodeError, ValueError):
        return _not_ok("error", "The file reader returned an invalid reply.")


# Results by file identity (device, inode, size, mtime, md5), so paging with `offset`
# does not parse the same file again.
_CACHE: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
_CACHE_SIZE = 8
_CACHE_LOCK = threading.Lock()


def extract_cached(key: tuple, data: bytes, name: str, *, deadline: Optional[float] = None,
                   cancel: Optional[threading.Event] = None) -> dict[str, Any]:
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    result = extract_in_worker(data, name, deadline=deadline, cancel=cancel)
    if result.get("ok"):
        with _CACHE_LOCK:
            _CACHE[key] = result
            while len(_CACHE) > _CACHE_SIZE:
                _CACHE.popitem(last=False)
    return result
