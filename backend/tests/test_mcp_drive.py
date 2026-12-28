"""The read-only Drive tools of the MCP server: the account comes from the server setting, folders outside the allowed places are refused,
and the resource helper keeps threads inside the budget. Google is replaced by a fake; temporary database."""
import os, tempfile, unittest
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "mcpdrive.db")
os.environ["DRIVE_TOKEN_KEY"] = "test-key-not-a-secret"
import db, gdrive, mcp_tools as t, resources


class R:
    def __init__(self, status=200, body=None): self.status_code, self._b, self.content = status, body, b"x"
    def json(self): return self._b
    def close(self): pass


class DriveToolsTest(unittest.TestCase):
    def setUp(self):
        for d in (gdrive._tok, gdrive._roots_memo, gdrive._folder_cache, gdrive._parents, gdrive._cache, gdrive._real_root):
            d.clear()
        db.init(); gdrive.init()
        self.cleanup()
        os.environ.pop("MCP_DRIVE_OWNER", None)

    def cleanup(self):
        for tb in ("drive_tokens", "drive_roots"): db.execute("DELETE FROM " + tb + " WHERE owner=?", ("u:mcp1",))

    def tearDown(self):
        self.cleanup(); os.environ.pop("MCP_DRIVE_OWNER", None)

    def connect(self, owner="u:mcp1"):
        gdrive._save(owner, "REFRESH", "ACCESS", 3600, "a@b.c")
        db.execute("INSERT INTO drive_roots (owner, folder_id, name, added) VALUES (?,?,?,?)", (owner, "FA", "Folder A", 1.0))
        os.environ["MCP_DRIVE_OWNER"] = owner

    def fake_get(self, url, headers=None, params=None, **kw):
        q = (params or {}).get("q", "")
        if url == gdrive.FILES_URL + "/root": return R(200, {"id": "MYROOT"})
        if url == gdrive.FILES_URL and "google-apps.folder" in q: return R(200, {"files": []})
        if url == gdrive.FILES_URL: return R(200, {"files": [{"id": "v1", "name": "Talk.mp4", "size": "10", "mimeType": "video/mp4", "modifiedTime": "x"}]})
        if url.endswith("/voice"): return R(200, {"id": "voice", "name": "Interview", "size": "5", "mimeType": "audio/mpeg", "parents": ["FA"]})
        if url.endswith("/inside"): return R(200, {"id": "inside", "name": "In.mp4", "size": "5", "mimeType": "video/mp4", "parents": ["FA"]})
        if url.endswith("/outside"): return R(200, {"id": "outside", "name": "Out.mp4", "size": "5", "mimeType": "video/mp4", "parents": ["ZZ"]})
        if url.endswith("/ZZ"): return R(200, {"id": "ZZ", "parents": []})
        return R(404, {})

    def test_not_enabled(self):
        with self.assertRaises(t.ToolError): t.drive_list_videos()
        self.assertFalse(t.drive_status()["enabled"])

    def test_status_and_list(self):
        self.connect()
        st = t.drive_status()
        self.assertTrue(st["connected"]); self.assertEqual(st["allowed_places"][0]["uri"], "gdrive://folder/FA")
        with mock.patch("requests.get", self.fake_get):
            out = t.drive_list_videos("talk")
        self.assertEqual(out["count"], 1); self.assertEqual(out["files"][0]["name"], "Talk.mp4")

    def test_roots_enforced(self):
        self.connect()
        with mock.patch("requests.get", self.fake_get):
            self.assertEqual(t.drive_file_info("inside")["name"], "In.mp4")
            with self.assertRaises(t.ToolError) as e: t.drive_file_info("outside")
            self.assertIn("outside", str(e.exception))
            with self.assertRaises(t.ToolError): t.drive_file_info("")

    def test_voice_recordings_allowed(self):
        self.connect()
        with mock.patch("requests.get", self.fake_get):
            self.assertEqual(t.drive_file_info("voice")["mime"], "audio/mpeg")
            self.fake_q = []
        self.assertEqual(gdrive.media_name("Interview", "audio/mpeg"), "Interview.mp3")
        self.assertEqual(gdrive.media_name("call.m4a", "audio/mp4"), "call.m4a")
        self.assertEqual(gdrive.media_name("Board", "video/mp4"), "Board")

    def test_audio_needs_no_picture_conversion(self):
        import proxy
        d = tempfile.mkdtemp(); f = os.path.join(d, "a.mp3"); open(f, "wb").write(b"x")
        self.assertEqual(proxy.ensure("a-1", f)["state"], "not_needed")

    def test_no_roots_refused(self):
        self.connect(); db.execute("DELETE FROM drive_roots WHERE owner=?", ("u:mcp1",)); gdrive._forget("u:mcp1")
        with mock.patch("requests.get", self.fake_get), self.assertRaises(t.ToolError): t.drive_list_videos()

    def test_token_not_reread_every_call(self):
        self.connect()
        with mock.patch("requests.get", self.fake_get), mock.patch.object(gdrive, "_row", wraps=gdrive._row) as row:
            for _ in range(5): t.drive_list_videos()
        self.assertLessEqual(row.call_count, 1)  # the token and the allowed places are remembered between calls

    def test_resources_budget(self):
        self.assertGreaterEqual(resources.threads(8), 1)
        self.assertLessEqual(resources.threads(8), max(resources.budget(), 1))
        with mock.patch.dict(os.environ, {"MCCIA_CPU_THREADS": "2"}):
            self.assertEqual(resources.threads(8), 2)
            self.assertEqual(resources.threads(1), 1)


if __name__ == "__main__":
    unittest.main()
