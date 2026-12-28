"""Google Drive connector through the real Flask app. Google itself is replaced by a fake (no network); a temporary database and folders."""
import threading, json, os, tempfile, time, unittest, urllib.parse
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "drive.db")
os.environ["DRIVE_TOKEN_KEY"] = "test-key-not-a-secret"
import app as appmod, db, gdrive, requests

PW = "correct horse 42"
VIDEO = os.urandom(300_000)


class Resp:
    def __init__(self, status=200, body=None, raw=None, chunks=None):
        self.status_code, self._b, self._raw, self._chunks = status, body, raw, chunks
        self.content = b"x" if (body is not None or raw is not None) else b""
    def json(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def iter_content(self, n):
        for c in (self._chunks or [self._raw or b""]): yield c


class FakeGoogle:
    """Answers the few Google addresses the connector uses."""
    def __init__(self): self.posts, self.gets, self.break_once, self.refresh_ok, self.files = [], [], False, True, [
        {"id": "f1", "name": "Board meeting.mp4", "size": str(len(VIDEO)), "mimeType": "video/mp4", "modifiedTime": "2026-12-01T10:00:00Z", "parents": ["sub1"]}]
    tree = {"MYROOT": [], "folderA": ["MYROOT"], "sub1": ["folderA"], "elsewhere": [], "folderB": ["elsewhere"]}  # folder id -> its parents
    def post(self, url, data=None, **kw):
        self.posts.append((url, dict(data or {})))
        if url == gdrive.TOKEN_URL:
            if data.get("grant_type") == "refresh_token":
                return Resp(200, {"access_token": "ACCESS-2", "expires_in": 3600}) if self.refresh_ok else Resp(400, {"error": "invalid_grant"})
            return Resp(200, {"access_token": "ACCESS-1", "refresh_token": "REFRESH-SECRET", "expires_in": 3600}) if data.get("code") == "good" else Resp(400, {"error": "invalid_grant"})
        return Resp(200, {})
    def get(self, url, headers=None, params=None, stream=False, **kw):
        self.gets.append((url, dict(headers or {}), dict(params or {})))
        if url == gdrive.USERINFO_URL: return Resp(200, {"email": "asha@gmail.com"})
        if url == gdrive.FILES_URL and "mimeType = 'application/vnd.google-apps.folder' or" in (params or {}).get("q", ""):   # the mini-drive listing of one folder
            import re as _re
            par = _re.search(r"'([^']+)' in parents", params["q"]).group(1)
            kids = [{"id": k, "name": "Folder " + k, "mimeType": "application/vnd.google-apps.folder"} for k, pr in self.tree.items() if par in pr]
            return Resp(200, {"files": kids + [f for f in self.files if par in f.get("parents", [])]})
        if url == gdrive.FILES_URL and "google-apps.folder" in (params or {}).get("q", ""):
            q = params["q"]; kids = [k for k, par in self.tree.items() if any(f"'{p}' in parents" in q for p in par)]
            return Resp(200, {"files": [{"id": k, "name": "Folder " + k} for k in kids]})
        if url == gdrive.FILES_URL: return Resp(200, {"files": [f for f in self.files if (params or {}).get("q", "").count("name contains") == 0 or "board" in params["q"].lower()]})
        if url == gdrive.FILES_URL + "/root": return Resp(200, {"id": "MYROOT"})
        if url.rsplit("/", 1)[-1] in self.tree and url.startswith(gdrive.FILES_URL + "/"):
            fid = url.rsplit("/", 1)[1]; return Resp(200, {"id": fid, "name": "Folder " + fid, "mimeType": "application/vnd.google-apps.folder", "parents": self.tree[fid]})
        if url.startswith(gdrive.FILES_URL + "/"):
            fid = url.rsplit("/", 1)[1]
            if fid == "doc1": return Resp(200, {"id": "doc1", "name": "notes", "mimeType": "application/pdf"})
            if fid == "nope": return Resp(404, {})
            if fid == "out1": return Resp(200, {"id": "out1", "name": "Private.mp4", "size": "10", "mimeType": "video/mp4", "parents": ["folderB"]})
            if (params or {}).get("alt") != "media": return Resp(200, {"id": "f1", "name": "Board meeting.mp4", "size": str(len(VIDEO)), "mimeType": "video/mp4", "parents": ["sub1"]})
            start = int((headers or {}).get("Range", "bytes=0-")[6:-1] or 0)
            rest = VIDEO[start:]; pieces = [rest[i:i + 50_000] for i in range(0, len(rest), 50_000)]
            if self.break_once:
                self.break_once = False
                def broken():
                    yield pieces[0]; raise requests.ConnectionError("dropped")
                r = Resp(206 if start else 200, raw=b""); r.iter_content = lambda n: broken(); return r
            return Resp(206 if start else 200, chunks=pieces)
        return Resp(404, {})


class Drive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = appmod.app.test_client(); cls.dir = tempfile.mkdtemp(); cls.n = 0
    def setUp(self):
        self.g = FakeGoogle(); gdrive._cache.clear(); gdrive._imports.clear()
        self.env = mock.patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "cid.apps.googleusercontent.com", "GOOGLE_CLIENT_SECRET": "csecret",
                                                "GOOGLE_REDIRECT_URI": "http://localhost:8000/api/drive/callback", "FRONTEND_URL": "http://localhost:5173/"}); self.env.start()
        self.p = [mock.patch.object(gdrive.requests, "post", self.g.post), mock.patch.object(gdrive.requests, "get", self.g.get),
                  mock.patch.object(appmod, "VIDEOS_DIR", self.dir), mock.patch.object(appmod, "_UPLOADS", os.path.join(self.dir, ".uploads")),
                  mock.patch.object(appmod.jobs, "enqueue", lambda vid, n, lang, redo: ({"id": "job-" + vid, "status": "queued"}, True)), mock.patch.object(appmod.store, "set_status", lambda *a, **k: None),
                  mock.patch.object(appmod, "_register", lambda fn: {"video_id": "vid-" + fn[:4], "filename": fn, "status": "processing", "already_registered": False})]
        for p in self.p: p.start()
    def tearDown(self):
        for p in self.p: p.stop()
        self.env.stop()
    def account(self):
        Drive.n += 1; r = self.c.post("/api/auth/signup", json={"email": f"d{Drive.n}-{os.urandom(3).hex()}@example.com", "password": PW}).get_json(); return {"Authorization": "Bearer " + r["token"]}
    def connect(self, h, allow="folderA"):
        r = self._connect(h)
        if allow: self.assertEqual(self.c.post("/api/drive/roots", json={"folder_id": allow}, headers=h).status_code, 200)
        return r
    def _connect(self, h):
        url = self.c.post("/api/drive/connect", headers=h).get_json()["url"]; state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        return self.c.get("/api/drive/callback", query_string={"code": "good", "state": state})
    def wait(self, h, iid, until=("done", "failed", "cancelled")):
        for _ in range(100):
            s = self.c.get("/api/drive/import/" + iid, headers=h).get_json()
            if s["state"] in until: return s
            time.sleep(0.05)
        self.fail("import did not finish")

    def test_every_drive_call_needs_a_signed_in_account(self):
        for m, path in (("get", "/api/drive/status"), ("post", "/api/drive/connect"), ("get", "/api/drive/files"), ("post", "/api/drive/import"), ("post", "/api/drive/disconnect")):
            r = getattr(self.c, m)(path); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "login_required"), path)       # this is what opens the sign-in window
        r = self.c.get("/api/drive/status", headers={"Authorization": "Bearer nonsense"}); self.assertEqual(r.get_json()["code"], "session_expired")
        r = self.c.get("/api/drive/status", headers={"X-Client-Id": "guest-browser-0001"}); self.assertEqual(r.status_code, 401)            # a guest id is not enough
    def test_not_configured_says_so_clearly(self):
        h = self.account()
        with mock.patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""}):
            r = self.c.post("/api/drive/connect", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (503, "drive_not_configured"))
            self.assertFalse(self.c.get("/api/drive/status", headers=h).get_json()["configured"])
    def test_connect_url_asks_for_read_only_access_and_a_signed_state(self):
        h = self.account(); u = urllib.parse.urlparse(self.c.post("/api/drive/connect", headers=h).get_json()["url"]); q = urllib.parse.parse_qs(u.query)
        self.assertEqual(u.netloc, "accounts.google.com"); self.assertIn("drive.readonly", q["scope"][0]); self.assertNotIn("auth/drive ", q["scope"][0] + " ")
        self.assertEqual((q["access_type"][0], q["client_id"][0]), ("offline", "cid.apps.googleusercontent.com")); self.assertNotIn("csecret", u.query)
    def test_full_connect_stores_the_refresh_token_encrypted_and_reports_the_email(self):
        h = self.account(); r = self.connect(h)
        self.assertEqual(r.status_code, 302); self.assertTrue(r.headers["Location"].endswith("?drive=connected"))
        self.assertEqual(self.c.get("/api/drive/status", headers=h).get_json(), {"configured": True, "connected": True, "email": "asha@gmail.com"})
        raw = str(db.query("SELECT * FROM drive_tokens")); self.assertNotIn("REFRESH-SECRET", raw); self.assertNotIn("ACCESS-1", raw)  # never stored in clear
        self.assertEqual(gdrive._dec(db.query("SELECT refresh_enc FROM drive_tokens")[0]["refresh_enc"]), "REFRESH-SECRET")
    def test_forged_expired_or_refused_callbacks_connect_nothing(self):
        h = self.account(); n0 = len(db.query("SELECT 1 FROM drive_tokens"))
        for state in ("garbage", "x.y", gdrive._sign({"o": "u:1", "exp": time.time() - 5}), gdrive._sign({"o": "u:1", "exp": time.time() + 99}) + "0"):
            r = self.c.get("/api/drive/callback", query_string={"code": "good", "state": state}); self.assertIn("drive=error", r.headers["Location"])
        r = self.c.get("/api/drive/callback", query_string={"error": "access_denied"}); self.assertIn("drive=error", r.headers["Location"])
        url = self.c.post("/api/drive/connect", headers=h).get_json()["url"]; state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        r = self.c.get("/api/drive/callback", query_string={"code": "bad-code", "state": state}); self.assertIn("drive=error", r.headers["Location"])
        self.assertEqual(len(db.query("SELECT 1 FROM drive_tokens")), n0)
    def test_files_listing_is_video_only_searchable_and_per_account(self):
        a, b = self.account(), self.account(); self.connect(a)
        j = self.c.get("/api/drive/files", headers=a).get_json(); self.assertEqual([f["name"] for f in j["files"]], ["Board meeting.mp4"])
        q = [x for x in self.g.gets if x[0] == gdrive.FILES_URL][-1][2]["q"]; self.assertIn("mimeType contains 'video/'", q); self.assertIn("trashed = false", q)
        self.assertEqual(self.c.get("/api/drive/files?q=zzz", headers=a).get_json()["files"], [])
        self.assertEqual(self.c.get("/api/drive/files", headers=b).get_json()["code"], "not_connected")                                  # b never connected
        n = len(self.g.gets); self.c.get("/api/drive/files", headers=a); self.assertEqual(len(self.g.gets), n)                            # repeated request: served from the short cache
        self.c.get("/api/drive/files?q=o'brien \\ x", headers=a)                                                                         # quotes in a search cannot break the query
    def test_expired_access_token_is_renewed_silently(self):
        h = self.account(); self.connect(h); db.execute("UPDATE drive_tokens SET expires_at=0")
        self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)
        self.assertTrue(any(p[1].get("grant_type") == "refresh_token" for p in self.g.posts))
        self.assertEqual(self.g.gets[-1][1]["Authorization"], "Bearer ACCESS-2")
    def test_access_removed_in_google_asks_to_connect_again(self):
        h = self.account(); self.connect(h); db.execute("UPDATE drive_tokens SET expires_at=0"); self.g.refresh_ok = False
        r = self.c.get("/api/drive/files", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "reconnect_needed"))
        self.assertFalse(self.c.get("/api/drive/status", headers=h).get_json()["connected"])
    def test_import_downloads_the_whole_file_and_registers_it(self):
        h = self.account(); self.connect(h); r = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json()
        self.assertEqual(r["name"], "Board meeting.mp4"); s = self.wait(h, r["import_id"])
        self.assertEqual(s["state"], "done", s); self.assertEqual(s["percent"], 100); self.assertEqual(s["video"]["video_id"], "vid-Boar")
        with open(os.path.join(self.dir, "Board meeting.mp4"), "rb") as f: self.assertEqual(f.read(), VIDEO)                              # byte for byte
        self.assertEqual([f for f in os.listdir(os.path.join(self.dir, ".uploads")) if f.endswith(".part")], [])
    def test_a_broken_connection_resumes_instead_of_restarting(self):
        h = self.account(); self.connect(h); self.g.break_once = True
        s = self.wait(h, self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json()["import_id"])
        self.assertEqual(s["state"], "done", s)
        with open(os.path.join(self.dir, "Board meeting (2).mp4") if os.path.exists(os.path.join(self.dir, "Board meeting (2).mp4")) else os.path.join(self.dir, "Board meeting.mp4"), "rb") as f: self.assertEqual(f.read(), VIDEO)
        self.assertTrue(any("Range" in x[1] for x in self.g.gets))
    def test_import_refuses_non_video_unknown_and_other_peoples_imports(self):
        a, b = self.account(), self.account(); self.connect(a); self.connect(b)
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "doc1"}, headers=a).get_json()["code"], "not_video")
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "nope"}, headers=a).get_json()["code"], "not_found")
        self.assertEqual(self.c.post("/api/drive/import", json={}, headers=a).status_code, 400)
        iid = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=a).get_json()["import_id"]
        self.assertEqual(self.c.get("/api/drive/import/" + iid, headers=b).status_code, 404); self.assertEqual(self.c.delete("/api/drive/import/" + iid, headers=b).get_json()["ok"], False)
        self.wait(a, iid)
    def test_not_enough_disk_stops_before_downloading(self):
        h = self.account(); self.connect(h)
        with mock.patch.object(appmod.shutil, "disk_usage", lambda p: mock.Mock(free=1000)):
            r = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (507, "no_space"))
        self.assertFalse([x for x in self.g.gets if (x[2] or {}).get("alt") == "media"])
    def test_disconnect_forgets_the_account_and_tells_google(self):
        h = self.account(); self.connect(h); self.assertTrue(self.c.post("/api/drive/disconnect", headers=h).get_json()["ok"])
        self.assertFalse(self.c.get("/api/drive/status", headers=h).get_json()["connected"]); self.assertTrue(any(p[0] == gdrive.REVOKE_URL for p in self.g.posts))
        self.assertEqual(self.c.get("/api/drive/files", headers=h).get_json()["code"], "not_connected")
    def test_connectors_list_offers_drive_with_the_sign_in_hint(self):
        d = [c for c in self.c.get("/api/connectors").get_json()["connectors"] if c["id"] == "google-drive"][0]
        self.assertTrue(d["available"]); self.assertTrue(d["needs_login"]); self.assertIn("/drive", d["description"])

    # ---------- roots: the places the user allows ----------
    def test_nothing_is_listed_or_imported_until_a_place_is_allowed(self):
        h = self.account(); self.connect(h, allow=None)
        for r in (self.c.get("/api/drive/files", headers=h), self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h)):
            self.assertEqual((r.status_code, r.get_json()["code"]), (403, "no_roots"))
        self.assertFalse([x for x in self.g.gets if (x[2] or {}).get("alt") == "media"])
    def test_roots_can_be_added_listed_removed_and_only_folders_count(self):
        h = self.account(); self.connect(h, allow=None)
        self.assertEqual(self.c.get("/api/drive/roots", headers=h).get_json()["roots"], [])
        r = self.c.post("/api/drive/roots", json={"folder_id": "folderA"}, headers=h).get_json(); self.assertEqual([x["id"] for x in r["roots"]], ["folderA"])
        self.c.post("/api/drive/roots", json={"folder_id": "folderA"}, headers=h); self.assertEqual(len(self.c.get("/api/drive/roots", headers=h).get_json()["roots"]), 1)  # twice = once
        self.assertEqual(self.c.post("/api/drive/roots", json={"folder_id": "f1"}, headers=h).get_json()["code"], "not_folder")      # a file is not a place
        self.assertEqual(self.c.post("/api/drive/roots", json={"folder_id": "nope"}, headers=h).get_json()["code"], "not_found")
        self.assertEqual(self.c.post("/api/drive/roots", json={}, headers=h).status_code, 400)
        self.assertEqual(self.c.delete("/api/drive/roots/folderA", headers=h).get_json()["roots"], [])
    def test_files_outside_the_allowed_places_cannot_be_imported_even_if_picked_in_googles_window(self):
        h = self.account(); self.connect(h)                                                          # folderA allowed; out1 sits in folderB (outside)
        r = self.c.post("/api/drive/import", json={"file_id": "out1"}, headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "outside_roots"))
        self.assertFalse([x for x in self.g.gets if (x[2] or {}).get("alt") == "media"])
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).status_code, 200)   # f1 is in sub1, below folderA: allowed at any depth
    def test_listing_only_looks_inside_the_allowed_folders_and_their_sub_folders(self):
        h = self.account(); self.connect(h); self.c.get("/api/drive/files", headers=h)
        q = [x for x in self.g.gets if x[0] == gdrive.FILES_URL and "mimeType contains 'video/'" in (x[2] or {}).get("q", "")][-1][2]["q"]
        self.assertIn("'folderA' in parents", q); self.assertIn("'sub1' in parents", q); self.assertNotIn("'elsewhere' in parents", q); self.assertNotIn("'folderB' in parents", q)
    def test_allowing_all_of_my_drive_lists_what_the_user_owns(self):
        h = self.account(); self.connect(h, allow="root"); self.c.get("/api/drive/files", headers=h)
        self.assertEqual([x["id"] for x in self.c.get("/api/drive/roots", headers=h).get_json()["roots"]], ["MYROOT"])
        q = [x for x in self.g.gets if x[0] == gdrive.FILES_URL and "mimeType contains 'video/'" in (x[2] or {}).get("q", "")][-1][2]["q"]; self.assertIn("'me' in owners", q)
        self.assertEqual(self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).status_code, 200)                  # f1 -> sub1 -> folderA -> MYROOT
    def test_roots_belong_to_one_account_and_disconnect_forgets_them(self):
        a, b = self.account(), self.account(); self.connect(a); self.connect(b, allow=None)
        self.assertEqual(self.c.get("/api/drive/roots", headers=b).get_json()["roots"], []); self.assertEqual(self.c.get("/api/drive/files", headers=b).get_json()["code"], "no_roots")
        self.c.post("/api/drive/disconnect", headers=a); self.connect(a, allow=None); self.assertEqual(self.c.get("/api/drive/roots", headers=a).get_json()["roots"], [])
    def test_folder_chooser_lists_sub_folders(self):
        h = self.account(); self.connect(h, allow=None); j = self.c.get("/api/drive/folders?parent=MYROOT", headers=h).get_json()
        self.assertEqual([f["id"] for f in j["folders"]], ["folderA"]); self.c.get("/api/drive/folders?parent=a'b\\c", headers=h)  # quotes cannot break the query
    def test_picker_needs_an_api_key_and_hands_over_only_the_users_own_token(self):
        h = self.account(); self.connect(h)
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": ""}):                                   # whatever the real .env holds, no key means no Google window
            self.assertFalse(self.c.get("/api/drive/picker", headers=h).get_json()["available"])
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "AIza-test"}):
            j = self.c.get("/api/drive/picker", headers=h).get_json()
        self.assertEqual((j["available"], j["api_key"], j["app_id"], j["token"]), (True, "AIza-test", "cid.apps.googleusercontent.com", "ACCESS-1")); self.assertNotIn("csecret", json.dumps(j)); self.assertNotIn("REFRESH", json.dumps(j))
        self.assertEqual([r["id"] for r in j["roots"]], ["folderA"])
    def test_an_import_queues_processing_on_the_server_by_itself(self):
        h = self.account(); self.connect(h); iid = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json()["import_id"]
        s = self.wait(h, iid); self.assertEqual(s["state"], "done", s); self.assertEqual(s["video"]["job_id"], "job-" + s["video"]["video_id"])

    # ---------- the mini-drive and the speed-ups ----------
    def test_browse_walks_places_then_folders_then_files_and_refuses_outside(self):
        h = self.account(); self.connect(h)
        j = self.c.get("/api/drive/browse", headers=h).get_json(); self.assertEqual(([f["id"] for f in j["folders"]], j["files"]), (["folderA"], []))   # the places themselves
        self.assertFalse([x for x in self.g.gets if x[0] == gdrive.FILES_URL and "in parents" in (x[2] or {}).get("q", "")])                              # ...with no web call
        j = self.c.get("/api/drive/browse?parent=folderA", headers=h).get_json(); self.assertEqual([f["id"] for f in j["folders"]], ["sub1"])
        n = len(self.g.gets); j = self.c.get("/api/drive/browse?parent=sub1", headers=h).get_json()
        self.assertEqual([f["name"] for f in j["files"]], ["Board meeting.mp4"])
        self.assertFalse([x for x in self.g.gets[n:] if x[0].startswith(gdrive.FILES_URL + "/")])                                                       # a folder just seen needs no new ancestry check
        r = self.c.get("/api/drive/browse?parent=folderB", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "outside_roots"))
        self.assertEqual(self.c.get("/api/drive/browse?parent=no'pe\\", headers=h).status_code, 403)                                                    # quotes cannot break the query
    def test_browse_needs_a_place_first(self):
        h = self.account(); self.connect(h, allow=None); self.assertEqual(self.c.get("/api/drive/browse", headers=h).get_json()["code"], "no_roots")
    def test_overview_is_everything_in_one_answer(self):
        h = self.account(); self.connect(h); j = self.c.get("/api/drive/overview", headers=h).get_json()
        self.assertEqual((j["configured"], j["connected"], j["email"], [r["id"] for r in j["roots"]]), (True, True, "asha@gmail.com", ["folderA"]))
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "AIza-x"}): self.assertTrue(self.c.get("/api/drive/overview", headers=h).get_json()["picker"])
        self.assertEqual(self.c.get("/api/drive/overview").status_code, 401)
    def test_a_just_checked_sign_in_is_not_looked_up_again_and_logout_forgets_it(self):
        import auth
        r = self.c.post("/api/auth/signup", json={"email": f"m{os.urandom(3).hex()}@example.com", "password": PW}).get_json(); tok = r["token"]
        with mock.patch.object(auth, "_seen_ttl", lambda: 30):
            auth._seen.clear(); real = auth.db.query; calls = []
            def spy(sql, *a, **k): calls.append(sql); return real(sql, *a, **k)
            with mock.patch.object(auth.db, "query", spy):
                self.assertTrue(auth.user_for(tok)); self.assertTrue(auth.user_for(tok)); self.assertTrue(auth.user_for(tok))
            self.assertEqual(len([c for c in calls if "FROM sessions" in c]), 1)                 # three requests, one database call
            auth.logout(tok); self.assertIsNone(auth.user_for(tok))                                # signing out is noticed at once

    # ---------- production hardening ----------
    def _token_rows(self): return len(db.query("SELECT 1 FROM drive_tokens"))
    def _expire(self): db.execute("UPDATE drive_tokens SET expires_at=0"); gdrive._tok.clear(); gdrive._row_memo.clear(); gdrive._cache.clear()
    def test_ended_access_asks_to_reconnect_but_keeps_the_allowed_places(self):
        h = self.account(); self.connect(h); self._expire(); self.g.refresh_ok = False
        self.assertEqual(self.c.get("/api/drive/files", headers=h).get_json()["code"], "reconnect_needed")
        self.assertEqual(len(db.query("SELECT 1 FROM drive_roots WHERE folder_id=?", ("folderA",))) >= 1, True)             # the places stay
        self._connect(h); self.assertEqual(self.c.get("/api/drive/roots", headers=h).get_json()["roots"][0]["id"], "folderA")
        self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)                                          # works again after reconnecting
    def test_a_google_hiccup_is_retried_and_never_looks_like_removed_access(self):
        h = self.account(); self.connect(h); self._expire(); real = self.g.post; calls = []
        def flaky(url, data=None, **kw):
            if data and data.get("grant_type") == "refresh_token":
                calls.append(1)
                if len(calls) <= 2: return Resp(503, {})
            return real(url, data=data, **kw)
        with mock.patch.object(gdrive, "RETRY_PAUSE", 0), mock.patch.object(gdrive.requests, "post", flaky):
            self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)
        self.assertEqual(len(calls), 3)
        self._expire(); calls.clear()
        with mock.patch.object(gdrive, "RETRY_PAUSE", 0), mock.patch.object(gdrive.requests, "post", lambda url, data=None, **kw: Resp(503, {})):
            r = self.c.get("/api/drive/files", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (502, "google_unreachable"))
        self.assertEqual(self._token_rows() >= 1, True)                                                                     # the connection is kept
        with mock.patch.object(gdrive, "RETRY_PAUSE", 0), mock.patch.object(gdrive.requests, "post", mock.Mock(side_effect=gdrive.requests.ConnectionError("down"))):
            self.assertEqual(self.c.get("/api/drive/files", headers=h).get_json()["code"], "google_unreachable")
    def test_a_wrong_server_secret_is_not_blamed_on_the_user(self):
        h = self.account(); self.connect(h); self._expire(); n = self._token_rows()
        with mock.patch.object(gdrive.requests, "post", lambda url, data=None, **kw: Resp(401, {"error": "invalid_client"})):
            r = self.c.get("/api/drive/files", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (503, "server_misconfigured"))
        self.assertEqual(self._token_rows(), n)                                                                             # the user's grant is untouched
    def test_google_busy_or_failing_answers_are_retried(self):
        h = self.account(); self.connect(h); real = self.g.get; seen = []
        def busy(url, **kw):
            if url == gdrive.FILES_URL and not seen: seen.append(1); return Resp(429, {})
            if url == gdrive.FILES_URL and len(seen) == 1: seen.append(2); return Resp(503, {})
            return real(url, **kw)
        with mock.patch.object(gdrive, "RETRY_PAUSE", 0), mock.patch.object(gdrive.requests, "get", busy):
            self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)
        self.assertEqual(len(seen), 2)
    def _interrupt(self, h, keep=None):
        """Start an import whose connection ends half-way (the part file stays). Returns (paused state, part path)."""
        got = {}
        def dl(owner, fid, dest, size, state):
            got["dest"] = dest
            with open(dest, "wb") as f: f.write(keep if keep is not None else VIDEO[:len(VIDEO) // 2])
            raise gdrive.DriveError("gone", 409, "reconnect_needed")
        with mock.patch.object(gdrive, "_download", dl):
            r = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json(); st = self.wait(h, r["import_id"], until=("paused", "done", "failed", "cancelled"))
        return st, got["dest"]
    def test_an_import_cut_by_the_end_of_access_pauses_and_continues_after_reconnecting(self):
        h = self.account(); self.connect(h); st, part = self._interrupt(h)
        self.assertEqual((st["state"], st["code"]), ("paused", "reconnect_needed")); self.assertTrue(os.path.exists(part))   # the downloaded half is kept
        self.assertEqual(os.path.getsize(part), len(VIDEO) // 2)
        r = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json(); s = self.wait(h, r["import_id"])
        self.assertEqual(s["state"], "done", s)
        with open(os.path.join(self.dir, "Board meeting.mp4"), "rb") as f: self.assertEqual(f.read(), VIDEO)
        self.assertIn(f"bytes={len(VIDEO) // 2}-", [x[1].get("Range") for x in self.g.gets])                                  # only the missing half was downloaded
    def test_a_leftover_part_from_another_version_of_the_file_starts_clean(self):
        h = self.account(); self.connect(h); st, part = self._interrupt(h, keep=os.urandom(len(VIDEO) + 500))
        r = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h).get_json(); s = self.wait(h, r["import_id"]); self.assertEqual(s["state"], "done", s)
        with open(os.path.join(self.dir, "Board meeting.mp4"), "rb") as f: self.assertEqual(f.read(), VIDEO)
    def test_the_same_file_cannot_be_imported_twice_at_once_and_old_parts_are_cleaned(self):
        h = self.account(); self.connect(h); ev = threading.Event()
        def dl(owner, fid, dest, size, state): ev.wait(5); raise gdrive.DriveError("Cancelled.", 499, "cancelled")
        up = os.path.join(self.dir, ".uploads"); os.makedirs(up, exist_ok=True); old = os.path.join(up, "drive-stale.part")
        with open(old, "wb") as f: f.write(b"x")
        os.utime(old, (time.time() - gdrive.PART_KEEP_SEC - 60,) * 2)
        with mock.patch.object(gdrive, "_download", dl):
            r1 = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h); self.assertEqual(r1.status_code, 200)
            r2 = self.c.post("/api/drive/import", json={"file_id": "f1"}, headers=h); self.assertEqual((r2.status_code, r2.get_json()["code"]), (409, "busy"))
            ev.set(); self.wait(h, r1.get_json()["import_id"])
        self.assertFalse(os.path.exists(old))
    def test_keys_can_be_rotated_without_everyone_reconnecting(self):
        h = self.account(); self.connect(h); old_key = os.environ["DRIVE_TOKEN_KEY"]
        with mock.patch.dict(os.environ, {"DRIVE_TOKEN_KEY": "a-brand-new-key-0123456789-abcdef", "DRIVE_TOKEN_KEY_OLD": old_key}):
            self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)                                       # old tokens still readable
            self.assertGreaterEqual(gdrive.reencrypt_all(), 1)
        with mock.patch.dict(os.environ, {"DRIVE_TOKEN_KEY": "a-brand-new-key-0123456789-abcdef", "DRIVE_TOKEN_KEY_OLD": ""}):
            self.assertEqual(self.c.get("/api/drive/files", headers=h).status_code, 200)                                       # now only the new key is needed
            self.assertEqual(gdrive._dec(gdrive._enc("x")), "x")
        with mock.patch.dict(os.environ, {"DRIVE_TOKEN_KEY": "some-other-key-that-was-never-used-123", "DRIVE_TOKEN_KEY_OLD": ""}):
            self.assertEqual(gdrive._dec(db.query("SELECT refresh_enc FROM drive_tokens")[0]["refresh_enc"]), "")              # a wrong key reads nothing
    def test_an_unreadable_saved_token_asks_to_reconnect(self):
        h = self.account(); self.connect(h); self._expire()
        with mock.patch.dict(os.environ, {"DRIVE_TOKEN_KEY": "the-key-was-changed-by-mistake-0123456789"}):
            r = self.c.get("/api/drive/files", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "reconnect_needed"))
    def test_production_settings_are_checked(self):
        base = {"GOOGLE_CLIENT_ID": "id", "GOOGLE_CLIENT_SECRET": "s", "GOOGLE_REDIRECT_URI": "https://api.x.org/api/drive/callback", "FRONTEND_URL": "https://x.org/",
                "DRIVE_TOKEN_KEY": "k" * 40, "GOOGLE_API_KEY": "AIza-test"}
        with mock.patch.dict(os.environ, {**base, "APP_ENV": ""}): self.assertEqual(gdrive.production_problems(), [])               # development: no nagging
        with mock.patch.dict(os.environ, {**base, "APP_ENV": "production"}): self.assertEqual(gdrive.production_problems(), [])
        with mock.patch.dict(os.environ, {**base, "APP_ENV": "production", "GOOGLE_REDIRECT_URI": "http://localhost:8000/x", "FRONTEND_URL": "http://x.org", "DRIVE_TOKEN_KEY": "short", "GOOGLE_API_KEY": ""}):
            txt = " | ".join(gdrive.production_problems())
        for w in ("GOOGLE_REDIRECT_URI", "FRONTEND_URL", "DRIVE_TOKEN_KEY is short", "GOOGLE_API_KEY"): self.assertIn(w, txt)
        with mock.patch.dict(os.environ, {**base, "APP_ENV": "production", "DRIVE_TOKEN_KEY": ""}): self.assertIn("DRIVE_TOKEN_KEY is not set", " ".join(gdrive.production_problems()))

if __name__ == "__main__":
    unittest.main()
