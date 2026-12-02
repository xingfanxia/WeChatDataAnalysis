"""Fork: account archives can carry WeChat's own media (standalone_export/archive_media.py).

Everything here is synthetic: a fake WeChat account folder with images encrypted the
way WeChat 4 stores them (V2 `.dat`), plain videos, covers, files and Moments cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sqlite3
import struct
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from Crypto.Cipher import AES
from Crypto.Util import Padding
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from starlette.requests import Request

from wechat_decrypt_tool import media_helpers
from wechat_decrypt_tool.routers import account_archive_export, chat_media, import_decrypted
from wechat_decrypt_tool.routers import sns as sns_router
from wechat_decrypt_tool.standalone_export import archive_media

ACCOUNT = "wxid_media_owner"
FRIEND = "wxid_media_friend"
XOR_KEY = 0x5A
AES_KEY = b"0123456789abcdef"
MONTH = "2026-11"
CHAT_HASH = hashlib.md5(FRIEND.encode()).hexdigest()
IMAGE_MD5 = "a" * 32
PLAIN_IMAGE_MD5 = "b" * 32
VIDEO_TOKEN = "c" * 32
FILE_MD5 = "d" * 32
SNS_TID, SNS_MEDIA_ID = "13800000000000000001", "14000000000000000002"
SNS_KEY = hashlib.md5(f"{SNS_TID}_{SNS_MEDIA_ID}_2".encode()).hexdigest()


def _jpeg(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def _encrypt_v2(plain: bytes, aes_size: int = 1024, xor_size: int = 16) -> bytes:
    aes_part, rest = plain[:aes_size], plain[aes_size:]
    raw, tail = (rest[:-xor_size], rest[-xor_size:]) if xor_size else (rest, b"")
    encrypted = AES.new(AES_KEY, AES.MODE_ECB).encrypt(Padding.pad(aes_part, AES.block_size))
    header = b"\x07\x08V2\x08\x07" + struct.pack("<LL", len(aes_part), len(tail)) + b"\x00"
    return header + encrypted + raw + bytes(b ^ XOR_KEY for b in tail)


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sqlite(path: Path, statements: list[tuple[str, tuple]]) -> None:
    conn = sqlite3.connect(path)
    try:
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"synthetic-video" * 4096
COVER = _jpeg(32, 24, (10, 200, 10))
BIG = _jpeg(64, 48, (200, 10, 10))
THUMB = _jpeg(16, 12, (10, 10, 200))
SNS_IMAGE = _jpeg(40, 30, (120, 120, 0))
FILE_BYTES = b"%PDF-1.4 synthetic file\n" * 64


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake WeChat account folder and an app account folder pointing at it."""
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE", "1")
    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path / "data"))
    wechat = tmp_path / "xwechat_files" / f"{ACCOUNT}_1a2b"
    attach = wechat / "msg" / "attach" / CHAT_HASH / MONTH
    files = {
        "img": _write(attach / "Img" / f"{IMAGE_MD5}.dat", _encrypt_v2(BIG)),
        "img_t": _write(attach / "Img" / f"{IMAGE_MD5}_t.dat", _encrypt_v2(THUMB)),
        "img_plain": _write(attach / "Img" / f"{PLAIN_IMAGE_MD5}.dat", COVER),
        "img_bad": _write(attach / "Img" / f"{'e' * 32}.dat", b"\x07\x08V2\x08\x07" + b"\x00" * 9 + b"garbage" * 40),
        "rec_img": _write(attach / "Rec" / "771" / "Img" / "1", _encrypt_v2(THUMB)),
        "rec_video": _write(attach / "Rec" / "771" / "V" / "2.mp4", MP4),
        "rec_file": _write(attach / "Rec" / "771" / "F" / "3" / "report.pdf", FILE_BYTES),
        "video": _write(wechat / "msg" / "video" / MONTH / f"{VIDEO_TOKEN}.mp4", MP4),
        "cover": _write(wechat / "msg" / "video" / MONTH / f"{VIDEO_TOKEN}_thumb.jpg", COVER),
        "file": _write(wechat / "msg" / "file" / MONTH / "notes.pdf", FILE_BYTES),
        "bubble": _write(wechat / "cache" / MONTH / "Message" / CHAT_HASH / "Bubble" / f"{'f' * 32}_b.dat", _encrypt_v2(THUMB)),
        "sns_img": _write(wechat / "cache" / MONTH / "Sns" / "Img" / SNS_KEY[:2] / SNS_KEY[2:], _encrypt_v2(SNS_IMAGE)),
        "sns_video": _write(wechat / "cache" / MONTH / "Sns" / "Video" / "ab" / ("1" * 30 + ".mp4"), MP4),
        "sns_bkg": _write(wechat / "business" / "sns" / "bkg" / "cd" / ("2" * 32), COVER),
    }
    # Not media: never copied.
    _write(wechat / "db_storage" / "message" / "message_0.db", b"encrypted db")
    _write(wechat / "config" / "setting", b"config")
    _write(wechat / "temp" / "RWTemp" / MONTH / "x.jpg", COVER)
    os.utime(files["video"], (1_780_000_000, 1_780_000_000))

    account_dir = tmp_path / "data" / "output" / "databases" / ACCOUNT
    account_dir.mkdir(parents=True)
    _sqlite(account_dir / "contact.db", [
        ("CREATE TABLE contact (username TEXT, remark TEXT, nick_name TEXT, alias TEXT, big_head_url TEXT, small_head_url TEXT)", ()),
        ("INSERT INTO contact VALUES (?, '', 'Owner', '', '', '')", (ACCOUNT,)),
    ])
    _sqlite(account_dir / "session.db", [("CREATE TABLE SessionTable (username TEXT)", ())])
    _sqlite(account_dir / "hardlink.db", [
        ("CREATE TABLE file_hardlink_info_v3 (md5 TEXT, dir1 INTEGER, dir2 INTEGER, file_name TEXT, file_size INTEGER, modify_time INTEGER)", ()),
        ("INSERT INTO file_hardlink_info_v3 VALUES (?, 0, 0, 'notes.pdf', ?, 0)", (FILE_MD5, len(FILE_BYTES))),
    ])
    (account_dir / "_source.json").write_text(json.dumps({"wxid_dir": str(wechat)}), encoding="utf-8")
    (account_dir / "_media_keys.json").write_text(json.dumps({"xor": XOR_KEY, "aes": AES_KEY.decode()}), encoding="utf-8")
    _write(account_dir / "resource" / "aa" / "x.bin", b"resource")
    _write(account_dir / archive_media.MEDIA_DIR_NAME / "stale.bin", b"stale copy")
    return {"wechat": wechat, "account_dir": account_dir, "files": files, "root": tmp_path}


