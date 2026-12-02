"""Text of document files from chats and Favorites, for agent tools (fork).

Only formats whose text can be read reliably are handled: plain-text files
(by extension), PDF (pypdf), Word `.docx`, Excel `.xlsx` and PowerPoint
`.pptx`. Anything else gets a clear "not supported" result.

Untrusted bytes are parsed in a short-lived child process
(`extract_in_worker`) with a wall-clock timeout and a CPU-time limit, so a
crafted document can neither hang nor crash the backend. Nothing in a file is
executed or followed: no macros, scripts, links, embedded files or external
programs (pypdf's `jbig2dec` hook is switched off). XML that declares a DTD is
refused, so no entity is ever expanded. Zip containers are checked for entry
count, declared total size, per-entry size and compression ratio before any
entry is read, and every read is capped again while decompressing.

This module imports only the standard library at module level: the worker
process imports it first, and pypdf is loaded only for a PDF.
"""

from __future__ import annotations

import codecs
import html
import io
import multiprocessing
import posixpath
import re
import threading
import time
import zipfile
from collections import OrderedDict
from typing import Any, Callable, Optional
from xml.etree import ElementTree as ET

MAX_FILE_BYTES = 30 * 1024 * 1024      # larger files are not read at all
MAX_TEXT_INPUT_BYTES = 8 * 1024 * 1024  # plain-text files: only this prefix is decoded
MAX_CHARS = 500_000                     # extracted characters kept; the tool pages through them
PDF_MAX_PAGES = 200
PDF_STREAM_MAX_BYTES = 32 * 1024 * 1024
ZIP_MAX_ENTRIES = 5_000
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
MAX_PARALLEL_WORKERS = 2

TEXT_EXTENSIONS = frozenset(
    """
    txt text md markdown csv tsv json jsonl ndjson log xml yaml yml ini cfg conf toml srt vtt lrc
    py js mjs cjs ts tsx jsx java kt c h cc cpp hpp cs go rs rb php swift sh bash zsh sql css scss
    tex bib properties
    """.split()
)
HTML_EXTENSIONS = frozenset({"html", "htm", "xhtml"})
SUPPORTED_HINT = "plain text, PDF, Word (.docx), Excel (.xlsx) and PowerPoint (.pptx)"

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_DTD_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_NS_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class Refused(Exception):
    """The file is refused (unsafe or over a limit); the message is shown to the agent."""


def _ok(kind: str, text: str, notes: list[str], **extra: Any) -> dict[str, Any]:
    text = text.strip()
    truncated = len(text) > MAX_CHARS
    if truncated:
        text = text[:MAX_CHARS]
        notes = notes + [f"Only the first {MAX_CHARS} characters of the text are kept."]
    return {"ok": True, "kind": kind, "text": text, "truncated": truncated, "notes": notes, **extra}


def _not_ok(kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "kind": kind, "message": message}


def extension(name: str) -> str:
    base = str(name or "").strip().rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


# --------------------------------------------------------------------------- detection


def detect_kind(data: bytes, name: str) -> str:
    """pdf | docx | xlsx | pptx | text | html | zip | ole | unknown — by content first, then extension."""

    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())  # the central directory only; bounded by MAX_FILE_BYTES
        except (zipfile.BadZipFile, ValueError, OSError):
            return "zip"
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
    return _ok(kind, text, notes, encoding=encoding)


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
    parts: list[str] = []
    size = 0
    read = 0
    unreadable = 0
    for index in range(min(total, PDF_MAX_PAGES)):
        try:
            page_text = reader.pages[index].extract_text() or ""
        except Exception:
            page_text = ""
            unreadable += 1
        read += 1
        parts.append(f"--- page {index + 1} ---\n{page_text.strip()}")
        size += len(page_text)
        if size > MAX_CHARS:
            break
    if read < total:
        notes.append(f"Text of pages 1-{read} of {total}.")
    if unreadable:
        notes.append(f"{unreadable} page(s) could not be read.")
    if not "".join(p.split("\n", 1)[-1] for p in parts).strip():
        notes.append("No text layer found (a scanned or image-only PDF); the pictures are not read.")
    return _ok("pdf", "\n\n".join(parts), notes, pages=total, pages_read=read)


# --------------------------------------------------------------------------- Office Open XML


class _Zip:
    """A zip container checked against size and count limits; entries are read with a byte budget."""

    def __init__(self, data: bytes):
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
            if info.file_size > 1024 * 1024 and info.file_size > ZIP_MAX_RATIO * max(1, info.compress_size):
                raise Refused("The file is compressed suspiciously well (a possible zip bomb); refusing to read it.")
        self.infos = {i.filename: i for i in infos}
        self.read_budget = ZIP_MAX_READ_BYTES

    def has(self, name: str) -> bool:
        return name in self.infos

    def read(self, name: str) -> bytes:
        info = self.infos.get(name)
        if info is None:
            raise KeyError(name)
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

    def xml(self, name: str) -> ET.Element:
        return parse_xml(self.read(name))

    def iter_xml(self, name: str):
        data = self.read(name)
        if _DTD_RE.search(data):
            raise Refused("The document contains an XML document type declaration; refusing to parse it.")
        return ET.iterparse(io.BytesIO(data), events=("end",))


