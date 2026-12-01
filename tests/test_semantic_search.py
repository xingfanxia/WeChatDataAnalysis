"""Semantic search core: chunking, incremental build, crash safety, filters, fusion.

Synthetic chats and a deterministic fake embedder only; no model, no real data.
"""

from __future__ import annotations

import threading
import zlib

import numpy as np
import pytest

from wechat_decrypt_tool.semantic_search import store as store_mod
from wechat_decrypt_tool.semantic_search.builder import BuildOptions, run_build
from wechat_decrypt_tool.semantic_search.chunking import ChatMessage, ChunkingConfig, chunk_messages, message_text
from wechat_decrypt_tool.semantic_search.search import (
    Candidate,
    filter_rows,
    keyword_candidates,
    load_chunks,
    pick_line,
    rrf_fuse,
    semantic_candidates,
    snippet_window,
    top_k,
)
from wechat_decrypt_tool.semantic_search.store import IndexStore, decode_msg_ids, encode_msg_ids, load_published

FAST = BuildOptions(pause_seconds=0, embed_batch=1, publish_interval=10**9)


class FakeEmbedder:
    """Bag-of-characters hashing: texts sharing characters are similar."""

    model_key = "fake-embedder"
    dim = 64

    def __init__(self, fail_on_call: int | None = None):
        self.calls: list[int] = []
        self.fail_on_call = fail_on_call

    def embed(self, texts, *, is_query=False):
        self.calls.append(len(texts))
        if self.fail_on_call is not None and len(self.calls) >= self.fail_on_call:
            raise RuntimeError("simulated crash during embedding")
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            body = " ".join(line.split(": ", 1)[-1] for line in str(text).split("\n"))
            for ch in body:
                if not ch.isspace():
                    out[i, zlib.crc32(ch.encode()) % self.dim] += 1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return out / norms

    @property
    def embedded(self) -> int:
        return sum(self.calls)


class FakeSource:
    def __init__(self, chats: dict[str, list[ChatMessage]]):
        self.chats = chats
        self.reads: list[str] = []

    def chat_signature(self, username):
        msgs = self.chats.get(username) or []
        if not msgs:
            return []
        last = int(msgs[-1].msg_id.rsplit(":", 1)[1])
        return [["message_0", f"Msg_{username}", last, msgs[-1].sort_seq, len(msgs)]]

    def read_messages(self, username):
        self.reads.append(username)
        return list(self.chats[username])


def msg(chat: str, local_id: int, t: int, sender: str, text: str) -> ChatMessage:
    return ChatMessage(
        msg_id=f"message_0:Msg_{chat}:{local_id}",
        create_time=t,
        sort_seq=t * 1000,
        sender=sender,
        label=sender,
        text=text,
    )


def synthetic_chats() -> dict[str, list[ChatMessage]]:
    base = 1_700_000_000
    return {
        "alice": [
            msg("alice", 1, base, "alice", "下周六我要搬家到新公寓"),
            msg("alice", 2, base + 60, "me", "需要我帮忙搬箱子吗"),
            msg("alice", 3, base + 120, "alice", "不用了叫了搬家公司"),
            msg("alice", 4, base + 90_000, "alice", "推荐一家牙医诊所给你"),
            msg("alice", 5, base + 90_060, "me", "好的我去看看牙"),
        ],
        "team@chatroom": [
            msg("team@chatroom", 1, base + 1000, "bob", "季度汇报定在周一上午"),
            msg("team@chatroom", 2, base + 1060, "carol", "我来准备用户增长的数据"),
        ],
        "dave": [
            msg("dave", 1, base + 5000, "dave", "周末去爬山吗 带上登山杖"),
            msg("dave", 2, base + 5060, "me", "好啊 天气预报说晴天"),
        ],
    }


