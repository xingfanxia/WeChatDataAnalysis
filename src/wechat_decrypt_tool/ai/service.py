"""Chat runs and scheduled tasks on top of the agent loop.

A chat run is an asyncio task that runs the agent and pushes events into a
queue; the SSE endpoint drains the queue. Cancelling (button or client
disconnect) sets the run's cancel event; the loop stops at the next stream
chunk or tool boundary and the partial answer is saved as `cancelled`.

Tasks are saved prompts with a schedule (daily at HH:MM, every N hours, or
manual). The scheduler advances `next_run_at` before a run starts, so a failed
run is recorded and the schedule simply continues.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..logging_config import get_logger
from .agent import AgentConfig, AgentResult, RegistryTools, ToolRunner, run_agent
from .citations import Ref
from .llm import LLMClient, LLMError, build_client
from .prompts import summary_question, user_turn
from .scope import Scope, ScopeSession
from .settings import SETTINGS, SettingsError, SettingsStore
from .store import STORE, Store

logger = get_logger(__name__)

HISTORY_TURNS = 12
MAX_QUESTION_CHARS = 4000

ClientFactory = Callable[[Any, str, Optional[str]], LLMClient]


class ServiceError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# -- schedule math -------------------------------------------------------------

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_daily_time(value: str) -> tuple[int, int]:
    match = _TIME_RE.match(str(value or "").strip())
    if not match:
        raise ServiceError("每日时间格式应为 HH:MM，例如 09:00。")
    return int(match.group(1)), int(match.group(2))


def compute_next_run(task: dict[str, Any], now: int) -> Optional[int]:
    if not task.get("enabled", True):
        return None
    kind = task.get("schedule_kind")
    if kind == "interval":
        hours = max(1, int(task.get("interval_hours") or 24))
        return now + hours * 3600
    if kind == "daily":
        hour, minute = parse_daily_time(task.get("daily_time") or "09:00")
        current = dt.datetime.fromtimestamp(now)
        candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate.timestamp() <= now:
            candidate = (current + dt.timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return int(candidate.timestamp())
    return None


def normalize_task_fields(data: dict[str, Any], *, partial: bool) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if "name" in data or not partial:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ServiceError("请填写任务名称。")
        fields["name"] = name[:60]
    if "prompt" in data or not partial:
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ServiceError("请填写任务要问的问题。")
        if len(prompt) > MAX_QUESTION_CHARS:
            raise ServiceError("问题太长了。")
        fields["prompt"] = prompt
    if "schedule_kind" in data or not partial:
        kind = str(data.get("schedule_kind") or "manual")
        if kind not in ("daily", "interval", "manual"):
            raise ServiceError("不支持的执行方式。")
        fields["schedule_kind"] = kind
    if "daily_time" in data:
        hour, minute = parse_daily_time(data.get("daily_time"))
        fields["daily_time"] = f"{hour:02d}:{minute:02d}"
    if "interval_hours" in data:
        try:
            hours = int(data.get("interval_hours"))
        except (TypeError, ValueError):
            raise ServiceError("间隔小时数必须是整数。")
        if not 1 <= hours <= 24 * 30:
            raise ServiceError("间隔小时数应在 1 到 720 之间。")
        fields["interval_hours"] = hours
    for key in ("account", "provider_id", "model"):
        if key in data:
            fields[key] = str(data.get(key) or "").strip()
    if "scope" in data:
        fields["scope"] = Scope.from_dict(data.get("scope")).to_dict()
    if "enabled" in data:
        fields["enabled"] = bool(data.get("enabled"))
    return fields


# -- chat runs -----------------------------------------------------------------


@dataclass
class ChatRun:
    id: str
    conversation_id: str
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional[asyncio.Task] = None
    partial: str = ""
    finished: bool = False


def _history(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Ref]]:
    """Earlier turns as neutral messages (text only) plus refs they validly cited."""

    pairs: list[tuple[str, str]] = []
    refs: list[Ref] = []
    pending_user: Optional[str] = None
    for message in messages:
        if message["role"] == "user":
            pending_user = message["model_content"] or message["content"]
        elif message["role"] == "assistant" and pending_user is not None:
            if message["content"].strip():
                pairs.append((pending_user, message["content"]))
                for item in message.get("citations") or []:
                    refs.append(Ref(str(item.get("session")), str(item.get("id")), str(item.get("snippet") or "")))
            pending_user = None
    history: list[dict[str, Any]] = []
    for user_text, answer in pairs[-HISTORY_TURNS:]:
        history.append({"role": "user", "text": user_text})
        history.append({"role": "assistant", "text": answer})
    return history, refs


class AssistantService:
    def __init__(self, *, store: Store = STORE, settings: SettingsStore = SETTINGS,
                 client_factory: Optional[ClientFactory] = None,
                 tools_factory: Optional[Callable[[Optional[str], str], ToolRunner]] = None,
                 config: Optional[AgentConfig] = None):
        self.store = store
        self.settings = settings
        self.client_factory: ClientFactory = client_factory or (lambda provider, key, model: build_client(provider, key, model))
        self.tools_factory = tools_factory or (lambda account, caller: RegistryTools(account=account, caller=caller))
        self.config = config or AgentConfig()
        self.runs: dict[str, ChatRun] = {}
        self._task_running: set[str] = set()
        self._task_slots = asyncio.Semaphore(2)
        self._scheduler: Optional[asyncio.Task] = None

    def _client(self, provider_id: Optional[str], model: Optional[str]) -> tuple[LLMClient, str]:
        try:
            provider, key = self.settings.resolve(provider_id)
            client = self.client_factory(provider, key, model)
        except (SettingsError, LLMError) as exc:
            raise ServiceError(str(exc)) from exc
        return client, provider.id

    # -- chat ----------------------------------------------------------------

    def start_chat(self, body: dict[str, Any]) -> ChatRun:
        account = str(body.get("account") or "").strip()
        summary = body.get("summary") if isinstance(body.get("summary"), dict) else None
        if summary:
            username = str(summary.get("username") or "").strip()
            if not username:
                raise ServiceError("请选择要总结的聊天。")
            name = str(summary.get("name") or username).strip()
            start = str(summary.get("start") or "").strip()
            end = str(summary.get("end") or "").strip()
            if not start or not end:
                raise ServiceError("请选择总结的时间范围。")
            question = summary_question(name, start, end)
            scope = Scope([ScopeSession(username, name)])
            display = f"总结「{name}」{start} 至 {end}"
        else:
            question = str(body.get("question") or "").strip()
            if not question:
                raise ServiceError("请输入问题。")
            if len(question) > MAX_QUESTION_CHARS:
                raise ServiceError("问题太长了，请精简到 4000 字以内。")
            scope = Scope.from_dict(body.get("scope"))
            display = question

        conversation_id = str(body.get("conversation_id") or "").strip()
        conversation = self.store.get_conversation(conversation_id) if conversation_id else None
        if conversation_id and conversation is None:
            raise ServiceError("对话不存在或已被删除。", 404)
        provider_id = str(body.get("provider_id") or (conversation or {}).get("provider_id") or "").strip() or None
        model = str(body.get("model") or (conversation or {}).get("model") or "").strip() or None
        client, resolved_provider = self._client(provider_id, model)

        if conversation is None:
            title = display if len(display) <= 40 else display[:39] + "…"
            conversation = self.store.create_conversation(
                title=title, account=account, scope=scope.to_dict(), provider_id=resolved_provider, model=client.model
            )
            prior: list[dict[str, Any]] = []
        else:
            prior = self.store.list_messages(conversation["id"])
            self.store.update_conversation(
                conversation["id"], scope=scope.to_dict(), provider_id=resolved_provider, model=client.model, account=account or None
            )
        history, known_refs = _history(prior)
        model_text = user_turn(question, scope)
        user_message = self.store.add_message(
            conversation["id"], role="user", content=display, model_content=model_text, scope=scope.to_dict(),
            meta={"summary": summary} if summary else None,
        )
        run = ChatRun(id=f"run_{user_message['id']}", conversation_id=conversation["id"])
        self.runs[run.id] = run

        def emit(event: dict[str, Any]) -> None:
            if event.get("type") == "text":
                run.partial += str(event.get("delta") or "")
            elif event.get("type") == "note":
                run.partial = ""
            run.queue.put_nowait(event)

        run.queue.put_nowait({
            "type": "meta",
            "run_id": run.id,
            "conversation_id": conversation["id"],
            "title": conversation["title"],
            "user_message": user_message,
            "model": client.model,
            "provider_id": resolved_provider,
        })
        tools = self.tools_factory(account or None, "assistant")
        run.task = asyncio.create_task(self._execute_chat(run, client, model_text, history, scope, tools, known_refs, emit))
        return run

    async def _execute_chat(self, run: ChatRun, client: LLMClient, question: str, history: list[dict[str, Any]],
                            scope: Scope, tools: ToolRunner, known_refs: list[Ref], emit) -> None:
        result: Optional[AgentResult] = None
        try:
            result = await run_agent(
                client=client, question=question, history=history, scope=scope, tools=tools,
                emit=emit, cancel=run.cancel, config=self.config, known_refs=known_refs,
            )
        except asyncio.CancelledError:
            result = AgentResult(status="cancelled", answer=run.partial, model=client.model)
        finally:
            result = result or AgentResult(status="error", error="内部错误", model=client.model)
            message = self.store.add_message(
                run.conversation_id, role="assistant", content=result.answer, citations=result.citations,
                activity=result.activity, status=result.status, error=result.error, model=result.model,
                meta={"rounds": result.rounds, "elapsed_ms": result.elapsed_ms, "usage": result.usage,
                      "dropped_citations": result.dropped_citations},
            )
            logger.info(
                "[ai] chat run done status=%s rounds=%s citations=%s dropped=%s elapsed_ms=%s",
                result.status, result.rounds, len(result.citations), result.dropped_citations, result.elapsed_ms,
            )
            run.queue.put_nowait({
                "type": "done",
                "status": result.status,
                "message": message,
                "rounds": result.rounds,
                "elapsed_ms": result.elapsed_ms,
                "citations": len(result.citations),
                "dropped_citations": result.dropped_citations,
            })
            run.queue.put_nowait(None)
            run.finished = True

    def cancel_run(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if run is None or run.finished:
            return False
        run.cancel.set()
        return True

    async def stop_run(self, run: ChatRun, grace: float = 5.0) -> None:
        """Ask the run to stop, then force it after `grace` seconds."""

        run.cancel.set()
        if run.task is None or run.task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(run.task), timeout=grace)
        except asyncio.TimeoutError:
            run.task.cancel()
        except Exception:
            pass

    def forget_run(self, run_id: str) -> None:
        self.runs.pop(run_id, None)

    # -- tasks ---------------------------------------------------------------

    def create_task(self, data: dict[str, Any]) -> dict[str, Any]:
        fields = normalize_task_fields(data, partial=False)
        fields.setdefault("enabled", True)
        fields["next_run_at"] = compute_next_run({**fields}, int(time.time()))
        return self.store.create_task(fields)

    def update_task(self, task_id: str, data: dict[str, Any]) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise ServiceError("任务不存在。", 404)
        fields = normalize_task_fields(data, partial=True)
        merged = {**task, **fields}
        if {"schedule_kind", "daily_time", "interval_hours", "enabled"} & set(fields):
            fields["next_run_at"] = compute_next_run(merged, int(time.time()))
        return self.store.update_task(task_id, fields) or {}

    def task_running(self, task_id: str) -> bool:
        return task_id in self._task_running

    def run_task_soon(self, task_id: str, trigger: str = "manual") -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise ServiceError("任务不存在。", 404)
        if task_id in self._task_running:
            raise ServiceError("这个任务正在运行，请等它完成。", 409)
        run = self.store.start_run(task_id, trigger)
        self._task_running.add(task_id)
        asyncio.create_task(self._execute_task(task, run))
        return run

    async def _execute_task(self, task: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
        status, answer, citations, activity, error, model, meta = "error", "", [], [], "", "", {}
        try:
            async with self._task_slots:
                client, _ = self._client(task.get("provider_id") or None, task.get("model") or None)
                model = client.model
                scope = Scope.from_dict(task.get("scope"))
                tools = self.tools_factory(task.get("account") or None, "task")
                result = await run_agent(
                    client=client, question=user_turn(task["prompt"], scope), history=[], scope=scope,
                    tools=tools, emit=lambda _event: None, config=self.config,
                )
                status, answer, citations, activity = result.status, result.answer, result.citations, result.activity
                error, model = result.error, result.model or model
                meta = {"rounds": result.rounds, "elapsed_ms": result.elapsed_ms, "usage": result.usage,
                        "dropped_citations": result.dropped_citations}
        except ServiceError as exc:
            error = str(exc)
        except asyncio.CancelledError:
            status, error = "cancelled", "任务被中断。"
            raise
        except Exception as exc:
            logger.exception("[ai] task run failed")
            error = f"内部错误：{type(exc).__name__}"
        finally:
            self.store.finish_run(run["id"], status=status, answer=answer, citations=citations, activity=activity,
                                  error=error, model=model, meta=meta)
            self._task_running.discard(task["id"])
            logger.info("[ai] task run done status=%s citations=%s", status, len(citations))
        return self.store.get_run(run["id"]) or {}

    async def tick(self, now: Optional[int] = None) -> list[str]:
        """Start every due task once; returns the run ids started."""

        now = int(now if now is not None else time.time())
        started: list[str] = []
        for task in self.store.due_tasks(now):
            # Advance first: a failing or slow run never blocks the schedule.
            try:
                next_at = compute_next_run(task, now)
            except ServiceError:
                next_at = None
            self.store.update_task(task["id"], {"next_run_at": next_at})
            if task["id"] in self._task_running:
                continue
            try:
                started.append(self.run_task_soon(task["id"], trigger="schedule")["id"])
            except ServiceError:
                continue
        return started

    async def _scheduler_loop(self, interval: float) -> None:
        self.store.mark_stale_runs()
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("[ai] scheduler tick failed")
            await asyncio.sleep(interval)

    def start_scheduler(self, interval: float = 30.0) -> None:
        if os.environ.get("WECHAT_TOOL_AI_SCHEDULER", "1").strip() == "0":
            return
        if self._scheduler is None or self._scheduler.done():
            self._scheduler = asyncio.create_task(self._scheduler_loop(interval))

    async def stop_scheduler(self) -> None:
        if self._scheduler is not None:
            self._scheduler.cancel()
            try:
                await self._scheduler
            except (asyncio.CancelledError, Exception):
                pass
            self._scheduler = None


SERVICE = AssistantService()
