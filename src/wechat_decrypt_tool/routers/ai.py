"""HTTP API of the built-in AI assistant (`/api/ai/...`).

Only the local UI may use these routes: they hold provider keys and send chat
content to an external provider, so requests carrying an API/MCP token or
coming from another host are refused here regardless of the global access
rules.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..ai.agent import assistant_tools, tool_label
from ..ai.llm import LLMError, ToolDef, build_client
from ..ai.service import SERVICE, ServiceError
from ..ai.settings import SETTINGS, SettingsError

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


async def _local_ui_only(request: Request) -> None:
    if request.headers.get("authorization") or request.headers.get("x-mcp-token"):
        raise HTTPException(status_code=403, detail="AI 助手接口只对本机界面开放，不接受 API Token。")
    host = request.client.host if request.client else ""
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="AI 助手接口只对本机界面开放。")


async def _startup() -> None:
    SERVICE.start_scheduler()


async def _shutdown() -> None:
    await SERVICE.stop_scheduler()


router = APIRouter(prefix="/api/ai", dependencies=[Depends(_local_ui_only)], on_startup=[_startup], on_shutdown=[_shutdown])


def _fail(exc: Exception) -> HTTPException:
    status = getattr(exc, "status", 400) or 400
    return HTTPException(status_code=status, detail=str(exc))


def _public_message(message: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in message.items() if k != "model_content"}


# -- status & settings ---------------------------------------------------------


@router.get("/status", summary="AI 助手状态")
async def ai_status() -> dict[str, Any]:
    providers = SETTINGS.providers()
    default_id = SETTINGS.default_provider_id()
    default = next((p for p in providers if p.id == default_id), None)
    return {
        "configured": SETTINGS.is_configured(),
        "providers": len(providers),
        "default_provider": SETTINGS.public_provider(default) if default else None,
        "tools": len(assistant_tools()),
    }


@router.get("/tools", summary="助手可用的工具")
async def ai_tools() -> dict[str, Any]:
    return {
        "tools": [
            {"name": spec.name, "title": spec.title, "label": tool_label(spec), "read_only": spec.read_only}
            for spec in assistant_tools()
        ]
    }


@router.get("/settings", summary="AI 服务商设置（Key 只返回掩码）")
async def get_settings() -> dict[str, Any]:
    return SETTINGS.public_settings()


def _provider_fields(body: dict[str, Any]) -> dict[str, Any]:
    keys = ("name", "kind", "base_url", "models", "default_model", "effort", "refusal_fallback", "openai_api")
    return {k: body[k] for k in keys if k in body}


@router.post("/settings/providers", summary="添加服务商")
async def create_provider(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        provider = SETTINGS.upsert(_provider_fields(body), api_key=body.get("api_key"))
    except SettingsError as exc:
        raise _fail(exc)
    return {"provider": SETTINGS.public_provider(provider), "settings": SETTINGS.public_settings()}


@router.put("/settings/providers/{provider_id}", summary="修改服务商")
async def update_provider(provider_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if SETTINGS.get(provider_id) is None:
        raise HTTPException(status_code=404, detail="服务商不存在。")
    fields = _provider_fields(body)
    fields["id"] = provider_id
    try:
        provider = SETTINGS.upsert(fields, api_key=body.get("api_key"), clear_key=bool(body.get("clear_key")))
    except SettingsError as exc:
        raise _fail(exc)
    return {"provider": SETTINGS.public_provider(provider), "settings": SETTINGS.public_settings()}


@router.delete("/settings/providers/{provider_id}", summary="删除服务商")
async def delete_provider(provider_id: str) -> dict[str, Any]:
    SETTINGS.delete(provider_id)
    return {"settings": SETTINGS.public_settings()}


@router.put("/settings/share-file-text", summary="是否允许把文件正文发给服务商（默认关闭）")
async def set_share_file_text(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from ..agent_api.internal_api import is_internal_scope

    if is_internal_scope(request.scope):  # fork: an agent tool can never change what the assistant may send
        raise HTTPException(status_code=403, detail="这个设置只能在本机界面里修改。")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="`enabled` must be true or false.")
    SETTINGS.set_share_file_text(enabled)
    return {"settings": SETTINGS.public_settings()}


@router.put("/settings/default", summary="设为默认服务商")
async def set_default_provider(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        SETTINGS.set_default(str(body.get("provider_id") or ""))
    except SettingsError as exc:
        raise _fail(exc)
    return {"settings": SETTINGS.public_settings()}


# Offered (and never run) during the connection test, so a model that cannot take
# function tools on this endpoint fails the test instead of the first question.
_PROBE_TOOL = ToolDef(
    "connectivity_probe",
    "Unused. Present only to check that this model accepts function tools. Do not call it.",
    {"type": "object", "properties": {}},
)


@router.post("/settings/providers/{provider_id}/test", summary="测试服务商连接")
async def test_provider(provider_id: str, body: Optional[dict[str, Any]] = Body(None)) -> dict[str, Any]:
    try:
        provider, key = SETTINGS.resolve(provider_id)
        client = build_client(provider, key, (body or {}).get("model"))
    except (SettingsError, LLMError) as exc:
        return {"ok": False, "error": str(exc)}
    # Which OpenAI endpoint is used ("chat" / "responses"; empty for Claude).
    api = getattr(client, "wire", "")
    started = time.monotonic()
    text = ""
    try:
        async for event in client.stream_turn(
            system="This is a connectivity check. Reply with the single word OK.",
            messages=[{"role": "user", "text": "ping"}],
            tools=[_PROBE_TOOL],
            allow_tools=True,
        ):
            if event.kind == "text":
                text += event.text
    except LLMError as exc:
        return {"ok": False, "error": str(exc), "model": client.model, "api": api}
    return {"ok": True, "model": client.model, "api": api, "elapsed_ms": int((time.monotonic() - started) * 1000), "reply": text[:40]}


@router.post("/settings/providers/{provider_id}/models", summary="从服务商获取模型列表")
async def fetch_provider_models(provider_id: str) -> dict[str, Any]:
    provider = SETTINGS.get(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="服务商不存在。")
    key = SETTINGS.api_key(provider_id)
    try:
        client = build_client(provider, key, provider.default_model or "placeholder")
        models = await client.list_models()
    except LLMError as exc:
        return {"ok": False, "error": str(exc), "models": []}
    return {"ok": True, "models": sorted(set(models))}


# -- conversations -------------------------------------------------------------


@router.get("/conversations", summary="对话列表")
async def list_conversations(q: str = "") -> dict[str, Any]:
    return {"conversations": SERVICE.store.list_conversations(q)}


@router.get("/conversations/{conversation_id}", summary="对话详情")
async def get_conversation(conversation_id: str) -> dict[str, Any]:
    conversation = SERVICE.store.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="对话不存在。")
    messages = [_public_message(m) for m in SERVICE.store.list_messages(conversation_id)]
    running = next((r.id for r in SERVICE.runs.values() if r.conversation_id == conversation_id and not r.finished), None)
    return {"conversation": conversation, "messages": messages, "running_run_id": running}


@router.patch("/conversations/{conversation_id}", summary="重命名对话")
async def rename_conversation(conversation_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="标题不能为空。")
    conversation = SERVICE.store.update_conversation(conversation_id, title=title)
    if conversation is None:
        raise HTTPException(status_code=404, detail="对话不存在。")
    return {"conversation": conversation}


@router.delete("/conversations/{conversation_id}", summary="删除对话")
async def delete_conversation(conversation_id: str) -> dict[str, Any]:
    for run in list(SERVICE.runs.values()):
        if run.conversation_id == conversation_id:
            run.cancel.set()
    return {"deleted": SERVICE.store.delete_conversation(conversation_id)}


# -- chat (SSE) ----------------------------------------------------------------


def _sse(event: dict[str, Any]) -> str:
    payload = dict(event)
    if payload.get("type") in ("meta",) and isinstance(payload.get("user_message"), dict):
        payload["user_message"] = _public_message(payload["user_message"])
    if payload.get("type") == "done" and isinstance(payload.get("message"), dict):
        payload["message"] = _public_message(payload["message"])
    return f"event: {payload.get('type', 'message')}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat", summary="提问（SSE 流式返回）")
async def chat(body: dict[str, Any] = Body(...)) -> StreamingResponse:
    try:
        run = SERVICE.start_chat(body)
    except ServiceError as exc:
        raise _fail(exc)

    async def stream():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(run.queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if event is None:
                    break
                yield _sse(event)
        finally:
            if not run.finished:
                # Client went away: stop the run (saved as cancelled) in the background.
                run.cancel.set()
                asyncio.get_event_loop().create_task(SERVICE.stop_run(run))
            SERVICE.forget_run(run.id)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/cancel", summary="停止生成")
async def cancel_run(run_id: str) -> dict[str, Any]:
    return {"cancelled": SERVICE.cancel_run(run_id)}


# -- tasks ---------------------------------------------------------------------


def _task_view(task: dict[str, Any]) -> dict[str, Any]:
    return {**task, "running": SERVICE.task_running(task["id"])}


@router.get("/tasks", summary="任务列表")
async def list_tasks() -> dict[str, Any]:
    return {"tasks": [_task_view(t) for t in SERVICE.store.list_tasks()]}


@router.post("/tasks", summary="新建任务")
async def create_task(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return {"task": _task_view(SERVICE.create_task(body))}
    except ServiceError as exc:
        raise _fail(exc)


@router.patch("/tasks/{task_id}", summary="修改任务")
async def update_task(task_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return {"task": _task_view(SERVICE.update_task(task_id, body))}
    except ServiceError as exc:
        raise _fail(exc)


@router.delete("/tasks/{task_id}", summary="删除任务")
async def delete_task(task_id: str) -> dict[str, Any]:
    return {"deleted": SERVICE.store.delete_task(task_id)}


@router.post("/tasks/{task_id}/run", summary="立即运行任务")
async def run_task(task_id: str) -> dict[str, Any]:
    try:
        run = SERVICE.run_task_soon(task_id, trigger="manual")
    except ServiceError as exc:
        raise _fail(exc)
    return {"run": run}


@router.get("/tasks/{task_id}/runs", summary="任务运行历史")
async def list_task_runs(task_id: str) -> dict[str, Any]:
    if SERVICE.store.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return {"runs": SERVICE.store.list_runs(task_id)}


@router.get("/task-runs/{run_id}", summary="任务运行结果")
async def get_task_run(run_id: str) -> dict[str, Any]:
    run = SERVICE.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在。")
    return {"run": run}
