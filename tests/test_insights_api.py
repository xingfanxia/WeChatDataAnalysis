"""Insights HTTP routes, exports and agent tools over a synthetic account."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import time
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_insights_fixture import DAY, build_account

from wechat_decrypt_tool.agent_api.internal_api import InternalApi
from wechat_decrypt_tool.agent_api.registry import ToolContext, call_tool, list_tools
from wechat_decrypt_tool.insights.builder import refresh_account
from wechat_decrypt_tool.insights.service import InsightsService
from wechat_decrypt_tool.routers import insights as route

list_tools()
from wechat_decrypt_tool.agent_api.tools import insights as _insights_tools  # noqa: E402,F401  (registers the tools)

NOW = int(time.time())


@pytest.fixture
def env(tmp_path, monkeypatch):
    output = tmp_path / "output"
    acct = build_account(output, NOW)
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(output))
    monkeypatch.setattr(route, "_resolve_account_dir", lambda account: acct.dir)
    service = InsightsService()
    monkeypatch.setattr(route, "INSIGHTS", service)
    application = FastAPI()
    application.include_router(route.router)
    yield application, acct, output
    service.stop()


def client(app):
    return TestClient(app)


def wait_ready(app, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client(app).get("/api/insights/status").json()
        if body["index"].get("ready"):
            return body
        time.sleep(0.1)
    raise AssertionError(f"index not ready: {body}")


def test_first_use_returns_409_then_builds_in_background(env):
    app, _, _ = env
    resp = client(app).get("/api/insights/contacts")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "index_not_ready"
    status = wait_ready(app)
    assert status["index"]["chats"] == 5 and status["index"]["shards"] == 6 and status["index"]["contactsTracked"] >= 5
    assert status["build"]["hook"]
    body = client(app).get("/api/insights/contacts", params={"inactive_days": 365, "sort": "name", "order": "asc"}).json()
    assert body["total"] == 2 and [i["username"] for i in body["items"]] == ["wxid_bob", "wxid_carol"]
    assert body["items"][0]["avatar"].endswith("username=wxid_bob")
    assert len(body["items"][0]["trend"]) == 12 and sum(body["items"][0]["trend"]) == 0  # Bob's only message is 500 days old


@pytest.fixture
def ready(env):
    app, acct, output = env
    refresh_account(acct.dir, now=NOW)
    return app, acct, output


def test_routes_validate_and_filter(ready):
    app, _, _ = ready
    c = client(app)
    assert c.get("/api/insights/contacts", params={"kind": "nope"}).status_code == 400
    assert c.get("/api/insights/contacts", params={"min_messages": "x"}).status_code == 400
    assert c.get("/api/insights/ranking", params={"period": "not-a-period"}).status_code == 400
    groups = c.get("/api/insights/groups", params={"never_spoke": "true"}).json()
    assert [g["username"] for g in groups["items"]] == ["quiet@chatroom"] and groups["items"][0]["dead"]
    rank = c.get("/api/insights/ranking", params={"kind": "all", "period": "last_30_days"}).json()
    assert [i["username"] for i in rank["items"]] == ["team@chatroom", "wxid_alice"]
    assert sum(rank["items"][1]["trend"]) == 4
    speakers = c.get("/api/insights/groups/speakers", params={"username": "team@chatroom"}).json()
    assert speakers["messages"] == 7 and speakers["items"][0]["username"] == "wxid_alice"
    assert c.get("/api/insights/groups/speakers", params={"username": "wxid_alice"}).status_code == 400
    ann = c.get("/api/insights/groups/announcement", params={"username": "team@chatroom"}).json()
    assert ann["announcement"] == "fixture announcement"
    detail = c.get("/api/insights/chat", params={"username": "wxid_alice"}).json()
    assert detail["contact"]["total"] == 8 and detail["months"]
    calls = c.get("/api/insights/calls", params={"status": "missed"}).json()
    assert calls["total"] == 1 and calls["items"][0]["direction"] == "in"
    assert c.get("/api/insights/calls", params={"q": "alice_id"}).json()["total"] == 2
    assert c.get("/api/insights/calls", params={"q": "bob"}).json()["total"] == 0
    moments = c.get("/api/insights/moments", params={"scope": "all"}).json()
    assert moments["summary"]["people"] == 3
    revokes = c.get("/api/insights/revokes", params={"by": "me"}).json()
    assert revokes["total"] == 1
    labels = c.get("/api/insights/labels").json()
    assert [l["name"] for l in labels["labels"]] == ["同事", "家人"]
    refresh = c.post("/api/insights/refresh").json()
    assert refresh["build"]["status"] in {"scheduled", "running", "idle"}


def test_export_selection_writes_server_named_file_and_downloads_by_id(ready):
    app, _, output = ready
    c = client(app)
    resp = c.post("/api/insights/export", json={"view": "contacts", "format": "csv", "usernames": ["wxid_alice", "wxid_bob"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["rows"] == 2 and body["fileName"] == "insights-contacts.csv"
    files = list((output / "insights_exports").rglob("*.csv"))
    assert [f.parent.name for f in files] == [body["exportId"]]
    download = c.get(body["downloadUrl"])
    assert download.status_code == 200 and "attachment" in download.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(download.content.decode("utf-8-sig"))))
    assert rows[0][0] == "名称" and {r[-1] for r in rows[1:]} == {"wxid_alice", "wxid_bob"}

    groups = c.post("/api/insights/export", json={"view": "groups", "format": "json", "filters": {"never_spoke": "true"}}).json()
    data = json.loads(c.get(groups["downloadUrl"]).content)
    assert [g["username"] for g in data] == ["quiet@chatroom"]

    xlsx = c.post("/api/insights/export", json={"view": "ranking", "format": "xlsx", "filters": {"kind": "all", "period": "last_30_days"}}).json()
    archive = zipfile.ZipFile(io.BytesIO(c.get(xlsx["downloadUrl"]).content))
    assert "xl/worksheets/sheet1.xml" in archive.namelist() and xlsx["rows"] == 2


def test_export_rejects_bad_input_and_foreign_paths(ready, tmp_path):
    app, _, output = ready
    c = client(app)
    assert c.post("/api/insights/export", json={"view": "secrets", "format": "csv"}).status_code == 400
    assert c.post("/api/insights/export", json={"view": "contacts", "format": "exe"}).status_code == 400
    assert c.post("/api/insights/export", json={"view": "contacts", "format": "csv", "path": "/tmp/x"}).status_code == 200  # extra keys ignored
    assert c.get("/api/insights/exports/not-an-id").status_code == 404
    assert c.get("/api/insights/exports/..%2F..%2Fetc").status_code == 404
    body = c.post("/api/insights/export", json={"view": "contacts", "format": "csv"}).json()
    target = output / "insights_exports" / body["exportId"] / body["fileName"]
    target.unlink()
    outside = tmp_path / "outside.csv"
    outside.write_text("secret")
    target.symlink_to(outside)
    assert c.get(body["downloadUrl"]).status_code == 404


# --------------------------------------------------------------------------- agent tools


def run(app, name, args):
    ctx = ToolContext(api=InternalApi(app=app), caller="task")
    return asyncio.run(call_tool(name, args, ctx))


def test_tools_are_registered_read_only_and_bounded():
    specs = {t.name: t for t in list_tools() if t.name in {
        "wechat_filter_contacts", "wechat_rank_contacts", "wechat_find_groups", "wechat_group_speakers", "wechat_contact_changes",
        "wechat_list_calls", "wechat_moments_interactions", "wechat_list_labels", "wechat_list_revokes",
    }}
    assert len(specs) == 9
    for spec in specs.values():
        assert spec.read_only and len(spec.description) > 80
        limit = (spec.input_schema.get("properties") or {}).get("limit")
        assert limit is None or limit["maximum"] <= 200


def test_tool_waits_for_first_build_then_answers(env):
    app, _, _ = env
    result = run(app, "wechat_filter_contacts", {"never": True})
    assert not result.is_error, result.text
    assert "1 friend contacts match" in result.text and "wxid_carol" in result.text and "never" in result.text


def test_tools_render_compact_text_with_paging(ready):
    app, _, _ = ready
    page = run(app, "wechat_filter_contacts", {"sort": "name", "order": "asc", "limit": 1})
    assert "(more: call again with offset=1; 3 in total)" in page.text and page.structured["items"][0]["username"] == "wxid_alice"
    labelled = run(app, "wechat_filter_contacts", {"label": "家人"})
    assert [i["username"] for i in labelled.structured["items"]] == ["wxid_carol"]
    by_source = run(app, "wechat_filter_contacts", {"source": "群聊"})
    assert [i["username"] for i in by_source.structured["items"]] == ["wxid_alice"]
    bad_label = run(app, "wechat_filter_contacts", {"label": "nope"})
    assert bad_label.is_error and "同事" in bad_label.text

    rank = run(app, "wechat_rank_contacts", {"kind": "all", "period": "last_30_days"})
    assert rank.text.startswith("Period ") and "#1 Team" in rank.text and "new" in rank.text

    groups = run(app, "wechat_find_groups", {"dead_days": 180})
    assert "Quiet" in groups.text and "dead" in groups.text and "I never spoke" in groups.text

    speakers = run(app, "wechat_group_speakers", {"group": "team@chatroom", "since": NOW - int(6.5 * DAY), "include_silent": True})
    assert "2 senders" in speakers.text and "Me" in speakers.text

    calls = run(app, "wechat_list_calls", {"chat": "wxid_alice"})
    assert "2 calls" in calls.text and "answered 1:05" in calls.text and "avatar" not in json.dumps(calls.structured)

    moments = run(app, "wechat_moments_interactions", {"mode": "recent", "kind": "comment"})
    assert "nice" in moments.text and "great" in moments.text

    labels = run(app, "wechat_list_labels", {})
    assert "同事 (id=1): 1 friends" in labels.text

    revokes = run(app, "wechat_list_revokes", {"by": "others"})
    assert "revoked by Alice备注" in revokes.text

    changes = run(app, "wechat_contact_changes", {})
    assert "No changes recorded yet" in changes.text
