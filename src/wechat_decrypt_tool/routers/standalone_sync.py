"""Fork: status and manual trigger for standalone sync."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException

from ..path_fix import PathFixRoute
from ..standalone_sync import STANDALONE_SYNC

router = APIRouter(route_class=PathFixRoute)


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
