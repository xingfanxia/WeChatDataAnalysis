"""The MCP server: tools/resources/prompts from the registry, in-process and over Streamable HTTP."""

from __future__ import annotations

import asyncio
import base64
import io

import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from wechat_decrypt_tool import access_control as ac
from wechat_decrypt_tool.agent_api import mcp_server
from wechat_decrypt_tool.agent_api.registry import ToolContext, list_tools

from tests.test_agent_tools import GROUP, FakeApi, fake_pictures


def _server(api: FakeApi):
    return mcp_server.build_server(lambda: ToolContext(api=api, caller="mcp", pictures=fake_pictures(api)))


def test_inprocess_tools_resources_prompts():
    from PIL import Image

    api = FakeApi()
    buffer = io.BytesIO()
    Image.new("RGB", (64, 32), (1, 2, 3)).save(buffer, format="PNG")
    api.image_bytes = buffer.getvalue()
    image_msg = next(m for m in api.messages if m["renderType"] == "image")

    async def scenario():
        async with Client(_server(api)) as client:
            tools = await client.list_tools()
            listed = await client.call_tool("wechat_list_sessions", {"limit": 2})
            image = await client.call_tool("wechat_get_image", {"ref": f"[[msg:{GROUP}|{image_msg['id']}]]"})
            bad = await client.call_tool("wechat_get_messages", {"chat": GROUP, "nope": 1})
            resources = await client.list_resources()
            guide = await client.read_resource(mcp_server.GUIDE_URI)
            prompts = await client.list_prompts()
            prompt = await client.get_prompt(mcp_server.GUIDE_PROMPT)
            return tools, listed, image, bad, resources, guide, prompts, prompt

    tools, listed, image, bad, resources, guide, prompts, prompt = asyncio.run(scenario())
    names = {t.name for t in tools.tools}
    assert names == {t.name for t in list_tools()}
    by_name = {t.name: t for t in tools.tools}
    assert by_name["wechat_get_messages"].annotations.read_only_hint is True
    assert by_name["wechat_start_export"].annotations.read_only_hint is False
    assert listed.is_error is False and "Fixture Dinner Club" in listed.content[0].text
    assert listed.structured_content is None  # compact text only, unless opted in
    kinds = [c.type for c in image.content]
    assert kinds == ["text", "image"]
    assert base64.b64decode(image.content[1].data)
    assert bad.is_error is True and "Unknown argument" in bad.content[0].text
    assert [str(r.uri) for r in resources.resources] == [mcp_server.GUIDE_URI]
    assert "wechat_search_messages" in guide.contents[0].text
    assert [p.name for p in prompts.prompts] == [mcp_server.GUIDE_PROMPT]
    assert "wechat_" in prompt.messages[0].content.text


def test_structured_content_opt_in(monkeypatch):
    monkeypatch.setenv(mcp_server.ENV_STRUCTURED, "1")
    from wechat_decrypt_tool.agent_api.registry import ToolResult

    result = mcp_server.to_call_result(ToolResult(text="t", structured={"a": 1}))
    assert result.structured_content == {"a": 1}


@pytest.fixture
def http_app(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv(ac.ENV_TOKEN_KEY, raising=False)
    ac.STORE.reset_cache()
    from wechat_decrypt_tool.routers import mcp as mcp_router

    monkeypatch.setattr(mcp_router, "InternalApi", lambda *a, **k: FakeApi())
    endpoint = mcp_router.McpHttpEndpoint()
    app = FastAPI()
    app.add_route("/mcp", endpoint, methods=["GET", "POST", "DELETE"])
    ac.install_access_control(app)
    yield app, endpoint
    ac.STORE.reset_cache()


def test_streamable_http_round_trip_with_token(http_app):
    app, endpoint = http_app

    async def scenario():
        transport = httpx2.ASGITransport(app=app, client=("127.0.0.1", 40000))
        http = httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:10494", headers={"Authorization": f"Bearer {ac.get_token()}"})
        try:
            async with Client(streamable_http_client("http://127.0.0.1:10494/mcp", http_client=http)) as client:
                tools = await client.list_tools()
                result = await client.call_tool("wechat_get_messages", {"chat": GROUP, "limit": 3})
            unauth = await httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:10494").post(
                "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
            return tools, result, unauth.status_code
        finally:
            await endpoint.shutdown()

    tools, result, unauth_status = asyncio.run(scenario())
    assert len(tools.tools) == len(list_tools())
    assert result.is_error is False
    assert result.content[0].text.count("[[msg:") == 3
    assert unauth_status == 401
