"""Phase 3: the LLM gateway (concurrency limit + queue) and the streaming /ask/stream endpoint. The provider is faked."""
import json, os, threading, time, unittest
import app as appmod, llm

VID = "PART-01-3d452006"


def events(resp):
    out = []
    for block in resp.get_data(as_text=True).split("\n\n"):
        if block.strip():
            ev, data = block.split("\n", 1)
            out.append((ev[7:], json.loads(data[6:])))
    return out


class Gateway(unittest.TestCase):
    def setUp(self):
        self.real = llm._chat; self.saved = {k: os.environ.get(k) for k in ("LLM_MAX_CONCURRENCY", "LLM_QUEUE_TIMEOUT")}
        self.now = self.peak = 0; self.lock = threading.Lock()
        def slow(*a, **k):
            with self.lock: self.now += 1; self.peak = max(self.peak, self.now)
            time.sleep(0.15)
            with self.lock: self.now -= 1
            return "ok", "m"
        llm._chat = slow
    def tearDown(self):
        llm._chat = self.real
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_never_more_than_the_limit_run_at_once(self):
        os.environ["LLM_MAX_CONCURRENCY"] = "2"; os.environ["LLM_QUEUE_TIMEOUT"] = "10"
        ts = [threading.Thread(target=lambda: llm.chat([])) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(self.peak, 2)
    def test_waiting_too_long_gives_a_clear_busy_error_not_a_hang(self):
        os.environ["LLM_MAX_CONCURRENCY"] = "1"; os.environ["LLM_QUEUE_TIMEOUT"] = "0.05"
        errs = []
        def go():
            try: llm.chat([])
            except llm.LLMError as e: errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertTrue(errs); self.assertEqual(errs[0].status, 429); self.assertIn("try again", str(errs[0]))
    def test_slots_are_released_after_a_failure(self):
        os.environ["LLM_MAX_CONCURRENCY"] = "1"; os.environ["LLM_QUEUE_TIMEOUT"] = "1"
        llm._chat = lambda *a, **k: (_ for _ in ()).throw(llm.LLMError("x"))
        for _ in range(3):
            with self.assertRaises(llm.LLMError): llm.chat([])
        self.assertEqual(llm.gateway_status()["active"], 0)


class Stream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real, cls.real_chat = llm.chat_stream, llm.chat; cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat_stream, llm.chat = cls.real, cls.real_chat
    def post(self, q="what happend in the first 10 mins"): return self.c.post("/ask/stream", json={"video_id": VID, "question": q})

    def test_words_arrive_in_pieces_then_done_with_full_answer(self):
        def gen(*a, **k):
            for w in ["The ", "first ten minutes ", "cover the intro and ", "the program."]: yield w
            return "fake"
        llm.chat_stream = gen
        r = self.post(); self.assertEqual(r.mimetype, "text/event-stream")
        ev = events(r); names = [n for n, _ in ev]
        self.assertEqual(names[0], "meta"); self.assertEqual(names[-1], "done"); self.assertGreaterEqual(names.count("token"), 1)
        done = ev[-1][1]
        self.assertEqual(done["answer"], "The first ten minutes cover the intro and the program.")
        self.assertEqual("".join(d["text"] for n, d in ev if n == "token"), done["answer"])
        self.assertGreater(len(done["sources"]), 0)
    def test_not_found_is_held_back_then_retried_wider(self):
        llm.chat_stream = lambda *a, **k: iter(["I could not find ", "this in the video."])
        llm.chat = lambda *a, **k: ("It is covered near minute 3.", "fake")
        ev = events(self.post()); names = [n for n, _ in ev]
        self.assertNotIn("token", names)                       # the "could not find" words never flashed on screen
        self.assertIn("status", names); self.assertEqual(ev[-1][1]["answer"], "It is covered near minute 3.")
        self.assertTrue(ev[-1][1]["retrieval"]["escalated"])
    def test_provider_error_is_an_error_event_not_a_hang(self):
        def gen(*a, **k):
            raise llm.LLMError("The LLM provider is busy right now (503).", status=503); yield
        llm.chat_stream = gen
        ev = events(self.post()); self.assertEqual(ev[-1][0], "error"); self.assertEqual(ev[-1][1]["status"], 503)
    def test_bad_request_is_plain_json_400(self):
        r = self.c.post("/ask/stream", json={"video_id": VID, "question": ""}); self.assertEqual(r.status_code, 400)
    def test_status_endpoint(self):
        j = self.c.get("/api/llm/status").get_json(); self.assertIn("max_concurrency", j); self.assertIn("waiting", j)

if __name__ == "__main__":
    unittest.main()
