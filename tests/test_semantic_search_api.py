"""Semantic search HTTP routes and the agent tool, over a synthetic index (fake embedder)."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_semantic_search import FAST, FakeEmbedder, FakeSource, synthetic_chats

import wechat_decrypt_tool.routers.chat as chat_router
from wechat_decrypt_tool.agent_api.internal_api import InternalApi
from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool
from wechat_decrypt_tool.agent_api.tools import semantic as _semantic_tool  # noqa: F401  (registers the tool)
from wechat_decrypt_tool.routers import semantic_search as route
from wechat_decrypt_tool.semantic_search import models
from wechat_decrypt_tool.semantic_search import store as store_mod
from wechat_decrypt_tool.semantic_search.builder import run_build
from wechat_decrypt_tool.semantic_search.store import IndexStore


@pytest.fixture
def app(tmp_path, monkeypatch):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    store_mod._CACHE.clear()
    monkeypatch.setattr(route, "_resolve_account_dir", lambda account: tmp_path)
    monkeypatch.setattr(models, "is_downloaded", lambda spec=None: True)
    monkeypatch.setattr(models, "_load", lambda spec, threads: FakeEmbedder())
    fake_spec = dataclasses.replace(models.CPU_MODEL, key=FakeEmbedder.model_key, dim=FakeEmbedder.dim)
    monkeypatch.setattr(models, "active_model", lambda: fake_spec)
    monkeypatch.setattr(models, "_EMBEDDERS", {})
    monkeypatch.setattr(models, "_LAST_USED", {})
    monkeypatch.setattr(models, "_LEASES", {})
    monkeypatch.setattr(route, "get_chat_search_index_status", lambda account_dir, **kw: {"index": {"ready": False}})
    monkeypatch.setattr(route, "_load_contact_rows", lambda path, names: {u: {"remark": f"Name-{u}"} for u in names})
    application = FastAPI()
    application.include_router(route.router)
    return application


def get(app, path, **params):
    return TestClient(app).get(path, params=params)


def test_semantic_query_returns_excerpts_with_message_ids(app):
    resp = get(app, "/api/semantic-search/query", q="搬家公司", mode="semantic", k=2)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    top = body["results"][0]
    assert top["username"] == "alice" and top["chatName"] == "Name-alice"
    assert top["matchedBy"] == ["semantic"] and top["semanticRank"] == 1
    assert top["citationMessageId"] == "message_0:Msg_alice:3"  # line with most query overlap
    assert "搬家公司" in top["snippet"][top["citationLine"]]
    assert top["firstMessageId"] == "message_0:Msg_alice:1" and top["lastMessageId"] == "message_0:Msg_alice:3"
    assert any("搬家公司" in line for line in top["snippet"])
    assert body["keyword"] == {"used": False}
    assert len(body["results"]) == 2


def test_filters_pass_through_the_route(app):
    body = get(app, "/api/semantic-search/query", q="搬家", usernames="dave", mode="semantic").json()
    assert {r["username"] for r in body["results"]} == {"dave"}
    body = get(app, "/api/semantic-search/query", q="数据", sender="carol", mode="semantic").json()
    assert [r["username"] for r in body["results"]] == ["team@chatroom"]
    body = get(app, "/api/semantic-search/query", q="搬家", end_time=1_699_000_000, mode="semantic").json()
    assert body["results"] == []


def test_hybrid_fuses_keyword_hits(app, monkeypatch):
    monkeypatch.setattr(route, "get_chat_search_index_status", lambda account_dir, **kw: {"index": {"ready": True}})
    team_msg = synthetic_chats()["team@chatroom"][1]
    calls = []

    async def fake_search(request, **kwargs):
        calls.append(kwargs)
        return {"status": "success", "hits": [{"username": "team@chatroom", "id": team_msg.msg_id, "createTime": team_msg.create_time}]}

    monkeypatch.setattr(chat_router, "search_chat_messages", fake_search)
    body = get(app, "/api/semantic-search/query", q="搬家公司", keywords="增长", k=5).json()
    assert calls[0]["q"] == "增长" and calls[0]["allow_native_enrichment"] is False
    assert body["keyword"]["used"] and body["keyword"]["chunkHits"] == 1
    team = next(r for r in body["results"] if r["username"] == "team@chatroom")
    assert "keyword" in team["matchedBy"] and team["citationMessageId"] == team_msg.msg_id
    assert body["results"][0]["username"] in {"alice", "team@chatroom"}


def test_unavailable_states_return_409_with_codes(app, tmp_path, monkeypatch):
    resp = TestClient(app).delete("/api/semantic-search/index")
    assert resp.status_code == 200 and resp.json()["freedBytes"] > 0
    resp = get(app, "/api/semantic-search/query", q="搬家")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "index_missing"

    monkeypatch.setattr(models, "is_downloaded", lambda spec=None: False)
    resp = get(app, "/api/semantic-search/query", q="搬家")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "model_missing"
    resp = TestClient(app).post("/api/semantic-search/build")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "model_missing"


def test_agent_tool_through_registry(app):
    context = ToolContext(api=InternalApi(app))
    result = asyncio.run(call_tool("wechat_semantic_search", {"query": "搬家公司", "mode": "semantic", "limit": 2}, context))
    assert not result.is_error, result.text
    assert "[[msg:alice|message_0:Msg_alice:3]]" in result.text
    assert "Name-alice (direct, username=alice)" in result.text
    assert len(result.structured["results"]) == 2


def test_agent_tool_explains_missing_index(app):
    TestClient(app).delete("/api/semantic-search/index")
    context = ToolContext(api=InternalApi(app))
    result = asyncio.run(call_tool("wechat_semantic_search", {"query": "搬家"}, context))
    assert result.is_error
    assert "not been built" in result.text and "POST /api/semantic-search/build" in result.text


def test_another_active_model_explains_the_rebuild(app, monkeypatch):
    other = dataclasses.replace(models.CPU_MODEL, key="other-model")
    monkeypatch.setattr(models, "active_model", lambda: other)
    monkeypatch.setattr(models, "selection", lambda: {"model": "other-model", "reason": "GPU runtime not installed"})
    status = get(app, "/api/semantic-search/status").json()
    assert status["index"]["modelMatches"] is False and status["model"]["key"] == "other-model"
    assert status["model"]["selection"]["reason"] == "GPU runtime not installed"
    resp = get(app, "/api/semantic-search/query", q="搬家")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "index_model_mismatch"
    result = asyncio.run(call_tool("wechat_semantic_search", {"query": "搬家"}, ToolContext(api=InternalApi(app))))
    assert result.is_error
    assert FakeEmbedder.model_key in result.text and "other-model" in result.text
    assert "GPU runtime not installed" in result.text and "rebuild=true" in result.text


def test_status_and_query_while_a_first_build_is_creating_the_schema(app, tmp_path):
    import sqlite3

    TestClient(app).delete("/api/semantic-search/index")
    (tmp_path / "semantic_index").mkdir()
    sqlite3.connect(tmp_path / "semantic_index" / "index.sqlite").close()  # file exists, no tables yet
    body = get(app, "/api/semantic-search/status").json()
    assert body["index"]["exists"] is True and body["index"]["ready"] is False and body["index"]["chatsIndexed"] == 0
    resp = get(app, "/api/semantic-search/query", q="搬家")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "index_missing"
