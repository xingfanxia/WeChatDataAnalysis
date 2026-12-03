"""Regressions for the sixth review of the record-window change (after 70d22a4): the annual summary page never
quotes a message hidden in this app.

Cards pick message text to show: card 0 the peak day's first/last text and the top phrase, card 1 the year's
first/last sent message, the earliest/latest sent moments and the late-night moment, card 2 the typed phrases,
card 6 the common phrases (whole short messages), bubble messages and example sentences, card 7 what it takes from
those. They skip a hidden message and pick the next eligible one; an unreadable local-edits store gives no quoted
text at all while the page still loads; hiding or unhiding after a card was cached never serves the other set's
quotes. Statistics keep counting hidden messages.

Synthetic data only. The tests marked "first run on 70d22a4" failed there.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from test_agent_fourth_review import World, world  # noqa: F401
from test_agent_record_window_review4 import _mount
from test_insights_fixture import SELF, table_name

PEER = "wxid_carol"
HIDDEN = "藏起来的话"
NEXT = "接下来的话"
DAY_FIRST = "白天第一句"
DAY_SECOND = "白天第二句"
REPLY = "对方的回复"
KEYWORD = "的话"  # card 6: a phrase sent twice; HIDDEN and NEXT are its example sentences
TEXTS = (HIDDEN, NEXT, DAY_FIRST, DAY_SECOND, REPLY, KEYWORD, "fixture message", "通话时长")  # every text sent in 2026
CARDS = (0, 1, 2, 6, 7)


def _at(month: int, day: int, hh: int, mm: int) -> int:
    return int(time.mktime((2026, month, day, hh, mm, 0, 0, 0, -1)))


def _wrapped_world(world: World, *, index: bool) -> dict[str, str]:
    """My sent texts to one friend in 2026. HIDDEN (Jan 2, 04:50) is the year's first sent message, the latest sent
    moment (04:50 ranks after 23:xx), the late-night moment and the peak day's first text; the next picks are
    DAY_FIRST (Jan 2, 06:00) for the first and the last, NEXT (Jan 3, 04:40) for the two late ones."""

    from wechat_decrypt_tool.chat_search_index import _build_worker
    from wechat_decrypt_tool.routers.wrapped import router

    rows = [(SELF, _at(1, 2, 4, 50), 1, HIDDEN), (SELF, _at(1, 2, 6, 0), 1, DAY_FIRST),
            (SELF, _at(1, 2, 10, 0), 1, DAY_SECOND), (PEER, _at(1, 2, 11, 0), 1, REPLY),
            (PEER, _at(1, 2, 11, 30), 1, REPLY), (SELF, _at(1, 3, 4, 40), 1, NEXT),
            (SELF, _at(1, 5, 12, 0), 1, KEYWORD), (SELF, _at(1, 5, 12, 1), 1, KEYWORD)]
    ids = world.acct.add_messages(0, PEER, rows)
    world.acct.add_sessions([PEER], _at(1, 5, 12, 1))
    if index:
        _build_worker(world.acct.dir, True)
    _mount(world, router)
    return {row[3]: f"message_0:{table_name(PEER)}:{local_id}" for row, local_id in zip(rows, ids)}


def _card(world: World, cid: int, *, refresh: bool = False) -> dict:
    return asyncio.run(world.api.get(f"/api/wrapped/annual/cards/{cid}", {"year": 2026, "account": SELF, "refresh": refresh}))


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _annual(world: World, *, refresh: bool = False) -> dict:
    return asyncio.run(world.api.get("/api/wrapped/annual", {"year": 2026, "account": SELF, "refresh": refresh}))


def _hide(world: World, ref: str) -> None:
    from wechat_decrypt_tool.local_edits.service import hide_message

    hide_message(world.acct.dir, username=PEER, message_id=ref)


def _unhide(world: World, ref: str) -> None:
    from wechat_decrypt_tool.local_edits.service import restore_message

    restore_message(world.acct.dir, username=PEER, message_id=ref)


def _picks(cards: dict[int, dict]) -> dict[str, object]:
    """The quoted text each selection showed (None: no quote)."""

    one, zero = cards[1]["data"], cards[0]["data"]
    return {
        "yearFirstSent": (one.get("yearFirstSent") or {}).get("content"),
        "latestSent": (one.get("latestSent") or {}).get("content"),
        "earliestSent": (one.get("earliestSent") or {}).get("content"),
        "nightMoment": ((one.get("nightCompanion") or {}).get("latestMoment") or {}).get("content"),
        "peakFirst": (zero.get("peakDay") or {}).get("firstText"),
        "bentoNightMoment": ((cards[7]["data"]["snapshot"].get("nightCompanion") or {}).get("latestMoment") or {}).get("content"),
        "bentoPeakFirst": (cards[7]["data"]["snapshot"].get("peakDay") or {}).get("firstText"),
    }


# --------------------------------------------------------------------------- 1. the next eligible message is quoted


@pytest.mark.parametrize("index", [True, False], ids=["search index", "message tables"])
def test_cards_skip_a_hidden_message_and_quote_the_next_one(world, index):
    """First run on 70d22a4: every card still quoted the hidden message."""

    refs = _wrapped_world(world, index=index)
    before = {cid: _card(world, cid, refresh=True) for cid in CARDS}
    quoting = CARDS if index else (1, 2, 6, 7)  # card 0 quotes the peak day only from the search index
    assert [cid for cid in quoting if HIDDEN not in _dump(before[cid])] == []  # each would quote it
    _hide(world, refs[HIDDEN])
    after = {cid: _card(world, cid, refresh=True) for cid in CARDS}

    assert [cid for cid in CARDS if HIDDEN in _dump(after[cid])] == []
    picks = _picks(after)
    assert picks["latestSent"] == picks["nightMoment"] == picks["bentoNightMoment"] == NEXT
    assert picks["yearFirstSent"] == DAY_FIRST
    assert picks["earliestSent"] == DAY_FIRST  # a pick the hidden message never won stays as it was
    if index:  # the peak day's first/last text is read from the search index only
        assert picks["peakFirst"] == picks["bentoPeakFirst"] == DAY_FIRST
        assert after[0]["data"]["peakDay"]["firstTime"] == "06:00" and after[0]["data"]["peakDay"]["lastText"] == DAY_SECOND
    six = after[6]["data"]
    assert NEXT in six["bubbleMessages"] and NEXT in six["examples"][0]["messages"]
    assert NEXT in [p["text"] for p in after[2]["data"]["typedPhrases"]]

    # Statistics keep counting the hidden message.
    assert after[1]["data"]["totalMessages"] == before[1]["data"]["totalMessages"]
    assert after[1]["data"]["nightCompanion"]["nightMessagesTotal"] == before[1]["data"]["nightCompanion"]["nightMessagesTotal"] == 2
    assert after[0]["data"]["peakDay"]["count"] == before[0]["data"]["peakDay"]["count"] == 5
    assert after[2]["data"]["sentChars"] == before[2]["data"]["sentChars"]


def test_the_agent_tool_quotes_the_peak_days_next_text(world):
    """`wechat_annual_summary` forwards peakDay's firstText/lastText (strings); they come from the card route, so
    they skip the hidden message. First run on 70d22a4: firstText was the hidden message."""

    refs = _wrapped_world(world, index=True)
    _hide(world, refs[HIDDEN])
    result = world.call("wechat_annual_summary", {"year": 2026})
    text = result.text + _dump(result.structured or {})
    assert not result.is_error and HIDDEN not in text and f"firstText={DAY_FIRST}" in result.text, result.text[-300:]


# --------------------------------------------------------------------------- 2. an unreadable store quotes nothing


def _break_store(world: World, monkeypatch, how: str) -> None:
    from wechat_decrypt_tool.local_edits import store

    if how == "not a regular file":
        store.store_path(world.acct.dir).unlink(missing_ok=True)
        store.store_path(world.acct.dir).mkdir()
        return
    from test_agent_record_window_review2 import _unreadable_store

    error = {"locked": sqlite3.OperationalError("database is locked"), "damaged": sqlite3.DatabaseError("file is not a database")}[how]
    _unreadable_store(monkeypatch, error)


@pytest.mark.parametrize("how", ["not a regular file", "locked", "damaged"])
def test_an_unreadable_store_quotes_no_message_and_the_page_still_loads(world, how):
    """First run on 70d22a4: the cards quoted messages whatever the store's state."""

    from wechat_decrypt_tool.local_edits import store

    refs = _wrapped_world(world, index=True)
    _hide(world, refs[DAY_SECOND])  # the store exists and hides something
    baseline = {cid: _card(world, cid, refresh=True) for cid in CARDS}
    with pytest.MonkeyPatch.context() as mp:
        _break_store(world, mp, how)
        cards = {cid: _card(world, cid, refresh=True) for cid in CARDS}
        annual = _annual(world, refresh=True)
    for name, value in [*cards.items(), ("annual", annual)]:
        assert [t for t in TEXTS if t in _dump(value)] == [], name
    assert set(_picks(cards).values()) == {None}
    assert cards[2]["data"]["typedPhrases"] == [] and cards[6]["data"]["bubbleMessages"] == []
    # The page loads with its statistics.
    assert sorted(c["id"] for c in annual["cards"]) == list(range(8))
    assert cards[1]["data"]["totalMessages"] == baseline[1]["data"]["totalMessages"] > 0
    assert cards[0]["data"]["peakDay"]["count"] == baseline[0]["data"]["peakDay"]["count"]

    # Nothing from the unreadable state was cached: once the store reads again, the quotes come back.
    if store.store_path(world.acct.dir).is_dir():
        store.store_path(world.acct.dir).rmdir()
    assert _picks({cid: _card(world, cid) for cid in CARDS})["yearFirstSent"] == HIDDEN
    assert HIDDEN in _dump(_annual(world))


