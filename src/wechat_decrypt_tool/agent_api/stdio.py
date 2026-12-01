"""MCP over stdio, for clients that launch a command instead of connecting to a URL.

Runs the same registry-backed server as `/mcp`, in this process: the backend
app is imported and its routes are called in-process (no socket, no token).
Anyone able to launch this command can already read the output directory, so
it adds no access beyond that. Startup jobs (sync, autosync) do not run here;
the running app keeps the data fresh.

    uv run --directory <repo> --no-sync python mcp_stdio.py [--output-dir <dir>]

`--output-dir` points at the data the running app uses (its `output` folder);
the settings dialog fills it in. Without it, `WECHAT_TOOL_OUTPUT_DIR` /
`WECHAT_TOOL_DATA_DIR` or `./output` apply as for the backend.
"""

from __future__ import annotations

import os


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(description="WeChat Data Analysis MCP server over stdio")
    parser.add_argument("--output-dir", help="the app's output directory (holds databases/ and agent_access.json)")
    args = parser.parse_args(argv)
    if args.output_dir:
        os.environ["WECHAT_TOOL_OUTPUT_DIR"] = os.path.abspath(os.path.expanduser(args.output_dir))
    # Keep stdout for the protocol: the backend logs to its file, not the console.
    os.environ.setdefault("WECHAT_TOOL_ENABLE_CONSOLE_LOG", "0")
    import anyio

    anyio.run(_serve)


async def _serve() -> None:
    from mcp.server.stdio import stdio_server

    # stdio_server diverts fd 1 to stderr while it owns the real stdout, so
    # anything the backend import prints cannot corrupt the protocol stream.
    async with stdio_server() as (read_stream, write_stream):
        from ..api import app
        from .internal_api import InternalApi
        from .mcp_server import build_server
        from .registry import ToolContext

        api = InternalApi(app)
        server = build_server(lambda: ToolContext(api=api, caller="mcp"))
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    main()