def _export(account_dir: Path, out_dir: Path, **options) -> account_archive_export.AccountArchiveExportJob:
    job = account_archive_export.AccountArchiveExportJob(export_id=f"media-{len(account_archive_export._JOBS)}-{id(options)}")
    with account_archive_export._JOBS_LOCK:
        account_archive_export._JOBS[job.export_id] = job
    payload = {"account": account_dir.name, "output_dir": str(out_dir), "include_databases": True,
               "include_resources": True, "file_name": "archive.zip", "include_media": True}
    payload.update(options)
    try:
        with patch.object(account_archive_export, "_resolve_account_dir", return_value=account_dir):
            account_archive_export._run_account_archive_export(job.export_id, payload)
    finally:
        with account_archive_export._JOBS_LOCK:
            account_archive_export._JOBS.pop(job.export_id, None)
    return job


def _media(name: str) -> str:
    return f"{ACCOUNT}/{archive_media.MEDIA_DIR_NAME}/{name}"


def test_media_archive_decrypts_images_copies_the_rest_and_carries_no_key(world):
    job = _export(world["account_dir"], world["root"] / "out")
    assert job.status == "done", job.error
    public = job.to_public_dict()
    assert public["mediaFileCount"] == 13
    assert public["mediaFailures"] == {"unreadable": 0, "undecryptable": 1, "unsafeName": 0}
    attach = f"msg/attach/{CHAT_HASH}/{MONTH}"
    with zipfile.ZipFile(job.zip_path) as archive:
        names = set(archive.namelist())
        assert archive.read(_media(f"{attach}/Img/{IMAGE_MD5}.dat")) == BIG
        assert archive.read(_media(f"{attach}/Img/{IMAGE_MD5}_t.dat")) == THUMB
        assert archive.read(_media(f"{attach}/Img/{PLAIN_IMAGE_MD5}.dat")) == COVER
        assert archive.read(_media(f"{attach}/Rec/771/Img/1")) == THUMB
        assert archive.read(_media(f"{attach}/Rec/771/V/2.mp4")) == MP4
        assert archive.read(_media(f"{attach}/Rec/771/F/3/report.pdf")) == FILE_BYTES
        assert archive.read(_media(f"msg/video/{MONTH}/{VIDEO_TOKEN}.mp4")) == MP4
        assert archive.read(_media(f"msg/video/{MONTH}/{VIDEO_TOKEN}_thumb.jpg")) == COVER
        assert archive.read(_media(f"msg/file/{MONTH}/notes.pdf")) == FILE_BYTES
        assert archive.read(_media(f"cache/{MONTH}/Sns/Img/{SNS_KEY[:2]}/{SNS_KEY[2:]}")) == SNS_IMAGE
        assert archive.read(_media(f"business/sns/bkg/cd/{'2' * 32}")) == COVER
        assert _media(f"{attach}/Img/{'e' * 32}.dat") not in names  # encrypted and undecryptable: left out
        assert not any("db_storage" in n or "/config/" in n or "/temp/" in n for n in names)
        assert _media("stale.bin") not in names  # the account's own old copy is replaced, not duplicated
        assert f"{ACCOUNT}/_media_keys.json" not in names
        assert f"{ACCOUNT}/resource/aa/x.bin" in names and f"{ACCOUNT}/hardlink.db" in names
        for info in archive.infolist():
            with archive.open(info) as stream:
                assert stream.read(6) not in (b"\x07\x08V1\x08\x07", b"\x07\x08V2\x08\x07"), info.filename
        video_info = archive.getinfo(_media(f"msg/video/{MONTH}/{VIDEO_TOKEN}.mp4"))
        assert abs(Path(world["files"]["video"]).stat().st_mtime - _zip_mtime(video_info)) <= 2
        assert archive.testzip() is None