def parse_xml(data: bytes) -> ET.Element:
    """Parse XML without any DTD: a declaration (and so any entity) is refused outright."""

    if _DTD_RE.search(data):
        raise Refused("The document contains an XML document type declaration; refusing to parse it.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise Refused("A part of the document is not well-formed XML.") from exc


def _rels(z: _Zip, rels_name: str, base_dir: str) -> dict[str, str]:
    """Relationship id -> entry name inside the container (targets outside it are dropped)."""

    if not z.has(rels_name):
        return {}
    out: dict[str, str] = {}
    for rel in z.xml(rels_name).iter(f"{_NS_PKG_REL}Relationship"):
        if str(rel.get("TargetMode") or "").lower() == "external":
            continue
        target = str(rel.get("Target") or "")
        name = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(base_dir, target))
        if z.has(name):
            out[str(rel.get("Id") or "")] = name
    return out


def _extract_docx(z: _Zip) -> dict[str, Any]:
    lines: list[str] = []
    current: list[str] = []
    size = 0
    for _event, el in z.iter_xml("word/document.xml"):
        tag = el.tag
        if tag == f"{_NS_W}t":
            current.append(el.text or "")
        elif tag == f"{_NS_W}tab":
            current.append("\t")
        elif tag in (f"{_NS_W}br", f"{_NS_W}cr"):
            current.append("\n")
        elif tag == f"{_NS_W}p":
            line = "".join(current)
            lines.append(line)
            size += len(line) + 1
            current = []
            el.clear()
            if size > MAX_CHARS:
                break
    text = "\n".join(lines)
    notes = ["Text of the document body; headers, footers, comments and embedded objects are not included."]
    return _ok("docx", re.sub(r"\n{3,}", "\n\n", text), notes)


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Za-z]+", ref or "")
    if not letters:
        return -1
    index = 0
    for ch in letters.group(0).upper():
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _extract_xlsx(z: _Zip) -> dict[str, Any]:
    shared: list[str] = []
    if z.has("xl/sharedStrings.xml"):
        for _event, el in z.iter_xml("xl/sharedStrings.xml"):
            if el.tag == f"{_NS_S}si":
                shared.append("".join(t.text or "" for t in el.iter(f"{_NS_S}t")))
                el.clear()
    rels = _rels(z, "xl/_rels/workbook.xml.rels", "xl")
    sheets = []
    for sheet in z.xml("xl/workbook.xml").iter(f"{_NS_S}sheet"):
        target = rels.get(str(sheet.get(f"{_NS_R}id") or ""))
        if target:
            sheets.append((str(sheet.get("name") or "sheet"), target))
    notes = ["Cell values as stored (dates are spreadsheet serial numbers; formulas show their last saved result)."]
    if len(sheets) > XLSX_MAX_SHEETS:
        notes.append(f"Only the first {XLSX_MAX_SHEETS} of {len(sheets)} sheets.")
    parts: list[str] = []
    size = 0
    for name, target in sheets[:XLSX_MAX_SHEETS]:
        rows: list[str] = []
        clipped_rows = clipped_cols = False
        row_cells: dict[int, str] = {}
        for _event, el in z.iter_xml(target):
            tag = el.tag
            if tag == f"{_NS_S}c":
                col = _column_index(str(el.get("r") or ""))
                if col < 0:
                    col = len(row_cells)
                kind = str(el.get("t") or "")
                value_el = el.find(f"{_NS_S}v")
                raw = value_el.text if value_el is not None and value_el.text is not None else ""
                if kind == "s":
                    try:
                        value = shared[int(raw)]
                    except (ValueError, IndexError):
                        value = ""
                elif kind == "inlineStr":
                    value = "".join(t.text or "" for t in el.iter(f"{_NS_S}t"))
                elif kind == "b":
                    value = "TRUE" if raw == "1" else "FALSE"
                else:
                    value = raw
                if col >= XLSX_MAX_COLUMNS:
                    clipped_cols = True
                elif value != "":
                    row_cells[col] = value.replace("\t", " ").replace("\n", " ⏎ ")
                el.clear()
            elif tag == f"{_NS_S}row":
                if row_cells:
                    width = max(row_cells) + 1
                    line = "\t".join(row_cells.get(i, "") for i in range(width))
                    rows.append(line)
                    size += len(line) + 1
                row_cells = {}
                el.clear()
                if len(rows) >= XLSX_MAX_ROWS or size > MAX_CHARS:
                    clipped_rows = True
                    break
        header = f"## Sheet: {name}"
        if clipped_rows:
            header += f" (first {len(rows)} non-empty rows)"
        if clipped_cols:
            header += f" (columns after {XLSX_MAX_COLUMNS} left out)"
        parts.append(header + "\n" + ("\n".join(rows) if rows else "(empty)"))
        if size > MAX_CHARS:
            break
    return _ok("xlsx", "\n\n".join(parts), notes, sheets=len(sheets))


