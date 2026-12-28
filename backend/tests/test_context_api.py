"""The /ask flow with a saved chat uses the database memory, folds old turns in batches, recalls them later, and the read-only
/api/conversations/resolve route returns to a chat by id or by recency without reordering the list. Real Flask app, LLM faked, temporary database."""
import os, tempfile, unittest
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "ctxapi.db")
import app as appmod, context_manager as cm, db, llm

VID = "PART-01-3d452006"
ME, OTHER = {"X-Client-Id": "browser-ctx-0001"}, {"X-Client-Id": "browser-ctx-0002"}
SEEN = []


def fake_chat(messages, **kw):
    SEEN.append(messages)
    if messages[0]["content"].startswith("Update the running summary"):
        return "SUMMARY: the user asked about the zebra budget code ZB-9917", "fake"
    return "answer to " + messages[-1]["content"].split("Question: ")[-1][:30], "fake"


class ContextAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real, llm.chat = llm.chat, fake_chat
        cls.c = appmod.app.test_client()

    @classmethod
    def tearDownClass(cls): llm.chat = cls.real

    def ask(self, q, conv="conv-ctx-00001", h=ME):
        r = self.c.post("/ask", headers=h, json={"video_id": VID, "question": q, "conversation_id": conv})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200]); return r.get_json()

    def test_long_chat_is_folded_then_recalled_and_resolvable(self):
        self.ask("my zebra budget code is ZB-9917 please remember it")
        for i in range(8): self.ask(f"filler question number {i} about the talk")
        cm.compact_if_needed(self.owner(), "conv-ctx-00001")  # the answer saver also does this in the background; the compare-and-set makes it safe twice
        row = db.query("SELECT summary_upto_seq, pinned_summary FROM conversations WHERE id = 'conv-ctx-00001'")[0]
        self.assertGreater(row["summary_upto_seq"], 0); self.assertIn("ZB-9917", row["pinned_summary"])
        SEEN.clear()
        self.ask("what was my zebra code again ZB-9917?")
        final = [m for m in SEEN if m[0]["content"] and not m[0]["content"].startswith(("Update the running", "Rewrite"))][-1]
        self.assertIn("Earlier in this conversation", final[-1]["content"])      # exact old wording is brought back at the end of the prompt
        self.assertIn("ZB-9917", final[-1]["content"])
        self.assertEqual(final[1]["role"], "system"); self.assertTrue(final[1]["content"].startswith("Summary of the earlier conversation"))

        before = self.c.get("/api/conversations", headers=ME).get_json()
        r = self.c.get("/api/conversations/resolve?offset=0", headers=ME)
        self.assertEqual(r.status_code, 200)
        j = r.get_json(); self.assertEqual(j["conversation"]["id"], "conv-ctx-00001"); self.assertGreater(j["memory"]["summary_upto_seq"], 0)
        self.assertEqual(self.c.get("/api/conversations/resolve?id=conv-ctx-00001", headers=ME).status_code, 200)
        self.assertEqual(self.c.get("/api/conversations", headers=ME).get_json(), before)   # looking changed nothing
        self.assertEqual(self.c.get("/api/conversations/resolve?offset=5", headers=ME).status_code, 404)
        self.assertEqual(self.c.get("/api/conversations/resolve?id=conv-ctx-00001", headers=OTHER).status_code, 404)  # someone else's chat
        self.assertEqual(self.c.get("/api/conversations/resolve", headers=ME).status_code, 400)

    def owner(self):
        return db.query("SELECT owner FROM conversations WHERE id = 'conv-ctx-00001'")[0]["owner"]


if __name__ == "__main__":
    unittest.main()
