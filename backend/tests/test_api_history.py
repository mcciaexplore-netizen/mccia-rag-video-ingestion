"""Simulated browser talking to the real Flask app: history endpoints + /ask saving both sides. LLM is replaced by a stub."""
import os, tempfile, unittest
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "api.db")
import app as appmod, llm

VID = "PART-01-3d452006"
ME, OTHER = {"X-Client-Id": "browser-me-0001"}, {"X-Client-Id": "browser-other-02"}
MODE = {"fail": False}

def fake_chat(messages, **kw):
    if MODE["fail"]: raise llm.LLMError("The LLM provider is busy right now (503).", status=503)
    return "It is about " + messages[-1]["content"].split("Question: ")[-1][:20], "fake"

class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.real = llm.chat; llm.chat = fake_chat; cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): MODE["fail"] = False

    def test_requires_client_id(self):
        self.assertEqual(self.c.get("/api/conversations").status_code, 400)
        self.assertEqual(self.c.post("/ask", json={"video_id": VID, "question": "hi there", "conversation_id": "conv-nohdr-0001"}).status_code, 400)
    def test_ask_saves_both_sides_and_history_restores(self):
        r = self.c.post("/ask", headers=ME, json={"video_id": VID, "question": "what happend in the first 10 mins", "conversation_id": "conv-api-0001"})
        j = r.get_json(); self.assertEqual(r.status_code, 200); self.assertEqual(j["conversation_id"], "conv-api-0001"); self.assertTrue(j["message"]["id"])
        # second turn of the same chat
        self.c.post("/ask", headers=ME, json={"video_id": VID, "question": "and who is speaking?", "conversation_id": "conv-api-0001", "session_id": j["session_id"]})
        got = self.c.get("/api/conversations/conv-api-0001", headers=ME).get_json()
        self.assertEqual([m["role"] for m in got["messages"]], ["user", "bot", "user", "bot"])
        self.assertEqual(got["title"], "what happend in the first 10 mins"); self.assertEqual(got["video"]["video_id"], VID)
        self.assertEqual(got["sessionId"], j["session_id"]); self.assertTrue(got["messages"][1]["sources"])
        lst = self.c.get("/api/conversations", headers=ME).get_json()["conversations"]
        self.assertIn("conv-api-0001", [c["id"] for c in lst]); self.assertEqual([c for c in lst if c["id"] == "conv-api-0001"][0]["count"], 4)
    def test_other_browser_cannot_see_it(self):
        self.c.post("/ask", headers=ME, json={"video_id": VID, "question": "private question here", "conversation_id": "conv-api-0002"})
        self.assertEqual(self.c.get("/api/conversations/conv-api-0002", headers=OTHER).status_code, 404)
        self.assertNotIn("conv-api-0002", [c["id"] for c in self.c.get("/api/conversations", headers=OTHER).get_json()["conversations"]])
        self.assertEqual(self.c.delete("/api/conversations/conv-api-0002", headers=OTHER).status_code, 404)
        r = self.c.post("/ask", headers=OTHER, json={"video_id": VID, "question": "steal this chat", "conversation_id": "conv-api-0002"}); self.assertEqual(r.status_code, 403)
    def test_llm_failure_is_saved_as_an_error_bubble(self):
        MODE["fail"] = True
        r = self.c.post("/ask", headers=ME, json={"video_id": VID, "question": "will this fail now", "conversation_id": "conv-api-0003"}); self.assertEqual(r.status_code, 503)
        m = self.c.get("/api/conversations/conv-api-0003", headers=ME).get_json()["messages"]
        self.assertEqual([x["role"] for x in m], ["user", "bot"]); self.assertTrue(m[1]["error"]); self.assertIn("busy", m[1]["content"])
    def test_rename_pin_delete(self):
        self.c.post("/api/conversations", headers=ME, json={"id": "conv-api-0004", "video": {"video_id": VID, "filename": "PART 01.mp4"}})
        p = self.c.patch("/api/conversations/conv-api-0004", headers=ME, json={"title": "Edufest talk", "pinned": True}).get_json()
        self.assertEqual((p["title"], p["pinned"]), ("Edufest talk", True))
        self.assertEqual(self.c.delete("/api/conversations/conv-api-0004", headers=ME).status_code, 200)
        self.assertEqual(self.c.get("/api/conversations/conv-api-0004", headers=ME).status_code, 404)
    def test_import_then_clear_all(self):
        body = {"conversations": [{"id": "old-browser-0001", "title": "From browser", "video": {"video_id": VID}, "messages": [{"role": "user", "content": "q"}, {"role": "bot", "content": "a"}]}]}
        self.assertEqual(self.c.post("/api/conversations/import", headers=OTHER, json=body).get_json()["imported"], 1)
        self.assertEqual(self.c.post("/api/conversations/import", headers=OTHER, json=body).get_json()["imported"], 0)
        self.assertEqual(self.c.delete("/api/conversations", headers=OTHER).status_code, 200)
        self.assertEqual(self.c.get("/api/conversations", headers=OTHER).get_json()["conversations"], [])
        self.assertTrue(self.c.get("/api/conversations", headers=ME).get_json()["conversations"])   # the other browser is untouched
    def test_cors_allows_the_new_header_and_method(self):
        r = self.c.options("/api/conversations/x", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "x-client-id,content-type"})
        self.assertIn("PATCH", r.headers.get("Access-Control-Allow-Methods", "")); self.assertIn("X-Client-Id".lower(), r.headers.get("Access-Control-Allow-Headers", "").lower())

if __name__ == "__main__":
    unittest.main()
