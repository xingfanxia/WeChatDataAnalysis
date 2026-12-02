"""MCP server over the agent tool registry (official `mcp` SDK, low-level Server).

Tools are listed and dispatched dynamically from `registry.list_tools()`, so a
tool added under `agent_api/tools/` appears over MCP with no change here. The
usage guide (`docs/fork/agent-skill.md`) is exposed as a resource and a prompt.

Transports: `routers/mcp.py` serves Streamable HTTP at `/mcp`; `stdio.py` runs
the same server over stdin/stdout.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any, Callable

import mcp_types as types
from mcp.server.lowlevel import Server

from .. import __version__
from ..logging_config import get_logger
from .registry import ToolContext, ToolResult, call_tool, get_tool, list_tools
from .render import scrub_structured

logger = get_logger(__name__)

SERVER_NAME = "wechat-data-analysis"
GUIDE_URI = "wechat://guide"
GUIDE_PROMPT = "wechat_guide"
GUIDE_PATH = Path(__file__).resolve().parents[3] / "docs" / "fork" / "agent-skill.md"
# structuredContent is off by default: several clients hand it to the model in
# place of the compact text, which multiplies token use. Opt in per process.
ENV_STRUCTURED = "WECHAT_TOOL_MCP_STRUCTURED"
MAX_STRUCTURED_BYTES = 256 * 1024

INSTRUCTIONS = (
    "Read-only access to the owner's WeChat archive (chats, contacts, groups, Moments, favorites, payments). "
    "Resolve a person or group by name with wechat_find_contacts (or pass the name directly to chat tools), "
    "search with wechat_search_messages before paging through history, read ranges with wechat_get_messages, "
    "and cite messages with the [[msg:...]] tags the tools return. Look at pictures with wechat_get_image / "
    "wechat_get_moment_image and read sent files with wechat_read_file. Times are local to the owner's computer. "
    f"Full guide: resource {GUIDE_URI} or prompt {GUIDE_PROMPT}."
)

_FALLBACK_GUIDE = "# Using the WeChat tools\n\n" + INSTRUCTIONS + "\n"


def guide_text() -> str:
    try:
        return GUIDE_PATH.read_text(encoding="utf-8")
    except OSError:
        return _FALLBACK_GUIDE


def _annotations(spec: Any) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        title=spec.title,
        read_only_hint=bool(spec.read_only),
        destructive_hint=False,
        idempotent_hint=bool(spec.read_only),
        open_world_hint=bool(getattr(spec, "open_world", False)),
    )


def mcp_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name=spec.name,
            title=spec.title,
            description=spec.description,
            input_schema=spec.input_schema or {"type": "object", "properties": {}},
            annotations=_annotations(spec),
        )
        for spec in list_tools()
    ]


def to_call_result(result: ToolResult) -> types.CallToolResult:
    content: list[Any] = [types.TextContent(type="text", text=result.text or "")]
    for image in result.images:
        content.append(
            types.ImageContent(type="image", data=base64.b64encode(image.data).decode("ascii"), mime_type=image.mime_type)
        )
    structured = None
    if result.structured is not None and os.environ.get(ENV_STRUCTURED, "").strip() in {"1", "true", "yes"}:
        # Every tool's structured output, scrubbed again at any depth: no raw XML or presentation-only fields.
        clean = scrub_structured(result.structured)
        encoded = json.dumps(clean, ensure_ascii=False, default=str)
        structured = clean if len(encoded.encode("utf-8")) <= MAX_STRUCTURED_BYTES else {"truncated": True}
    return types.CallToolResult(content=content, structured_content=structured, is_error=bool(result.is_error))


def build_server(context_factory: Callable[[], ToolContext]) -> Server:
    """An MCP server whose tools come from the registry; `context_factory` gives each call its context."""

    async def on_list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=mcp_tools())

    async def on_call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        arguments = dict(params.arguments or {})
        logger.info("[mcp] call tool=%s args=%s", params.name, sorted(arguments))
        result = await call_tool(params.name, arguments, context_factory())
        return to_call_result(result)

    async def on_list_resources(ctx: Any, params: Any) -> types.ListResourcesResult:
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    uri=GUIDE_URI,
                    name="wechat-guide",
                    title="How to use the WeChat tools",
                    description="Usage guide for agents: resolving people, searching, paging, citing, limits.",
                    mime_type="text/markdown",
                )
            ]
        )

    async def on_read_resource(ctx: Any, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
        if str(params.uri) != GUIDE_URI:
            raise ValueError(f"Unknown resource: {params.uri}")
        return types.ReadResourceResult(
            contents=[types.TextResourceContents(uri=GUIDE_URI, mime_type="text/markdown", text=guide_text())]
        )

    async def on_list_prompts(ctx: Any, params: Any) -> types.ListPromptsResult:
        return types.ListPromptsResult(
            prompts=[
                types.Prompt(
                    name=GUIDE_PROMPT,
                    title="WeChat tools guide",
                    description="Load the guide for answering questions from the owner's WeChat data.",
                )
            ]
        )

    async def on_get_prompt(ctx: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
        if params.name != GUIDE_PROMPT:
            raise ValueError(f"Unknown prompt: {params.name}")
        return types.GetPromptResult(
            description="Guide for answering questions from the owner's WeChat data.",
            messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=guide_text()))],
        )

    def tool_schema(name: str) -> Any:
        spec = get_tool(name)
        return spec.input_schema if spec else None

    return Server(
        SERVER_NAME,
        version=str(__version__),
        title="WeChat Data Analysis",
        instructions=INSTRUCTIONS,
        get_tool_input_schema=tool_schema,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_read_resource=on_read_resource,
        on_list_prompts=on_list_prompts,
        on_get_prompt=on_get_prompt,
    )
