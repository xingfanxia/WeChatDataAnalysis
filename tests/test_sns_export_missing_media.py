"""Moments export: what `mediaMissing` counts and what the pages show for it (fork)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest import mock

from wechat_decrypt_tool import sns_export_service, sns_media

JPEG = b"\xff\xd8\xff\x00synthetic-jpeg"
OK = "https://mmsns.qpic.cn/sns/ok"
GONE = "https://mmsns.qpic.cn/sns/gone"


def _posts() -> list[dict]:
    return [
        {"id": "p-image", "type": 1, "media": [{"id": "i1", "type": 2, "url": f"{GONE}/image/0"}]},
        {  # video shown, its cover missing
            "id": "p-video", "type": 1,
            "media": [{"id": "v1", "type": 6, "url": "https://snsvideo.c2c.wechat.com/ok.mp4",
                       "thumb": f"{GONE}/poster/150", "thumbAttrs": {"key": "0"}, "videoKey": "vk"}],
        },
        {  # two videos, the second missing: one placeholder, its cover not counted
            "id": "p-grid", "type": 1,
            "media": [
                {"id": "v2", "type": 6, "url": "https://snsvideo.c2c.wechat.com/ok2.mp4",
                 "thumb": f"{OK}/poster2/150", "videoKey": "vk"},
                {"id": "v3", "type": 6, "url": "https://snsvideo.c2c.wechat.com/gone.mp4",
                 "thumb": f"{GONE}/poster3/150", "videoKey": "vk"},
            ],
        },
        {  # live photo: still image exported, motion clip missing
            "id": "p-live", "type": 1,
            "media": [{"id": "l1", "type": 2, "url": f"{OK}/still/0",
                       "livePhoto": {"url": "https://snsvideo.c2c.wechat.com/gone-clip?token=c&idx=1", "key": "lk"}}],
        },
        {  # comment image missing, sticker-only comment
            "id": "p-comments", "type": 1, "media": [],
            "comments": [
                {"nickname": "A", "content": "", "images": [{"type": 2, "id": "c1", "url": f"{GONE}/comment/0"}]},
                {"nickname": "B", "content": "", "emojis": [{"md5": "m"}]},
            ],
        },
        {  # link card without its thumbnail
            "id": "p-link", "type": 5, "title": "t", "contentUrl": "https://example.com/a",
            "media": [{"id": "k1", "type": 2, "url": "https://example.com/a", "thumb": f"{GONE}/link/150"}],
        },
    ]


def _run(root: Path):
    account_dir = root / "wxid_test"
    account_dir.mkdir()
    video = root / "ok.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42video")
    image_calls: list[dict] = []

    async def fetch_image(**kwargs):
        image_calls.append(kwargs)
        if str(kwargs.get("url") or "").startswith(OK):
            return sns_media.SnsRemoteImageResult(payload=JPEG, media_type="image/jpeg", source="remote")
        return None

    async def fetch_video(**kwargs):
        return None if "gone" in str(kwargs.get("url") or "") else video

    for post in (posts := _posts()):
        post.setdefault("username", "wxid_alice")
        post.setdefault("likes", [])
        post.setdefault("comments", [])
    cover = {"id": "cover-1", "media": [{"id": "cv", "type": 2, "url": f"{GONE}/cover/0"}]}

    manager = sns_export_service.SnsExportManager()
    job = sns_export_service.ExportJob(
        export_id="sns-missing-kinds",
        account=account_dir.name,
        options={"scope": "selected", "usernames": ["wxid_alice"], "format": "html", "useCache": False,
                 "outputDir": str(root), "fileName": "sns_missing.zip"},
    )
    patches = [
        mock.patch.object(sns_export_service, "_load_sns_users",
                          return_value=[{"username": "wxid_alice", "displayName": "Alice", "postCount": len(posts)}]),
        mock.patch.object(sns_export_service, "list_sns_timeline",
                          return_value={"timeline": posts, "hasMore": False, "cover": cover}),
        mock.patch.object(sns_export_service, "_try_fetch_and_decrypt_sns_image_remote", side_effect=fetch_image),
        mock.patch.object(sns_export_service, "_materialize_sns_remote_video", side_effect=fetch_video),
    ]
    for patch in patches:
        patch.start()
    try:
        output = manager._run_job(job, account_dir)
    finally:
        for patch in patches:
            patch.stop()
    with zipfile.ZipFile(output) as archive:
        page = next(archive.read(n).decode("utf-8") for n in archive.namelist() if n.startswith("sns_") and n.endswith(".html"))
        manifest = json.loads(archive.read("manifest.json"))
    return job, page, manifest, image_calls


def test_missing_media_is_counted_once_per_file_by_kind(tmp_path):
    job, page, manifest, _calls = _run(tmp_path)
    expected = {"image": 1, "video": 1, "videoPoster": 1, "livePhotoVideo": 1, "commentImage": 1,
                "linkThumb": 1, "cover": 1}
    public = job.to_public_dict()["progress"]
    assert public["mediaMissingByKind"] == expected
    assert public["mediaMissing"] == sum(expected.values()) == 7
    assert manifest["stats"]["mediaMissingByKind"] == expected

    # What the pages show for each kind.
    assert page.count(">图片未导出<") == 2  # body image + comment image
    assert page.count(">视频未导出<") == 1  # the missing video only; its cover is not counted
    assert page.count("<video") == 2  # the shown video and the second grid video
    assert page.count(">[表情]<") == 1  # sticker comments are not exported as files
    assert 'flex-shrink-0 text-xs">链接</div>' in page


def test_video_cover_is_fetched_with_the_video_key(tmp_path):
    _job, _page, _manifest, calls = _run(tmp_path)
    poster_keys = {c["url"].rsplit("/", 2)[-2]: c["key"] for c in calls if "poster" in c["url"]}
    assert poster_keys == {"poster": "vk", "poster2": "vk", "poster3": "vk"}
    media = {"type": 6, "thumb": "https://x.video.qq.com/c/150", "thumbAttrs": {"key": "0", "token": "t"},
             "videoKey": "vk", "url": "https://x.video.qq.com/v"}
    assert sns_export_service._sns_image_source(media, prefer_thumb=True) == ("https://x.video.qq.com/c/150", "vk", "t", False)
    image = {"type": 2, "thumb": "https://mmsns.qpic.cn/c/150", "thumbAttrs": {"key": "tk"}, "videoKey": "vk"}
    assert sns_export_service._sns_image_source(image, prefer_thumb=True)[1] == "tk"


def test_zip_entry_digest_streams(tmp_path):
    import hashlib

    data = b"abc" * 500_000
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("media/videos/x.mp4", data)
    with zipfile.ZipFile(path) as archive:
        assert sns_export_service._zip_entry_digest(archive, archive.getinfo("media/videos/x.mp4")) == (
            hashlib.sha256(data).hexdigest(),
            len(data),
        )
