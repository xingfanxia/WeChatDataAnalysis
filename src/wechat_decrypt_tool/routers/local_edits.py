"""Fork-local message edits: an overlay on the fork's own views; never writes to WeChat (fork).

Routes under `/api/local-edits` (docs/fork/local-edits.md). They change only
`<output>/databases/<account>/local_edits.db`; the mirrored message databases
and WeChat's files are never written. Like every `/api` route they are served
to the local UI only (the MCP token is not accepted, forwarded requests are
refused; see access_control.py). In addition the mutating routes refuse
in-process agent calls, so no MCP or assistant tool can create, change or undo
a local edit.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..agent_api.internal_api import is_internal_scope
from ..chat_helpers import _resolve_account_dir
from ..local_edits import service

_P = "/api/local-edits"

router = APIRouter()


def install_store_error_handler(app: Any) -> None:
    """Every route: a local-edits store that cannot be read is HTTP 503, never "nothing is hidden"."""

    from fastapi.responses import JSONResponse

    from ..local_edits.store import StoreUnreadable

    async def unreadable(_request: Request, exc: StoreUnreadable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": exc.detail}, headers={"Cache-Control": "no-store"})

    app.add_exception_handler(StoreUnreadable, unreadable)


class _Target(BaseModel):
    account: Optional[str] = None
    username: str
    messageId: str


class _Edit(_Target):
    content: Any = None


class _Note(_Target):
    note: Any = None


class _Add(BaseModel):
    account: Optional[str] = None
    username: str
    content: Any = None
    createTime: Any = None
    isSent: Any = None
    senderUsername: Optional[str] = None
    renderType: Optional[str] = None


class _Undo(BaseModel):
    account: Optional[str] = None
    opId: Any = None


class _Chat(BaseModel):
    account: Optional[str] = None
    username: str


def _ui_only(request: Request) -> None:
    if is_internal_scope(request.scope):
        raise HTTPException(
            status_code=403,
            detail={"code": "local_edits_ui_only", "message": "本地修改只能在应用界面里操作，AI 和 MCP 工具不能修改。"},
        )


def _run(fn, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return {"status": "success", **fn(*args, **kwargs)}
    except service.LocalEditError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message}) from None


@router.get(_P, summary="本地修改列表（仅本应用）")
def list_local_edits(account: Optional[str] = None, username: Optional[str] = None, include_undone: bool = False):
    account_dir = _resolve_account_dir(account)
    return {"status": "success", **service.listing(account_dir, username=username or None, include_undone=include_undone)}


@router.post(f"{_P}/edit", summary="修改消息文字（仅本应用）")
def edit_message(body: _Edit, request: Request):
    _ui_only(request)
    return _run(service.edit_message, _resolve_account_dir(body.account), username=body.username,
                message_id=body.messageId, content=body.content)


@router.post(f"{_P}/hide", summary="隐藏消息（仅本应用）")
def hide_message(body: _Target, request: Request):
    _ui_only(request)
    return _run(service.hide_message, _resolve_account_dir(body.account), username=body.username, message_id=body.messageId)


@router.post(f"{_P}/restore", summary="恢复隐藏的消息")
def restore_message(body: _Target, request: Request):
    _ui_only(request)
    return _run(service.restore_message, _resolve_account_dir(body.account), username=body.username,
                message_id=body.messageId)


@router.post(f"{_P}/note", summary="给消息加备注（仅本应用）")
def note_message(body: _Note, request: Request):
    _ui_only(request)
    return _run(service.note_message, _resolve_account_dir(body.account), username=body.username,
                message_id=body.messageId, note=body.note)


@router.post(f"{_P}/add", summary="补录一条文字消息（仅本应用）")
def add_message(body: _Add, request: Request):
    _ui_only(request)
    return _run(service.add_message, _resolve_account_dir(body.account), username=body.username, content=body.content,
                create_time=body.createTime, is_sent=body.isSent, sender_username=body.senderUsername,
                render_type=body.renderType)


@router.post(f"{_P}/undo", summary="撤销一次本地修改")
def undo(body: _Undo, request: Request):
    _ui_only(request)
    return _run(service.undo, _resolve_account_dir(body.account), op_id=body.opId)


@router.post(f"{_P}/reset-message", summary="撤销这条消息的全部本地修改")
def reset_message(body: _Target, request: Request):
    _ui_only(request)
    return _run(service.reset_message, _resolve_account_dir(body.account), username=body.username,
                message_id=body.messageId)


@router.post(f"{_P}/reset-chat", summary="撤销这个会话的全部本地修改")
def reset_chat(body: _Chat, request: Request):
    _ui_only(request)
    return _run(service.reset_chat, _resolve_account_dir(body.account), username=body.username)