# --------------------------------------------------------------------------- 3. caches follow the hidden set


def test_hiding_after_a_cached_result_never_serves_the_old_quote(world):
    """First run on 70d22a4: the cached cards and the cached whole-page result still quoted it."""

    refs = _wrapped_world(world, index=True)
    cached = {cid: _card(world, cid) for cid in CARDS}
    assert HIDDEN in _dump(cached[1]) and HIDDEN in _dump(_annual(world))
    assert _annual(world)["cached"] is True  # the whole-page result is served from its cache

    _hide(world, refs[HIDDEN])
    cards = {cid: _card(world, cid) for cid in CARDS}
    annual = _annual(world)
    assert [name for name, value in [*cards.items(), ("annual", annual)] if HIDDEN in _dump(value)] == []
    assert _picks(cards)["yearFirstSent"] == DAY_FIRST and _picks(cards)["nightMoment"] == NEXT


def test_unhiding_after_a_cached_result_quotes_the_message_again(world):
    refs = _wrapped_world(world, index=True)
    _hide(world, refs[HIDDEN])
    hidden = {cid: _card(world, cid) for cid in CARDS}
    assert HIDDEN not in _dump(hidden) and HIDDEN not in _dump(_annual(world))

    _unhide(world, refs[HIDDEN])
    cards = {cid: _card(world, cid) for cid in CARDS}
    assert _picks(cards)["yearFirstSent"] == _picks(cards)["nightMoment"] == _picks(cards)["peakFirst"] == HIDDEN
    assert HIDDEN in _dump(_annual(world))


def test_an_unhide_during_a_build_never_lands_in_the_hidden_sets_cache(world, monkeypatch):
    """A build reads the hidden set once and its cache key names that set: a message unhidden while the card is
    computed (and hidden again later) is not quoted from the cache entry for the set that hides it."""

    from wechat_decrypt_tool.wrapped import service

    refs = _wrapped_world(world, index=True)
    _hide(world, refs[HIDDEN])
    real = service.build_card_01_cyber_schedule

    def unhide_then_build(**kwargs):
        _unhide(world, refs[HIDDEN])
        return real(**kwargs)

    monkeypatch.setattr(service, "build_card_01_cyber_schedule", unhide_then_build)
    assert HIDDEN not in _dump(_card(world, 1))  # built for the set read when the build began
    monkeypatch.setattr(service, "build_card_01_cyber_schedule", real)
    assert HIDDEN in _dump(_card(world, 1))  # now visible: another key, built again
    _hide(world, refs[HIDDEN])  # the first set again: its cache entry is served
    assert HIDDEN not in _dump(_card(world, 1))
