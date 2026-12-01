"""Fork: what an interrupted SQLCipher write leaves behind (synthetic data only).

Context: the local write-back experiment (tools/fork/experiments/local-write/).
These tests drive the real sqlcipher CLI against encrypted databases made by
the synthetic SQLCipher builder in test_standalone_sync.py, interrupt it at
chosen points, and require that both sqlcipher (after its own recovery) and
the fork's pure-Python reader (standalone_sync.sqlcipher: committed WAL frames
only, strict HMAC) see either the old database or the new one, never a mix.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from test_standalone_sync import (
    KEY_HEX,
    SALT,
    EncryptedDb,
    _message_db,
    _message_statements,
    _msg_table,
    _plain_db,
    _rows,
    _wal,
    FRIEND,
)
from wechat_decrypt_tool.sqlite_wal import _checksum
from wechat_decrypt_tool.standalone_sync.sqlcipher import (
    EffectiveImage,
    KeyCache,
    decrypt_page,
    patch_plain_header,
    read_committed_wal,
)
from wechat_decrypt_tool.wechat_decrypt import PAGE_SIZE

SQLCIPHER = Path(os.environ.get("LWEXP_SQLCIPHER", "/opt/homebrew/bin/sqlcipher"))
pytestmark = pytest.mark.skipif(not SQLCIPHER.is_file(), reason="sqlcipher CLI not installed")

TABLE = _msg_table(FRIEND)
# The builder uses KEY directly as the AES key: SQLCipher's raw-key syntax with the salt appended.
KEY_SQL = f"PRAGMA key = \"x'{KEY_HEX}{SALT.hex()}'\";"
BASE_ROWS = 50
EDITED_ID = 7
EDITED_TEXT = "edited in place"
FRAME = 24 + PAGE_SIZE


def _transaction(count: int) -> list[str]:
    return [
        f"UPDATE \"{TABLE}\" SET message_content = '{EDITED_TEXT}' WHERE local_id = {EDITED_ID};",
        f"WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < {count}) "
        f'INSERT INTO "{TABLE}"(server_id, local_type, sort_seq, real_sender_id, create_time, status, message_content) '
        "SELECT 50000 + i, 1, 1800000000000 + i, 1, 1800000000 + i, 2, "
        "'tx row ' || i || ' ' || replace(hex(zeroblob(150)), '0', 'y') FROM n;",
    ]


def _expected_new(old: list[tuple], count: int) -> list[tuple]:
    rows = [(i, EDITED_TEXT if i == EDITED_ID else text) for i, text in old]
    last = max(i for i, _ in old)
    return rows + [(last + i, f"tx row {i} " + "y" * 300) for i in range(1, count + 1)]


# -- engine --------------------------------------------------------------------------
def _argv(db: Path) -> list[str]:
    return [str(SQLCIPHER), "-batch", "-bail", "-init", "/dev/null", str(db)]


def _sqlcipher(db: Path, *statements: str) -> list[str]:
    script = ".output /dev/null\n" + KEY_SQL + "\n.output\n" + "\n".join(statements) + "\n"
    proc = subprocess.run(_argv(db), input=script, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0 and not proc.stderr.strip(), proc.stderr
    return proc.stdout.splitlines()


class _Session:
    """sqlcipher fed line by line, so it can be SIGKILLed at a known point."""

    def __init__(self, db: Path) -> None:
        self.proc = subprocess.Popen(
            _argv(db), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
        )
        self.send(".output /dev/null", KEY_SQL, ".output")
        self.marker = db.parent / f".marker-{uuid.uuid4().hex}"

    def send(self, *lines: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write("\n".join(lines) + "\n")
        self.proc.stdin.flush()

    def reach(self) -> None:
        """Return once every statement sent so far has run."""

        self.send(f".system touch '{self.marker}'")
        deadline = time.monotonic() + 60
        while not self.marker.exists():
            assert self.proc.poll() is None, self.proc.stderr.read() if self.proc.stderr else ""
            assert time.monotonic() < deadline, "sqlcipher did not reach the marker"
            time.sleep(0.005)
        self.marker.unlink()

    def kill(self) -> None:
        self.proc.kill()  # SIGKILL: no rollback, no checkpoint, no close
        self.proc.wait(timeout=30)
        for stream in (self.proc.stdin, self.proc.stderr):
            try:
                stream.close() if stream else None
            except BrokenPipeError:
                pass


# -- readers ---------------------------------------------------------------------------
def _python_rows(db: Path, scratch: Path) -> list[tuple]:
    """The chat table as the fork's pure-Python reader sees db + committed WAL (strict HMAC)."""

    main = db.read_bytes()
    wal_path = Path(str(db) + "-wal")
    wal = wal_path.read_bytes() if wal_path.exists() else b""
    image = EffectiveImage(main, wal, read_committed_wal(wal))
    keys = KeyCache(KEY_HEX).resolve(image.page(1))
    plain = scratch / f"plain-{uuid.uuid4().hex}.db"
    with open(plain, "wb") as stream:
        for pgno in range(1, image.page_count + 1):
            page, ok = decrypt_page(keys, image.page(pgno), pgno)
            assert ok, f"HMAC failed on page {pgno}"
            stream.write(patch_plain_header(page, image.page_count) if pgno == 1 else page)
    assert _rows(plain, "PRAGMA integrity_check") == [("ok",)]
    return _rows(plain, f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id')


def _engine_rows(db: Path) -> list[tuple]:
    """Open with sqlcipher (runs its WAL recovery), read, check, close (checkpoints)."""

    lines = _sqlcipher(
        db,
        "PRAGMA cipher_integrity_check;",
        ".print @@",
        "PRAGMA integrity_check;",
        ".print @@",
        f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id;',
    )
    first = lines.index("@@")
    second = lines.index("@@", first + 1)
    assert lines[:first] == [], "cipher_integrity_check reported problems"
    assert lines[first + 1 : second] == ["ok"]
    out = []
    for line in lines[second + 1 :]:
        local_id, text = line.split("|", 1)
        out.append((int(local_id), text))
    return out


def _wal_frames(db: Path) -> tuple[int, int]:
    """(frames in the WAL's valid checksum chain, of which commit frames)."""

    path = Path(str(db) + "-wal")
    wal = path.read_bytes() if path.exists() else b""
    if len(wal) < 32:
        return 0, 0
    magic = struct.unpack(">I", wal[:4])[0]
    endian = "<" if magic == 0x377F0682 else ">"
    state = _checksum(wal[:24], endian)
    if state != struct.unpack(">II", wal[24:32]):
        return 0, 0
    valid = commits = 0
    for offset in range(32, len(wal) - FRAME + 1, FRAME):
        header = wal[offset : offset + 24]
        if header[8:16] != wal[16:24]:
            break
        state = _checksum(wal[offset + 24 : offset + FRAME], endian, _checksum(header[:8], endian, state))
        if state != struct.unpack(">II", header[16:24]):
            break
        valid += 1
        commits += 1 if struct.unpack(">I", header[4:8])[0] else 0
    return valid, commits


def _copy(src_db: Path, dest_dir: Path, *, wal: bytes | None = None) -> Path:
    dest_dir.mkdir(parents=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(src_db) + suffix)
        if src.exists():
            shutil.copyfile(src, dest_dir / (src_db.name + suffix))
    db = dest_dir / src_db.name
    if wal is not None:
        Path(str(db) + "-wal").write_bytes(wal)
    return db


def _state(db: Path, scratch: Path, old: list[tuple], new: list[tuple]) -> str:
    """"old" or "new": what both readers see in a (crash) state; anything else fails.

    Pure Python reads the state as left behind; sqlcipher reads a second copy
    (running its own WAL recovery, then checkpointing on close); pure Python
    then reads that recovered copy again. All three must agree.
    """

    py_rows = _python_rows(_copy(db, scratch / f"py-{uuid.uuid4().hex}"), scratch)
    assert py_rows in (old, new), "pure-Python reader saw a mixed state"
    engine_view = _copy(db, scratch / f"engine-{uuid.uuid4().hex}")
    assert _engine_rows(engine_view) == py_rows, "sqlcipher and the pure-Python reader disagree"
    assert _python_rows(engine_view, scratch) == py_rows, "state changed across the engine's recovery"
    return "old" if py_rows == old else "new"


@pytest.fixture
def base(tmp_path: Path):
    plain = tmp_path / "plain" / "message_0.db"
    plain.parent.mkdir()
    _message_db(plain, BASE_ROWS)
    enc = EncryptedDb(plain)
    db = tmp_path / "live" / "message_0.db"
    enc.write_main(db)
    old = _rows(plain, f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id')
    return db, plain, enc, old


# -- tests -------------------------------------------------------------------------------
def test_sqlcipher_opens_the_synthetic_builder_with_its_raw_key(base) -> None:
    db, _plain, _enc, old = base
    assert _engine_rows(db) == old  # also: cipher_integrity_check empty, integrity_check ok
    assert len(old) == BASE_ROWS


def test_committed_wal_not_checkpointed_is_seen_and_checkpointed_whole(base, tmp_path: Path) -> None:
    db, plain, enc, old = base
    before = {p: v[1] for p, v in enc.pages.items()}
    _plain_db(plain, _message_statements(BASE_ROWS, 40))
    new_pages = enc.encrypted_pages()
    frames = [(p, new_pages[p], 0) for p in sorted(new_pages) if new_pages[p] != before.get(p)]
    frames[-1] = (frames[-1][0], frames[-1][1], max(new_pages))
    Path(str(db) + "-wal").write_bytes(_wal(frames))
    new = _rows(plain, f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id')

    assert _state(db, tmp_path / "a", old, new) == "new"
    engine_copy = _copy(db, tmp_path / "a2")
    _engine_rows(engine_copy)
    assert not Path(str(engine_copy) + "-wal").exists()  # last close checkpointed and removed the WAL
    assert _python_rows(engine_copy, tmp_path) == new  # now from the main file alone


def test_uncommitted_tail_frames_after_a_commit_are_ignored_by_both_readers(base, tmp_path: Path) -> None:
    db, plain, enc, old = base
    committed_pages = {p: v[1] for p, v in enc.pages.items()}
    _plain_db(plain, _message_statements(BASE_ROWS, 40))
    mid_pages = enc.encrypted_pages()
    mid = _rows(plain, f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id')
    frames = [(p, mid_pages[p], 0) for p in sorted(mid_pages) if mid_pages[p] != committed_pages.get(p)]
    frames[-1] = (frames[-1][0], frames[-1][1], max(mid_pages))
    # A legitimate next transaction whose commit frame never made it to disk.
    _plain_db(plain, _message_statements(BASE_ROWS + 40, 5))
    tail_pages = enc.encrypted_pages()
    tail = [(p, tail_pages[p], 0) for p in sorted(tail_pages) if tail_pages[p] != mid_pages.get(p)]
    assert tail

    Path(str(db) + "-wal").write_bytes(_wal(frames + tail))
    assert _wal_frames(db) == (len(frames) + len(tail), 1)  # the tail continues the checksum chain
    assert _state(db, tmp_path / "b", old, mid) == "new"

    # Control: the same tail with a commit flag would have been applied.
    tail[-1] = (tail[-1][0], tail[-1][1], max(tail_pages))
    full = _rows(plain, f'SELECT local_id, message_content FROM "{TABLE}" ORDER BY local_id')
    committed_tail = _copy(db, tmp_path / "b-control", wal=_wal(frames + tail))
    assert _state(committed_tail, tmp_path / "b2", old, full) == "new"


def test_kill_before_commit_leaves_the_old_database(base, tmp_path: Path) -> None:
    db, _plain, _enc, old = base
    session = _Session(db)
    session.send("BEGIN IMMEDIATE;", *_transaction(3))
    session.reach()
    session.kill()
    assert _wal_frames(db)[1] == 0
    assert _state(db, tmp_path / "c1", old, _expected_new(old, 3)) == "old"


def test_kill_after_a_spill_leaves_uncommitted_frames_that_both_readers_ignore(base, tmp_path: Path) -> None:
    db, _plain, _enc, old = base
    session = _Session(db)
    session.send("PRAGMA cache_size = 10;", "BEGIN IMMEDIATE;", *_transaction(3000))
    session.reach()
    session.kill()
    frames, commits = _wal_frames(db)
    assert frames > 0 and commits == 0, "the transaction should have spilled uncommitted frames into the WAL"
    assert read_committed_wal(Path(str(db) + "-wal").read_bytes()).committed_frames == 0
    assert _state(db, tmp_path / "c2", old, _expected_new(old, 3000)) == "old"


def test_torn_commit_is_old_until_the_commit_frame_is_whole(base, tmp_path: Path) -> None:
    """A real spilled commit, its WAL cut at frame boundaries and inside frames."""

    db, _plain, _enc, old = base
    new = _expected_new(old, 3000)
    session = _Session(db)
    session.send("PRAGMA cache_size = 10;", "BEGIN IMMEDIATE;", *_transaction(3000), "COMMIT;")
    session.reach()
    session.kill()  # committed, never checkpointed
    wal = Path(str(db) + "-wal").read_bytes()
    frames, commits = _wal_frames(db)
    assert commits == 1 and frames > 10
    assert len(wal) >= 32 + frames * FRAME

    full = 32 + frames * FRAME
    cuts = sorted({32, 32 + FRAME, 32 + (frames // 2) * FRAME, full - FRAME, full - FRAME + 24 + PAGE_SIZE // 2,
                   full - 1, full})
    outcomes = {}
    for cut in cuts:
        cut_db = _copy(db, tmp_path / f"cut-{cut}", wal=wal[:cut])
        outcomes[cut] = _state(cut_db, tmp_path / f"cut-{cut}-r", old, new)
    assert outcomes == {cut: ("new" if cut == full else "old") for cut in cuts}

    # One flipped byte in the commit frame's page (a torn sector) also leaves the old database.
    torn = bytearray(wal[:full])
    torn[full - 100] ^= 0xFF
    torn_db = _copy(db, tmp_path / "torn", wal=bytes(torn))
    assert _state(torn_db, tmp_path / "torn-r", old, new) == "old"


@pytest.mark.parametrize("delay", [0.0, 0.001, 0.005, 0.02])
def test_kill_at_a_random_point_around_commit_is_all_or_nothing(base, tmp_path: Path, delay: float) -> None:
    db, _plain, _enc, old = base
    session = _Session(db)
    session.send("PRAGMA cache_size = 10;", "BEGIN IMMEDIATE;", *_transaction(3000))
    session.reach()
    session.send("COMMIT;")
    time.sleep(delay)
    session.kill()
    _state(db, tmp_path / "c3", old, _expected_new(old, 3000))
