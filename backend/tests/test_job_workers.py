"""Phase 3: several worker processes/threads can share one queue; no job is ever taken twice, and a dead worker's job is re-queued."""
import os, tempfile, threading, unittest
import jobs   # may already be imported by another test file, so set the path on the module itself, never rely on the env var


class Workers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = jobs.DB_PATH; jobs.DB_PATH = os.path.join(tempfile.mkdtemp(), "jobs.db")   # a private queue, never the real jobs.db
    @classmethod
    def tearDownClass(cls): jobs.DB_PATH = cls.old
    def test_eight_competing_workers_never_take_the_same_job(self):
        ids = {jobs.enqueue(f"vid-{i}")[0]["id"] for i in range(20)}
        taken, lock = [], threading.Lock()
        def work():
            while True:
                j = jobs.claim()
                if j is None: return
                with lock: taken.append(j["id"])
        ts = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(len(taken), 20); self.assertEqual(set(taken), ids)      # all taken, none twice
    def test_job_of_a_dead_worker_goes_back_to_the_queue(self):
        j, _ = jobs.enqueue("vid-dead"); c = jobs.claim(pid=99999999)           # a process id that does not exist
        self.assertEqual(c["id"], j["id"])
        requeued, _ = jobs.recover(); self.assertIn(j["id"], requeued)
        self.assertEqual(jobs.get(j["id"])["status"], "queued")
    def test_same_video_is_not_queued_twice(self):
        a, made1 = jobs.enqueue("vid-same"); b, made2 = jobs.enqueue("vid-same")
        self.assertTrue(made1); self.assertFalse(made2); self.assertEqual(a["id"], b["id"])

if __name__ == "__main__":
    unittest.main()
