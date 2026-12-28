"""Zoho Mail connector through the real Flask app. Zoho itself is replaced by a fake (no network, no keys); a temporary database."""
import json, os, tempfile, time, unittest, urllib.parse
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "mail.db")
os.environ["DRIVE_TOKEN_KEY"] = "test-key-not-a-secret"
import app as appmod, db, gdrive, zmail

PW = "correct horse 42"
HTML = ("<html><head><title>x</title><style>p{color:red}</style></head><body><script>alert('xss')</script><p>Hello <b>Asha</b>,</p>"
        "<div>The meeting is at&nbsp;10.</div><br><a href='http://evil.example' onclick='x()'>link text</a><img src=x onerror=alert(1)></body></html>")


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._b = status, body
        self.content = b"x" if body is not None else b""
    def json(self): return self._b


class FakeZoho:
    def __init__(self):
        self.posts, self.reqs, self.refresh_error, self.api_401_once, self.send_status = [], [], None, False, 200
        self.folders = [{"folderId": "101", "folderName": "Inbox", "folderType": "Inbox"}, {"folderId": "102", "folderName": "Sent", "folderType": "Sent"}]
        self.inbox = [{"messageId": "9001", "folderId": "101", "subject": "Board meeting", "sender": "Ravi", "fromAddress": "ravi@example.com", "summary": "Agenda attached",
                       "receivedTime": "1797500000000", "status": "0", "hasAttachment": "1"},
                      {"messageId": "9002", "folderId": "101", "subject": "Invoice", "sender": "Accounts", "fromAddress": "acc@example.com", "summary": "Paid",
                       "receivedTime": "1797400000000", "status": "1", "hasAttachment": "0"}]
    def post(self, url, data=None, **kw):
        self.posts.append((url, dict(data or {})))
        if url.endswith("/oauth/v2/token"):
            if data.get("grant_type") == "refresh_token":
                return Resp(200, {"error": self.refresh_error}) if self.refresh_error else Resp(200, {"access_token": "ACCESS-2", "expires_in": 3600})
            return Resp(200, {"access_token": "ACCESS-1", "refresh_token": "REFRESH-SECRET", "expires_in": 3600}) if data.get("code") == "good" else Resp(200, {"error": "invalid_code"})
        return Resp(200, {})
    def get(self, url, headers=None, **kw):
        self.reqs.append(("GET", url, dict(headers or {}), kw.get("params")))
        if url.endswith("/api/accounts"): return Resp(200, {"data": [{"accountId": "5551", "primaryEmailAddress": "asha@mcciapune.app"}]})
        return Resp(404, {})
    def request(self, method, url, headers=None, params=None, json=None, **kw):
        self.reqs.append((method, url, dict(headers or {}), params, json))
        if self.api_401_once and (headers or {}).get("Authorization") == "Zoho-oauthtoken ACCESS-1":
            self.api_401_once = False; return Resp(401, {})
        path = urllib.parse.urlparse(url).path
        if method == "POST" and path.endswith("/messages"): return Resp(self.send_status, {"status": {"code": self.send_status}})
        if path.endswith("/content"): return Resp(200, {"data": {"messageId": path.split("/")[-2], "content": HTML}})
        if path.endswith("/messages/view"): return Resp(200, {"data": self.inbox if params["folderId"] == "101" else []})
        if path.endswith("/messages/search"): return Resp(200, {"data": [dict(self.inbox[0], receivedtime=self.inbox[0]["receivedTime"])]})
        if path.endswith("/folders"): return Resp(200, {"data": self.folders})
        return Resp(404, {})


