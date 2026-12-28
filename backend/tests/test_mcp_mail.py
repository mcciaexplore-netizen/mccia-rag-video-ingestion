"""The read-only Zoho Mail tools of the MCP server: the account comes from the server setting (never from the caller), there is no send tool,
and mail text reaches the model as plain text. Zoho is replaced by a fake; temporary database."""
import os, tempfile, unittest
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "mcpmail.db")
os.environ["DRIVE_TOKEN_KEY"] = "test-key-not-a-secret"
os.environ["MCCIA_TESTING"] = "1"
import db, zmail, mcp_tools as t


class R:
    def __init__(self, status=200, body=None): self.status_code, self._b, self.content = status, body, b"x"
    def json(self): return self._b


def fake_request(method, url, headers=None, params=None, json=None, **kw):
    if url.endswith("/folders"): return R(200, {"data": [{"folderId": "101", "folderName": "Inbox", "folderType": "Inbox"}]})
    if url.endswith("/messages/view"): return R(200, {"data": [{"messageId": "9", "folderId": "101", "subject": "Hello", "fromAddress": "a@b.com", "receivedTime": "5"}]})
    if url.endswith("/content"): return R(200, {"data": {"content": "<script>x()</script><p>Body text</p>"}})
    return R(404, {})


class MailToolsTest(unittest.TestCase):
    def setUp(self):
        for d in (zmail._tok, zmail._cache, zmail._row_memo): d.clear()
        os.environ.pop("MCP_MAIL_OWNER", None); os.environ["ZOHO_CLIENT_ID"] = "id"; os.environ["ZOHO_CLIENT_SECRET"] = "s"
        db.init(); zmail.init(); db.execute("DELETE FROM mail_tokens WHERE owner=?", ("u:mcpm",))
        self.p = mock.patch.object(zmail.requests, "request", fake_request); self.p.start()
    def tearDown(self):
        self.p.stop(); db.execute("DELETE FROM mail_tokens WHERE owner=?", ("u:mcpm",)); os.environ.pop("MCP_MAIL_OWNER", None)
    def connect(self):
        zmail._save("u:mcpm", "REFRESH", "ACCESS", 3600, "me@mcciapune.app", "5551", "https://accounts.zoho.in"); os.environ["MCP_MAIL_OWNER"] = "u:mcpm"

    def test_disabled_until_the_server_sets_an_owner(self):
        self.assertFalse(t.mail_status()["enabled"])
        for call in (t.mail_list_folders, lambda: t.mail_search("x"), lambda: t.mail_read("101", "9")):
            with self.assertRaisesRegex(t.ToolError, "MCP_MAIL_OWNER"): call()
    def test_reads_folders_list_and_plain_text(self):
        self.connect(); self.assertEqual(t.mail_status(), {"enabled": True, "configured": True, "connected": True, "email": "me@mcciapune.app"})
        self.assertEqual(t.mail_list_folders()["folders"][0]["name"], "Inbox")
        r = t.mail_search(); self.assertEqual((r["count"], r["messages"][0]["subject"], r["next"]), (1, "Hello", 0))
        m = t.mail_read("101", "9"); self.assertEqual(m["text"], "Body text")
    def test_bad_input_is_a_clean_tool_error(self):
        self.connect()
        with self.assertRaises(t.ToolError): t.mail_read("", "9")
        with self.assertRaises(t.ToolError): t.mail_search(start="abc")
        with self.assertRaises(t.ToolError): t.mail_read("../x", "9")
    def test_not_connected_is_a_tool_error_and_there_is_no_send_tool(self):
        os.environ["MCP_MAIL_OWNER"] = "u:nobody"
        with self.assertRaisesRegex(t.ToolError, "not connected"): t.mail_list_folders()
        self.assertFalse([n for n in dir(t) if "send" in n.lower() and callable(getattr(t, n))])
        src = open(os.path.join(os.path.dirname(__file__), "..", "mcp_server.py"), encoding="utf-8").read()
        self.assertNotIn("def mail_send", src); self.assertNotIn("def mail_draft", src)

if __name__ == "__main__":
    unittest.main()
