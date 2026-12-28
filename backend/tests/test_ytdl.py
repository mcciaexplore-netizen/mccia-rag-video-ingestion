"""YouTube import. yt-dlp is replaced by a fake (no network, nothing downloaded from YouTube); the app's registration step is replaced too."""
import os, sys, tempfile, time, types, unittest
from unittest import mock
os.environ["MCCIA_TESTING"] = "1"
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "yt.db")
import app as appmod, ytdl

PW = "correct horse 42"


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL. Class settings choose what the 'video' looks like."""
    info = {"title": "Board review: Q4 / 2026 \U0001F600", "duration": 120, "is_live": False, "requested_formats": [{"filesize": 6_000_000}, {"filesize": 2_000_000}]}
    fail = None
    block = None  # a threading.Event: the download waits for it (to test cancelling)
    seen = []
    def __init__(self, opts): self.opts = opts
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def extract_info(self, url, download=True):
        FakeYDL.seen.append((url, download, dict(self.opts)))
        if FakeYDL.fail: raise FakeYDL.fail
        if not download: return dict(FakeYDL.info)
        hook = self.opts["progress_hooks"][0]; base = self.opts["outtmpl"].replace("%(ext)s", "f1.mp4")
        for i in (1, 2, 3, 4):
            hook({"status": "downloading", "filename": base, "downloaded_bytes": i * 1_500_000, "total_bytes": 6_000_000, "speed": 2_000_000, "eta": 4 - i})
            if FakeYDL.block is not None: FakeYDL.block.wait(5)
        hook({"status": "finished", "filename": base, "total_bytes": 6_000_000})
        path = self.opts["outtmpl"].replace("%(ext)s", "mp4"); open(path, "wb").write(b"video-bytes")
        return {"requested_downloads": [{"filepath": path}]}


class Cancelled(Exception): pass


def fake_module():
    m = types.ModuleType("yt_dlp"); m.YoutubeDL = FakeYDL; m.utils = types.SimpleNamespace(DownloadCancelled=Cancelled); return m


def wait(iid, owner, until=("done", "failed", "cancelled"), secs=10):
    end = time.time() + secs
    while time.time() < end:
        st = ytdl.state(iid, owner)
        if st["state"] in until: return st
        time.sleep(0.02)
    raise AssertionError("timeout in state " + st["state"])


class Link(unittest.TestCase):
    def test_accepts_the_usual_youtube_links(self):
        for u in ("https://www.youtube.com/watch?v=jNQXAC9IVRw", "http://youtube.com/watch?v=jNQXAC9IVRw&t=30s", "https://youtu.be/jNQXAC9IVRw?si=abc", "youtu.be/jNQXAC9IVRw",
                  "https://m.youtube.com/watch?v=jNQXAC9IVRw", "https://music.youtube.com/watch?v=jNQXAC9IVRw", "https://www.youtube.com/shorts/jNQXAC9IVRw",
                  "https://www.youtube.com/live/jNQXAC9IVRw", "https://www.youtube.com/embed/jNQXAC9IVRw", "https://www.youtube.com/watch?v=jNQXAC9IVRw&list=PLabc&index=2", "  https://youtu.be/jNQXAC9IVRw  "):
            self.assertEqual(ytdl.video_id(u), "jNQXAC9IVRw", u)
        self.assertEqual(ytdl.canonical("jNQXAC9IVRw"), "https://www.youtube.com/watch?v=jNQXAC9IVRw")
    def test_rejects_everything_else(self):
        for u, code in (("", "bad_link"), ("hello", "not_youtube"), ("https://vimeo.com/123456789", "not_youtube"), ("https://evil.com/watch?v=jNQXAC9IVRw", "not_youtube"),
                        ("https://youtube.com.evil.com/watch?v=jNQXAC9IVRw", "not_youtube"), ("file:///C:/secret.mp4", "not_youtube"), ("ftp://youtube.com/watch?v=jNQXAC9IVRw", "not_youtube"),
                        ("https://www.youtube.com/watch?v=short", "bad_link"), ("https://www.youtube.com/", "bad_link"), ("https://www.youtube.com/playlist?list=PLabc", "not_a_video"),
                        ("https://www.youtube.com/@somechannel", "not_a_video"), ("https://www.youtube.com/watch?v=jNQXAC9IVRw https://x.com", "bad_link"), ("https://youtu.be/" + "a" * 500, "bad_link")):
            with self.assertRaises(ytdl.YtError) as e: ytdl.video_id(u)
            self.assertEqual(e.exception.code, code, u)
    def test_error_messages_are_plain(self):
        for text, code in (("ERROR: [youtube] x: Private video. Sign in", "private"), ("Sign in to confirm you're not a bot", "bot_check"), ("HTTP Error 429: Too Many Requests", "rate_limited"),
                           ("Video unavailable", "unavailable"), ("urlopen error [Errno 11001] getaddrinfo failed", "network"), ("Join this channel to get access", "members_only"),
                           ("Sign in to confirm your age", "age_restricted"), ("something odd \x1b[0;31mred\x1b[0m", "youtube_failed")):
            e = ytdl.explain(Exception(text)); self.assertEqual(e.code, code, text); self.assertNotIn("\x1b", str(e))


class Import(unittest.TestCase):
    def setUp(self):
        FakeYDL.fail = FakeYDL.block = None; FakeYDL.seen = []; FakeYDL.info = dict(FakeYDL.__dict__["info"], is_live=False, duration=120)
        p = mock.patch.dict(sys.modules, {"yt_dlp": fake_module()}); p.start(); self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp(); self.owner = "g:yt-" + os.urandom(3).hex(); self.finished = []
    def finish(self, path, name):
        self.finished.append((path, name, open(path, "rb").read())); return {"id": "vid-1", "video_id": "vid-1", "filename": name, "already_registered": False, "job_id": "j1"}
    def go(self, url="https://youtu.be/jNQXAC9IVRw", check=None):
        iid, _ = ytdl.start(self.owner, url, self.dir, self.finish, check); return iid

    def test_full_import_downloads_then_hands_the_file_to_the_upload_path(self):
        iid = self.go(); st = wait(iid, self.owner)
        self.assertEqual((st["state"], st["percent"], st["name"]), ("done", 100, "Board review: Q4 / 2026 \U0001F600"))
        self.assertEqual(st["video"]["video_id"], "vid-1"); (path, name, data), = self.finished
        self.assertEqual((data, name), (b"video-bytes", "Board review: Q4 / 2026 \U0001F600.mp4")); self.assertTrue(os.path.dirname(path) == self.dir)
        looked, got = FakeYDL.seen; self.assertEqual((looked[1], got[1]), (False, True))
        self.assertEqual(got[0], "https://www.youtube.com/watch?v=jNQXAC9IVRw"); self.assertTrue(got[2]["noplaylist"]); self.assertEqual(got[2]["merge_output_format"], "mp4")
        self.assertIn("720", got[2]["format"]); self.assertTrue(got[2]["ffmpeg_location"])
    def test_progress_speed_and_eta_are_reported_while_downloading(self):
        FakeYDL.block = __import__("threading").Event(); iid = self.go(); st = wait(iid, self.owner, ("downloading",))
        time.sleep(0.2); st = ytdl.state(iid, self.owner); self.assertEqual(st["state"], "downloading"); self.assertEqual((st["size"], st["speed"]), (8_000_000, 2_000_000)); self.assertTrue(0 < st["percent"] < 100)
        FakeYDL.block.set(); self.assertEqual(wait(iid, self.owner)["state"], "done")
    def test_cancel_removes_the_partial_files(self):
        FakeYDL.block = __import__("threading").Event(); iid = self.go(); wait(iid, self.owner, ("downloading",))
        open(os.path.join(self.dir, "yt_jNQXAC9IVRw.f1.mp4.part"), "wb").write(b"x"); self.assertTrue(ytdl.cancel(iid, self.owner)); FakeYDL.block.set()
        self.assertEqual(wait(iid, self.owner)["state"], "cancelled"); self.assertEqual([f for f in os.listdir(self.dir) if f.startswith("yt_")], []); self.assertEqual(self.finished, [])
    def test_refused_videos_fail_with_a_clear_message(self):
        FakeYDL.info["is_live"] = True; st = wait(self.go(), self.owner); self.assertEqual((st["state"], st["code"]), ("failed", "live"))
        FakeYDL.info.update(is_live=False, duration=ytdl.MAX_MINUTES * 60 + 60); st = wait(self.go(), self.owner); self.assertEqual(st["code"], "too_long"); self.assertIn("limit", st["error"])
        FakeYDL.info["duration"] = 60
        def deny(info): raise ytdl.YtError("Not enough free disk space", 507, "no_space")
        st = wait(self.go(check=deny), self.owner); self.assertEqual(st["code"], "no_space"); self.assertEqual(FakeYDL.seen[-1][1], False)       # refused before anything was downloaded
        FakeYDL.fail = Exception("ERROR: Private video"); st = wait(self.go(), self.owner); self.assertEqual((st["state"], st["code"]), ("failed", "private"))
        self.assertEqual(self.finished, [])
    def test_same_video_twice_follows_the_running_one_and_others_cannot_see_it(self):
        FakeYDL.block = __import__("threading").Event(); a = self.go(); b = self.go("https://www.youtube.com/watch?v=jNQXAC9IVRw&t=5"); self.assertEqual(a, b)
        self.assertIsNone(ytdl.state(a, "g:someone-else")); self.assertFalse(ytdl.cancel(a, "g:someone-else")); FakeYDL.block.set(); wait(a, self.owner)
    def test_bad_link_is_refused_before_anything_starts(self):
        with self.assertRaises(ytdl.YtError): ytdl.start(self.owner, "https://vimeo.com/1", self.dir, self.finish)
        self.assertEqual(FakeYDL.seen, [])


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.c = appmod.app.test_client()
    def setUp(self):
        FakeYDL.fail = FakeYDL.block = None; FakeYDL.seen = []; FakeYDL.info = dict(FakeYDL.__dict__["info"], is_live=False, duration=120)
        for target, name, val in ((sys.modules, "yt_dlp", fake_module()),):
            p = mock.patch.dict(target, {name: val}); p.start(); self.addCleanup(p.stop)
        self.reg = []
        p = mock.patch.object(appmod, "_drive_finish", lambda path, name: (self.reg.append(name), {"id": "v9", "video_id": "v9", "filename": name, "already_registered": False})[1]); p.start(); self.addCleanup(p.stop)
        r = self.c.post("/api/auth/signup", json={"email": f"yt{os.urandom(3).hex()}@mcciapune.com", "password": PW, "name": "Y"}); self.h = {"Authorization": "Bearer " + r.get_json()["token"]}
    def test_start_poll_done_and_cancel_routes(self):
        r = self.c.post("/api/youtube/import", headers=self.h, json={"url": "https://youtu.be/jNQXAC9IVRw"}); self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); iid = r.get_json()["import_id"]
        for _ in range(200):
            st = self.c.get("/api/youtube/import/" + iid, headers=self.h).get_json()
            if st["state"] in ("done", "failed"): break
            time.sleep(0.02)
        self.assertEqual((st["state"], st["video"]["video_id"], st["percent"]), ("done", "v9", 100)); self.assertEqual(len(self.reg), 1)
        other = {"Authorization": "Bearer " + self.c.post("/api/auth/signup", json={"email": f"yt2{os.urandom(3).hex()}@mcciapune.com", "password": PW, "name": "Z"}).get_json()["token"]}
        self.assertEqual(self.c.get("/api/youtube/import/" + iid, headers=other).status_code, 404); self.assertEqual(self.c.delete("/api/youtube/import/" + iid, headers=other).status_code, 404)
        self.assertEqual(self.c.delete("/api/youtube/import/" + iid, headers=self.h).status_code, 200)
    def test_bad_links_and_no_identity(self):
        for url, code in (("https://vimeo.com/123", "not_youtube"), ("", "bad_link"), ("https://www.youtube.com/playlist?list=PLx", "not_a_video")):
            r = self.c.post("/api/youtube/import", headers=self.h, json={"url": url}); self.assertEqual((r.status_code, r.get_json()["code"]), (400, code))
        self.assertEqual(self.c.post("/api/youtube/import", json={"url": "https://youtu.be/jNQXAC9IVRw"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
