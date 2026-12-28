"""The list-everything route. The real app, real stored transcript; only the LLM is replaced by a stand-in that extracts digits from the passages."""
import json, re, unittest
import app as appmod, listing, llm, vstore

VID = "PART-01-3d452006"
TS = re.compile(r"\[(\d\d):(\d\d):(\d\d) - \d\d:\d\d:\d\d\]")
SP = re.compile(r"Speaker \d+")
MODE = {"compose": "ok", "map_fail": 0, "calls": []}


NUM = re.compile(r"\d[\d,]*\.?\d*")


def line_items(line):
    """(time, value, context) for every number on one transcript line; context = the words around it (what a careful extractor would write)."""
    m = TS.search(line)
    if not m:
        return []
    t = f"{m.group(1)}:{m.group(2)}:{m.group(3)}"; body = SP.sub(" ", TS.sub(" ", line)); out = []
    for k in NUM.finditer(body):
        ctx = " ".join(body[:k.start()].split()[-5:] + body[k.end():].split()[:3])
        out.append((t, k.group(0).rstrip(".,"), ctx))
    return out


def fake_chat(messages, **kw):
    sys_, user = messages[0]["content"], messages[-1]["content"]
    if not (sys_.startswith("You extract data") or "COMPLETE list" in user):
        return "A plain answer.", "fake"                              # an ordinary question (not the list route)
    MODE["calls"].append("map" if sys_.startswith("You extract data") else "compose")
    if sys_.startswith("You extract data"):                      # the extractor: every number in every passage line, with that line's start time
        if MODE["map_fail"] > 0:
            MODE["map_fail"] -= 1
            return "Sorry, here is some prose and no JSON at all.", "fake"
        items = [{"time": t, "value": v, "detail": ctx} for line in user.split("Passages:")[-1].splitlines() for t, v, ctx in line_items(line)]
        return "```json\n" + json.dumps(items) + "\n```", "fake"
    n = int(re.search(r"(\d+) items, numbered", user).group(1))   # the organiser
    if MODE["compose"] == "bad":
        return "I think the list looks great!", "fake"
    if MODE["compose"] == "forgets":                               # places only the first three ids, and one twice
        return json.dumps({"intro": "Figures from the video.", "groups": [{"title": "Start:", "ids": [1, 2, 3, 3]}, {"title": "Ghost", "ids": [999]}], "closing": "Noted."}), "fake"
    half = max(1, n // 2)
    return json.dumps({"intro": "These are the figures.", "groups": [{"title": "First half", "ids": list(range(1, half + 1))}, {"title": "Second half", "ids": list(range(half + 1, n + 1))}],
                       "closing": "Taken together they show the scale."}), "fake"


def truth(upto=None, since=0):
    """Every number really on a transcript line (a line that two overlapping passages both contain counts once)."""
    seen = set()
    for c in vstore.list_chunks(VID):
        if (upto is None or c["start_sec"] < upto) and c["start_sec"] >= since:
            for line in c["text"].splitlines():
                seen.update(line_items(line))
    return sorted(v for _, v, _ in seen)


class Detect(unittest.TestCase):
    def test_list_questions_are_detected(self):
        for q in ("list all the numbers and figures mentioned in the first 10 minutes", "List all the numbers and statistics mentioned in the whole video",
                  "give me every date mentioned", "what numbers are mentioned in the video", "show me all the percentages", "list every program mentioned",
                  "extract the names of the people", "which figures were quoted?", "Give me the complete list of numbers", "what are all the statistics"):
            self.assertTrue(listing.is_listing(q), q)
    def test_ordinary_questions_are_not(self):
        for q in ("summarise this video", "which World Bank program reached 11,932 MSMEs", "what did he say about the National Education Policy", "list the key takeaways",
                  "what happened in the first 10 mins", "how many MSMEs were reached", "who is speaking", "what is the first topic of the video", "what number of districts"):
            self.assertFalse(listing.is_listing(q), q)


class Pieces(unittest.TestCase):
    def test_batches_cover_everything_once_in_order(self):
        chunks = vstore.list_chunks(VID)
        for budget in (3000, 24000, 10 ** 7):
            b = listing.make_batches(chunks, budget=budget, max_batches=1000)
            self.assertEqual([c["start_sec"] for x in b for c in x], [c["start_sec"] for c in chunks])
        self.assertLessEqual(len(listing.make_batches(chunks, budget=100, max_batches=5)), 5)      # a long video gets bigger batches, not endless calls
    def test_merge_orders_and_drops_only_true_repeats(self):
        a = [{"sec": 100, "value": "50", "detail": "share of orders", "order": (0, 0)}, {"sec": 10, "value": "7", "detail": "speed", "order": (0, 1)}]
        b = [{"sec": 101, "value": "50", "detail": "the share of orders", "order": (1, 0)},        # same sentence read twice (overlap): dropped
             {"sec": 105, "value": "50", "detail": "districts covered by the bootcamp", "order": (1, 1)},   # same number, different meaning: kept
             {"sec": 900, "value": "50", "detail": "share of orders", "order": (1, 2)}]            # same words but far away: kept
        m = listing.merge([a, b]); self.assertEqual([i["sec"] for i in m], [10, 100, 105, 900])


class Run(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.real = llm.chat; llm.chat = fake_chat
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): MODE.update(compose="ok", map_fail=0, calls=[])
    def go(self, chunks=None, scope=None, q="list all the numbers"):
        return listing.run(q, chunks or vstore.list_chunks(VID), scope)

    def test_whole_video_list_is_complete_counted_and_in_order(self):
        ans, model, items, stats = self.go(); want = truth()
        self.assertEqual(len(items), len(want))
        self.assertGreater(stats["batches"], 1)                                                      # it really read the video in batches
        bullets = [l for l in ans.splitlines() if l.startswith("- ")]
        self.assertEqual(len(bullets), len(items)); self.assertEqual(sorted(i["value"] for i in items), sorted(want))   # every number, none extra
        self.assertIn(f"In total, {len(items)} items are listed", ans)
        secs = [i["sec"] for i in items]; self.assertEqual(secs, sorted(secs))
        self.assertTrue(re.search(r"^First half:$", ans, re.M)); self.assertIn("Taken together", ans)
        self.assertEqual(MODE["calls"].count("compose"), 1)
    def test_a_model_that_forgets_items_cannot_make_the_list_incomplete(self):
        MODE["compose"] = "forgets"; ans, _, items, _ = self.go()
        self.assertEqual(len([l for l in ans.splitlines() if l.startswith("- ")]), len(items)); self.assertIn("More items from the video:", ans)   # leftovers are still listed
        self.assertEqual(ans.count("- " + items[2]["value"] + ": " + items[2]["detail"]), 1)                              # the duplicated id 3 was not printed twice
    def test_unreadable_organiser_still_gives_the_full_list(self):
        MODE["compose"] = "bad"; ans, _, items, _ = self.go()
        self.assertEqual(len([l for l in ans.splitlines() if l.startswith("- ")]), len(items)); self.assertIn("complete list", ans)
    def test_a_batch_that_never_parses_fails_loudly_never_a_partial_list(self):
        MODE["map_fail"] = 10**6
        with self.assertRaises(llm.LLMError): self.go()
    def test_a_batch_that_parses_on_the_second_try_is_fine(self):
        MODE["map_fail"] = 1; ans, _, items, _ = self.go(); self.assertEqual(len(items), len(truth()))
    def test_nothing_found_says_so_in_the_sheets_exact_words(self):
        real = llm.chat; llm.chat = lambda m, **k: ("[]", "fake") if m[0]["content"].startswith("You extract") else real(m, **k)
        try: ans, _, items, _ = self.go()
        finally: llm.chat = real
        self.assertEqual((ans, items), ("I could not find this in the video.", []))
    def test_window_is_stated_and_only_the_window_is_read(self):
        chunks = [c for c in vstore.list_chunks(VID) if c["start_sec"] < 600]
        ans, _, items, _ = self.go(chunks, {"from": 0, "to": 600, "why": "first 10 minutes"})
        self.assertEqual(sorted(i["value"] for i in items), sorted(truth(600))); self.assertIn("covers the video from 00:00:00 to 00:10:00", ans)
    def test_progress_is_reported(self):
        seen = []; listing.run("list all the numbers", vstore.list_chunks(VID), None, lambda s, d, t: seen.append((s, d, t)))
        self.assertEqual(seen[0][0:2], ("reading", 0)); self.assertEqual(seen[-1][0], "writing"); self.assertEqual([x[1] for x in seen if x[0] == "reading"][-1], seen[0][2])


class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.real = llm.chat; llm.chat = fake_chat; cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): MODE.update(compose="ok", map_fail=0, calls=[])
    def ask(self, q): return self.c.post("/ask", json={"video_id": VID, "question": q})

    def test_ask_whole_video_numbers(self):
        j = self.ask("list all the numbers and statistics mentioned in the whole video").get_json()
        self.assertEqual(j["retrieval"]["route"], "enumerate"); self.assertEqual(j["retrieval"]["items"], len(truth())); self.assertGreater(j["retrieval"]["batches"], 1)
        self.assertEqual(len([l for l in j["answer"].splitlines() if l.startswith("- ")]), len(truth()))
        self.assertTrue(j["sources"]); self.assertLessEqual(len(j["sources"]), j["retrieval"]["passages"])
    def test_a_long_window_is_not_thinned(self):                                                      # the normal time route keeps only 12 passages
        j = self.ask("list all the numbers mentioned in the first 30 minutes").get_json()
        self.assertEqual(j["retrieval"]["route"], "enumerate"); self.assertGreater(j["retrieval"]["passages"], 12)
        self.assertEqual(j["retrieval"]["items"], len(truth(1800)))
    def test_empty_window_never_calls_the_model(self):
        real = appmod.retrieval.parse_time_scope; appmod.retrieval.parse_time_scope = lambda q, total: {"from": 99999.0, "to": 100600.0, "why": "far past the end"}
        try: j = self.ask("list all the numbers in that part").get_json()
        finally: appmod.retrieval.parse_time_scope = real
        self.assertIn("No speech was found", j["answer"]); self.assertEqual(MODE["calls"], [])
    def test_ordinary_questions_keep_their_routes(self):
        self.assertEqual(self.ask("what happened in the first 10 mins").get_json()["retrieval"]["route"], "time")
        self.assertEqual(self.ask("what does he say about automation").get_json()["retrieval"]["route"], "semantic")
    def test_failure_is_a_clean_error(self):
        MODE["map_fail"] = 10**6; r = self.ask("list all the numbers in the whole video"); self.assertEqual(r.status_code, 502); self.assertIn("ask again", r.get_json()["error"])
    def test_stream_reports_progress_then_the_complete_answer(self):
        r = self.c.post("/ask/stream", json={"video_id": VID, "question": "list all the numbers in the whole video"}); ev = []
        for block in r.get_data(as_text=True).split("\n\n"):
            if block.strip(): a, b = block.split("\n", 1); ev.append((a[7:], json.loads(b[6:])))
        names = [n for n, _ in ev]; self.assertEqual(names[0], "meta"); self.assertEqual(names[-1], "done"); self.assertIn("status", names)
        self.assertTrue(any("Reading the video, part" in d["text"] for n, d in ev if n == "status")); self.assertTrue(any("together" in d["text"] for n, d in ev if n == "status"))
        self.assertEqual(len([l for l in ev[-1][1]["answer"].splitlines() if l.startswith("- ")]), len(truth()))
    def test_stream_failure_is_an_error_event(self):
        MODE["map_fail"] = 10**6; r = self.c.post("/ask/stream", json={"video_id": VID, "question": "list all the numbers in the whole video"})
        self.assertIn("event: error", r.get_data(as_text=True))

if __name__ == "__main__":
    unittest.main()
