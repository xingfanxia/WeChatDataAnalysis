"""Model idle unload and the debounced auto-update (fake clock, fake embedder)."""

from __future__ import annotations

import dataclasses
import time

import pytest
from test_semantic_search import FakeEmbedder
from test_semantic_search_source import FRIEND, make_account

from wechat_decrypt_tool.semantic_search import builder, models
from wechat_decrypt_tool.semantic_search.auto_update import AutoUpdater
from wechat_decrypt_tool.semantic_search.store import IndexStore, load_published
from wechat_decrypt_tool.standalone_sync.events import EventHub


class Clock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fake_models(monkeypatch):
    clock = Clock()
    loads: list[FakeEmbedder] = []

    def load(spec, threads):
        loads.append(FakeEmbedder())
        return loads[-1]

    monkeypatch.setattr(models, "_clock", clock)
    fake_spec = dataclasses.replace(models.CPU_MODEL, key=FakeEmbedder.model_key, dim=FakeEmbedder.dim)
    monkeypatch.setattr(models, "active_model", lambda: fake_spec)
    monkeypatch.setattr(models, "_load", load)
    monkeypatch.setattr(models, "is_downloaded", lambda spec=None: True)
    monkeypatch.setattr(models, "_EMBEDDERS", {})
    monkeypatch.setattr(models, "_LAST_USED", {})
    monkeypatch.setattr(models, "_LEASES", {})
    monkeypatch.setattr(models, "_ensure_reaper", lambda: None)
    monkeypatch.setenv(models.ENV_IDLE_UNLOAD, "600")
    return clock, loads


# -- idle unload ----------------------------------------------------------------


def test_model_unloads_after_idle_and_reloads_on_next_use(fake_models):
    clock, loads = fake_models
    with models.use_embedder() as first:
        assert models.loaded_status()["loaded"] and models.loaded_status()["inUse"] == 1
    clock.now = 599
    assert models.unload_idle() == [] and models.loaded_status()["loaded"]
    clock.now = 600
    assert len(models.unload_idle()) == 1
    assert models.loaded_status()["loaded"] is False
    with models.use_embedder() as second:
        assert second is not first
    assert len(loads) == 2


def test_gpu_model_uses_one_worker_for_any_thread_count(fake_models):
    _, loads = fake_models
    gpu = dataclasses.replace(models.CPU_MODEL, key="gpu-fake", runtime="torch")
    with models.use_embedder(gpu, threads=4) as query_worker:
        with models.use_embedder(gpu, threads=2, touch=False) as update_worker:  # auto-update
            assert update_worker is query_worker
    assert len(loads) == 1
    with models.use_embedder(threads=4), models.use_embedder(threads=2):
        pass
    assert len(loads) == 3  # the CPU path still keys workers by thread count


def test_a_held_lease_is_never_unloaded(fake_models):
    clock, _ = fake_models
    with models.use_embedder():
        clock.now = 10_000
        assert models.unload_idle() == []
    assert models.unload_idle(now=10_000 + 599) == []


def test_automatic_use_does_not_keep_the_model_loaded(fake_models):
    clock, loads = fake_models
    # Loaded only for an automatic update: dropped as soon as it finishes.
    with models.use_embedder(touch=False):
        assert models.loaded_status()["loaded"]
    assert models.loaded_status()["loaded"] is False

    # Loaded by a query at t=0; an automatic update at t=500 does not extend the idle window.
    with models.use_embedder():
        pass
    clock.now = 500
    with models.use_embedder(touch=False):
        pass
    assert models.loaded_status()["loaded"]
    clock.now = 600
    assert len(models.unload_idle()) == 1
    assert len(loads) == 2


def run_build_and_wait(account, options) -> dict:
    builder.start_build(account, options)
    deadline = time.time() + 20
    while builder.is_building(account) and time.time() < deadline:
        time.sleep(0.02)
    return builder.build_state(account)


def test_auto_build_releases_the_model_but_user_build_keeps_it(fake_models, tmp_path, monkeypatch):
    account = make_account(tmp_path)
    monkeypatch.setattr("wechat_decrypt_tool.semantic_search.source.list_index_chats", lambda account_dir, **kw: [FRIEND])
    state = run_build_and_wait(account, builder.BuildOptions(auto=True, pause_seconds=0, only_usernames=(FRIEND,)))
    assert state["status"] == "ready", state
    assert models.loaded_status()["loaded"] is False
    conn = IndexStore(account).connect()
    assert load_published(IndexStore(account), conn).size == 1
    conn.close()

    state = run_build_and_wait(account, builder.BuildOptions(pause_seconds=0, rebuild=True))
    assert state["status"] == "ready", state
    assert models.loaded_status()["loaded"] is True


# -- auto update -------------------------------------------------------------------


class Env:
    """Injected dependencies for AutoUpdater."""

    def __init__(self):
        self.clock = Clock()
        self.ready = {"acct"}
        self.building: set[str] = set()
        self.starts: list[tuple[str, builder.BuildOptions]] = []
        self.heads = {"acct": ("e1", 5)}
        self.mtimes = {"acct": 100}
        self.journal = {6: {"chat_b"}, 1: {"chat_all"}}

    def updater(self) -> AutoUpdater:
        return AutoUpdater(
            clock=self.clock,
            debounce=60,
            max_delay=600,
            min_interval=300,
            poll=300,
            accounts=lambda: ["acct", "other"],
            resolve=lambda name: name,  # account "dirs" are plain names here
            ready=lambda account_dir: account_dir in self.ready,
            is_building=lambda account_dir: account_dir in self.building,
            start_build=lambda account_dir, options: self.starts.append((account_dir, options)),
            journal_head=lambda account: self.heads.get(account, ("", 0)),
            journal_usernames=lambda account, seq: set(self.journal.get(seq, set())),
            db_mtime=lambda account_dir: self.mtimes.get(account_dir, 0),
        )