def query_ids(tmp_path, query: str, k: int = 3, **filters) -> list[int]:
    store = IndexStore(tmp_path)
    conn = store.connect()
    try:
        index = load_published(store, conn)
        cands = semantic_candidates(conn, index, FakeEmbedder(), query, limit=k, **filters)
        return [c.chunk_id for c in cands]
    finally:
        conn.close()


def chunk_text(tmp_path, chunk_id: int) -> str:
    conn = IndexStore(tmp_path).connect()
    try:
        return "\n".join(load_chunks(conn, [chunk_id])[chunk_id]["lines"])
    finally:
        conn.close()


# -- chunking -----------------------------------------------------------------


def test_message_text_keeps_meaningful_text_and_skips_noise():
    assert message_text({"renderType": "text", "content": "  明天\n见  "}) == "明天 见"
    assert message_text({"renderType": "text", "content": "[图片]"}) is None
    assert message_text({"renderType": "image", "content": "[图片]"}) is None
    assert message_text({"renderType": "system", "content": "你撤回了一条消息"}) is None
    assert message_text({"renderType": "transfer", "content": "转账"}) is None
    assert message_text({"renderType": "voice", "content": "[语音 3秒]"}) is None
    assert message_text({"renderType": "voice", "content": "[语音 3秒]"}, voice_transcript="我到楼下了") == "[语音] 我到楼下了"
    quote = message_text(
        {"renderType": "quote", "content": "就是这家", "quoteTitle": "小王", "quoteContent": "城东那家牙科"}
    )
    assert quote == "就是这家 〔引用 小王: 城东那家牙科〕"
    assert message_text({"renderType": "quote", "content": "好", "quoteContent": "[图片]"}) == "好"
    assert message_text({"renderType": "link", "title": "租房攻略", "content": "如何避坑"}) == "[链接] 租房攻略 — 如何避坑"
    assert message_text({"renderType": "file", "title": "合同.pdf", "content": "[文件] 合同.pdf"}) == "[文件] 合同.pdf"
    assert message_text({"renderType": "location", "locationPoiname": "人民广场"}) == "[位置] 人民广场"
    assert len(message_text({"renderType": "text", "content": "长" * 1000}, max_chars=50)) == 50


def test_chunks_split_on_time_gap():
    msgs = [msg("a", 1, 0, "x", "第一段对话内容"), msg("a", 2, 60, "y", "继续第一段"), msg("a", 3, 60 + 1801, "x", "隔了半小时以上")]
    chunks = chunk_messages(msgs, ChunkingConfig(gap_seconds=1800))
    assert [c.msg_ids for c in chunks] == [[msgs[0].msg_id, msgs[1].msg_id], [msgs[2].msg_id]]
    assert chunks[0].lines == ["x: 第一段对话内容", "y: 继续第一段"]
    assert chunks[0].first_time == 0 and chunks[0].last_time == 60
    assert chunks[0].senders == ["x", "y"]


def test_chunks_capped_in_size_with_overlap_and_tiny_chunks_dropped():
    cfg = ChunkingConfig(max_chars=100, overlap_messages=2, max_messages=50)
    msgs = [msg("a", i, i * 10, "x", f"消息{i:02d}" + "内容" * 10) for i in range(1, 13)]
    chunks = chunk_messages(msgs, cfg)
    assert len(chunks) > 2
    for c in chunks:
        assert sum(len(line) + 1 for line in c.lines) <= cfg.max_chars
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.msg_ids[:2] == prev.msg_ids[-2:]  # overlap carried over
    covered = {m for c in chunks for m in c.msg_ids}
    assert covered == {m.msg_id for m in msgs}

    tiny = chunk_messages([msg("a", 1, 0, "x", "嗯"), msg("a", 2, 5000, "x", "这条足够长了")], cfg)
    assert [c.msg_ids for c in tiny] == [["message_0:Msg_a:2"]]


