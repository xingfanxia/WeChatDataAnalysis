"""Fork: importing an account archive moves the extracted files into place instead of copying them.

The importer extracts the ZIP into `<data>/import-tmp/` and builds the account in a staging
folder; the extraction is deleted afterwards. Moving (rename) instead of copying keeps the
disk an import needs at about the extracted size (docs/fork/exports.md). Everything here is
synthetic.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import sqlite3
import zipfile
from pathlib import Path
from unittest.mock import patch

from wechat_decrypt_tool.routers import import_decrypted

ACCOUNT = "wxid_move_fixture"
EXTRA_FILES = {
    "resource/aa/photo.jpg": b"resource image",
    "wechat_media/msg/file/2020-01/report.pdf": b"%PDF wechat file",
    "wechat_media/msg/video/2019-05/clip.mp4": b"\x00\x00\x00\x18ftypmp42 video",
    "semantic_index/vectors.bin": b"vectors",
    "_cache/voice/1.txt": b"transcript cache",
}


def _sqlite_bytes(path: Path, statements: list[str]) -> bytes:
    conn = sqlite3.connect(path)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()
    return path.read_bytes()


def _make_archive(root: Path) -> Path:
    scratch = root / "build"
    scratch.mkdir()
    contact = _sqlite_bytes(scratch / "contact.db", [
        "CREATE TABLE contact (username TEXT, remark TEXT, nick_name TEXT, alias TEXT, big_head_url TEXT, small_head_url TEXT)",
        f"INSERT INTO contact VALUES ('{ACCOUNT}', '', 'Move Fixture', '', '', '')",
    ])
    session = _sqlite_bytes(scratch / "session.db", [
        "CREATE TABLE SessionTable (username TEXT, is_hidden INTEGER, summary TEXT, draft TEXT, last_msg_type INTEGER, "
        "last_msg_sub_type INTEGER, sort_timestamp INTEGER, last_timestamp INTEGER)",
    ])
    archive = root / "archive.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{ACCOUNT}/contact.db", contact)
        zf.writestr(f"{ACCOUNT}/session.db", session)
        zf.writestr(f"{ACCOUNT}/account.json", json.dumps({"username": ACCOUNT, "nick": "Move Fixture"}))
        for name, data in EXTRA_FILES.items():
            zf.writestr(f"{ACCOUNT}/{name}", data)
    return archive


def _existing_account(output_dir: Path) -> Path:
    existing = output_dir / ACCOUNT
    existing.mkdir(parents=True)
    (existing / "old-data.txt").write_text("old", encoding="utf-8")
    return existing


async def _run_import(path: Path, job_id: str, cancel_at_percent: int | None = None) -> list[dict]:
    response = await import_decrypted.import_decrypted_directory(import_path=str(path), job_id=job_id)
    events: list[dict] = []
    async for chunk in response.body_iterator:
        text = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
        for block in text.split("\n\n"):
            if block.startswith("data: "):
                event = json.loads(block[6:])
                events.append(event)
                if cancel_at_percent is not None and event.get("percent") == cancel_at_percent:
                    import_decrypted._IMPORT_CANCEL_EVENTS[job_id].set()
    return events


class _Env:
    """Data dir layout of the tests: <root>/data/import-tmp and <root>/data/output/databases."""

    def __init__(self, root: Path) -> None:
        self.data_dir = root / "data"
        self.output_dir = self.data_dir / "output" / "databases"
        self.import_tmp = self.data_dir / "import-tmp"
        self.extracted_inodes: dict[str, int] = {}

    def run(self, path: Path, job_id: str, **kwargs) -> list[dict]:
        real_extract = import_decrypted._extract_import_archive

        def extract_and_record(import_path, destination, check_cancel):
            real_extract(import_path, destination, check_cancel)
            account = Path(destination) / ACCOUNT
            for name in EXTRA_FILES:
                self.extracted_inodes[name] = (account / name).stat().st_ino

        with (
            patch.object(import_decrypted, "get_output_databases_dir", return_value=self.output_dir),
            patch.object(import_decrypted, "get_data_dir", return_value=self.data_dir),
            patch.object(import_decrypted, "_extract_import_archive", extract_and_record),
        ):
            return asyncio.run(_run_import(path, job_id, **kwargs))

    def assert_no_leftovers(self) -> None:
        assert not list(self.output_dir.glob(f".{ACCOUNT}.import-*"))
        assert not list(self.import_tmp.glob("account-archive-*"))


def _rename_fails_from(prefix: Path):
    """os.rename that behaves as if `prefix` were on another file system."""
    real_rename = os.rename

    def rename(src, dst, *args, **kwargs):
        if str(src).startswith(str(prefix)):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst, *args, **kwargs)

    return rename


def test_archive_import_moves_the_extracted_files(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    existing = _existing_account(env.output_dir)

    events = env.run(_make_archive(tmp_path), "move-ok")

    assert events[-1]["type"] == "complete", events
    imported = env.output_dir / ACCOUNT
    for name, data in EXTRA_FILES.items():
        assert (imported / name).read_bytes() == data
        # Same inode as the extracted file: renamed into place, not copied.
        assert (imported / name).stat().st_ino == env.extracted_inodes[name], name
    assert any(e.get("message") == "资源目录已移入账号目录。" for e in events)
    percents = [e["percent"] for e in events if e.get("type") == "progress"]
    assert percents == sorted(percents)
    assert not (existing / "old-data.txt").exists()
    assert (Path(events[-1]["backup_dir"]) / "old-data.txt").read_text(encoding="utf-8") == "old"
    env.assert_no_leftovers()


def test_archive_import_copies_when_the_extraction_is_on_another_file_system(tmp_path: Path) -> None:
    env = _Env(tmp_path)

    with patch.object(import_decrypted.os, "rename", _rename_fails_from(env.import_tmp)):
        events = env.run(_make_archive(tmp_path), "move-cross-fs")

    assert events[-1]["type"] == "complete", events
    imported = env.output_dir / ACCOUNT
    for name, data in EXTRA_FILES.items():
        assert (imported / name).read_bytes() == data
        assert (imported / name).stat().st_ino != env.extracted_inodes[name], name
    # The copy keeps its progress reporting.
    assert any(str(e.get("message", "")).startswith("正在复制资源文件") for e in events)
    env.assert_no_leftovers()


def test_cancel_after_the_move_keeps_the_existing_account(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    existing = _existing_account(env.output_dir)

    # 48 is reported right after the resource folder was moved into the staging account.
    events = env.run(_make_archive(tmp_path), "move-cancel", cancel_at_percent=48)

    assert any(e.get("percent") == 48 for e in events), events
    assert events[-1]["type"] == "error", events
    assert events[-1]["message"].startswith("导入已取消")
    assert sorted(p.name for p in existing.iterdir()) == ["old-data.txt"]
    assert not (env.output_dir.parent / "account_backups").exists()
    env.assert_no_leftovers()


def test_failure_after_the_move_keeps_the_existing_account(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    existing = _existing_account(env.output_dir)
    real_supplemental = import_decrypted._copy_supplemental_account_entries

    def move_then_fail(*args, **kwargs):
        real_supplemental(*args, **kwargs)
        raise OSError(errno.ENOSPC, "No space left on device")

    with patch.object(import_decrypted, "_copy_supplemental_account_entries", move_then_fail):
        events = env.run(_make_archive(tmp_path), "move-fail")

    assert events[-1]["type"] == "error", events
    assert events[-1]["message"].startswith("导入失败")
    assert sorted(p.name for p in existing.iterdir()) == ["old-data.txt"]
    env.assert_no_leftovers()


def test_directory_import_never_moves_the_source(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    source_root = tmp_path / "extracted"
    with zipfile.ZipFile(_make_archive(tmp_path)) as zf:
        zf.extractall(source_root)
    source = source_root / ACCOUNT
    before = sorted(str(p.relative_to(source)) for p in source.rglob("*") if p.is_file())

    events = env.run(source, "move-directory")

    assert events[-1]["type"] == "complete", events
    after = sorted(str(p.relative_to(source)) for p in source.rglob("*") if p.is_file())
    assert after == before
    for name, data in EXTRA_FILES.items():
        assert (env.output_dir / ACCOUNT / name).read_bytes() == data
