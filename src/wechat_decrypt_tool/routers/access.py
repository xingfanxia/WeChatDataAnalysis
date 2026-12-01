"""API token, extra /mcp host names and client connection info (fork).

Everything here is for the local settings dialog. The access middleware already
limits non-/mcp routes to trusted loopback UI requests; `_require_local`
repeats the check so these routes stay local-only even if that changes.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import access_control as ac
from ..app_paths import get_output_dir
from ..logging_config import get_logger
from ..runtime_settings import read_effective_backend_port

logger = get_logger(__name__)

router = APIRouter()

MCP_SERVER_NAME = "wechat"
TOKEN_ENV_VAR = "WECHAT_MCP_TOKEN"


class McpHostsRequest(BaseModel):
    hosts: list[str] = Field(default_factory=list, max_length=ac.MAX_ALLOWED_HOSTS * 2)


def _require_local(request: Request) -> None:
    if not ac.is_trusted_local(request.scope):
        raise HTTPException(status_code=403, detail="Only available in the app on this computer.")


def _request_port(request: Request) -> int:
    server = request.scope.get("server")
    if server and len(server) >= 2 and server[1]:
        return int(server[1])
    port, _ = read_effective_backend_port(default=10400)
    return int(port)


def _repo_root() -> Path | None:
    root = Path(__file__).resolve().parents[3]
    return root if (root / "mcp_stdio.py").is_file() else None


def _stdio_launch() -> dict[str, Any]:
    # The stdio server reads the same output directory as this running backend.
    output = ["--output-dir", str(get_output_dir().resolve())]
    root = _repo_root()
    if root is not None:
        return {
            "command": "uv",
            "args": ["run", "--directory", str(root), "--no-sync", "python", "mcp_stdio.py", *output],
            "available": True,
        }
    if getattr(sys, "frozen", False):
        return {"command": "", "args": [], "available": False}
    return {"command": sys.executable, "args": ["-m", "wechat_decrypt_tool.agent_api.stdio", *output], "available": True}


@router.get("/api/access/token", summary="读取 MCP API Token（仅本机界面）")
async def access_token(request: Request, response: Response):
    _require_local(request)
    response.headers["Cache-Control"] = "no-store"
    return {"status": "success", "token": ac.get_token(), "source": ac.token_source()}


@router.post("/api/access/token/rotate", summary="重新生成 MCP API Token（仅本机界面）")
async def access_rotate_token(request: Request, response: Response):
    _require_local(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        token = ac.rotate_token()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "success", "token": token, "source": ac.token_source()}


@router.put("/api/access/mcp-hosts", summary="设置 /mcp 额外允许的 Host（隧道域名，仅本机界面）")
async def access_set_mcp_hosts(req: McpHostsRequest, request: Request, response: Response):
    _require_local(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        hosts = ac.set_mcp_allowed_hosts(req.hosts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info("[access] /mcp extra allowed hosts updated count=%d", len(hosts))
    return {"status": "success", "mcpAllowedHosts": hosts}


@router.get("/api/access/connection", summary="MCP 连接信息（仅本机界面）")
async def access_connection(request: Request, response: Response):
    _require_local(request)
    response.headers["Cache-Control"] = "no-store"
    base = f"http://127.0.0.1:{_request_port(request)}"
    return {
        "status": "success",
        "serverName": MCP_SERVER_NAME,
        "mcpUrl": f"{base}{ac.MCP_PATH}",
        "docsUrl": f"{base}/docs",
        "apiBase": f"{base}/api",
        "tokenHeader": "Authorization: Bearer <token>",
        "tokenEnvVar": TOKEN_ENV_VAR,
        "tokenSource": ac.token_source(),
        "mcpAllowedHosts": ac.mcp_allowed_hosts_setting(),
        "mcpAllowedHostsEnv": ac.mcp_allowed_hosts_env(),
        "stdio": _stdio_launch(),
    }