def test_appending_messages_only_changes_the_tail():
    cfg = ChunkingConfig(max_chars=80)
    msgs = [msg("a", i, i * 30, "x", f"第{i}条消息说点什么") for i in range(1, 30)]
    before = chunk_messages(msgs[:20], cfg)
    after = chunk_messages(msgs, cfg)
    assert [c.text for c in before[:-1]] == [c.text for c in after[: len(before) - 1]]


def test_msg_id_encoding_round_trip():
    ids = ["message_0:Msg_x:1", "message_0:Msg_x:2", "message_1:Msg_x:7", "message_0:Msg_x:9"]
    assert decode_msg_ids(encode_msg_ids(ids)) == ids


# -- build: incremental, resumable, crash-safe ---------------------------------------


def test_incremental_build_does_only_new_work(tmp_path):
    chats = synthetic_chats()
    src, emb = FakeSource(chats), FakeEmbedder()
    stats = run_build(IndexStore(tmp_path), src, list(chats), emb, options=FAST)
    assert stats["chatsToIndex"] == 3 and stats["phase"] == "done"
    first_total = emb.embedded
    assert first_total == stats["chunksEmbedded"] == 4  # alice: 2 chunks (time gap), team: 1, dave: 1
    conn = IndexStore(tmp_path).connect()
    assert IndexStore.get_meta(conn)["current_gen"] == "1"
    conn.close()

    # Unchanged source: nothing read, nothing embedded, no new generation.
    src.reads.clear()
    emb2 = FakeEmbedder()
    stats = run_build(IndexStore(tmp_path), src, list(chats), emb2, options=FAST)
    assert src.reads == [] and emb2.embedded == 0 and stats["chatsToIndex"] == 0
    conn = IndexStore(tmp_path).connect()
    assert IndexStore.get_meta(conn)["current_gen"] == "1"
    conn.close()

    # Append to one chat: only that chat is re-read, only its changed tail chunk embedded.
    chats["alice"].append(msg("alice", 6, chats["alice"][-1].create_time + 30, "alice", "城东那家口腔医院"))
    emb3 = FakeEmbedder()
    stats = run_build(IndexStore(tmp_path), src, list(chats), emb3, options=FAST)
    assert src.reads == ["alice"]
    assert emb3.embedded == 1 and stats["chunksKept"] == 1
    hit = query_ids(tmp_path, "口腔医院", k=1)[0]
    assert "口腔医院" in chunk_text(tmp_path, hit)

    # A chat that disappears from the eligible list is dropped from the next generation.
    del chats["dave"]
    stats = run_build(IndexStore(tmp_path), src, list(chats), FakeEmbedder(), options=FAST)
    assert stats["chatsDropped"] == 1
    conn = IndexStore(tmp_path).connect()
    index = load_published(IndexStore(tmp_path), conn)
    assert "dave" not in index.chats and index.size == 3
    conn.close()


def test_crash_mid_build_keeps_previous_generation_and_resume_finishes(tmp_path):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    before = query_ids(tmp_path, "搬家公司")

    chats["erin"] = [msg("erin", 1, 1_700_100_000, "erin", "护照丢了要去补办")]
    chats["frank"] = [msg("frank", 1, 1_700_200_000, "frank", "信用卡被盗刷了")]
    chats["team@chatroom"].append(msg("team@chatroom", 3, 1_700_001_100, "bob", "汇报改到周二"))
    with pytest.raises(RuntimeError):
        run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(fail_on_call=2), options=FAST)

    # Previous generation untouched and fully readable.
    conn = IndexStore(tmp_path).connect()
    assert IndexStore.get_meta(conn)["current_gen"] == "1"
    conn.close()
    assert query_ids(tmp_path, "搬家公司") == before
    for chunk_id in before:
        assert chunk_text(tmp_path, chunk_id)

    # Resume: chats committed before the crash are not redone.
    src, emb = FakeSource(chats), FakeEmbedder()
    stats = run_build(IndexStore(tmp_path), src, list(chats), emb, options=FAST)
    assert stats["chatsToIndex"] == 2 and len(src.reads) == 2
    assert "补办" in chunk_text(tmp_path, query_ids(tmp_path, "护照补办", k=1)[0])
    assert "盗刷" in chunk_text(tmp_path, query_ids(tmp_path, "信用卡盗刷", k=1)[0])


