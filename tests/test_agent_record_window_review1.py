"""Regressions for the first review of the record-window change (after 2e77c14).

1. A message hidden in this app gives nothing away through the chat window: the nested-history and
   app-message resolvers (which find a message by server id anywhere in the account) treat a hidden row as
   not found, and the hidden anchor of /around keeps only its position and sender (no forwarded record, no
   text, titles, links, quotes, media ids or URLs, local edits). A visible copy embedded in another message
   still renders.
2. The nested-history resolver picks the stored record (strict) or upstream's text first and only then
   tests for empty, so a record only the strict reading finds resolves as it shows in /around.
3. A forwarded file (datatype 8) is a file card even when it carries a URL (shared fixture case "a file with
   a URL is still a file card"); its binding is unchanged.

Real routes over a synthetic message database. The tests marked "first run on 2e77c14" failed there.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from wechat_decrypt_tool.agent_api.internal_api import InternalApiError

from test_agent_fifth_review import GOOD, _read
from test_agent_fourth_review import CHAT, ITEM2, World, _put_secret_everywhere, history_message, world  # noqa: F401

SECRET_MARK = "HIDDEN-SECRET"
MD5 = "0123456789abcdef0123456789abcdef"


def _split(ref: str) -> tuple[str, str]:
    chat, mid = ref[6:-2].split("|", 1)
    return chat, mid


def _get(world: World, path: str, params: dict):
    return asyncio.run(world.api.get(path, params))


def _anchor(world: World, ref: str) -> dict:
    chat, mid = _split(ref)
    data = _get(world, "/api/chat/messages/around", {"username": chat, "anchor_id": mid, "before": 1, "after": 1})
    return next(m for m in data["messages"] if m["id"] == mid)


def _server_id(world: World, ref: str) -> int:
    chat, mid = _split(ref)
    return int(_get(world, "/api/chat/messages/raw", {"username": chat, "message_id": mid})["row"]["server_id"])


def _hide(world: World, ref: str) -> None:
    from wechat_decrypt_tool.local_edits.service import hide_message

    chat, mid = _split(ref)
    hide_message(world.acct.dir, username=chat, message_id=mid)


def _resolve_nested(world: World, server_id: int):
    try:
        return _get(world, "/api/chat/chat_history/resolve", {"server_id": server_id})
    except InternalApiError as exc:
        return exc


RECORD = ('<recordinfo><datalist count="2"><dataitem datatype="1"><sourcename>Alice</sourcename>'
          f'<datadesc>{SECRET_MARK}-RECORD</datadesc></dataitem>{ITEM2}</datalist></recordinfo>')


# --------------------------------------------------------------------------- 1. hidden messages (first run on 2e77c14)


def test_a_hidden_source_is_not_found_by_the_nested_history_resolver(world):
    ref = world.add(history_message(RECORD), compressed=True)
    server_id = _server_id(world, ref)
    assert _resolve_nested(world, server_id)["recordItem"] == RECORD
    _hide(world, ref)
    result = _resolve_nested(world, server_id)
    assert isinstance(result, InternalApiError) and "Message not found" in str(result) and SECRET_MARK not in str(result)

    from wechat_decrypt_tool.local_edits.service import restore_message

    chat, mid = _split(ref)
    restore_message(world.acct.dir, username=chat, message_id=mid)
    assert _resolve_nested(world, server_id)["recordItem"] == RECORD


def test_a_hidden_link_is_not_found_by_the_app_message_resolver(world):
    link = (f'<msg><appmsg><title>{SECRET_MARK}-TITLE</title><des>{SECRET_MARK}-DES</des><type>5</type>'
            f'<url>https://x.test/{SECRET_MARK}</url></appmsg></msg>')
    ref = world.add(f"wxid_alice:\n{link}")
    server_id = _server_id(world, ref)
    assert SECRET_MARK in json.dumps(_get(world, "/api/chat/appmsg/resolve", {"server_id": server_id}))
    _hide(world, ref)
    with pytest.raises(InternalApiError) as caught:
        _get(world, "/api/chat/appmsg/resolve", {"server_id": server_id})
    assert "Message not found" in str(caught.value) and SECRET_MARK not in str(caught.value)


def test_a_visible_copy_embedded_in_another_message_still_renders(world):
    hidden = world.add(history_message(RECORD))
    visible = world.add(history_message(RECORD))
    _hide(world, hidden)
    assert _anchor(world, visible)["recordItem"] == RECORD


HIDDEN_KINDS = {
    "chat history": (49, lambda: history_message(RECORD)),
    "link": (49, lambda: (f'wxid_alice:\n<msg><appmsg><title>{SECRET_MARK}-TITLE</title><des>{SECRET_MARK}-DES</des><type>5</type>'
                          f'<url>https://x.test/{SECRET_MARK}</url><thumburl>https://x.test/{SECRET_MARK}.jpg</thumburl></appmsg></msg>')),
    "file": (49, lambda: (f'wxid_alice:\n<msg><appmsg><title>{SECRET_MARK}.pdf</title><type>6</type><appattach><totallen>2048</totallen>'
                          f'<fileext>pdf</fileext></appattach><md5>{MD5}</md5></appmsg></msg>')),
    "quote": (49, lambda: (f'wxid_alice:\n<msg><appmsg><title>{SECRET_MARK}-REPLY</title><type>57</type><refermsg><type>1</type>'
                           f'<svrid>777</svrid><fromusr>wxid_bob</fromusr><displayname>Bob</displayname><content>{SECRET_MARK}-QUOTED</content>'
                           '</refermsg></appmsg></msg>')),
    "text": (1, lambda: f"wxid_alice:\n{SECRET_MARK}-TEXT"),
    "image": (3, lambda: f'wxid_alice:\n<msg><img md5="{MD5}" length="10" cdnthumburl="{SECRET_MARK}" /></msg>'),
    "voice": (34, lambda: 'wxid_alice:\n<msg><voicemsg voicelength="5000" length="100" /></msg>'),
    "location": (48, lambda: f'wxid_alice:\n<msg><location x="1.5" y="2.5" label="{SECRET_MARK}-PLACE" poiname="{SECRET_MARK}-POI" /></msg>'),
}
# What the window's placeholder may carry: its position and sender (seal_hidden_anchor), the hide marker, and
# the sender's display name and avatar that /around adds for every row from the contact list.
ALLOWED = {"id", "localId", "serverId", "serverIdStr", "type", "createTime", "sortSeq", "senderUsername", "isSent",
           "renderType", "localHidden", "senderDisplayName", "senderAvatar", "senderEnterpriseName"}


@pytest.mark.parametrize("kind", sorted(HIDDEN_KINDS))
def test_a_hidden_anchor_keeps_only_its_position_and_sender(world, kind):
    from wechat_decrypt_tool.local_edits.service import note_message

    local_type, content = HIDDEN_KINDS[kind]
    ref = world.add(content(), local_type=local_type)
    shown = _anchor(world, ref)
    before = json.dumps(shown, ensure_ascii=False)
    # Not vacuous: before hiding, the row carries its own text, digest or a media URL.
    assert shown["renderType"] != "localHidden" and (SECRET_MARK in before or MD5 in before or "/api/chat/media" in before), kind
    chat, mid = _split(ref)
    note_message(world.acct.dir, username=chat, message_id=mid, note=f"{SECRET_MARK}-NOTE")
    _hide(world, ref)
    anchor = _anchor(world, ref)
    assert anchor["renderType"] == "localHidden" and anchor["localHidden"]["opId"] > 0
    leftover = {k for k, v in anchor.items() if k not in ALLOWED and v not in ("", [], {}, None, 0, False)}
    assert not leftover, (kind, sorted(leftover))
    text = json.dumps(anchor, ensure_ascii=False)
    assert SECRET_MARK not in text and MD5 not in text and "/api/chat/media" not in text, (kind, text[:400])


def test_the_agent_tools_still_refuse_a_hidden_anchor(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(RECORD))
    _hide(world, ref)
    for name, args in (("wechat_get_message", {"ref": ref}), ("wechat_read_file", {"ref": ref, "item": 2})):
        result = world.call(name, args)
        assert result.is_error and "hidden" in result.text and SECRET_MARK not in result.text


# --------------------------------------------------------------------------- 2. strict-only nested record (first run on 2e77c14)


@pytest.mark.parametrize("start_tag", ['<recorditem kind="1">', "<recorditem >"])
def test_a_record_only_the_strict_reading_finds_resolves_as_nested_history(world, start_tag):
    stored = f'<msg><appmsg><title>Chat history</title><type>19</type>{start_tag}<![CDATA[{GOOD}]]></recorditem></appmsg></msg>'
    ref = world.add(stored)
    assert _anchor(world, ref)["recordItem"] == GOOD
    resolved = _resolve_nested(world, _server_id(world, ref))
    assert not isinstance(resolved, InternalApiError), str(resolved)
    assert resolved["recordItem"] == GOOD


# --------------------------------------------------------------------------- 3. a file carrying a URL (first run on 2e77c14)


def test_a_forwarded_file_with_a_url_is_listed_as_a_file_and_still_opens(world):
    _put_secret_everywhere(world)
    item = ITEM2.replace("<datatitle>b.txt</datatitle>", "<datatitle>b.txt</datatitle><datadesc>UNSHOWN-DESC</datadesc>"
                         "<link>https://x.test/b.txt</link>")
    record = f'<recordinfo><datalist count="2"><dataitem datatype="1"><datadesc>hi</datadesc></dataitem>{item}</datalist></recordinfo>'
    ref = world.add(history_message(record))
    listing = world.call("wechat_get_message", {"ref": ref})
    assert "#2 2026-11-20 10:02 Bob: [file: b.txt, 36 B]" in listing.text and "UNSHOWN-DESC" not in listing.text, listing.text[-400:]
    opened = _read(world, ref, 2)
    assert not opened.is_error and "belongs to item #2 only" in opened.text, opened.text[:300]
