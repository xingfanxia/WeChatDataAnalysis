"""Regressions for the fifth review of the agent file and picture tools (after 750616b).

1. The chat-history `<type>` and `<recorditem>` must belong to the single `<appmsg>` directly under `<msg>`,
   and be the first such elements in the stored text (the ones the app's renderer shows).
2. The record is read from the column the app displays (compress_content when it decodes, else
   message_content); a second column holding a different record refuses the row.

Real /api/chat/messages/around and /raw routes over a synthetic message database (tests/test_agent_fourth_review.py).
The tests marked "first run on 750616b" failed there. Synthetic data only.
"""

from __future__ import annotations

import sqlite3

import pytest

from test_agent_fourth_review import (  # noqa: F401  (fixture)
    ITEM1_HEAD,
    ITEM2,
    SECRET,
    SECRET_MD5,
    World,
    _put_secret_everywhere,
    _record,
    history_message,
    world,
)
from test_insights_fixture import table_name

CHAT = "team@chatroom"
OTHER_FILE = b"another chat's file, not this history's\n"


def _cdata(record: str) -> str:
    return f"<![CDATA[{record}]]>"


GOOD = _record(ITEM1_HEAD + "</dataitem>")  # item #2 is b.txt with SECRET's checksum


def _other_record() -> str:
    import hashlib

    md5 = hashlib.md5(OTHER_FILE).hexdigest()
    return GOOD.replace(SECRET_MD5, md5).replace(f"<datasize>{len(SECRET)}</datasize>", f"<datasize>{len(OTHER_FILE)}</datasize>")


def _put_other_file(world: World) -> None:
    import hashlib

    month = world.wx / "msg" / "file" / "2026-11"
    month.mkdir(parents=True, exist_ok=True)
    (month / "c.txt").write_bytes(OTHER_FILE)
    world.hardlink("file_hardlink_info_v4", [(hashlib.md5(OTHER_FILE).hexdigest(), "2026-11", "", "c.txt")])


def _set_compress(world: World, ref: str, content: bytes, *, message: object = "keep") -> None:
    import zstandard

    local_id = int(ref.rsplit(":", 1)[1].rstrip("]"))
    conn = sqlite3.connect(world.acct.dir / "message_0.db")
    conn.execute(f"UPDATE {table_name(CHAT)} SET compress_content = ? WHERE local_id = ?",
                 (zstandard.ZstdCompressor().compress(content), local_id))
    if message != "keep":
        conn.execute(f"UPDATE {table_name(CHAT)} SET message_content = ? WHERE local_id = ?", (message, local_id))
    conn.commit()
    conn.close()


def _read(world: World, ref: str, item: int = 2):
    return world.call("wechat_read_file", {"ref": ref, "item": item})


# --------------------------------------------------------------------------- 1. one appmsg (first run on 750616b)


SPLIT_SIBLINGS = (f'wxid_alice:\n<msg><appmsg><type>19</type><title>x</title></appmsg>'
                  f'<appmsg><type>5</type><recorditem>{_cdata(GOOD)}</recorditem></appmsg></msg>')
SPLIT_SIBLINGS_2 = (f'wxid_alice:\n<msg><appmsg><type>19</type></appmsg>'
                    f'<appmsg><recorditem>{_cdata(GOOD)}</recorditem></appmsg></msg>')
DEEPER = f'<msg><wrap><appmsg><type>19</type><recorditem>{_cdata(GOOD)}</recorditem></appmsg></wrap></msg>'
EARLIER_RECORDITEM = (f'<msg><extra><recorditem>{_cdata(_other_record())}</recorditem></extra>'
                      f'<appmsg><type>19</type><recorditem>{_cdata(GOOD)}</recorditem></appmsg></msg>')


@pytest.mark.parametrize("stored", [SPLIT_SIBLINGS, SPLIT_SIBLINGS_2, DEEPER, EARLIER_RECORDITEM],
                         ids=["type and record in sibling appmsgs", "sibling appmsgs, record without type",
                              "appmsg not directly under msg", "another recorditem shown first"])
def test_type_and_record_must_come_from_the_single_appmsg_the_app_shows(world, stored):
    _put_secret_everywhere(world)
    _put_other_file(world)
    ref = world.add(stored)
    result = _read(world, ref)
    assert result.is_error and "belongs to item #2" not in result.text and "another chat's file" not in result.text, result.text[:300]
    assert "cannot be confirmed" in result.text  # refused by the stored-row check, not earlier


@pytest.mark.parametrize("compressed", [False, True], ids=["plain row", "zstd row"])
def test_a_genuine_record_still_opens(world, compressed):
    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD), compressed=compressed)
    result = _read(world, ref)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


# --------------------------------------------------------------------------- 2. the displayed column (first run on 750616b)


def test_two_columns_with_different_records_are_refused(world):
    """The app shows compress_content; message_content holds another history. Never the other one's file."""

    _put_secret_everywhere(world)
    _put_other_file(world)
    ref = world.add(history_message(_other_record()))  # message_content: the other record
    _set_compress(world, ref, history_message(GOOD).encode())  # compress_content: what the app displays
    shown = world.call("wechat_get_message", {"ref": ref})
    result = _read(world, ref)
    assert "another chat's file" not in result.text
    assert result.is_error and "stored twice with different contents" in result.text, result.text[:300]
    assert "cannot be confirmed" in shown.text  # the listing says so too


def test_two_columns_with_the_same_record_open(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD))
    _set_compress(world, ref, history_message(GOOD).encode())
    result = _read(world, ref)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


def test_record_only_in_compress_content_opens(world):
    _put_secret_everywhere(world)
    ref = world.add("placeholder")
    _set_compress(world, ref, history_message(GOOD).encode(), message=None)
    assert world.call("wechat_get_message", {"ref": ref}).text.count("#") >= 2
    result = _read(world, ref)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


def test_record_only_in_message_content_opens(world):
    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD), compressed=True)
    result = _read(world, ref)
    assert not result.is_error and "belongs to item #2 only" in result.text, result.text[:300]


def test_displayed_column_that_is_no_record_is_refused_not_replaced(world):
    """compress_content decodes (so the app shows it) but holds no record: message_content's record is not used."""

    _put_secret_everywhere(world)
    ref = world.add(history_message(GOOD))
    _set_compress(world, ref, b"<msg><appmsg><type>19</type><title>shown</title></appmsg></msg>")
    result = _read(world, ref)
    assert result.is_error and "belongs to item #2" not in result.text and "cannot be confirmed" in result.text, result.text[:300]
