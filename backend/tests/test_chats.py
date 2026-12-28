import os, tempfile, threading, unittest
_tmp = tempfile.mkdtemp(); os.environ["CHAT_DB"] = os.path.join(_tmp, "t.db"); os.environ.pop("DATABASE_URL", None)
import chats, db

A, B = "owner-aaaaaaaa", "owner-bbbbbbbb"
VID = {"video_id": "v1", "filename": "a.mp4"}

class Chats(unittest.TestCase):
    def test_create_add_read_in_order(self):
        c = chats.create(A, "conv-0001-aaaa", video=VID)
        self.assertEqual(c["title"], "New chat"); self.assertEqual(c["video"]["filename"], "a.mp4")
        chats.add_message(A, c["id"], "user", "What is the first topic of the talk?")
        chats.add_message(A, c["id"], "bot", "Welcome.", sources=[{"start": "00:00:01", "text": "hi"}], meta={"whole_video": True, "filtered_by": ["Raj"]})
        got = chats.get(A, c["id"])
        self.assertEqual([m["role"] for m in got["messages"]], ["user", "bot"])
        self.assertEqual(got["title"], "What is the first topic of the talk?")            # first question = title
        self.assertEqual(got["messages"][1]["sources"][0]["text"], "hi")
        self.assertTrue(got["messages"][1]["wholeVideo"]); self.assertEqual(got["messages"][1]["filteredBy"], ["Raj"])
    def test_create_is_idempotent(self):
        a = chats.create(A, "conv-0002-aaaa"); b = chats.create(A, "conv-0002-aaaa"); self.assertEqual(a["id"], b["id"])
    def test_owners_cannot_see_or_touch_each_other(self):
        chats.create(A, "conv-0003-aaaa"); chats.add_message(A, "conv-0003-aaaa", "user", "secret")
        self.assertIsNone(chats.get(B, "conv-0003-aaaa"))
        with self.assertRaises(KeyError): chats.add_message(B, "conv-0003-aaaa", "user", "hack")
        self.assertIsNone(chats.update(B, "conv-0003-aaaa", title="x")); self.assertFalse(chats.delete(B, "conv-0003-aaaa"))
        with self.assertRaises(ValueError): chats.create(B, "conv-0003-aaaa")              # cannot claim A's id
        self.assertNotIn("conv-0003-aaaa", [c["id"] for c in chats.list_conversations(B)])
        self.assertIsNotNone(chats.get(A, "conv-0003-aaaa"))
    def test_bad_ids_rejected(self):
        with self.assertRaises(ValueError): chats.create(A, "x")
        with self.assertRaises(ValueError): chats.create(A, "bad id with spaces!!")
    def test_list_newest_activity_first_and_pin_does_not_reorder(self):
        chats.create(A, "conv-0004-old1"); chats.add_message(A, "conv-0004-old1", "user", "old")
        chats.create(A, "conv-0005-new1"); chats.add_message(A, "conv-0005-new1", "user", "new")
        ids = [c["id"] for c in chats.list_conversations(A)]; self.assertLess(ids.index("conv-0005-new1"), ids.index("conv-0004-old1"))
        chats.update(A, "conv-0004-old1", pinned=True)
        ids2 = [c["id"] for c in chats.list_conversations(A)]; self.assertEqual(ids, ids2)
        self.assertTrue([c for c in chats.list_conversations(A) if c["id"] == "conv-0004-old1"][0]["pinned"])
    def test_rename_and_delete(self):
        chats.create(A, "conv-0006-aaaa"); chats.add_message(A, "conv-0006-aaaa", "user", "q")
        self.assertEqual(chats.update(A, "conv-0006-aaaa", title="Budget talk")["title"], "Budget talk")
        self.assertTrue(chats.delete(A, "conv-0006-aaaa")); self.assertIsNone(chats.get(A, "conv-0006-aaaa"))
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", ("conv-0006-aaaa",))[0]["n"], 0)  # no orphans
    def test_import_from_browser_is_idempotent(self):
        old = [{"id": "legacy-0001-aaaa", "title": "Old chat", "video": VID, "sessionId": "s1", "pinned": True, "created": 1000, "updated": 5000,
                "messages": [{"role": "user", "content": "hello"}, {"role": "bot", "content": "hi", "sources": [{"start": "00:00:01"}], "wholeVideo": True}]}]
        self.assertEqual(chats.import_many(B, old), 1); self.assertEqual(chats.import_many(B, old), 0)
        g = chats.get(B, "legacy-0001-aaaa"); self.assertEqual(len(g["messages"]), 2); self.assertTrue(g["pinned"]); self.assertEqual(g["updated"], 5000)
        self.assertEqual(g["sessionId"], "s1"); self.assertTrue(g["messages"][1]["wholeVideo"])
    def test_many_chats_written_in_parallel(self):                                    # parallel chats: no lost or mixed messages
        for i in range(8): chats.create(A, f"par-{i:04d}-aaaa")
        def work(i):
            for k in range(15): chats.add_message(A, f"par-{i:04d}-aaaa", "user" if k % 2 == 0 else "bot", f"chat {i} message {k}")
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]; [t.start() for t in ts]; [t.join() for t in ts]
        for i in range(8):
            msgs = chats.get(A, f"par-{i:04d}-aaaa")["messages"]
            self.assertEqual([m["content"] for m in msgs], [f"chat {i} message {k}" for k in range(15)])   # all there, in order, only its own
    def test_postgres_placeholder_translation(self):
        os.environ["DATABASE_URL"] = "postgresql://u:p@h/db"; os.environ["MCCIA_TEST_PG"] = "1"      # a fake address: only the text is checked, nothing connects
        try: self.assertEqual(db._sql("SELECT * FROM t WHERE a = ? AND b = ?"), "SELECT * FROM t WHERE a = %s AND b = %s"); self.assertTrue(db.is_pg())
        finally: os.environ.pop("DATABASE_URL"); os.environ.pop("MCCIA_TEST_PG")
        self.assertFalse(db.is_pg())

if __name__ == "__main__":
    unittest.main()
