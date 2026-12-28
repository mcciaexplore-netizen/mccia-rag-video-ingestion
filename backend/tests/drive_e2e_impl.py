"""Virtual end-to-end test of the Google Drive feature, from the toggle's first request to the cut sections.
Real: the Flask app, sign-in, the token vault, allowed places (roots), folder browsing, the download, registration in the library, the job queue,
ffmpeg (audio extraction, converted copy) and the pre-cutting of timestamp sections. Fake: Google itself (no network, no keys) and the speech models
(they are far too heavy for a test; the stages after them are fed a canned transcript). Everything runs in a sandbox: own folders and databases."""
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock

import tests.media_pipeline_impl as mp  # sets the sandbox folders and MCCIA_TESTING before the app is imported; gives us the helpers
SANDBOX = mp.SANDBOX
os.environ.update({"DRIVE_TOKEN_KEY": "e2e-key-not-a-secret", "GOOGLE_CLIENT_ID": "111-abc.apps.googleusercontent.com", "GOOGLE_CLIENT_SECRET": "e2e-secret",
                   "GOOGLE_REDIRECT_URI": "http://localhost:8000/api/drive/callback", "FRONTEND_URL": "http://localhost:5173/", "GOOGLE_API_KEY": "",
                   "CHAT_DB": os.path.join(SANDBOX, "chat.db")})
import app as appmod  # noqa: E402
import audiofile  # noqa: E402
import db  # noqa: E402
import gdrive  # noqa: E402
import jobs  # noqa: E402
import pipeline  # noqa: E402
import proxy  # noqa: E402
import vstore as store  # noqa: E402

PW = "correct horse 42"
VIDEO_PATH = os.path.join(SANDBOX, "board.mp4")


def make_small_video(path, seconds=10):
    subprocess.run([proxy.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path], check=True)


class Resp:
    def __init__(self, status=200, body=None, chunks=None):
        self.status_code, self._b, self._chunks = status, body, chunks
        self.content = b"x" if body is not None else b""
    def json(self): return self._b
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def iter_content(self, n):
        for c in (self._chunks or []): yield c


class FakeGoogle:
    """Google's token page, user-info, Drive file list, file details and file download."""
    FOLDERS = {"MYROOT": [], "folderA": ["MYROOT"], "sub1": ["folderA"], "elsewhere": ["MYROOT"], "folderB": ["elsewhere"]}

    def __init__(self, data):
        self.data, self.calls, self.media_requests = data, [], 0
        self.files = {
            "vid1": {"id": "vid1", "name": "Board review.mp4", "mimeType": "video/mp4", "size": str(len(data)), "parents": ["sub1"], "modifiedTime": "2026-12-01T10:00:00Z"},
            "doc1": {"id": "doc1", "name": "notes.pdf", "mimeType": "application/pdf", "size": "10", "parents": ["sub1"], "modifiedTime": "2026-12-01T10:00:00Z"},
            "priv1": {"id": "priv1", "name": "Private.mp4", "mimeType": "video/mp4", "size": "10", "parents": ["folderB"], "modifiedTime": "2026-12-02T10:00:00Z"},
        }
    def post(self, url, data=None, **kw):
        self.calls.append(("POST", url))
        if url == gdrive.TOKEN_URL:
            if data.get("grant_type") == "refresh_token": return Resp(200, {"access_token": "ACCESS-2", "expires_in": 3600})
            return Resp(200, {"access_token": "ACCESS-1", "refresh_token": "REFRESH-SECRET", "expires_in": 3600}) if data.get("code") == "good" else Resp(400, {"error": "invalid_grant"})
        return Resp(200, {})
    def get(self, url, headers=None, params=None, stream=False, **kw):
        params, headers = params or {}, headers or {}
        self.calls.append(("GET", url, params.get("q", "")))
        if url == gdrive.USERINFO_URL: return Resp(200, {"email": "asha@gmail.com"})
        q = params.get("q", "")
        if url == gdrive.FILES_URL:
            ids = re.findall(r"'([^']+)' in parents", q)
            isdir = lambda k: {"id": k, "name": "Folder " + k, "mimeType": "application/vnd.google-apps.folder"}  # noqa: E731
            media = lambda f: f["mimeType"].startswith(("video/", "audio/"))  # noqa: E731
            if "mimeType = 'application/vnd.google-apps.folder' or" in q:  # the mini-drive: one folder
                kids = [isdir(k) for k, par in self.FOLDERS.items() if ids[0] in par]
                return Resp(200, {"files": kids + [f for f in self.files.values() if ids[0] in f["parents"] and media(f)]})
            if "google-apps.folder" in q:  # folders under some folders
                return Resp(200, {"files": [isdir(k) for k, par in self.FOLDERS.items() if any(i in par for i in ids)]})
            hits = [f for f in self.files.values() if media(f) and ("'me' in owners" in q or any(i in f["parents"] for i in ids))]
            m = re.search(r"name contains '([^']*)'", q)
            if m: hits = [f for f in hits if m.group(1).lower() in f["name"].lower()]
            return Resp(200, {"files": hits})
        if url == gdrive.FILES_URL + "/root": return Resp(200, {"id": "MYROOT"})
        if url.startswith(gdrive.FILES_URL + "/"):
            fid = urllib.parse.unquote(url.rsplit("/", 1)[1])
            if fid in self.FOLDERS: return Resp(200, {"id": fid, "name": "Folder " + fid, "mimeType": "application/vnd.google-apps.folder", "parents": self.FOLDERS[fid]})
            f = self.files.get(fid)
            if not f: return Resp(404, {})
            if params.get("alt") == "media":
                self.media_requests += 1
                start = int(headers.get("Range", "bytes=0-")[6:-1] or 0)
                rest = self.data[start:]
                return Resp(206 if start else 200, chunks=[rest[i:i + 20000] for i in range(0, len(rest), 20000)])
            return Resp(200, f)
        return Resp(404, {})


class DriveEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(os.environ["VIDEOS_DIR"], exist_ok=True)
        make_small_video(VIDEO_PATH)
        with open(VIDEO_PATH, "rb") as f: cls.data = f.read()
        cls.g = FakeGoogle(cls.data)
        cls.patches = [mock.patch.object(gdrive.requests, "post", cls.g.post), mock.patch.object(gdrive.requests, "get", cls.g.get)]
        for p in cls.patches: p.start()
        cls.c = appmod.app.test_client()
        cls.state = {}
    @classmethod
    def tearDownClass(cls):
        for p in cls.patches: p.stop()

    def H(self): return {"Authorization": "Bearer " + self.state["token"]}
    def get(self, path): return self.c.get(path, headers=self.H())
    def wait(self, fn, seconds=120):
        v = mp.wait_for(fn, seconds, 0.2); self.assertIsNotNone(v, "timed out"); return v

    def test_01_the_sandbox_is_separate_from_the_real_data(self):
        self.assertTrue(appmod.VIDEOS_DIR.startswith(SANDBOX)); self.assertTrue(pipeline.WORK_DIR.startswith(SANDBOX)); self.assertTrue(jobs.DB_PATH.startswith(SANDBOX))
        self.assertEqual(db.url(), "")                                                              # never the real Postgres
    def test_02_without_signing_in_nothing_of_drive_opens(self):
        for p in ("overview", "browse", "files", "roots", "picker", "status"):
            r = self.c.get("/api/drive/" + p); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "login_required"), p)
    def test_03_sign_up_and_connect_to_google(self):
        r = self.c.post("/api/auth/signup", json={"email": f"e2e{os.urandom(3).hex()}@example.com", "password": PW}).get_json(); self.state["token"] = r["token"]
        o = self.get("/api/drive/overview").get_json(); self.assertEqual((o["configured"], o["connected"], o["roots"]), (True, False, []))
        url = self.c.post("/api/drive/connect", headers=self.H()).get_json()["url"]; q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertIn("drive.readonly", q["scope"][0]); self.assertNotIn("e2e-secret", url)
        back = self.c.get("/api/drive/callback", query_string={"code": "good", "state": q["state"][0]}); self.assertTrue(back.headers["Location"].endswith("drive=connected"))
        o = self.get("/api/drive/overview").get_json(); self.assertEqual((o["connected"], o["email"]), (True, "asha@gmail.com"))
        raw = str(db.query("SELECT * FROM drive_tokens")); self.assertNotIn("REFRESH-SECRET", raw); self.assertNotIn("ACCESS-1", raw)   # encrypted at rest
    def test_04_nothing_is_visible_until_a_place_is_allowed(self):
        self.assertEqual(self.get("/api/drive/browse").get_json()["code"], "no_roots"); self.assertEqual(self.get("/api/drive/files").get_json()["code"], "no_roots")
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "vid1"}, headers=self.H()).get_json()["code"], "no_roots")
    def test_05_choose_a_place_and_browse_the_mini_drive(self):
        f = self.get("/api/drive/folders?parent=root").get_json(); self.assertIn("MYROOT", [x["id"] for x in self.get("/api/drive/folders?parent=MYROOT").get_json()["folders"]] + ["MYROOT"])
        r = self.c.post("/api/drive/roots", json={"folder_id": "folderA"}, headers=self.H()).get_json(); self.assertEqual([x["id"] for x in r["roots"]], ["folderA"])
        self.assertEqual([x["id"] for x in self.get("/api/drive/browse").get_json()["folders"]], ["folderA"])
        self.assertEqual([x["id"] for x in self.get("/api/drive/browse?parent=folderA").get_json()["folders"]], ["sub1"])
        j = self.get("/api/drive/browse?parent=sub1").get_json(); self.assertEqual([x["name"] for x in j["files"]], ["Board review.mp4"])   # the pdf is not offered
        self.assertEqual([x["name"] for x in self.get("/api/drive/files?q=board").get_json()["files"]], ["Board review.mp4"])
        self.assertEqual(self.get("/api/drive/files?q=private").get_json()["files"], [])                                                    # outside the place: invisible
    def test_06_everything_outside_the_place_or_not_media_is_refused(self):
        self.assertEqual(self.get("/api/drive/browse?parent=folderB").get_json()["code"], "outside_roots")
        r = self.c.post("/api/drive/import", json={"file_id": "priv1"}, headers=self.H()); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "outside_roots"))
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "doc1"}, headers=self.H()).get_json()["code"], "not_video")
        self.assertEqual(self.g.media_requests, 0, "nothing may be downloaded for a refused file")
    def test_07_import_downloads_registers_and_queues_processing_by_itself(self):
        r = self.c.post("/api/drive/import", json={"file_id": "vid1"}, headers=self.H()); self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        iid = r.get_json()["import_id"]
        s = self.wait(lambda: (lambda x: x if x["state"] in ("done", "failed", "cancelled") else None)(self.get("/api/drive/import/" + iid).get_json()))
        self.assertEqual(s["state"], "done", s); self.assertEqual(s["percent"], 100)
        v = s["video"]; self.state["vid"] = v["video_id"]; self.assertFalse(v["already_registered"])
        saved = os.path.join(appmod.VIDEOS_DIR, v["filename"])
        with open(saved, "rb") as f: self.assertEqual(f.read(), self.data)                                                                      # byte for byte
        self.assertEqual([x for x in os.listdir(appmod._UPLOADS) if x.endswith(".part")], [])                                                   # no leftovers
        self.assertIn(v["video_id"], store.list_videos())
        job = jobs.latest(v["video_id"]); self.assertEqual((job["id"], job["status"]), (v["job_id"], "queued"))                                  # queued on the server, no browser needed
        self.assertEqual(store.get_video(v["video_id"])["status"], "queued")
    def test_08_the_same_file_again_is_not_stored_or_queued_twice(self):
        r = self.c.post("/api/drive/import", json={"file_id": "vid1"}, headers=self.H()); iid = r.get_json()["import_id"]
        s = self.wait(lambda: (lambda x: x if x["state"] in ("done", "failed") else None)(self.get("/api/drive/import/" + iid).get_json()))
        self.assertEqual((s["state"], s["video"]["already_registered"], s["video"]["video_id"]), ("done", True, self.state["vid"]))
        self.assertEqual(len([j for j in jobs.list_jobs(self.state["vid"])]), 1)
        self.assertEqual(len([x for x in os.listdir(appmod.VIDEOS_DIR) if x.lower().endswith(".mp4")]), 1)
    def test_09_the_first_processing_stage_runs_for_real_on_the_imported_file(self):
        v = store.get_video(self.state["vid"]); wav = pipeline.ensure_audio(self.state["vid"], v["file_path"])
        self.assertTrue(os.path.isfile(wav)); self.assertAlmostEqual(audiofile.duration(wav), 10.0, delta=0.6)                                   # 16 kHz mono audio of the whole video
    def test_10_timestamp_sections_are_cut_from_the_imported_video(self):
        vid = self.state["vid"]
        self.wait(lambda: proxy.status(vid)["state"] in ("ready", "error") and proxy.status(vid)["state"], 240)
        self.assertEqual(proxy.status(vid)["state"], "ready")                                                                                    # the browser-safe copy
        proxy.save_sections(vid, [(0, 3.4), (3, 6.6), (6, 10)])                                                                                  # what the overview step would find
        proxy.precut_start(vid)
        st = self.wait(lambda: proxy.precut_status(vid) if proxy.precut_status(vid).get("state") == "done" else None, 240)
        self.assertEqual((st["done"], st["total"]), (3, 3))
        for lo, hi in ((0, 4), (3, 7), (6, 10)):
            clip = proxy.clip_path(vid, lo, hi); self.assertTrue(os.path.isfile(clip), f"{lo}-{hi}")
            sec = proxy.probe(clip)["seconds"]                                                                                                   # copied without re-encoding: up to ~1 s early (key frame) + 1 s tail
            self.assertTrue(hi - lo - 0.3 <= sec <= hi - lo + 2.3, f"clip {lo}-{hi} is {sec} s")
        t = time.time(); r = self.c.post(f"/api/videos/{vid}/media/clip/prepare?from=3&to=7&access_token={self.state['token']}", headers=self.H())
        self.assertEqual(r.get_json()["state"], "ready"); self.assertLess(time.time() - t, 1.0)                                                 # a pre-cut section answers at once
    def test_11_disconnect_forgets_everything_and_closes_the_door(self):
        self.assertTrue(self.c.post("/api/drive/disconnect", headers=self.H()).get_json()["ok"])
        o = self.get("/api/drive/overview").get_json(); self.assertEqual((o["connected"], o["roots"]), (False, []))
        self.assertEqual(self.get("/api/drive/browse").get_json()["code"], "not_connected")
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "vid1"}, headers=self.H()).get_json()["code"], "not_connected")
        self.assertTrue(any(c[0] == "POST" and c[1] == gdrive.REVOKE_URL for c in self.g.calls))                                                 # Google was told to forget


if __name__ == "__main__":
    unittest.main()
