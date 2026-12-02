"""Local semantic search over chat history (fork feature).

Model download and the first index build only start through these routes.
At startup the router starts `auto_update`, which keeps an *existing* index
current after syncs. All computation is local.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from ..chat_helpers import _load_contact_rows, _pick_display_name, _resolve_account_dir
from ..chat_search_index import get_chat_search_index_status
from .. import local_edits
from ..semantic_search import builder, models
from ..semantic_search.auto_update import AUTO_UPDATER
from ..semantic_search.search import (
    SearchUnavailable,
    keyword_candidates,
    open_index,
    render_results,
    rrf_fuse,
    semantic_candidates,
)
from ..semantic_search.store import IndexStore

router = APIRouter()


# Router event handlers are merged into the app by `app.include_router`.
@router.on_event("startup")
def _start_auto_update() -> None:
    AUTO_UPDATER.start()


@router.on_event("shutdown")
def _stop_auto_update() -> None:
    AUTO_UPDATER.stop()

_PREFIX = "/api/semantic-search"


def _csv(value: Optional[str]) -> list[str]:
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def _unavailable(exc: SearchUnavailable) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})


def _index_status(account_dir: Path) -> dict[str, Any]:
    store = IndexStore(account_dir)
    if not store.exists():
        return {"exists": False, "ready": False}
    conn = store.connect_reader()
    try:
        meta = store.get_meta(conn)
        chats = live = 0
        if meta:  # empty while a first build is still creating the schema
            chats = int(conn.execute("SELECT count(*) FROM chat").fetchone()[0])
            live = int(conn.execute("SELECT count(*) FROM chunk WHERE live = 1").fetchone()[0])
    finally:
        conn.close()
    gen = int(meta.get("current_gen") or 0)
    model_ok = meta.get("published_model_key") == models.active_model().key
    return {
        "exists": True,
        "ready": bool(gen and model_ok),
        "generation": gen,
        "modelKey": meta.get("published_model_key", ""),
        "modelMatches": model_ok,
        "publishedAt": int(meta.get("published_at") or 0) or None,
        "publishedChunks": int(meta.get("published_chunks") or 0),
        "publishedChats": int(meta.get("published_chats") or 0),
        "chatsIndexed": chats,
        "liveChunks": live,
        "diskBytes": store.disk_bytes(),
    }


@router.get(f"{_PREFIX}/status", summary="语义搜索：模型、索引与构建状态")
def semantic_status(account: Optional[str] = None):
    account_dir = _resolve_account_dir(account)
    keyword = get_chat_search_index_status(account_dir).get("index") or {}
    return {
        "status": "success",
        "account": account_dir.name,
        "model": models.model_status(),
        "index": _index_status(account_dir),
        "build": builder.build_state(account_dir),
        "autoUpdate": AUTO_UPDATER.status(account_dir.name),
        "keywordIndexReady": bool(keyword.get("ready")),
    }


@router.get(f"{_PREFIX}/model", summary="语义搜索：嵌入模型状态")
def semantic_model_status():
    return models.model_status()


@router.post(f"{_PREFIX}/model/download", summary="语义搜索：下载嵌入模型（显式操作）")
def semantic_model_download():
    return models.start_model_download()


@router.get(f"{_PREFIX}/build", summary="语义搜索：索引构建进度")
def semantic_build_progress(account: Optional[str] = None):
    return builder.build_state(_resolve_account_dir(account))


@router.post(f"{_PREFIX}/build", summary="语义搜索：开始/继续构建索引（增量）")
def semantic_build_start(
    account: Optional[str] = None,
    rebuild: bool = False,
    max_chats: Optional[int] = None,
    only_usernames: Optional[str] = None,
    include_official: bool = False,
    threads: Optional[int] = None,
):
    account_dir = _resolve_account_dir(account)
    if not models.is_downloaded():
        raise HTTPException(
            status_code=409,
            detail={"code": "model_missing", "message": f"Download the model first: POST {_PREFIX}/model/download"},
        )
    options = builder.BuildOptions(
        rebuild=bool(rebuild),
        max_chats=max_chats if max_chats and max_chats > 0 else None,
        only_usernames=tuple(_csv(only_usernames)) or None,
        include_official=bool(include_official),
        threads=max(1, min(int(threads), 16)) if threads else None,
    )
    return builder.start_build(account_dir, options)


@router.post(f"{_PREFIX}/build/cancel", summary="语义搜索：取消构建（已完成部分保留）")
def semantic_build_cancel(account: Optional[str] = None):
    return builder.cancel_build(_resolve_account_dir(account))


@router.delete(f"{_PREFIX}/index", summary="语义搜索：删除本账号的语义索引")
def semantic_index_delete(account: Optional[str] = None):
    account_dir = _resolve_account_dir(account)
    if builder.is_building(account_dir):
        raise HTTPException(status_code=409, detail={"code": "building", "message": "Cancel the running build first."})
    store = IndexStore(account_dir)
    freed = store.disk_bytes()
    store.delete()
    return {"status": "success", "account": account_dir.name, "freedBytes": freed}


async def _keyword_hits(
    request: Request,
    *,
    account: Optional[str],
    account_dir: Path,
    keywords: str,
    usernames: list[str],
    sender: Optional[str],
    start_time: Optional[int],
    end_time: Optional[int],
) -> tuple[list[dict[str, Any]], str]:
    index = get_chat_search_index_status(account_dir).get("index") or {}
    if not index.get("ready"):
        # Never trigger the multi-GB keyword index build from here.
        return [], "keyword index not built"
    from .chat import search_chat_messages

    try:
        resp = await search_chat_messages(
            request,
            q=keywords,
            account=account,
            username=usernames[0] if len(usernames) == 1 else None,
            sender=sender,
            session_type=None,
            limit=100,
            offset=0,
            start_time=start_time,
            end_time=end_time,
            render_types=None,
            include_hidden=True,
            include_official=False,
            source=None,
            allow_native_enrichment=False,
            session_limit=200,
            per_chat_scan=200,
            scan_limit=20000,
        )
    except HTTPException as exc:  # e.g. a keyword string the FTS query rejects
        return [], f"keyword search rejected the query: {exc.detail}"
    hits = list((resp or {}).get("hits") or [])
    if len(usernames) > 1:
        allowed = set(usernames)
        hits = [h for h in hits if h.get("username") in allowed]
    return hits, str((resp or {}).get("status") or "")


@router.get(f"{_PREFIX}/query", summary="语义搜索：按意思检索聊天片段（可混合关键词）")
async def semantic_query(
    request: Request,
    q: str,
    account: Optional[str] = None,
    k: int = 10,
    usernames: Optional[str] = None,
    sender: Optional[str] = None,
    start_time: Optional[int] = None,
    end_time: Optional[int] = None,
    mode: str = "hybrid",
    keywords: Optional[str] = None,
    max_lines: int = 8,
):
    query = str(q or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Missing q.")
    mode = "semantic" if str(mode).lower() == "semantic" else "hybrid"
    k = max(1, min(int(k), 50))
    chats = _csv(usernames)
    account_dir = _resolve_account_dir(account)
    if not models.is_downloaded():
        raise _unavailable(SearchUnavailable("model_missing", "Semantic search model is not downloaded."))

    timings: dict[str, float] = {}
    t0 = time.perf_counter()

    def _semantic() -> tuple[Any, Any, list]:
        # Index first: a missing index must not load the ~1 GB model.
        spec = models.active_model()
        conn, index = open_index(IndexStore(account_dir), spec.key)
        try:
            with models.use_embedder(spec) as embedder:
                found = semantic_candidates(
                    conn,
                    index,
                    embedder,
                    query,
                    limit=max(50, 3 * k),
                    usernames=chats or None,
                    start_time=start_time,
                    end_time=end_time,
                    sender=sender,
                )
        except BaseException:
            conn.close()
            raise
        return conn, index, found

    try:
        conn, index, semantic = await run_in_threadpool(_semantic)
    except SearchUnavailable as exc:
        raise _unavailable(exc) from exc
    try:
        timings["semanticMs"] = round((time.perf_counter() - t0) * 1000, 1)

        keyword_info: dict[str, Any] = {"used": False}
        keyword = []
        if mode == "hybrid":
            t1 = time.perf_counter()
            hits, kw_status = await _keyword_hits(
                request,
                account=account,
                account_dir=account_dir,
                keywords=str(keywords or query),
                usernames=chats,
                sender=sender,
                start_time=start_time,
                end_time=end_time,
            )
            keyword = await run_in_threadpool(keyword_candidates, conn, index, hits)
            keyword_info = {"used": True, "status": kw_status, "messageHits": len(hits), "chunkHits": len(keyword)}
            timings["keywordMs"] = round((time.perf_counter() - t1) * 1000, 1)
            ranked = rrf_fuse(semantic, keyword)
        else:
            for rank, cand in enumerate(semantic, start=1):
                cand.semantic_rank, cand.score = rank, float(cand.semantic_score or 0.0)
            ranked = list(semantic)

        results = await run_in_threadpool(
            render_results, conn, ranked[:k], query, max_lines=max(1, min(max_lines, 30)),
            chunk_filter=local_edits.chunk_line_filter(account_dir),  # hidden / edited messages
        )
    finally:
        conn.close()

    names = _load_contact_rows(account_dir / "contact.db", list({r["username"] for r in results}))
    for item in results:
        item["chatName"] = _pick_display_name(names.get(item["username"]), item["username"])
    timings["totalMs"] = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "status": "success",
        "account": account_dir.name,
        "mode": mode,
        "k": k,
        "index": {"generation": index.gen, "chunks": index.size, "modelKey": index.model_key},
        "keyword": keyword_info,
        "timings": timings,
        "results": results,
    }
