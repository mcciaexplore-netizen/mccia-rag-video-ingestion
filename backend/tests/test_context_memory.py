"""Context memory in the database: finding a thread by id or recency, an identical prompt prefix after reopening, recall of folded turns
inside one thread only, fallback for a passage that no longer exists, and batch compaction that moves the watermark atomically.
Temporary SQLite database (the real Neon is never touched while MCCIA_TESTING is set); the model is replaced by a fake."""
import json, os, tempfile, unittest
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "ctx.db")
import chats, context_manager as cm, db, llm, memory

U, V = "u-test-1", "vid-1"


def make_thread(owner, tid, n_pairs=0, video=V, start_ms=1_000, texts=None):
    chats.create(owner, tid, video={"video_id": video, "filename": "f.mp4"})
    for i in range(n_pairs):
        q = (texts or {}).get(i, f"question {i} about topic {i}")
        chats.add_message(owner, tid, "user", q, at=start_ms + i * 2)
        chats.add_message(owner, tid, "bot", f"answer {i}", sources=[{"start_sec": 10 * i, "text": f"snippet {i}", "video_id": video}], at=start_ms + i * 2 + 1)


class Ctx(unittest.TestCase):
    def setUp(self):
        db.init()
        for t in ("messages", "conversations"):
            db.execute(f"DELETE FROM {t}")
        self.fake = mock.patch.object(llm, "chat", side_effect=lambda m, **k: ("SUMMARY of " + str(len(m[-1]["content"])), "fake"))
        self.fake.start()

    def tearDown(self):
        self.fake.stop()

    # 1 ---------------------------------------------------------------------------------------------------------------
    def test_tenth_most_recent_is_deterministic_and_reading_changes_nothing(self):
        for i in range(12):  # thread-00 is the oldest, thread-11 the newest; two share a time to test the tie break
            make_thread(U, f"thread-{i:02d}", 1, start_ms=1_000 + i * 100)
        db.execute("UPDATE conversations SET updated_ms = 5000 WHERE id IN ('thread-03', 'thread-04')")
        order = [r["id"] for r in db.query("SELECT id FROM conversations WHERE owner = ? ORDER BY updated_ms DESC, id DESC", (U,))]
        before = db.query("SELECT id, updated_ms FROM conversations ORDER BY id")
        th = cm.resolve_thread(U, recency_offset=9)
        self.assertEqual(th.thread_id, order[9])
        self.assertEqual(cm.resolve_thread(U, recency_offset=9).thread_id, order[9])  # same answer every time
        self.assertEqual(cm.resolve_thread(U, recency_offset=0).thread_id, order[0])
        cm.rehydrate_thread_state(U, th.thread_id); cm.session_view(U, th.thread_id)
        self.assertEqual(db.query("SELECT id, updated_ms FROM conversations ORDER BY id"), before)  # opening never reorders the list
        with self.assertRaises(cm.ThreadNotFound): cm.resolve_thread(U, recency_offset=12)
        with self.assertRaises(cm.ThreadNotFound): cm.resolve_thread("someone-else", thread_id="thread-01")
        with self.assertRaises(ValueError): cm.resolve_thread(U)

    # 2 ---------------------------------------------------------------------------------------------------------------
    def test_reopen_after_compaction_same_prefix_and_isolated_recall(self):
        secret = {0: "my variable name is zq_flux_7 and the budget is 4821"}
        make_thread(U, "thread-A", 10, texts=secret)
        make_thread(U, "thread-B", 10, texts={0: "zq_flux_7 appears here too but this is another chat"})
        self.assertTrue(cm.compact_if_needed(U, "thread-A"))
        row = db.query("SELECT pinned_summary, summary_upto_seq FROM conversations WHERE id = 'thread-A'")[0]
        self.assertGreater(row["summary_upto_seq"], 0)
        self.assertTrue(row["pinned_summary"].startswith("SUMMARY"))
        v1, v2 = cm.session_view(U, "thread-A", V), cm.session_view(U, "thread-A", V)
        m1 = llm.build_messages("next question", [], memory.history_messages(v1))
        m2 = llm.build_messages("a different question", [], memory.history_messages(v2))
        self.assertEqual(json.dumps(m1[:-1]), json.dumps(m2[:-1]))  # system + summary + tail: byte for byte the same on both calls
        self.assertEqual(v1["watermark"], row["summary_upto_seq"])
        hits = cm.recall(U, "thread-A", "what was my variable zq_flux_7", v1["watermark"])
        self.assertTrue(hits and "zq_flux_7" in hits[0]["content"])
        self.assertTrue(all(h["seq"] <= v1["watermark"] for h in hits))
        ids = {r["seq"] for r in db.query("SELECT seq FROM messages WHERE conversation_id = 'thread-A'")}
        self.assertTrue({h["seq"] for h in hits} <= ids)  # nothing from thread-B
        with self.assertRaises(cm.ThreadNotFound): cm.recall("someone-else", "thread-A", "zq_flux_7", 99)
        self.assertEqual(cm.recall(U, "thread-A", "zq_flux_7", 0), [])  # nothing is archived yet -> no recall
        self.assertIn("zq_flux_7", cm.episodic_text(hits))

    # 3 ---------------------------------------------------------------------------------------------------------------
    def test_missing_passage_falls_back_to_saved_snippet(self):
        make_thread(U, "thread-C", 2)
        with mock.patch("vstore.get_chunk_at", side_effect=lambda v, s: {"text": "live text"} if s == 0 else None):
            st = cm.rehydrate_thread_state(U, "thread-C")
        by = {p["start_sec"]: p for p in st.cited_chunks}
        self.assertEqual(by[0]["text"], "live text"); self.assertTrue(by[0]["from_store"])
        self.assertEqual(by[10]["text"], "snippet 1"); self.assertFalse(by[10]["from_store"])  # deleted from the index: the saved snippet is used

    # 4 ---------------------------------------------------------------------------------------------------------------
    def test_compaction_only_at_threshold_in_batches_and_atomic(self):
        make_thread(U, "thread-D", 7)  # 14 messages: exactly at the threshold, nothing to do
        self.assertFalse(cm.compact_if_needed(U, "thread-D"))
        self.assertEqual(db.query("SELECT summary_upto_seq FROM conversations WHERE id = 'thread-D'")[0]["summary_upto_seq"], 0)
        chats.add_message(U, "thread-D", "user", "one more"); chats.add_message(U, "thread-D", "bot", "ok")  # 16 messages
        first8 = [r["seq"] for r in db.query("SELECT seq FROM messages WHERE conversation_id = 'thread-D' ORDER BY seq LIMIT 8")]
        self.assertTrue(cm.compact_if_needed(U, "thread-D"))
        mark = db.query("SELECT summary_upto_seq FROM conversations WHERE id = 'thread-D'")[0]["summary_upto_seq"]
        self.assertEqual(mark, first8[-1])  # exactly the oldest 8 were folded
        self.assertFalse(cm.compact_if_needed(U, "thread-D"))  # 8 left: below the threshold, not folded every turn
        # a second worker that started from the old watermark cannot fold the same batch again
        n = db.run([("UPDATE conversations SET pinned_summary = 'x', summary_upto_seq = 999 WHERE id = ? AND owner = ? AND summary_upto_seq = ?", ("thread-D", U, 0))])
        self.assertEqual(n, 0)
        self.assertEqual(db.query("SELECT summary_upto_seq FROM conversations WHERE id = 'thread-D'")[0]["summary_upto_seq"], mark)

    def test_messages_are_append_only(self):
        make_thread(U, "thread-E", 1)
        with self.assertRaises(Exception): db.execute("UPDATE messages SET content = 'edited' WHERE conversation_id = 'thread-E'")
        self.assertEqual(db.query("SELECT content FROM messages WHERE conversation_id = 'thread-E' ORDER BY seq")[0]["content"], "question 0 about topic 0")

    def test_unanswered_question_is_not_replayed(self):
        make_thread(U, "thread-F", 2)
        chats.add_message(U, "thread-F", "user", "the question being asked right now")
        turns = cm.session_view(U, "thread-F", V)["turns"]
        self.assertEqual(len(turns), 2); self.assertNotIn("right now", json.dumps(turns))


if __name__ == "__main__":
    unittest.main()
