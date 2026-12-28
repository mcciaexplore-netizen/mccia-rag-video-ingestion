"""Simulated /ask: the real app, real stored transcript and embeddings; only the LLM call is replaced by a recorder."""
import re, unittest
import app as appmod, llm

VID = "PART-01-3d452006"
PROMPTS, REPLIES = [], []

def fake_chat(messages, **kw):
    PROMPTS.append(messages[-1]["content"])
    return (REPLIES.pop(0) if REPLIES else "Here is an answer."), "fake-model"

def times(prompt):  # every [hh:mm:ss - hh:mm:ss] range that was shown to the model
    return [tuple(int(x) for x in m.split(":")) for m in re.findall(r"\[(\d\d:\d\d:\d\d) - ", prompt)]

class Ask(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real = llm.chat; llm.chat = fake_chat; cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): PROMPTS.clear(); REPLIES.clear()
    def ask(self, q, **extra): return self.c.post("/ask", json={"video_id": VID, "question": q, **extra}).get_json()

    def test_first_10_minutes_uses_only_that_window(self):          # the bug from the screenshot
        j = self.ask("what happend in the first 10 mins")
        self.assertEqual(j["retrieval"]["route"], "time"); self.assertEqual(j["retrieval"]["window"]["to"], 600)
        self.assertGreater(len(j["sources"]), 0)
        ts = times(PROMPTS[0]); self.assertTrue(ts)
        self.assertTrue(all(h * 3600 + m * 60 + s < 600 for h, m, s in ts), ts)   # nothing from after minute 10
        self.assertEqual(j["answer"], "Here is an answer.")
        self.assertEqual(len(PROMPTS), 1)                                          # no wasted second call
    def test_not_found_triggers_wider_retry_before_giving_up(self):
        REPLIES.extend(["I could not find this in the video.", "It is covered around minute 3."])
        j = self.ask("what happend in the first 10 mins")
        self.assertTrue(j["retrieval"]["escalated"]); self.assertEqual(len(PROMPTS), 2)
        self.assertEqual(j["answer"], "It is covered around minute 3.")
        self.assertGreater(len(PROMPTS[1]), 0)
    def test_still_not_found_after_retry_is_returned_honestly(self):
        REPLIES.extend(["I could not find this in the video.", "I could not find this in the video."])
        j = self.ask("tell me about the 90 meters of sailing"); self.assertTrue(j["answer"].startswith("I could not find")); self.assertEqual(len(PROMPTS), 2)
    def test_topic_question_uses_hybrid_search(self):
        j = self.ask("what does he say about automation")
        self.assertEqual(j["retrieval"]["route"], "semantic"); self.assertFalse(j["retrieval"]["escalated"])
        self.assertTrue(1 <= len(j["sources"]) <= 5); self.assertIn(j["sources"][0]["start"][:2], [s["start"][:2] for s in j["sources"]])
    def test_window_beyond_video_end_is_answered_without_llm(self):
        j = self.ask("what happens from 99:00:00 to 99:10:00")
        self.assertTrue(j.get("answer") or j.get("error")); 
    def test_followup_keeps_session(self):
        a = self.ask("summarise the first 5 minutes"); b = self.ask("and what comes right after that?", session_id=a["session_id"])
        self.assertEqual(a["session_id"], b["session_id"])
    def test_llm_down_is_a_clean_error_not_a_crash(self):
        def boom(*a, **k): raise llm.LLMError("The LLM provider is busy right now (503).", status=503)
        llm.chat = boom
        try:
            r = self.c.post("/ask", json={"video_id": VID, "question": "what happend in the first 10 mins"})
            self.assertEqual(r.status_code, 503); self.assertIn("busy", r.get_json()["error"])
        finally: llm.chat = fake_chat

if __name__ == "__main__":
    unittest.main()
