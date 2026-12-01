"""Scheduled tasks: schedule math, runs, failed-run recovery (fake client, synthetic data)."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from test_ai_fakes import ALPHA, SEARCH, FakeClient, FakeTools, ref, search_results, step

from wechat_decrypt_tool.ai.llm import LLMError
from wechat_decrypt_tool.ai.service import AssistantService, ServiceError, compute_next_run
from wechat_decrypt_tool.ai.settings import SettingsStore
from wechat_decrypt_tool.ai.store import Store


def ts(*args) -> int:
    return int(dt.datetime(*args).timestamp())


def test_compute_next_run():
    now = ts(2026, 12, 2, 10, 0)
    assert compute_next_run({"schedule_kind": "daily", "daily_time": "18:30"}, now) == ts(2026, 12, 2, 18, 30)
    assert compute_next_run({"schedule_kind": "daily", "daily_time": "09:00"}, now) == ts(2026, 12, 3, 9, 0)
    assert compute_next_run({"schedule_kind": "daily", "daily_time": "10:00"}, now) == ts(2026, 12, 3, 10, 0)
    assert compute_next_run({"schedule_kind": "interval", "interval_hours": 6}, now) == now + 6 * 3600
    assert compute_next_run({"schedule_kind": "manual"}, now) is None
    assert compute_next_run({"schedule_kind": "daily", "daily_time": "09:00", "enabled": False}, now) is None


def make_service(tmp_path, clients):
    settings = SettingsStore(tmp_path)
    settings.upsert({"kind": "anthropic"}, api_key="sk-fake-task-key")
    queue = list(clients)

    def factory(provider, key, model):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    tools = FakeTools([SEARCH], search_results)
    service = AssistantService(store=Store(tmp_path / "assistant.db"), settings=settings, client_factory=factory,
                               tools_factory=lambda account, caller: tools)
    return service, tools


async def wait_idle(service):
    for _ in range(200):
        if not service._task_running:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("task did not finish")


def test_validation_errors(tmp_path):
    service, _ = make_service(tmp_path, [])
    with pytest.raises(ServiceError):
        service.create_task({"name": "", "prompt": "x"})
    with pytest.raises(ServiceError):
        service.create_task({"name": "n", "prompt": "x", "schedule_kind": "daily", "daily_time": "25:00"})
    with pytest.raises(ServiceError):
        service.create_task({"name": "n", "prompt": "x", "schedule_kind": "interval", "interval_hours": 0})


def test_failed_run_is_recorded_and_schedule_continues(tmp_path):
    good = FakeClient([
        step(calls=[("wechat_search_messages", {"query": "地址", "chat": ALPHA})]),
        step(text=f"今天有人发了地址{ref(ALPHA, 1)}"),
    ])
    service, tools = make_service(tmp_path, [LLMError("服务商暂时不可用（HTTP 529）"), good])

    async def scenario():
        task = service.create_task({"name": "每日地址", "prompt": "今天谁给我发过地址？", "schedule_kind": "interval",
                                    "interval_hours": 2, "scope": {"sessions": [{"chat": ALPHA, "name": "Alpha"}]}})
        assert task["next_run_at"] is not None
        now = task["next_run_at"] + 5

        first = await service.tick(now)
        assert len(first) == 1
        await wait_idle(service)
        failed = service.store.get_run(first[0])
        assert failed["status"] == "error" and "529" in failed["error"]
        task_after = service.store.get_task(task["id"])
        assert task_after["next_run_at"] == now + 2 * 3600  # advanced despite the failure
        assert task_after["last_status"] == "error"

        assert await service.tick(now + 60) == []  # not due yet

        second = await service.tick(now + 2 * 3600 + 1)
        await wait_idle(service)
        ok = service.store.get_run(second[0])
        assert ok["status"] == "ok"
        assert ok["citations"][0]["session"] == ALPHA
        assert ref(ALPHA, 1) in ok["answer"]
        assert tools.calls == [("wechat_search_messages", {"query": "地址", "chat": ALPHA})]
        assert [r["id"] for r in service.store.list_runs(task["id"])] == [second[0], first[0]]

    asyncio.run(scenario())


def test_manual_run_and_no_double_start(tmp_path):
    slow = FakeClient([step(chunks=["好", "的"], delay=0.05)])
    service, _ = make_service(tmp_path, [slow])

    async def scenario():
        task = service.create_task({"name": "手动", "prompt": "总结一下", "schedule_kind": "manual"})
        assert task["next_run_at"] is None
        assert await service.tick(10**10) == []  # manual tasks never fire on their own
        run = service.run_task_soon(task["id"])
        with pytest.raises(ServiceError) as info:
            service.run_task_soon(task["id"])
        assert info.value.status == 409
        await wait_idle(service)
        assert service.store.get_run(run["id"])["answer"] == "好的"

    asyncio.run(scenario())


def test_unconfigured_provider_fails_the_run_cleanly(tmp_path):
    service = AssistantService(store=Store(tmp_path / "a.db"), settings=SettingsStore(tmp_path / "empty"),
                               tools_factory=lambda account, caller: FakeTools([], search_results))

    async def scenario():
        task = service.create_task({"name": "t", "prompt": "p", "schedule_kind": "manual"})
        run = service.run_task_soon(task["id"])
        await wait_idle(service)
        recorded = service.store.get_run(run["id"])
        assert recorded["status"] == "error" and "还没有配置" in recorded["error"]

    asyncio.run(scenario())


def test_update_recomputes_schedule_and_stale_runs_are_closed(tmp_path):
    service, _ = make_service(tmp_path, [])
    task = service.create_task({"name": "t", "prompt": "p", "schedule_kind": "manual"})
    updated = service.update_task(task["id"], {"schedule_kind": "daily", "daily_time": "07:15"})
    assert updated["next_run_at"] is not None
    assert dt.datetime.fromtimestamp(updated["next_run_at"]).strftime("%H:%M") == "07:15"
    paused = service.update_task(task["id"], {"enabled": False})
    assert paused["next_run_at"] is None

    service.store.start_run(task["id"], "schedule")
    assert service.store.mark_stale_runs() == 1
    assert service.store.list_runs(task["id"])[0]["status"] == "error"