def _extract_pptx(z: _Zip) -> dict[str, Any]:
    rels = _rels(z, "ppt/_rels/presentation.xml.rels", "ppt")
    ordered: list[str] = []
    for sld in z.xml("ppt/presentation.xml").iter(f"{_NS_P}sldId"):
        target = rels.get(str(sld.get(f"{_NS_R}id") or ""))
        if target and target not in ordered:
            ordered.append(target)
    if not ordered:
        numbered = []
        for name in z.infos:
            match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
            if match:
                numbered.append((int(match.group(1)), name))
        ordered = [name for _n, name in sorted(numbered)]
    notes = ["Text on the slides; speaker notes, charts and pictures are not included."]
    if len(ordered) > PPTX_MAX_SLIDES:
        notes.append(f"Only the first {PPTX_MAX_SLIDES} of {len(ordered)} slides.")
    parts: list[str] = []
    size = 0
    for number, name in enumerate(ordered[:PPTX_MAX_SLIDES], start=1):
        paragraphs = []
        for para in z.xml(name).iter(f"{_NS_A}p"):
            line = "".join(t.text or "" for t in para.iter(f"{_NS_A}t")).strip()
            if line:
                paragraphs.append(line)
        block = f"--- slide {number} ---\n" + "\n".join(paragraphs)
        parts.append(block)
        size += len(block)
        if size > MAX_CHARS:
            break
    return _ok("pptx", "\n\n".join(parts), notes, slides=len(ordered))


# --------------------------------------------------------------------------- entry points


def extract_text(data: bytes, name: str) -> dict[str, Any]:
    """Extract text in this process. Prefer `extract_in_worker` for untrusted files."""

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
    except Refused as exc:
        return _not_ok(kind, str(exc))
    ext = extension(name)
    if kind == "ole":
        return _not_ok("unsupported", f"This is an old binary Office file (.{ext or 'doc/xls/ppt'}); only {SUPPORTED_HINT} files can be read.")
    if kind == "zip":
        return _not_ok("unsupported", f"This is a zip archive{f' (.{ext})' if ext else ''}; archives are not opened. Only {SUPPORTED_HINT} files can be read.")
    return _not_ok("unsupported", f"Files of this type{f' (.{ext})' if ext else ''} cannot be read as text; only {SUPPORTED_HINT} files can be.")


def _limit_cpu(seconds: int) -> None:
    try:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
        limit = seconds if hard == resource.RLIM_INFINITY else min(seconds, hard)
        resource.setrlimit(resource.RLIMIT_CPU, (limit, hard))
    except Exception:  # not available on this platform
        pass


def _worker(connection: Any, data: bytes, name: str) -> None:
    try:
        _limit_cpu(WORKER_CPU_SECONDS)
        result = extract_text(data, name)
    except BaseException as exc:  # report, never hang the parent
        result = _not_ok("error", f"The file could not be read ({type(exc).__name__}).")
    try:
        connection.send(result)
    finally:
        connection.close()


_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL_WORKERS)


def extract_in_worker(
    data: bytes,
    name: str,
    *,
    timeout: float = WORKER_TIMEOUT_SECONDS,
    target: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Run `extract_text` in a spawned child process; kill it after `timeout` seconds. Blocking."""

    if len(data) > MAX_FILE_BYTES:
        return _not_ok("too_large", f"The file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB; it is not read.")
    with _SLOTS:
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=False)
        process = context.Process(target=target or _worker, args=(child, data, name), daemon=True)
        try:
            process.start()
            child.close()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if parent.poll(0.1) or not process.is_alive():
                    if process.is_alive() or parent.poll(0.2):
                        return parent.recv()
                    raise EOFError
            return _not_ok("error", f"Reading the file took longer than {int(timeout)} seconds; stopped.")
        except EOFError:
            return _not_ok("error", "The file reader stopped unexpectedly (the file may be malformed or too complex).")
        except OSError as exc:
            return _not_ok("error", f"The file reader failed ({type(exc).__name__}).")
        finally:
            parent.close()
            child.close()
            if process.pid is not None:
                if process.is_alive():
                    process.kill()
                process.join(timeout=5)
                process.close()


# Results by file identity (device, inode, size, mtime), so paging with `offset`
# does not parse the same file again.
_CACHE: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
_CACHE_SIZE = 8
_CACHE_LOCK = threading.Lock()


def extract_cached(key: tuple, data: bytes, name: str) -> dict[str, Any]:
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    result = extract_in_worker(data, name)
    if result.get("ok"):
        with _CACHE_LOCK:
            _CACHE[key] = result
            while len(_CACHE) > _CACHE_SIZE:
                _CACHE.popitem(last=False)
    return result
