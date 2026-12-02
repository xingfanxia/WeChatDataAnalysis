"""Moments remote videos (fork): size cap, streaming to a temp file, cancellation and cleanup."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi import HTTPException

from wechat_decrypt_tool import safe_fetch, sns_export_service, sns_media
from wechat_decrypt_tool.routers import sns as sns_router

MP4_HEAD = b"\x00\x00\x00\x18ftypmp42"
VIDEO_URL = "http://snsvideo.c2c.wechat.com/102/20202/stodownload?encfilekey=x&token=t&idx=1"
CHUNK = 64 * 1024


@contextlib.contextmanager
def mock_cdn(handler):
    """Answer CDN requests with `handler` through the real safe_fetch path (public IP pinned)."""
    real_client = httpx.Client

    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def client_factory(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    with mock.patch.object(safe_fetch.socket, "getaddrinfo", getaddrinfo):
        with mock.patch.object(safe_fetch.httpx, "Client", client_factory):
            yield


class SlowBody:
    """An mp4 body served chunk by chunk; records how far the reader got."""

    def __init__(self, chunks: int, delay: float = 0.0) -> None:
        self.chunks = chunks
        self.delay = delay
        self.pulled = 0

    def __iter__(self):
        for i in range(self.chunks):
            self.pulled += 1
            if self.delay:
                time.sleep(self.delay)
            yield MP4_HEAD + b"\x00" * (CHUNK - len(MP4_HEAD)) if i == 0 else b"\x00" * CHUNK


def temp_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and p.name.endswith(".tmp")]


def wait_until_stable(body: SlowBody, seconds: float = 2.0) -> int:
    deadline = time.time() + seconds
    last = -1
    while time.time() < deadline:
        if body.pulled == last:
            return last
        last = body.pulled
        time.sleep(0.3)
    return body.pulled


def materialize(account_dir: Path, **kwargs):
    return sns_media.materialize_sns_remote_video(
        account_dir=account_dir, url=VIDEO_URL, key="", token="", use_cache=False, **kwargs
    )


def test_video_cap_defaults_to_2gb_and_follows_the_env(monkeypatch):
    monkeypatch.delenv(sns_media.SNS_VIDEO_MAX_MB_ENV, raising=False)
    assert sns_media.sns_video_max_bytes() == 2048 * 1024 * 1024
    monkeypatch.setenv(sns_media.SNS_VIDEO_MAX_MB_ENV, "300")
    assert sns_media.sns_video_max_bytes() == 300 * 1024 * 1024
    for bad in ("0", "-5", "lots"):
        monkeypatch.setenv(sns_media.SNS_VIDEO_MAX_MB_ENV, bad)
        assert sns_media.sns_video_max_bytes() == 2048 * 1024 * 1024


def test_video_larger_than_the_old_200mb_limit_scale_streams_to_disk(tmp_path, monkeypatch):
    # The old fixed cap was 200 MB; the cap now comes from the env (here 1 MB → 2 MB body is refused,
    # 4 MB → accepted) and the body only ever goes to the temp file.
    body = SlowBody(chunks=32)  # 2 MB
    monkeypatch.setenv(sns_media.SNS_VIDEO_MAX_MB_ENV, "1")
    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(materialize(tmp_path))
    assert caught.value.status_code == 400 and sns_media.SNS_VIDEO_MAX_MB_ENV in str(caught.value.detail)
    assert temp_files(tmp_path) == []

    monkeypatch.setenv(sns_media.SNS_VIDEO_MAX_MB_ENV, "4")
    body = SlowBody(chunks=32)
    seen_content: list[bytes] = []
    real_fetch = safe_fetch.fetch_public

    def recording_fetch(*args, **kwargs):
        result = real_fetch(*args, **kwargs)
        seen_content.append(result.content)
        return result

    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        with mock.patch.object(safe_fetch, "fetch_public", recording_fetch):
            path = asyncio.run(materialize(tmp_path))
    assert path is not None and path.stat().st_size == 32 * CHUNK
    assert path.read_bytes()[4:8] == b"ftyp"
    assert seen_content == [b""]  # streamed with a sink, never collected in memory
    assert temp_files(tmp_path) == []


def test_cancel_event_stops_the_download_and_removes_the_temp_file(tmp_path):
    body = SlowBody(chunks=400, delay=0.01)
    cancel = threading.Event()
    timer = threading.Timer(0.3, cancel.set)
    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        timer.start()
        with pytest.raises(safe_fetch.FetchCancelled):
            asyncio.run(materialize(tmp_path, cancel_event=cancel))
    assert body.pulled < 400
    assert temp_files(tmp_path) == []
    assert list((tmp_path / "sns_remote_video_cache").rglob("*.mp4")) == []


def test_cancelling_the_awaiting_task_stops_the_thread_and_removes_the_temp_file(tmp_path):
    body = SlowBody(chunks=400, delay=0.01)

    async def run():
        task = asyncio.ensure_future(materialize(tmp_path))
        await asyncio.sleep(0.4)
        assert temp_files(tmp_path), "the download should be writing its temp file"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        asyncio.run(run())  # asyncio.run waits for the worker thread to finish
        stopped_at = wait_until_stable(body)
    assert stopped_at < 400
    assert temp_files(tmp_path) == []


class FakeRequest:
    def __init__(self, disconnect_after_polls: int | None) -> None:
        self.polls = 0
        self.disconnect_after_polls = disconnect_after_polls

    async def is_disconnected(self) -> bool:
        self.polls += 1
        return self.disconnect_after_polls is not None and self.polls >= self.disconnect_after_polls


def test_video_endpoint_stops_downloading_when_the_browser_disconnects(tmp_path, monkeypatch):
    monkeypatch.setattr(sns_router, "_resolve_account_dir", lambda account=None: tmp_path)
    body = SlowBody(chunks=400, delay=0.01)

    async def call():
        return await sns_router.get_sns_video_remote(
            request=FakeRequest(disconnect_after_polls=1), account="acct", url=VIDEO_URL, key="", token="", use_cache=1
        )

    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(call())
        stopped_at = wait_until_stable(body)
    assert caught.value.status_code == 499
    assert stopped_at < 400
    assert temp_files(tmp_path) == []
    assert list((tmp_path / "sns_remote_video_cache").rglob("*.mp4")) == []


def test_video_endpoint_serves_the_file_when_the_browser_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(sns_router, "_resolve_account_dir", lambda account=None: tmp_path)
    body = SlowBody(chunks=4)

    async def call():
        return await sns_router.get_sns_video_remote(
            request=FakeRequest(disconnect_after_polls=None), account="acct", url=VIDEO_URL, key="", token="", use_cache=1
        )

    with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
        response = asyncio.run(call())
    assert response.media_type == "video/mp4"
    assert Path(response.path).stat().st_size == 4 * CHUNK
    assert temp_files(tmp_path) == []


def test_export_prefetch_stops_in_flight_downloads_on_cancel(tmp_path):
    bodies = [SlowBody(chunks=400, delay=0.01) for _ in range(3)]
    served = iter(bodies)
    cancel = threading.Event()
    tasks = [
        sns_export_service.SnsRemoteMediaTask(kind="video", url=f"{VIDEO_URL}&n={i}", key="", token="")
        for i in range(6)
    ]

    def handler(request):
        return httpx.Response(200, content=iter(next(served)))

    started = time.time()
    with mock_cdn(handler):
        threading.Timer(0.3, cancel.set).start()
        result = asyncio.run(
            sns_export_service._prefetch_sns_remote_media(
                account_dir=tmp_path, tasks=tasks, use_cache=False, concurrency=3, cancel_event=cancel
            )
        )
        for body in bodies:
            wait_until_stable(body)
    assert time.time() - started < 3.0  # 400 chunks x 10 ms would take 4 s per video
    assert all(body.pulled < 400 for body in bodies)
    assert result.succeeded == 0 and result.failed == 0  # cancelled tasks are not counted as failures
    assert temp_files(tmp_path) == []


def test_sns_router_has_no_raw_http_client():
    # Remote Moments media goes through sns_media → safe_fetch only.
    source = Path(sns_router.__file__).read_text(encoding="utf-8")
    assert "httpx" not in source
    assert not hasattr(sns_router, "_download_sns_remote_to_file")
    assert not hasattr(sns_router, "_download_sns_remote_bytes")


def test_disconnect_reaches_the_video_route_through_http_middlewares(tmp_path, monkeypatch):
    # `@app.middleware("http")` layers hide `http.disconnect` from `request.is_disconnected()`;
    # the real app has two. ClientDisconnectWatch must still stop the download.
    import uvicorn
    from fastapi import FastAPI, Request

    from wechat_decrypt_tool.client_disconnect import install_client_disconnect_watch

    app = FastAPI()

    @app.middleware("http")
    async def passthrough(request: Request, call_next):
        return await call_next(request)

    app.include_router(sns_router.router)
    install_client_disconnect_watch(app)
    monkeypatch.setattr(sns_router, "_resolve_account_dir", lambda account=None: tmp_path)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)

    body = SlowBody(chunks=400, delay=0.01)
    query = VIDEO_URL.replace("&", "%26").replace("?", "%3F")
    try:
        with mock_cdn(lambda request: httpx.Response(200, content=iter(body))):
            client = socket.socket()
            client.connect(("127.0.0.1", port))
            client.sendall(f"GET /api/sns/video_remote?url={query}&key=&token=&use_cache=1 HTTP/1.1\r\n"
                           f"Host: 127.0.0.1:{port}\r\n\r\n".encode())
            time.sleep(1.0)
            assert temp_files(tmp_path), "the download should be running"
            client.close()
            stopped_at = wait_until_stable(body, seconds=4.0)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert stopped_at < 400
    assert temp_files(tmp_path) == []
    assert list((tmp_path / "sns_remote_video_cache").rglob("*.mp4")) == []
