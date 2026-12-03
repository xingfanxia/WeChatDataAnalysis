"""Regressions for the sixth review of the record-window change (after 682adee): what the annual summary shows of
single messages is decided by the source row, never by comparing text afterwards.

1. Typed phrases (card 2): a hidden message is never collected as a phrase, on the search-index path, the
   direct-table path and the standalone sampler. The index drops every whitespace character, so a hidden
   multi-line short message used to slip past the old text comparison as a one-line phrase.
2. Sticker samples (card 5, and card 7's top sticker): a sticker sent only in a hidden message is never shown.
   The sticker counts keep counting it.
3. Cache entries written under the old rules (the 682adee tag, card 5's untagged file) are never read while
   something is hidden.

Synthetic data only. The tests marked "first run on 682adee" failed there.
"""

from __future__ import annotations

import json

import pytest

from test_agent_fourth_review import World, world  # noqa: F401
from test_agent_record_window_review4 import _mount
from test_agent_record_window_review6 import PEER, _annual, _at, _break_store, _card, _dump, _hide, _unhide
from test_insights_fixture import SELF, table_name

HIDDEN_LINES = "藏起来\n那句"  # one phrase once the index drops the line break
HIDDEN_PHRASE = "藏起来那句"
HIDDEN_LINE = "藏着这一句"  # single line: the direct-table scan keeps only single-line phrases
VISIBLE = "看得见的话"
HIDDEN_MD5 = "0123456789abcdef0123456789abcdef"
VISIBLE_MD5 = "fedcba9876543210fedcba9876543210"


def _sticker(md5: str) -> str:
    return f'<msg><emoji fromusername="{SELF}" md5="{md5}" cdnurl="https://emoji.invalid/{md5}" len="10"/></msg>'


def _typed_world(world: World, *, index: bool) -> dict[str, str]:
    """Two hidden-to-be phrases and a sticker sent only in a hidden-to-be message, each with a visible neighbor."""

    from wechat_decrypt_tool.chat_search_index import _build_worker
    from wechat_decrypt_tool.routers.wrapped import router

    rows = [(SELF, _at(2, 1, 9, 0), 1, HIDDEN_LINES), (SELF, _at(2, 1, 9, 1), 1, VISIBLE),
            (SELF, _at(2, 1, 9, 2), 1, HIDDEN_LINE),
            (SELF, _at(2, 1, 9, 3), 47, _sticker(HIDDEN_MD5)), (SELF, _at(2, 1, 9, 4), 47, _sticker(VISIBLE_MD5))]
    ids = world.acct.add_messages(0, PEER, rows)
    world.acct.add_sessions([PEER], _at(2, 1, 9, 4))
    if index:
        _build_worker(world.acct.dir, True)
    _mount(world, router)
    refs = {row[3]: f"message_0:{table_name(PEER)}:{local_id}" for row, local_id in zip(rows, ids)}
    return {"lines": refs[HIDDEN_LINES], "line": refs[HIDDEN_LINE], "sticker": refs[_sticker(HIDDEN_MD5)]}


def _phrases(card: dict) -> list[str]:
    return [p["text"] for p in card["data"]["typedPhrases"]]


def _hide_all(world: World, refs: dict[str, str]) -> None:
    for ref in refs.values():
        _hide(world, ref)


# --------------------------------------------------------------------------- 1. typed phrases


def test_a_hidden_multiline_phrase_is_never_a_typed_phrase_fresh_or_cached(world):
    """First run on 682adee: the indexed phrase of the hidden two-line message was shown."""

    refs = _typed_world(world, index=True)
    assert HIDDEN_PHRASE in _phrases(_card(world, 2, refresh=True))  # it would be collected
    _hide_all(world, refs)

    fresh, fresh_page = _card(world, 2, refresh=True), _annual(world, refresh=True)
    cached, cached_page = _card(world, 2), _annual(world)
    assert cached_page["cached"] is True
    for name, value in (("fresh", fresh), ("fresh page", fresh_page), ("cached", cached), ("cached page", cached_page)):
        assert HIDDEN_PHRASE not in _dump(value) and HIDDEN_LINE not in _dump(value), name
        assert VISIBLE in _dump(value), name
    # The keyboard statistics keep counting the hidden messages.
    _unhide(world, refs["lines"])
    _unhide(world, refs["line"])
    shown = _card(world, 2, refresh=True)
    assert HIDDEN_PHRASE in _phrases(shown)
    assert shown["data"]["keyboard"] == fresh["data"]["keyboard"] and shown["data"]["sentChars"] == fresh["data"]["sentChars"]


def test_the_direct_table_scan_skips_a_hidden_row(world):
    refs = _typed_world(world, index=False)
    assert HIDDEN_LINE in _phrases(_card(world, 2, refresh=True))
    _hide_all(world, refs)
    phrases = _phrases(_card(world, 2, refresh=True))
    assert HIDDEN_LINE not in phrases and VISIBLE in phrases