def test_changes_are_debounced_and_merged():
    env = Env()
    up = env.updater()
    up.notify("acct", {"chat_a"})
    env.clock.now = 30
    assert up.tick() == []
    env.clock.now = 40
    up.notify("acct", {"chat_c"})
    env.clock.now = 99
    assert up.tick() == []
    env.clock.now = 100
    assert up.tick() == ["acct"]
    (_, options), = env.starts
    assert options.only_usernames == ("chat_a", "chat_c")
    assert options.auto and options.threads == 2 and options.pause_seconds > 0.05


def test_at_most_one_update_per_min_interval_and_max_delay_caps_waiting():
    env = Env()
    up = env.updater()
    up.notify("acct", {"chat_a"})
    env.clock.now = 60
    assert up.tick() == ["acct"]
    for t in range(70, 670, 30):  # a chat that never goes quiet
        env.clock.now = t
        up.notify("acct", {"chat_a"})
        up.tick()
    # The second run is past the interval (60 + 300) but never quiet, so it
    # waits for the max delay since its first change (70 + 600).
    assert len(env.starts) == 1
    env.clock.now = 670
    up.notify("acct", {"chat_a"})
    assert up.tick() == ["acct"]
    assert len(env.starts) == 2


def test_never_while_building_and_never_a_first_build():
    env = Env()
    up = env.updater()
    env.building.add("acct")
    up.notify("acct", {"chat_a"})
    env.clock.now = 100
    assert up.tick() == [] and up.status("acct")["pending"]
    env.building.clear()
    assert up.tick() == ["acct"]

    up.notify("other", {"chat_a"})  # account without a (compatible) index
    env.clock.now = 1000
    assert up.tick() == []
    assert not up.status("other")["pending"] and up.status("other")["skipped"] == "no compatible index"
    assert [s[0] for s in env.starts] == ["acct"]


def test_only_excluded_chats_changed_does_nothing():
    env = Env()
    up = env.updater()
    up.notify("acct", {"gh_service_account", "weixin"})
    env.clock.now = 100
    assert up.tick() == [] and env.starts == []


def test_fallback_poll_uses_journal_then_mtime():
    env = Env()
    up = env.updater()
    assert up.check_sources() == []  # baseline
    env.heads["acct"] = ("e1", 7)  # journal advanced: rows 6..7 name the chats
    env.mtimes["acct"] = 200
    assert up.check_sources() == ["acct"]
    env.clock.now = 100
    up.tick()
    assert env.starts[-1][1].only_usernames == ("chat_b",)

    assert up.check_sources() == []  # the started update recorded the signature
    env.mtimes["acct"] = 300  # databases rewritten without journal rows: all chats
    assert up.check_sources() == ["acct"]
    env.clock.now = 500
    up.tick()
    assert env.starts[-1][1].only_usernames is None


def test_sync_events_reach_the_updater():
    env = Env()
    up = env.updater()
    hub = EventHub()
    hub.subscribe(up.on_event, types={"messages"})
    hub.publish({"type": "sessions", "account": "acct", "usernames": ["chat_x"]})
    assert not up.status("acct")["pending"]
    hub.publish({"type": "messages", "account": "acct", "username": "chat_x", "count": 2})
    assert up.status("acct")["pending"] and up.status("acct")["pendingChats"] == 1
    env.clock.now = 60
    assert up.tick() == ["acct"] and env.starts[0][1].only_usernames == ("chat_x",)


def test_only_one_backend_builds_an_index_at_a_time(fake_models, tmp_path):
    account = make_account(tmp_path)
    other_backend = IndexStore(account).build_lock()
    assert other_backend.__enter__() is True  # another process holding the lock looks the same
    try:
        state = run_build_and_wait(account, builder.BuildOptions(pause_seconds=0, only_usernames=(FRIEND,)))
        assert state["status"] == "busy" and models.loaded_status()["loaded"] is False
    finally:
        other_backend.__exit__(None, None, None)
    assert run_build_and_wait(account, builder.BuildOptions(pause_seconds=0, only_usernames=(FRIEND,)))["status"] == "ready"


@pytest.mark.skipif(not models.is_downloaded(models.CPU_MODEL), reason="needs the downloaded CPU model")
def test_worker_process_matches_in_process_embedder_and_exits_on_close():
    from wechat_decrypt_tool.semantic_search.embed_worker import ProcessEmbedder
    from wechat_decrypt_tool.semantic_search.embedder import OnnxEmbedder

    texts = ["周末一起去爬山吗", "someone recommended a dentist", "下周六搬家"]
    spec = models.CPU_MODEL
    local = OnnxEmbedder(models.model_dir(spec), spec, threads=2).embed(texts, is_query=True)
    worker = ProcessEmbedder(models.model_dir(spec), spec, threads=2)
    try:
        assert worker.pid > 0
        remote = worker.embed(texts, is_query=True)
        assert remote.shape == (3, spec.dim)
        assert abs(remote - local).max() < 1e-5
    finally:
        pid = worker.pid
        worker.close()
    import os
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_an_update_with_nothing_new_never_loads_the_model(fake_models, tmp_path):
    _, loads = fake_models
    account = make_account(tmp_path)
    assert run_build_and_wait(account, builder.BuildOptions(auto=True, pause_seconds=0, only_usernames=(FRIEND,)))["status"] == "ready"
    assert len(loads) == 1
    state = run_build_and_wait(account, builder.BuildOptions(auto=True, pause_seconds=0, only_usernames=(FRIEND,)))
    assert state["status"] == "ready" and state["chatsToIndex"] == 0 and state["modelLoaded"] is False
    assert len(loads) == 1
