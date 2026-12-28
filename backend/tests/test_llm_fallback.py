import json, os, threading, time, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
import llm

CALLS = []
BEHAVIOUR = {}   # model -> "ok" | "503" | "401" | "hang"

class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        m = body["model"]; CALLS.append(m); mode = BEHAVIOUR.get(m, "ok")
        if mode == "hang":
            time.sleep(3); return
        if mode in ("503", "401"):
            code = int(mode)  # Gemini wraps its error inside a LIST
            data = json.dumps([{"error": {"code": code, "message": "This model is currently experiencing high demand.", "status": "UNAVAILABLE"}}]).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data); return
        data = json.dumps({"choices": [{"message": {"content": "answer from " + m}}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)

class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"
        llm.settings = lambda: {"base_url": cls.url, "model": "main", "api_key": "k"}
        llm._sleep = None
        cls._sleep = time.sleep; time.sleep = lambda s: None   # do not really wait between retries in tests
    @classmethod
    def tearDownClass(cls):
        time.sleep = cls._sleep; cls.srv.shutdown()
    def setUp(self):
        CALLS.clear(); BEHAVIOUR.clear(); os.environ["LLM_FALLBACK_MODELS"] = "backup1,backup2"

    def test_main_ok_no_fallback_used(self):
        text, model = llm.chat([{"role": "user", "content": "hi"}])
        self.assertEqual((text, model), ("answer from main", "main")); self.assertEqual(CALLS, ["main"])
    def test_overloaded_main_falls_back(self):
        BEHAVIOUR["main"] = "503"
        text, model = llm.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(model, "backup1"); self.assertEqual(CALLS, ["main", "main", "backup1"])  # 2 tries, then the backup
    def test_chain_to_second_backup(self):
        BEHAVIOUR.update(main="503", backup1="503")
        self.assertEqual(llm.chat([{"role": "user", "content": "hi"}])[1], "backup2")
    def test_everything_down_gives_a_readable_error(self):
        BEHAVIOUR.update(main="503", backup1="503", backup2="503")
        with self.assertRaises(llm.LLMError) as cm: llm.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.status, 503)
        self.assertIn("busy", str(cm.exception)); self.assertIn("high demand", str(cm.exception))  # list-shaped body is read
    def test_bad_key_does_not_try_other_models(self):
        BEHAVIOUR["main"] = "401"
        with self.assertRaises(llm.LLMError) as cm: llm.chat([{"role": "user", "content": "hi"}])
        self.assertIn("rejected the API key", str(cm.exception)); self.assertEqual(CALLS, ["main"])
    def test_timeout_falls_back(self):
        BEHAVIOUR["main"] = "hang"
        text, model = llm.chat([{"role": "user", "content": "hi"}], timeout=1)
        self.assertEqual(model, "backup1")

if __name__ == "__main__":
    unittest.main()