def test_failed_publish_leaves_current_generation(tmp_path, monkeypatch):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    before = query_ids(tmp_path, "牙医")

    chats["alice"].append(msg("alice", 6, chats["alice"][-1].create_time + 30, "alice", "还有一家眼科也不错"))
    real_replace = store_mod.os.replace

    def flaky_replace(src, dst):
        if str(dst).endswith(".npz"):
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(store_mod.os, "replace", flaky_replace)
    with pytest.raises(OSError):
        run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    monkeypatch.setattr(store_mod.os, "replace", real_replace)

    conn = IndexStore(tmp_path).connect()
    assert IndexStore.get_meta(conn)["current_gen"] == "1"
    conn.close()
    store_mod._CACHE.clear()
    assert query_ids(tmp_path, "牙医") == before
    assert "牙医" in chunk_text(tmp_path, before[0])  # superseded row kept for gen 1

    # The next build publishes the pending change.
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    assert "眼科" in chunk_text(tmp_path, query_ids(tmp_path, "眼科", k=1)[0])
    assert not list(IndexStore(tmp_path).dir.glob("*.tmp"))


def test_cancel_publishes_committed_work(tmp_path):
    chats = synthetic_chats()
    cancel = threading.Event()
    seen = []

    def progress(values):
        seen.append(values.get("chatsDone"))
        if values.get("chatsDone") == 1:
            cancel.set()

    stats = run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST, cancel=cancel, progress=progress)
    assert stats["phase"] == "cancelled" and stats["chatsDone"] == 1
    conn = IndexStore(tmp_path).connect()
    assert load_published(IndexStore(tmp_path), conn).size >= 1
    conn.close()


def test_model_change_forces_reembedding(tmp_path):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)

    class OtherModel(FakeEmbedder):
        model_key = "other-model"

    emb = OtherModel()
    stats = run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), emb, options=FAST)
    assert stats["chatsToIndex"] == 3 and emb.embedded == 4
    conn = IndexStore(tmp_path).connect()
    assert load_published(IndexStore(tmp_path), conn).model_key == "other-model"
    conn.close()


# -- query: filters, top-k, fusion ----------------------------------------------------


def test_filters_by_chat_time_and_sender(tmp_path):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    store = IndexStore(tmp_path)
    conn = store.connect()
    try:
        index = load_published(store, conn)
        assert filter_rows(index, conn) is None
        rows = filter_rows(index, conn, usernames=["team@chatroom"])
        assert {index.chats[index.chat[r]] for r in rows} == {"team@chatroom"}
        late = filter_rows(index, conn, start_time=1_700_050_000)
        assert {int(index.ids[r]) for r in late} == {int(i) for i, t in zip(index.ids, index.last) if t >= 1_700_050_000}
        carol = filter_rows(index, conn, sender="carol")
        assert len(carol) == 1 and index.chats[index.chat[carol[0]]] == "team@chatroom"
        none = filter_rows(index, conn, usernames=["alice"], sender="carol")
        assert len(none) == 0
        # Filtered search never returns rows outside the filter.
        ids = query_ids(tmp_path, "搬家", k=10, usernames=["dave"])
        assert ids and all(load_chunks(conn, [i])[i]["username"] == "dave" for i in ids)
        assert query_ids(tmp_path, "搬家", k=10, usernames=["nobody"]) == []
    finally:
        conn.close()


