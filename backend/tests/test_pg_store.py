"""Postgres + pgvector store, against the real database in DATABASE_URL (skipped when there is none). Uses its own scratch video id."""
import os, unittest
from dotenv import dotenv_values
# read the URL WITHOUT putting it in the process environment, or the other test files would talk to the real database too
URL = (dotenv_values(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")).get("DATABASE_URL") or "").strip()
VID = "zz-test-pgstore"

@unittest.skipUnless(URL.startswith(("postgres://", "postgresql://")), "needs DATABASE_URL=postgresql://... in backend/.env")
class PgStore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = os.environ.get("DATABASE_URL"); os.environ["DATABASE_URL"] = URL; os.environ["MCCIA_TEST_PG"] = "1"   # the one test allowed to use Postgres
        import pg_store; cls.s = pg_store; cls.dim = pg_store.EMBEDDING_DIM
    @classmethod
    def tearDownClass(cls):
        os.environ.pop("DATABASE_URL", None); os.environ.pop("MCCIA_TEST_PG", None)
        if cls.old is not None: os.environ["DATABASE_URL"] = cls.old
    def vec(self, i):
        v = [0.0] * self.dim; v[i] = 1.0; return v
    def chunk(self, i, text):
        return {"start_sec": i * 10, "end_sec": i * 10 + 9, "text": text, "speakers": ["A"], "embedding": self.vec(i)}
    def tearDown(self): self.s.delete_video(VID)

    def test_roundtrip_search_and_order(self):
        s = self.s; s.add_video(VID, "x.mp4", "fp-zz"); self.assertEqual(s.find_video_by_fingerprint("fp-zz"), VID)
        s.replace_chunks(VID, [self.chunk(i, f"text {i}") for i in range(5)])
        r = s.search_chunks(VID, self.vec(3), 3)
        self.assertEqual(r[0]["text"], "text 3"); self.assertAlmostEqual(r[0]["score"], 1.0, places=4); self.assertEqual(len(r), 3)
        self.assertNotIn("embedding", r[0]); self.assertEqual(r[0]["speakers"], ["A"])
        self.assertEqual([c["start_sec"] for c in s.list_chunks(VID)], [0, 10, 20, 30, 40])
        self.assertEqual(s.get_chunk_at(VID, 20)["text"], "text 2")
    def test_replace_swaps_everything_and_wrong_size_is_rejected(self):
        s = self.s; s.add_video(VID, "x.mp4")
        s.replace_chunks(VID, [self.chunk(0, "old")]); s.replace_chunks(VID, [self.chunk(1, "new")])
        self.assertEqual([c["text"] for c in s.list_chunks(VID)], ["new"])
        with self.assertRaises(ValueError): s.insert_chunks(VID, [{"start_sec": 5, "end_sec": 6, "text": "bad", "embedding": [1.0, 2.0]}])
    def test_status_and_isolation_between_videos(self):
        s = self.s; s.add_video(VID, "x.mp4"); s.set_status(VID, "ready", "ok")
        self.assertEqual(s.get_video(VID)["status"], "ready")
        s.replace_chunks(VID, [self.chunk(0, "mine")])
        self.assertEqual(s.search_chunks("some-other-video", self.vec(0), 5), [])
    def test_delete_removes_everything(self):
        s = self.s; s.add_video(VID, "x.mp4"); s.replace_chunks(VID, [self.chunk(0, "a")]); s.delete_video(VID)
        self.assertIsNone(s.get_video(VID)); self.assertEqual(s.list_chunks(VID), [])
