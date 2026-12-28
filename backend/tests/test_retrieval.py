import unittest, retrieval as R

TOTAL = 7200.0  # a 2-hour video

class TimeScope(unittest.TestCase):
    def w(self, q, total=TOTAL):
        s = R.parse_time_scope(q, total)
        return (s["from"], s["to"]) if s else None

    def test_first_n_minutes(self):
        self.assertEqual(self.w("what happend in the first 10 mins"), (0, 600))      # the real failing question
        self.assertEqual(self.w("What happened in the first 10 minutes?"), (0, 600))
        self.assertEqual(self.w("summarise the first five minutes"), (0, 300))
        self.assertEqual(self.w("first 30 seconds"), (0, 30))
        self.assertEqual(self.w("the first hour"), None)  # needs a number: "first hour" alone is not matched
        self.assertEqual(self.w("first 1 hour"), (0, 3600))
    def test_last(self):
        self.assertEqual(self.w("what was said in the last 5 minutes"), (6900, 7200))
        self.assertIsNone(self.w("last 5 minutes", total=0))  # length unknown: cannot place it
    def test_ranges(self):
        self.assertEqual(self.w("what happens from 10:00 to 20:00"), (600, 1200))
        self.assertEqual(self.w("between 1:05:00 and 1:10:00"), (3900, 4200))
        self.assertEqual(self.w("between 5 and 10 minutes"), (300, 600))
        self.assertEqual(self.w("from 5 to 10 mins"), (300, 600))
    def test_point(self):
        a, b = self.w("what is he saying at 12:40")
        self.assertTrue(a < 760 < b)
        a, b = self.w("at the 20 minute mark")
        self.assertTrue(a < 1200 < b)
        a, b = self.w("what happens in minute 15")
        self.assertTrue(a < 900 < b)
    def test_start_end(self):
        self.assertEqual(self.w("how does the video start? what is said at the beginning"), (0, 300))
        self.assertEqual(self.w("what is the conclusion"), (6900, 7200))
        self.assertEqual(self.w("towards the end what do they say"), None if False else (6900, 7200))
    def test_clamped_to_video(self):
        self.assertEqual(self.w("first 10 minutes", total=240), (0, 240))
    def test_topic_questions_are_not_time_questions(self):
        for q in ["who is the speaker", "what does he say about marketing", "list the key takeaways",
                  "why do people ignore you", "what is the end goal of the company", "tell me about the 10 steps"]:
            self.assertIsNone(self.w(q), q)

CH = lambda s, e, t: {"start_sec": s, "end_sec": e, "text": t}
CHUNKS = [CH(0, 120, "Welcome everyone. Today we talk about waste automation with AI tools."),
          CH(120, 400, "Raj introduces Vinh Giang, a communication coach from Australia."),
          CH(400, 700, "The invoice number 48213 was processed by the Tally integration."),
          CH(700, 900, "Questions from the audience about pricing and licences."),
          CH(900, 1200, "Closing remarks and thanks.")]

class Windows(unittest.TestCase):
    def test_window_in_order(self):
        got = R.window_chunks(CHUNKS, 0, 600)
        self.assertEqual([c["start_sec"] for c in got], [0, 120, 400])
    def test_thinning_keeps_coverage(self):
        many = [CH(i * 10, i * 10 + 10, "x") for i in range(100)]
        got = R.window_chunks(many, 0, 1000, max_n=10)
        self.assertEqual(len(got), 10); self.assertEqual(got[0]["start_sec"], 0); self.assertGreater(got[-1]["start_sec"], 800)
    def test_sections(self):
        secs = [{"start_sec": 0, "end_sec": 300, "summary": "a"}, {"start_sec": 300, "end_sec": 600, "summary": "b"}, {"start_sec": 600, "end_sec": 900, "summary": "c"}]
        self.assertEqual([s["summary"] for s in R.window_sections(secs, 0, 400)], ["a", "b"])

class Keywords(unittest.TestCase):
    def test_exact_number_found(self):
        top = R.bm25_rank(CHUNKS, "invoice 48213")[0][1]
        self.assertEqual(top["start_sec"], 400)
    def test_name_found(self):
        self.assertEqual(R.bm25_rank(CHUNKS, "who is Vinh Giang")[0][1]["start_sec"], 120)
    def test_no_match_returns_empty(self):
        self.assertEqual(R.bm25_rank(CHUNKS, "zzzz qqqq"), [])
    def test_hybrid_merges_and_labels(self):
        vec = [dict(CHUNKS[3], score=.5), dict(CHUNKS[0], score=.4)]  # meaning search missed the invoice chunk
        out = R.hybrid(vec, CHUNKS, "invoice 48213", k=3)
        starts = [c["start_sec"] for c in out]
        self.assertIn(400, starts)                      # keyword search rescued it
        self.assertEqual([c for c in out if c["start_sec"] == 400][0]["found_by"], "keywords")
        self.assertTrue(all(0 <= c["score"] <= 1.5 for c in out))
    def test_both_lists_rank_first(self):
        vec = [dict(CHUNKS[2], score=.6), dict(CHUNKS[3], score=.5)]
        out = R.hybrid(vec, CHUNKS, "invoice 48213 tally", k=3)
        self.assertEqual(out[0]["start_sec"], 400); self.assertEqual(out[0]["found_by"], "both")

if __name__ == "__main__":
    unittest.main(verbosity=1)