def _zip_mtime(info: zipfile.ZipInfo) -> float:
    import time

    return time.mktime(info.date_time + (0, 0, -1))


def test_media_kinds_select_categories(world):
    job = _export(world["account_dir"], world["root"] / "out", media_kinds=["videos"], include_resources=False)
    assert job.status == "done", job.error
    with zipfile.ZipFile(job.zip_path) as archive:
        media = sorted(n.split("/wechat_media/", 1)[1] for n in archive.namelist() if "/wechat_media/" in n)
    assert media == [
        f"msg/attach/{CHAT_HASH}/{MONTH}/Rec/771/V/2.mp4",
        f"msg/video/{MONTH}/{VIDEO_TOKEN}.mp4",
        f"msg/video/{MONTH}/{VIDEO_TOKEN}_thumb.jpg",
    ]


def test_media_byte_cap_keeps_newest_months_first(world):
    old = _write(world["wechat"] / "msg" / "file" / "2020-01" / "old.pdf", FILE_BYTES)
    items = archive_media.scan_wechat_media(world["wechat"], ["files"])
    planned = archive_media.plan_media(items, max_bytes=2 * len(FILE_BYTES))
    assert old not in [item.path for item in planned]
    assert {item.month for item in planned} == {MONTH}


def test_estimate_reports_each_kind(world):
    app = FastAPI()
    app.include_router(account_archive_export.router)
    with patch.object(account_archive_export, "_resolve_account_dir", return_value=world["account_dir"]):
        with TestClient(app) as client:
            body = client.get("/api/account/archive_media/estimate").json()
    assert body["available"] is True
    assert {k: v["files"] for k, v in body["kinds"].items()} == {"images": 6, "videos": 3, "files": 2, "moments": 3}
    assert body["kinds"]["videos"]["bytes"] == 2 * len(MP4) + len(COVER)
    assert body["totalFiles"] == 14


def test_estimate_and_export_need_a_wechat_folder(world):
    (world["account_dir"] / "_source.json").write_text("{}", encoding="utf-8")
    with patch.object(media_helpers, "_guess_wxid_dir_from_common_paths", return_value=None):
        job = _export(world["account_dir"], world["root"] / "out")
    assert job.status == "error" and "微信数据目录" in job.error
    assert not list((world["root"] / "out").glob("*.zip*"))


class _FlakyFile(io.FileIO):
    """Fails on the second read, like a file WeChat removes while it is being copied."""

    reads = 0

    def read(self, size=-1):
        type(self).reads += 1
        if type(self).reads == 2:
            raise OSError("vanished")
        return super().read(size)


