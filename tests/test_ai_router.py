"""`/api/ai` routes: SSE chat stream, persistence, local-UI-only guard (fake client)."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ai_fakes import ALPHA, SEARCH, FakeClient, FakeTools, ref, search_results, step

from wechat_decrypt_tool.ai import service as service_module
from wechat_decrypt_tool.routers import ai as ai_router

FAKE_KEY = "sk-router-test-key-0000-SECRET"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("WECHAT_TOOL_AI_SCHEDULER", "0")
    service = service_module.SERVICE
    script: list = []
    fakes: list[FakeClient] = []
    tools = FakeTools([SEARCH], search_results)

    def factory(provider, key, model):
        fake = FakeClient(script)
        fakes.append(fake)
        return fake

    monkeypatch.setattr(service, "client_factory", factory)
    monkeypatch.setattr(service, "tools_factory", lambda account, caller: tools)
    app = FastAPI()
    app.include_router(ai_router.router)
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        test_client.script = script
        test_client.fakes = fakes
        test_client.tools = tools
        yield test_client


def read_events(response) -> list[dict]:
    events = []
    for block in response.text.split("\n\n"):
        data = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data:
            events.append(json.loads("\n".join(data)))
    return events


def configure(client):
    response = client.post("/api/ai/settings/providers", json={"kind": "anthropic", "api_key": FAKE_KEY})
    assert response.status_code == 200
    assert FAKE_KEY not in response.text
    return response.json()["provider"]


def test_first_use_status_and_unconfigured_chat(client):
    assert client.get("/api/ai/status").json()["configured"] is False
    response = client.post("/api/ai/chat", json={"question": "hi"})
    assert response.status_code == 400 and "还没有配置" in response.json()["detail"]


def test_chat_stream_persists_and_resumes(client):
    configure(client)
    client.script.extend([
        step(calls=[("wechat_search_messages", {"query": "搬家"})]),
        step(chunks=["Alpha 下周六", f"搬家{ref(ALPHA, 1)}，另一条{ref(ALPHA, 77)}"]),
    ])
    response = client.post("/api/ai/chat", json={"question": "谁要搬家", "account": "acct_fake"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = read_events(response)
    types = [e["type"] for e in events]
    assert types[0] == "meta" and types[-1] == "done"
    assert {"tool_start", "tool_end", "text", "citations", "final"} <= set(types)
    assert FAKE_KEY not in response.text
    done = events[-1]
    assert done["status"] == "ok" and done["citations"] == 1 and done["dropped_citations"] == 1
    assert "model_content" not in done["message"]
    conversation_id = events[0]["conversation_id"]

    detail = client.get(f"/api/ai/conversations/{conversation_id}").json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["citations"][0]["session"] == ALPHA
    assert ref(ALPHA, 77) not in detail["messages"][1]["content"]

    # Follow-up in the same conversation replays history and may cite earlier refs.
    client.script.append(step(text=f"就是这条{ref(ALPHA, 1)}"))
    events = read_events(client.post("/api/ai/chat", json={"question": "哪条？", "conversation_id": conversation_id}))
    assert events[-1]["status"] == "ok" and events[-1]["citations"] == 1
    replay = client.fakes[-1].calls[0]["messages"]
    assert replay[0]["role"] == "user" and "谁要搬家" in replay[0]["text"]
    assert replay[1]["role"] == "assistant" and ref(ALPHA, 1) in replay[1]["text"]

    listed = client.get("/api/ai/conversations", params={"q": "搬家"}).json()["conversations"]
    assert [c["id"] for c in listed] == [conversation_id]
    assert client.patch(f"/api/ai/conversations/{conversation_id}", json={"title": "新标题"}).json()["conversation"]["title"] == "新标题"
    assert client.delete(f"/api/ai/conversations/{conversation_id}").json()["deleted"] is True
    assert client.get(f"/api/ai/conversations/{conversation_id}").status_code == 404


def test_summary_request_pins_scope(client):
    configure(client)
    client.script.extend([step(calls=[("wechat_search_messages", {"query": "a"})]), step(text="总结完成")])
    events = read_events(client.post("/api/ai/chat", json={
        "summary": {"username": ALPHA, "name": "Alpha", "start": "2026-11-29", "end": "2026-12-02"},
    }))
    assert events[-1]["status"] == "ok"
    assert client.tools.calls[-1][1]["chat"] == ALPHA
    assert events[0]["title"].startswith("总结「Alpha」")


def test_settings_never_return_keys(client):
    provider = configure(client)
    settings = client.get("/api/ai/settings")
    assert FAKE_KEY not in settings.text
    assert settings.json()["providers"][0]["key_masked"].endswith("CRET")
    moved = client.put(f"/api/ai/settings/providers/{provider['id']}", json={"base_url": "https://proxy.example.test"})
    assert moved.json()["provider"]["has_key"] is False


def test_tasks_crud(client):
    configure(client)
    created = client.post("/api/ai/tasks", json={"name": "早报", "prompt": "总结昨天", "schedule_kind": "daily", "daily_time": "08:00"})
    assert created.status_code == 200
    task = created.json()["task"]
    assert task["next_run_at"] and task["running"] is False
    assert client.patch(f"/api/ai/tasks/{task['id']}", json={"daily_time": "bad"}).status_code == 400
    assert client.get(f"/api/ai/tasks/{task['id']}/runs").json()["runs"] == []
    assert client.delete(f"/api/ai/tasks/{task['id']}").json()["deleted"] is True


def test_token_and_remote_requests_are_refused(client, tmp_path):
    assert client.get("/api/ai/settings", headers={"Authorization": "Bearer some-mcp-token"}).status_code == 403
    assert client.get("/api/ai/tasks", headers={"X-MCP-Token": "some-mcp-token"}).status_code == 403
    app = FastAPI()
    app.include_router(ai_router.router)
    with TestClient(app, client=("192.168.1.20", 50000)) as remote:
        assert remote.get("/api/ai/settings").status_code == 403


def test_connection_test_offers_a_tool(client, monkeypatch):
    # A model that cannot take function tools must fail the test, not the first question.
    provider = configure(client)
    fakes = []

    def fake_build(provider, key, model):
        fakes.append(FakeClient([step(text="OK")]))
        fakes[-1].wire = "responses"
        return fakes[-1]

    monkeypatch.setattr(ai_router, "build_client", fake_build)
    result = client.post(f"/api/ai/settings/providers/{provider['id']}/test", json={}).json()
    assert result["ok"] is True and result["reply"] == "OK" and result["api"] == "responses"
    call = fakes[0].calls[0]
    assert call["allow_tools"] is True and list(call["tools"]) == ["connectivity_probe"]


def test_openai_endpoint_type_round_trips_through_the_api(client):
    created = client.post("/api/ai/settings/providers", json={
        "kind": "openai", "base_url": "https://api.openai.com/v1", "models": ["m"], "api_key": FAKE_KEY,
    }).json()["provider"]
    assert created["openai_api"] == "" and created["openai_api_effective"] == "responses"
    updated = client.put(f"/api/ai/settings/providers/{created['id']}", json={"openai_api": "chat"}).json()["provider"]
    assert updated["openai_api"] == "chat" and updated["openai_api_effective"] == "chat" and updated["has_key"] is True
    assert client.put(f"/api/ai/settings/providers/{created['id']}", json={"openai_api": "bogus"}).status_code == 400