class Mail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = appmod.app.test_client(); cls.n = 0
    def setUp(self):
        self.z = FakeZoho()
        for d in (zmail._tok, zmail._cache, zmail._used, zmail._sent, zmail._row_memo): d.clear()
        self.env = mock.patch.dict(os.environ, {"ZOHO_CLIENT_ID": "1000.TESTID", "ZOHO_CLIENT_SECRET": "zsecret", "ZOHO_ACCOUNTS_URL": "https://accounts.zoho.in",
                                                "ZOHO_REDIRECT_URI": "http://localhost:8000/api/mail/callback", "FRONTEND_URL": "http://localhost:5173/"}); self.env.start()
        self.p = [mock.patch.object(zmail.requests, "post", self.z.post), mock.patch.object(zmail.requests, "get", self.z.get), mock.patch.object(zmail.requests, "request", self.z.request)]
        for p in self.p: p.start()
    def tearDown(self):
        for p in self.p: p.stop()
        self.env.stop()
    def account(self):
        Mail.n += 1; r = self.c.post("/api/auth/signup", json={"email": f"m{Mail.n}-{os.urandom(3).hex()}@example.com", "password": PW}).get_json(); return {"Authorization": "Bearer " + r["token"]}
    def state(self, h):
        return urllib.parse.parse_qs(urllib.parse.urlparse(self.c.post("/api/mail/connect", headers=h).get_json()["url"]).query)["state"][0]
    def connect(self, h, server="https://accounts.zoho.in"):
        return self.c.get("/api/mail/callback", query_string={"code": "good", "state": self.state(h), "location": "in", "accounts-server": server})
    def draft(self, h, **kw):
        body = dict(to="ravi@example.com", cc="", subject="Hi", body="Hello Ravi"); body.update(kw); return body, self.c.post("/api/mail/draft", json=body, headers=h)
    def sends(self): return [r for r in self.z.reqs if r[0] == "POST"]

    def test_every_mail_call_needs_a_signed_in_account(self):
        for m, path in (("get", "/api/mail/overview"), ("post", "/api/mail/connect"), ("get", "/api/mail/folders"), ("get", "/api/mail/messages"), ("get", "/api/mail/message"),
                        ("post", "/api/mail/draft"), ("post", "/api/mail/send"), ("post", "/api/mail/disconnect")):
            r = getattr(self.c, m)(path); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "login_required"), path)
        self.assertEqual(self.c.get("/api/mail/overview", headers={"X-Client-Id": "guest-browser-0001"}).status_code, 401)            # a guest id is not enough
    def test_not_configured_says_so_clearly(self):
        h = self.account()
        with mock.patch.dict(os.environ, {"ZOHO_CLIENT_ID": "", "ZOHO_CLIENT_SECRET": ""}):
            r = self.c.post("/api/mail/connect", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (503, "mail_not_configured"))
            self.assertFalse(self.c.get("/api/mail/overview", headers=h).get_json()["configured"])
    def test_connect_url_goes_to_the_configured_data_centre_with_a_signed_state(self):
        h = self.account(); u = urllib.parse.urlparse(self.c.post("/api/mail/connect", headers=h).get_json()["url"]); q = urllib.parse.parse_qs(u.query)
        self.assertEqual((u.scheme + "://" + u.netloc, u.path), ("https://accounts.zoho.in", "/oauth/v2/auth")); self.assertEqual((q["access_type"][0], q["prompt"][0]), ("offline", "consent"))
        self.assertIn("ZohoMail.messages.CREATE", q["scope"][0]); self.assertIn("ZohoMail.messages.READ", q["scope"][0]); self.assertNotIn("zsecret", u.query)
        with mock.patch.dict(os.environ, {"ZOHO_ACCOUNTS_URL": "https://evil.example"}):                                                 # a setting outside Zoho's list is ignored
            self.assertTrue(self.c.post("/api/mail/connect", headers=h).get_json()["url"].startswith("https://accounts.zoho.in/"))
    def test_full_connect_stores_tokens_encrypted_and_reports_the_mailbox(self):
        h = self.account(); r = self.connect(h)
        self.assertEqual(r.status_code, 302); self.assertTrue(r.headers["Location"].endswith("?mail=connected"))
        self.assertEqual(self.c.get("/api/mail/overview", headers=h).get_json(), {"configured": True, "connected": True, "email": "asha@mcciapune.app"})
        raw = str(db.query("SELECT * FROM mail_tokens")); self.assertNotIn("REFRESH-SECRET", raw); self.assertNotIn("ACCESS-1", raw)
        self.assertEqual(gdrive._dec(db.query("SELECT refresh_enc FROM mail_tokens")[0]["refresh_enc"]), "REFRESH-SECRET")
        self.assertTrue(any(x[1].startswith("https://mail.zoho.in/api/accounts") for x in self.z.reqs))                                    # the mail host follows the data centre
    def test_a_hostile_accounts_server_in_the_callback_never_receives_the_secret(self):
        h = self.account(); self.connect(h, server="https://evil.example")
        urls = [p[0] for p in self.z.posts]; self.assertTrue(urls and all(u.startswith("https://accounts.zoho.in/") for u in urls), urls)
    def test_forged_expired_other_purpose_or_refused_callbacks_connect_nothing(self):
        h = self.account(); n0 = len(db.query("SELECT 1 FROM mail_tokens"))
        drive_state = gdrive._sign({"o": "u:1", "exp": time.time() + 99})                                                                # a Drive state has no "mail" purpose
        for st in ("garbage", "x.y", zmail._vault._sign({"o": "u:1", "p": "mail", "exp": time.time() - 5}), drive_state, drive_state + "0"):
            r = self.c.get("/api/mail/callback", query_string={"code": "good", "state": st}); self.assertIn("mail=error", r.headers["Location"])
        self.assertIn("mail=error", self.c.get("/api/mail/callback", query_string={"error": "access_denied"}).headers["Location"])
        self.assertIn("mail=error", self.c.get("/api/mail/callback", query_string={"code": "bad-code", "state": self.state(h)}).headers["Location"])   # Zoho answers 200 + error
        self.assertEqual(len(db.query("SELECT 1 FROM mail_tokens")), n0)
    def test_folders_list_search_and_reading(self):
        h = self.account(); self.connect(h)
        self.assertEqual([f["type"] for f in self.c.get("/api/mail/folders", headers=h).get_json()["folders"]], ["Inbox", "Sent"])
        j = self.c.get("/api/mail/messages", headers=h).get_json(); self.assertEqual([m["id"] for m in j["items"]], ["9001", "9002"]); self.assertEqual(j["next"], 0)
        a, b = j["items"]; self.assertEqual((a["unread"], a["attachment"], a["time"], a["subject"], a["from"]), (True, True, 1797500000000, "Board meeting", "ravi@example.com")); self.assertFalse(b["unread"])
        view = [r for r in self.z.reqs if r[1].endswith("/messages/view")][-1]; self.assertEqual(view[3]["folderId"], "101")              # no folder given = the Inbox
        self.assertEqual(self.c.get("/api/mail/messages?folder=102", headers=h).get_json()["items"], [])
        j = self.c.get("/api/mail/messages?q=board", headers=h).get_json(); self.assertEqual(j["items"][0]["time"], 1797500000000)       # "receivedtime" spelling too
        self.assertEqual([r for r in self.z.reqs if r[1].endswith("/messages/search")][-1][3]["searchKey"], "entire:board")
        self.c.get("/api/mail/messages?q=from:ravi", headers=h); self.assertEqual([r for r in self.z.reqs if r[1].endswith("/messages/search")][-1][3]["searchKey"], "from:ravi")
        m = self.c.get("/api/mail/message?folder=101&id=9001", headers=h).get_json()
        self.assertIn("Hello Asha,", m["text"]); self.assertIn("The meeting is at 10.", m["text"]); self.assertIn("link text", m["text"])
        for bad in ("alert", "<", "onerror", "color:red", "xss"): self.assertNotIn(bad, m["text"], bad)                                   # nothing from a mail can reach the page as code
        self.assertTrue(all(r[2]["Authorization"] == "Zoho-oauthtoken ACCESS-1" for r in self.z.reqs if r[1].endswith("/folders")))
    def test_odd_ids_and_numbers_are_rejected(self):
        h = self.account(); self.connect(h)
        self.assertEqual(self.c.get("/api/mail/messages?folder=../x", headers=h).status_code, 400)
        self.assertEqual(self.c.get("/api/mail/message?folder=101&id=1/../../x", headers=h).status_code, 400)
        self.assertEqual(self.c.get("/api/mail/messages?start=abc", headers=h).status_code, 400)
        self.assertEqual(self.c.get("/api/mail/message", headers=h).status_code, 400)
    def test_draft_checks_everything_and_sends_nothing(self):
        h = self.account(); self.connect(h)
        body, r = self.draft(h, to="ravi@example.com, sita@example.com", cc="boss@example.com"); j = r.get_json()
        self.assertEqual((r.status_code, j["preview"]["from"], j["preview"]["to"], j["preview"]["cc"]), (200, "asha@mcciapune.app", ["ravi@example.com", "sita@example.com"], ["boss@example.com"]))
        self.assertTrue(j["confirm_token"]); self.assertFalse(self.sends(), "a draft must never send")
        for kw, code in ((dict(to="not-an-address"), "bad_address"), (dict(to=""), "no_recipient"), (dict(subject="a\\nb".replace("\\n", "\n")), "bad_subject"),
                         (dict(to=",".join(f"u{i}@example.com" for i in range(21))), "too_many"), (dict(subject="", body=""), "empty"), (dict(subject="x" * 301), "bad_subject"),
                         (dict(body="x" * 100_001), "too_long"), (dict(to="a@b.com\nbcc:evil@example.com"), "bad_address")):
            r = self.draft(h, **kw)[1]; self.assertEqual((r.status_code, (r.get_json() or {}).get("code"), r.get_json()), (400, code, r.get_json()), kw)
    def test_send_needs_the_confirmation_for_exactly_this_text_and_works_once(self):
        h = self.account(); self.connect(h); body, r = self.draft(h, cc="boss@example.com"); tok = r.get_json()["confirm_token"]
        self.assertEqual(self.c.post("/api/mail/send", json=dict(body, confirm_token="garbage"), headers=h).get_json()["code"], "bad_confirmation")
        self.assertEqual(self.c.post("/api/mail/send", json=dict(body, body="Hello Ravi, send me the money", confirm_token=tok), headers=h).get_json()["code"], "changed")
        self.assertEqual(self.c.post("/api/mail/send", json=dict(body, to="someone-else@example.com", confirm_token=tok), headers=h).get_json()["code"], "changed")
        self.assertFalse(self.sends(), "nothing may go out before a valid confirmation")
        r = self.c.post("/api/mail/send", json=dict(body, confirm_token=tok), headers=h); self.assertEqual((r.status_code, r.get_json()["sent"]), (200, True))
        m, url, hd, params, sent = self.sends()[0]; self.assertTrue(url.endswith("/api/accounts/5551/messages")); self.assertEqual(hd["Authorization"], "Zoho-oauthtoken ACCESS-1")
        self.assertEqual(sent, {"fromAddress": "asha@mcciapune.app", "toAddress": "ravi@example.com", "ccAddress": "boss@example.com", "subject": "Hi", "content": "Hello Ravi", "mailFormat": "plaintext"})
        r = self.c.post("/api/mail/send", json=dict(body, confirm_token=tok), headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "already_sent"))   # no replay
        self.assertEqual(len(self.sends()), 1)
    def test_a_confirmation_cannot_be_used_by_another_account(self):
        a, b = self.account(), self.account(); self.connect(a); self.connect(b); body, r = self.draft(a); tok = r.get_json()["confirm_token"]
        self.assertEqual(self.c.post("/api/mail/send", json=dict(body, confirm_token=tok), headers=b).get_json()["code"], "bad_confirmation"); self.assertFalse(self.sends())
    def test_an_expired_confirmation_is_refused(self):
        h = self.account(); self.connect(h); body, r = self.draft(h); tok = r.get_json()["confirm_token"]
        real = time.time
        with mock.patch.object(zmail.time, "time", lambda: real() + zmail.CONFIRM_TTL + 5):
            self.assertEqual(self.c.post("/api/mail/send", json=dict(body, confirm_token=tok), headers=h).get_json()["code"], "bad_confirmation")
        self.assertFalse(self.sends())
    def test_at_most_ten_mails_an_hour(self):
        h = self.account(); self.connect(h)
        for i in range(zmail.SENDS_PER_HOUR):
            body, r = self.draft(h, subject=f"n{i}"); self.assertEqual(self.c.post("/api/mail/send", json=dict(body, confirm_token=r.get_json()["confirm_token"]), headers=h).status_code, 200)
        body, r = self.draft(h, subject="one too many"); r = self.c.post("/api/mail/send", json=dict(body, confirm_token=r.get_json()["confirm_token"]), headers=h)
        self.assertEqual((r.status_code, r.get_json()["code"]), (429, "rate_limited")); self.assertEqual(len(self.sends()), zmail.SENDS_PER_HOUR)
    def test_a_failed_send_does_not_use_up_the_allowance(self):
        h = self.account(); self.connect(h); self.z.send_status = 500; body, r = self.draft(h)
        r = self.c.post("/api/mail/send", json=dict(body, confirm_token=r.get_json()["confirm_token"]), headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (502, "zoho_unreachable"))
        self.assertEqual(len(zmail._sent.get(db.query("SELECT owner FROM mail_tokens")[0]["owner"], [])), 0)
        self.z.send_status = 200; body, r = self.draft(h); self.assertEqual(self.c.post("/api/mail/send", json=dict(body, confirm_token=r.get_json()["confirm_token"]), headers=h).status_code, 200)
    def test_expired_access_token_is_renewed_silently(self):
        h = self.account(); self.connect(h); db.execute("UPDATE mail_tokens SET expires_at=0"); zmail._tok.clear()
        self.assertEqual(self.c.get("/api/mail/folders", headers=h).status_code, 200)
        self.assertTrue(any(p[1].get("grant_type") == "refresh_token" and p[0].startswith("https://accounts.zoho.in/") for p in self.z.posts))
        self.assertEqual([r for r in self.z.reqs if r[1].endswith("/folders")][-1][2]["Authorization"], "Zoho-oauthtoken ACCESS-2")
    def test_a_token_zoho_rejects_is_renewed_and_the_call_retried_once(self):
        h = self.account(); self.connect(h); self.z.api_401_once = True
        self.assertEqual(self.c.get("/api/mail/folders", headers=h).status_code, 200); self.assertEqual(len([r for r in self.z.reqs if r[1].endswith("/folders")]), 2)
    def test_access_removed_in_zoho_asks_to_connect_again(self):
        h = self.account(); self.connect(h); db.execute("UPDATE mail_tokens SET expires_at=0"); zmail._tok.clear(); self.z.refresh_error = "invalid_code"      # Zoho answers 200 + error
        r = self.c.get("/api/mail/folders", headers=h); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "not_connected"))
        self.assertFalse(self.c.get("/api/mail/overview", headers=h).get_json()["connected"])
    def test_mailboxes_are_per_account_and_disconnect_forgets_and_tells_zoho(self):
        a, b = self.account(), self.account(); self.connect(a)
        self.assertEqual(self.c.get("/api/mail/folders", headers=b).get_json()["code"], "not_connected"); self.assertEqual(self.c.post("/api/mail/draft", json={"to": "x@example.com", "subject": "s"}, headers=b).get_json()["code"], "not_connected")
        self.assertTrue(self.c.post("/api/mail/disconnect", headers=a).get_json()["ok"]); self.assertTrue(any(p[0].endswith("/oauth/v2/token/revoke") for p in self.z.posts))
        self.assertFalse(self.c.get("/api/mail/overview", headers=a).get_json()["connected"]); self.assertEqual(self.c.get("/api/mail/folders", headers=a).get_json()["code"], "not_connected")
    def test_html_to_text_handles_broken_and_hostile_markup(self):
        self.assertEqual(zmail.to_text("<p>a</p><p>b</p>"), "a\n\nb"); self.assertNotIn("<", zmail.to_text("<scr<script>ipt>alert(1)</script>x<div"))
        self.assertEqual(zmail.to_text(""), ""); self.assertEqual(zmail.to_text(None), "")

if __name__ == "__main__":
    unittest.main()