def test_read_failure_mid_copy_drops_the_partial_entry(world, tmp_path, monkeypatch):
    items = archive_media.plan_media(archive_media.scan_wechat_media(world["wechat"], ["files", "videos"]))
    target = next(item for item in items if item.rel.endswith("notes.pdf"))
    others = [item for item in items if item is not target]
    monkeypatch.setattr(archive_media, "_COPY_CHUNK", 64)
    stats = archive_media.MediaWriteStats()
    zip_path = tmp_path / "flaky.zip"
    with zipfile.ZipFile(zip_path, "w", allowZip64=True) as raw:
        writer = account_archive_export.IntegrityZipWriter(raw)
        for item in [others[0], target, *others[1:]]:
            opener = (lambda p, mode="rb": _FlakyFile(p, "r")) if item is target else open
            with patch.object(archive_media, "open", opener, create=True):
                archive_media.write_media_item(
                    writer, raw, item, archive_media.media_arcname(ACCOUNT, item),
                    keys=archive_media.ImageKeys(None, b""), stats=stats, check_cancel=lambda: None,
                )
    assert stats.failures["unreadable"] == 1 and stats.written == len(others)
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.testzip() is None
        assert archive_media.media_arcname(ACCOUNT, target) not in archive.namelist()
        for item in others:
            assert archive.read(archive_media.media_arcname(ACCOUNT, item)) == item.path.read_bytes()


def test_file_removed_after_scan_is_counted_and_skipped(world):
    original = archive_media.scan_wechat_media

    def scan_then_remove(*args, **kwargs):
        items = original(*args, **kwargs)
        world["files"]["file"].unlink()
        return items

    with patch.object(archive_media, "scan_wechat_media", scan_then_remove):
        job = _export(world["account_dir"], world["root"] / "out")
    assert job.status == "done", job.error
    assert job.to_public_dict()["mediaFailures"]["unreadable"] == 1


def test_cancel_while_copying_media_leaves_no_archive(world):
    original = archive_media.write_media_item
    calls = []

    def cancel_after_first(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            with account_archive_export._JOBS_LOCK:
                for job in account_archive_export._JOBS.values():
                    job.cancel_requested = True
        return original(*args, **kwargs)

    with patch.object(archive_media, "write_media_item", cancel_after_first):
        job = _export(world["account_dir"], world["root"] / "out")
    assert job.status == "cancelled"
    assert not list((world["root"] / "out").iterdir())


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})


async def _consume_import(path: Path) -> list[dict]:
    response = await import_decrypted.import_decrypted_directory(import_path=str(path), job_id="media-import")
    payload = ""
    async for chunk in response.body_iterator:
        payload += chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
    return [json.loads(block[6:]) for block in payload.split("\n\n") if block.startswith("data: ")]


def _import(world, archive_path: Path) -> Path:
    output_dir = world["root"] / "imported" / "output" / "databases"
    with (
        patch.object(import_decrypted, "get_output_databases_dir", return_value=output_dir),
        patch.object(import_decrypted, "get_data_dir", return_value=world["root"] / "imported"),
    ):
        events = asyncio.run(_consume_import(archive_path))
    assert events[-1]["type"] == "complete", events
    return output_dir / ACCOUNT


def test_imported_archive_serves_media_from_the_copy_without_keys(world):
    job = _export(world["account_dir"], world["root"] / "out")
    assert job.status == "done", job.error
    # The live WeChat folder is gone: everything below must come from the archive.
    os.rename(world["wechat"], world["wechat"].with_name("moved-away"))
    imported = _import(world, Path(job.zip_path))
    mirror = imported / archive_media.MEDIA_DIR_NAME

    assert media_helpers._resolve_account_wxid_dir(imported) == mirror
    assert media_helpers._resolve_account_db_storage_dir(imported) is None
    assert not (imported / "_media_keys.json").exists()
    assert media_helpers._load_media_keys(imported).get("xor") is None
    copied_video = mirror / "msg" / "video" / MONTH / f"{VIDEO_TOKEN}.mp4"
    assert abs(copied_video.stat().st_mtime - 1_780_000_000) <= 2

    with patch.object(chat_media, "_resolve_account_dir", return_value=imported):
        image = asyncio.run(chat_media.get_chat_image(_request(), md5=IMAGE_MD5, account=ACCOUNT, username=FRIEND))
        video = asyncio.run(chat_media.get_chat_video(md5=VIDEO_TOKEN, account=ACCOUNT, username=FRIEND))
        cover = asyncio.run(chat_media.get_chat_video_thumb(md5=VIDEO_TOKEN, account=ACCOUNT, username=FRIEND))
    assert image.body == BIG  # the large variant, decrypted at export
    assert Path(video.path) == copied_video
    assert cover.body == COVER
    found = media_helpers._resolve_media_path_for_kind(imported, kind="file", md5=FILE_MD5, username=FRIEND)
    assert found == mirror / "msg" / "file" / MONTH / "notes.pdf"

    with patch.object(sns_router, "_resolve_account_dir", return_value=imported):
        moment = asyncio.run(sns_router.get_sns_media(
            account=ACCOUNT, post_id=SNS_TID, media_id=SNS_MEDIA_ID, post_type=1, media_type=2,
        ))
    assert moment.body == SNS_IMAGE and moment.headers["X-SNS-Source"] == "local-cache"