def test_top_k_orders_by_cosine():
    vectors = np.eye(4, dtype=np.float16)
    rows, scores = top_k(vectors, np.array([0.1, 0.9, 0.0, 0.4], dtype=np.float32), 2)
    assert rows.tolist() == [1, 3] and scores[0] > scores[1]
    rows, _ = top_k(vectors, np.array([1, 1, 1, 1], dtype=np.float32), 5, rows=np.array([2, 3]))
    assert sorted(rows.tolist()) == [2, 3]


def test_rrf_fusion_rewards_agreement():
    semantic = [Candidate(1, semantic_score=0.9), Candidate(2, semantic_score=0.8), Candidate(3, semantic_score=0.7)]
    keyword = [Candidate(3, keyword_msg_ids=["m3"]), Candidate(4, keyword_msg_ids=["m4"])]
    fused = rrf_fuse(semantic, keyword, k=60)
    assert [c.chunk_id for c in fused] == [3, 1, 2, 4]
    top = fused[0]
    assert top.semantic_rank == 3 and top.keyword_rank == 1 and top.keyword_msg_ids == ["m3"]
    assert top.score == pytest.approx(1 / 63 + 1 / 61)


def test_keyword_hits_map_to_published_chunks(tmp_path):
    chats = synthetic_chats()
    run_build(IndexStore(tmp_path), FakeSource(chats), list(chats), FakeEmbedder(), options=FAST)
    store = IndexStore(tmp_path)
    conn = store.connect()
    try:
        index = load_published(store, conn)
        target = chats["alice"][3]
        hits = [
            {"username": "alice", "id": target.msg_id, "createTime": target.create_time},
            {"username": "alice", "id": "message_0:Msg_alice:999", "createTime": target.create_time},
            {"username": "ghost", "id": "message_0:Msg_ghost:1", "createTime": 1},
        ]
        cands = keyword_candidates(conn, index, hits)
        assert len(cands) == 1 and cands[0].keyword_msg_ids == [target.msg_id]
        assert target.msg_id in load_chunks(conn, [cands[0].chunk_id])[cands[0].chunk_id]["msgIds"]
    finally:
        conn.close()


def test_citation_line_and_snippet_window():
    lines = ["a: 你好", "b: 推荐一家牙医", "a: 谢谢"]
    ids = ["m1", "m2", "m3"]
    assert pick_line(lines, ids, "牙医推荐") == 1
    assert pick_line(lines, ids, "whatever", keyword_msg_ids=["m3"]) == 2
    assert pick_line(lines, ids, "zzz") == 0
    assert snippet_window(3, 1, 8) == (0, 3)
    assert snippet_window(20, 0, 8) == (0, 8)
    assert snippet_window(20, 19, 8) == (12, 20)
    assert snippet_window(20, 10, 8) == (6, 14)


def test_empty_account_publishes_an_empty_generation(tmp_path):
    stats = run_build(IndexStore(tmp_path), FakeSource({}), [], FakeEmbedder(), options=FAST)
    assert stats["chatsTotal"] == 0
    assert query_ids(tmp_path, "anything") == []


def test_cancel_inside_a_large_chat_commits_nothing_for_it(tmp_path):
    big = {"big": [msg("big", i, i * 7200, "x", f"第{i}段很长的对话内容") for i in range(1, 30)]}
    cancel = threading.Event()

    class CancelAfterFirstSlice(FakeEmbedder):
        def embed(self, texts, *, is_query=False):
            cancel.set()
            return super().embed(texts, is_query=is_query)

    emb = CancelAfterFirstSlice()
    stats = run_build(IndexStore(tmp_path), FakeSource(big), ["big"], emb, options=FAST, cancel=cancel)
    assert stats["phase"] == "cancelled" and emb.embedded == 1 and stats["chatsDone"] == 0
    conn = IndexStore(tmp_path).connect()
    assert IndexStore.chat_signatures(conn) == {}
    conn.close()
    stats = run_build(IndexStore(tmp_path), FakeSource(big), ["big"], FakeEmbedder(), options=FAST)
    assert stats["chatsDone"] == 1 and stats["chunksEmbedded"] == 29
