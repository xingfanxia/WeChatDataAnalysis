"""Fork: status, manual trigger and new-message long-poll for standalone sync."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request

from ..chat_helpers import _resolve_account_dir
from ..path_fix import PathFixRoute
from ..standalone_sync import STANDALONE_SYNC
from ..standalone_sync.waiter import wait_for_messages

router = APIRouter(route_class=PathFixRoute)

WAIT_MAX_SECONDS = 50.0
WAIT_MAX_MESSAGES = 500


@router.get("/api/standalone-sync/status", summary="独立模式数据库同步状态")
def get_standalone_sync_status(account: Optional[str] = None):
    status = STANDALONE_SYNC.status()
    name = str(account or "").strip()
    if name:
        status["accounts"] = [STANDALONE_SYNC.account_status(name)]
    return {"status": "success", **status}


@router.post("/api/standalone-sync/run", summary="立即同步微信数据库")
async def run_standalone_sync(account: Optional[str] = None, full: bool = False, wait: bool = True):
    name = str(account or "").strip() or None
    finished = await asyncio.to_thread(STANDALONE_SYNC.run_now, name, full=bool(full), wait=bool(wait), timeout=180.0)
    if wait and not finished:
        raise HTTPException(status_code=504, detail="Sync is still running; check /api/standalone-sync/status.")
    status = STANDALONE_SYNC.status()
    if name:
        status["accounts"] = [STANDALONE_SYNC.account_status(name)]
    return {"status": "success", "finished": bool(finished), **status}


@router.get("/api/standalone-sync/messages/wait", summary="等待新消息（长轮询）")
async def wait_for_new_messages(
    request: Request,
    account: Optional[str] = None,
    usernames: Optional[str] = None,
    include_official: bool = False,
    cursor: Optional[str] = None,
    timeout: float = 25.0,
    limit: int = 100,
):
    """Block until synced new messages arrive in the chosen chats, or `timeout` seconds.

    Pass the returned `cursor` back to continue without gaps. Works on any
    backend sharing the data directory (the syncing one or a follower).
    """

    # Lazy: the chat routers import this package.
    from .chat import list_chat_messages
    from .chat_realtime_sse import _message_in_range, _message_local_id

    account_dir = _resolve_account_dir(account)
    wanted = {u.strip() for u in str(usernames or "").split(",") if u.strip()}

    async def fetch(event: dict[str, Any], after_local_id: int) -> list[dict[str, Any]]:
        page = await asyncio.to_thread(
            list_chat_messages,
            request,
            username=event["username"],
            account=account_dir.name,
            limit=min(WAIT_MAX_MESSAGES, int(event.get("count") or 0) + 20),
            offset=0,
            order="desc",
            render_types=None,
            filter_mode=None,
            scan_offset=0,
            scan_limit=WAIT_MAX_MESSAGES,
            source="decrypted",
        )
        rows = [
            m for m in page.get("messages") or []
            if isinstance(m, dict) and _message_in_range(m, event) and _message_local_id(m) > after_local_id
        ]
        return sorted(rows, key=_message_local_id)

    result = await wait_for_messages(
        account=account_dir.name,
        usernames=wanted or None,
        include_official=bool(include_official),
        cursor=cursor,
        timeout=max(0.0, min(WAIT_MAX_SECONDS, float(timeout))),
        limit=max(1, min(WAIT_MAX_MESSAGES, int(limit))),
        fetch=fetch,
        hub=STANDALONE_SYNC.events,
    )
    return {"status": "success", "account": account_dir.name, **result}