def test_imported_snapshot_without_media_copy_still_has_no_wechat_folder(world):
    (world["account_dir"] / archive_media.MEDIA_DIR_NAME / "stale.bin").unlink()
    (world["account_dir"] / archive_media.MEDIA_DIR_NAME).rmdir()
    job = _export(world["account_dir"], world["root"] / "out", include_media=False)
    imported = _import(world, Path(job.zip_path))
    assert media_helpers._resolve_account_wxid_dir(imported) is None


def test_live_account_with_a_media_copy_folder_still_uses_wechat(world):
    assert media_helpers._resolve_account_wxid_dir(world["account_dir"]) == world["wechat"]


def test_reexporting_an_imported_snapshot_keeps_one_copy_of_each_file(world):
    first = _export(world["account_dir"], world["root"] / "out")
    imported = _import(world, Path(first.zip_path))
    again = _export(imported, world["root"] / "again")
    assert again.status == "done", again.error
    with zipfile.ZipFile(again.zip_path) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert archive.read(_media(f"msg/attach/{CHAT_HASH}/{MONTH}/Img/{IMAGE_MD5}.dat")) == BIG
    assert again.to_public_dict()["mediaFileCount"] == first.to_public_dict()["mediaFileCount"]
    import_decrypted._validate_import_archive(Path(again.zip_path))


def test_request_rejects_unknown_media_kind():
    app = FastAPI()
    app.include_router(account_archive_export.router)
    with TestClient(app) as client:
        response = client.post("/api/account/archive_export", json={"include_media": True, "media_kinds": ["voice"]})
    assert response.status_code == 400


@pytest.mark.parametrize(
    "parts, kind",
    [
        (("msg", "attach", CHAT_HASH, MONTH, "Img", "x.dat"), "images"),
        (("msg", "attach", CHAT_HASH, MONTH, "Rec", "1", "V", "2.mp4"), "videos"),
        (("msg", "attach", CHAT_HASH, MONTH, "Rec", "1", "F", "3", "a.pdf"), "files"),
        (("msg", "video", MONTH, "x_thumb.jpg"), "videos"),
        (("msg", "file", MONTH, "a.pdf"), "files"),
        (("cache", MONTH, "Message", CHAT_HASH, "Bubble", "x_b.dat"), "images"),
        (("cache", MONTH, "Sns", "Img", "ab", "c" * 30), "moments"),
        (("cache", MONTH, "Emoticon", "ab", "x"), ""),
        (("business", "sns", "bkg", "ab", "x"), "moments"),
        (("business", "favorite", "temp", "x.jpg"), ""),
        (("db_storage", "message", "message_0.db"), ""),
    ],
)
def test_classify_media_path(parts, kind):
    assert archive_media.classify_media_path(parts) == kind


def test_decrypt_keeps_what_the_endpoint_reader_would_serve():
    keys = archive_media.ImageKeys(XOR_KEY, AES_KEY)
    assert archive_media.decrypt_wechat_image(_encrypt_v2(BIG), keys) == BIG
    # A partial download (no JPEG trailer) is still served by the reader; the endpoint decides.
    assert archive_media.decrypt_wechat_image(_encrypt_v2(BIG[:-300]), keys) == BIG[:-300]
    wxgf = b"wxgf" + b"\x00" * 2000
    assert archive_media.decrypt_wechat_image(_encrypt_v2(wxgf), keys) == wxgf  # converted when read
    assert archive_media.decrypt_wechat_image(_encrypt_v2(BIG), archive_media.ImageKeys(XOR_KEY, b"f" * 16)) is None


def test_names_the_importer_would_reject_are_skipped():
    assert archive_media.is_safe_archive_rel("msg/file/2026-11/a b.pdf")
    assert not archive_media.is_safe_archive_rel("msg/file/2026-11/a:b.pdf")
    assert not archive_media.is_safe_archive_rel("msg/file/2026-11/a\\b.pdf")