def test_the_standalone_sampler_skips_a_hidden_row(world):
    """First run on 682adee: the sampler's pool still had the hidden two-line message's phrase."""

    from wechat_decrypt_tool.wrapped.cards.card_02_message_chars import sample_typed_phrases

    refs = _typed_world(world, index=True)
    assert HIDDEN_PHRASE in [p["text"] for p in sample_typed_phrases(account_dir=world.acct.dir, year=2026)]
    _hide_all(world, refs)
    phrases = [p["text"] for p in sample_typed_phrases(account_dir=world.acct.dir, year=2026)]
    assert HIDDEN_PHRASE not in phrases and HIDDEN_LINE not in phrases and VISIBLE in phrases


@pytest.mark.parametrize("how", ["not a regular file", "locked"])
@pytest.mark.parametrize("index", [True, False], ids=["search index", "message tables"])
def test_an_unreadable_store_gives_no_typed_phrase_and_no_sticker(world, how, index):
    from wechat_decrypt_tool.wrapped.cards.card_02_message_chars import sample_typed_phrases

    refs = _typed_world(world, index=index)
    _hide(world, refs["sticker"])
    with pytest.MonkeyPatch.context() as mp:
        _break_store(world, mp, how)
        assert _phrases(_card(world, 2, refresh=True)) == []
        assert sample_typed_phrases(account_dir=world.acct.dir, year=2026) == []
        emoji = _card(world, 5, refresh=True)
        assert HIDDEN_MD5 not in _dump(emoji) and VISIBLE_MD5 not in _dump(emoji)
        assert emoji["data"]["sentStickerCount"] >= 2


# --------------------------------------------------------------------------- 2. sticker samples


@pytest.mark.parametrize("index", [True, False], ids=["search index", "message tables"])
def test_a_sticker_sent_only_in_a_hidden_message_is_never_shown(world, index):
    """First run on 682adee: the hidden message's sticker was a top/new/pool sample and card 7's top sticker."""

    refs = _typed_world(world, index=index)
    before = {cid: _card(world, cid, refresh=True) for cid in (5, 7)}
    assert HIDDEN_MD5 in _dump(before[5])
    _hide(world, refs["sticker"])
    after = {cid: _card(world, cid, refresh=True) for cid in (5, 7)}
    page = _annual(world, refresh=True)
    for name, value in (*after.items(), ("page", page)):
        assert HIDDEN_MD5 not in _dump(value), name
    assert VISIBLE_MD5 in json.dumps(after[5]["data"]["topStickers"])
    # Counts keep the hidden sticker message.
    for key in ("sentStickerCount", "stickerActiveDays", "stickerHourCounts"):
        assert after[5]["data"][key] == before[5]["data"][key], key


# --------------------------------------------------------------------------- 3. entries written under older rules


def test_cache_entries_from_older_rules_are_not_read(world):
    """Entries the 682adee filter could have written (card cache and whole-page cache under its `_h<digest>` tag,
    card 5's untagged file) are never read while something is hidden. First run on 682adee: they were served."""

    from wechat_decrypt_tool.local_edits import hidden_digest
    from wechat_decrypt_tool.wrapped import service
    from wechat_decrypt_tool.wrapped.storage import wrapped_cache_dir, wrapped_cache_path

    refs = _typed_world(world, index=True)
    _hide_all(world, refs)
    old_tag = f"_h{hidden_digest(world.acct.dir)}"
    cache_dir, suffix = wrapped_cache_dir(world.acct.dir), service._wrapped_cache_suffix()
    planted_card = {"id": 2, "title": "t", "narrative": "", "data": {"typedPhrases": [{"text": HIDDEN_PHRASE, "pinyin": "x"}]}}
    (cache_dir / f"global_2026_card_2{suffix}{old_tag}.json").write_text(json.dumps(planted_card, ensure_ascii=False))
    planted_emoji = {"id": 5, "title": "t", "narrative": "", "data": {"topStickers": [{"md5": HIDDEN_MD5}]}}
    (cache_dir / f"global_2026_card_5{suffix}.json").write_text(json.dumps(planted_emoji))
    page_path = wrapped_cache_path(account_dir=world.acct.dir, scope="global", year=2026,
                                   implemented_upto=service._IMPLEMENTED_UPTO_ID, options_tag=f"v{service._CACHE_VERSION}{old_tag}")
    page_path.write_text(json.dumps({"year": 2026, "cards": [planted_card, planted_emoji]}, ensure_ascii=False))

    card, emoji, page = _card(world, 2), _card(world, 5), _annual(world)
    assert HIDDEN_PHRASE not in _dump(card) and VISIBLE in _phrases(card)
    assert HIDDEN_MD5 not in _dump(emoji) and VISIBLE_MD5 in _dump(emoji)
    assert HIDDEN_PHRASE not in _dump(page) and HIDDEN_MD5 not in _dump(page) and page.get("cached") is not True
