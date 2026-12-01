"""Long-poll for new messages, driven by the on-disk journal (`journal.py`).

Works in the syncing backend (woken by in-process events) and in followers
(which only see the journal, polled every half second). The cursor makes
consecutive calls gapless: every journaled row after it is either returned or
skipped because it does not match the requested chats.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Optional

from ..chat_helpers import _should_keep_session
from . import journal
from .events import EventHub

Fetch = Callable[[dict[str, Any], int], Awaitable[list[dict[str, Any]]]]
_POLL_SECONDS = 0.5


def _wanted(event: dict[str, Any], usernames: Optional[set[str]], include_official: bool) -> bool:
    name = str(event.get("username") or "")
    if event.get("catchUp") or not name:
        return False  # startup catch-up is history, not "new"
    if usernames:
        return name in usernames
    return _should_keep_session(name, include_official=include_official)


async def wait_for_messages(
    *,
    account: str,
    usernames: Optional[set[str]],
    include_official: bool,
    cursor: Optional[str],
    timeout: float,
    limit: int,
    fetch: Fetch,
    hub: Optional[EventHub] = None,
) -> dict[str, Any]:
    """Return `{messages: [{username, message}], cursor, timedOut, cursorReset}`.

    `fetch(event, after_local_id)` returns the event's messages (ascending by
    local id) with local id > `after_local_id`.
    """

    epoch, top = await asyncio.to_thread(journal.head, account)
    parsed = journal.parse_cursor(cursor)
    reset = False
    # An empty epoch means no journal existed when the cursor was issued; a
    # journal created since then starts at seq 1, so the cursor still fits.
    if parsed is not None and parsed[0] in (epoch, "") and parsed[1] <= top + 1:
        seq, lid = parsed[1], parsed[2]
    else:
        reset = bool(cursor)
        seq, lid = top + 1, 0
    deadline = time.monotonic() + max(0.0, timeout)
    token, queue = (None, None)
    if hub is not None:
        token, queue = hub.subscribe_queue(asyncio.get_running_loop(), account=account, types={"messages"})
    delivered: list[dict[str, Any]] = []
    try:
        while True:
            for event in await asyncio.to_thread(journal.read_from, account, seq):
                if not _wanted(event, usernames, include_official):
                    seq, lid = int(event["seq"]) + 1, 0
                    continue
                after = lid if int(event["seq"]) == seq else 0
                messages = await fetch(event, after)
                room = limit - len(delivered)
                if len(messages) > room:
                    if room > 0:
                        delivered.extend({"username": event["username"], "message": m} for m in messages[:room])
                        seq, lid = int(event["seq"]), int(messages[room - 1].get("localId") or 0)
                    break
                delivered.extend({"username": event["username"], "message": m} for m in messages)
                seq, lid = int(event["seq"]) + 1, 0
            remaining = deadline - time.monotonic()
            if delivered or len(delivered) >= limit or remaining <= 0:
                break
            if queue is not None:
                try:
                    await asyncio.wait_for(queue.get(), timeout=min(_POLL_SECONDS, remaining))
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(min(_POLL_SECONDS, remaining))
    finally:
        if hub is not None and token is not None:
            hub.unsubscribe(token)
    epoch = epoch or (await asyncio.to_thread(journal.head, account))[0]
    return {
        "messages": delivered,
        "cursor": journal.format_cursor(epoch, seq, lid),
        "timedOut": not delivered,
        "cursorReset": reset,
        "journal": bool(epoch),
    }
