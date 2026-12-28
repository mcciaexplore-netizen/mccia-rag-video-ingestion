"""Phase 6: accounts and sign-in, through the real Flask app (a temporary database; the LLM is a stub)."""
import os, tempfile, unittest
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "auth.db")
import app as appmod, auth, db, llm

VID = "PART-01-3d452006"
GUEST = {"X-Client-Id": "guest-browser-0001"}
PW = "correct horse 42"
ENV = ("REQUIRE_LOGIN", "ALLOW_SIGNUP", "SIGNUP_DOMAINS")


def bearer(token, **extra): return {"Authorization": "Bearer " + token, **extra}


class Auth(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.real = llm.chat; llm.chat = lambda m, **k: ("A stub answer.", "fake"); cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): auth._fails.clear(); self.n = 0
    def tearDown(self):
        for k in ENV: os.environ.pop(k, None)
    def email(self): self.n += 1; return f"user{self.n}-{os.urandom(3).hex()}@example.com"
    def signup(self, email=None, pw=PW, **kw):
        return self.c.post("/api/auth/signup", json={"email": email or self.email(), "password": pw, **kw}, headers=kw.pop("headers", None))
    def account(self):
        e = self.email(); j = self.c.post("/api/auth/signup", json={"email": e, "password": PW, "name": "Test User"}).get_json(); return e, j["token"]

    # ---- signing up and in
    def test_signup_gives_a_working_token_and_stores_no_secrets(self):
        e = self.email(); r = self.c.post("/api/auth/signup", json={"email": e.upper(), "password": PW, "name": " Asha  P "}); j = r.get_json()
        self.assertEqual(r.status_code, 200); self.assertEqual(j["user"]["email"], e); self.assertEqual(j["user"]["name"], "Asha P")
        me = self.c.get("/api/auth/me", headers=bearer(j["token"])); self.assertEqual(me.status_code, 200); self.assertEqual(me.get_json()["user"]["email"], e)
        row = db.query("SELECT pw_hash FROM users WHERE email=?", (e,))[0]
        self.assertNotIn(PW, row["pw_hash"]); self.assertTrue(row["pw_hash"].startswith("scrypt:"))           # a slow salted hash, never the password
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM sessions WHERE token_hash=?", (j["token"],))[0]["n"], 0)  # only a hash of the token is stored
        self.assertNotIn("pw_hash", str(j)); self.assertNotIn(PW, str(j))
    def test_signup_rules(self):
        for body, code in (({"email": "not-an-email", "password": PW}, "bad_email"), ({"email": "a@b", "password": PW}, "bad_email"),
                           ({"email": self.email(), "password": "short"}, "weak_password"), ({"email": self.email(), "password": "password"}, "weak_password"),
                           ({"email": self.email(), "password": "x" * 129}, "bad_password"), ({"email": self.email()}, "weak_password"), ({}, "bad_email")):
            r = self.c.post("/api/auth/signup", json=body); self.assertEqual(r.status_code, 400, body); self.assertEqual(r.get_json()["code"], code, body)
        e = self.email(); self.assertEqual(self.signup(e).status_code, 200)
        r = self.signup(e.upper()); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "email_taken"))      # same e-mail in any letter case
    def test_login_and_the_same_message_for_unknown_email_and_wrong_password(self):
        e = self.email(); self.signup(e)
        self.assertEqual(self.c.post("/api/auth/login", json={"email": e, "password": PW}).status_code, 200)
        a = self.c.post("/api/auth/login", json={"email": e, "password": "wrong-password"}); b = self.c.post("/api/auth/login", json={"email": "nobody@example.com", "password": PW})
        self.assertEqual((a.status_code, b.status_code), (401, 401)); self.assertEqual(a.get_json(), b.get_json())   # does not reveal which e-mails exist
    def test_repeated_wrong_passwords_are_blocked_even_for_the_right_one(self):
        e = self.email(); self.signup(e)
        for _ in range(auth.MAX_TRIES): self.assertEqual(self.c.post("/api/auth/login", json={"email": e, "password": "nope-nope-1"}).status_code, 401)
        r = self.c.post("/api/auth/login", json={"email": e, "password": PW}); self.assertEqual((r.status_code, r.get_json()["code"]), (429, "too_many_attempts"))
        self.assertEqual(self.c.post("/api/auth/login", json={"email": self.email(), "password": "x-y-z-12345"}).status_code, 401)   # others are not affected
    def test_logout_kills_the_token_on_the_server(self):
        _, t = self.account(); self.assertEqual(self.c.post("/api/auth/logout", headers=bearer(t)).status_code, 200)
        r = self.c.get("/api/auth/me", headers=bearer(t)); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))
    def test_expired_token_is_refused_and_removed(self):
        _, t = self.account(); db.execute("UPDATE sessions SET expires_ms=? WHERE token_hash=?", (1000, auth._hash_token(t)))
        self.assertEqual(self.c.get("/api/auth/me", headers=bearer(t)).status_code, 401)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM sessions WHERE token_hash=?", (auth._hash_token(t),))[0]["n"], 0)
    def test_garbage_tokens(self):
        for t in ("", "abc", "x" * 500, "../../etc/passwd", "' OR '1'='1"):
            self.assertEqual(self.c.get("/api/auth/me", headers=bearer(t) if t else {}).status_code, 401)

    # ---- privacy between accounts
    def test_accounts_cannot_see_each_others_chats_nor_guests(self):
        _, a = self.account(); _, b = self.account()
        self.assertEqual(self.c.post("/api/conversations", headers=bearer(a), json={"id": "conv-auth-a001", "title": "A secret"}).status_code, 200)
        self.assertEqual([x["id"] for x in self.c.get("/api/conversations", headers=bearer(a)).get_json()["conversations"]], ["conv-auth-a001"])
        self.assertEqual(self.c.get("/api/conversations", headers=bearer(b)).get_json()["conversations"], [])
        self.assertEqual(self.c.get("/api/conversations/conv-auth-a001", headers=bearer(b)).status_code, 404)
        self.assertEqual(self.c.delete("/api/conversations/conv-auth-a001", headers=bearer(b)).status_code, 404)
        self.assertEqual(self.c.get("/api/conversations", headers=GUEST).get_json()["conversations"], [])
        self.assertEqual(self.c.get("/api/conversations/conv-auth-a001", headers=bearer(a)).status_code, 200)     # still there for its owner
    def test_a_dead_token_does_not_fall_back_to_guest_mode(self):
        r = self.c.get("/api/conversations", headers={**GUEST, "Authorization": "Bearer dead-token"}); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))
        r = self.c.post("/ask", headers={**GUEST, "Authorization": "Bearer dead-token"}, json={"video_id": VID, "question": "hello there", "conversation_id": "conv-auth-dead1"})
        self.assertEqual(r.status_code, 401)
    def test_ask_as_an_account_is_saved_in_the_account(self):
        _, t = self.account(); r = self.c.post("/ask", headers=bearer(t), json={"video_id": VID, "question": "what happend in the first 10 mins", "conversation_id": "conv-auth-ask1"})
        self.assertEqual(r.status_code, 200)
        msgs = self.c.get("/api/conversations/conv-auth-ask1", headers=bearer(t)).get_json()["messages"]; self.assertEqual([m["role"] for m in msgs], ["user", "bot"])
        self.assertEqual(self.c.get("/api/conversations/conv-auth-ask1", headers=GUEST).status_code, 404)

    # ---- chats made before signing in are not lost
    def test_guest_chats_move_into_the_account_on_signup_and_on_login(self):
        self.c.post("/api/conversations", headers=GUEST, json={"id": "conv-guest-0001", "title": "before"})
        e = self.email(); j = self.c.post("/api/auth/signup", headers=GUEST, json={"email": e, "password": PW}).get_json()
        self.assertEqual(j["claimed_chats"], 1)
        self.assertEqual([x["id"] for x in self.c.get("/api/conversations", headers=bearer(j["token"])).get_json()["conversations"]], ["conv-guest-0001"])
        self.assertEqual(self.c.get("/api/conversations", headers=GUEST).get_json()["conversations"], [])          # the guest identity is empty now
        other = {"X-Client-Id": "second-device-0002"}; self.c.post("/api/conversations", headers=other, json={"id": "conv-guest-0002", "title": "phone"})
        l = self.c.post("/api/auth/login", headers=other, json={"email": e, "password": PW}).get_json(); self.assertEqual(l["claimed_chats"], 1)
        self.assertEqual(sorted(x["id"] for x in self.c.get("/api/conversations", headers=bearer(l["token"])).get_json()["conversations"]), ["conv-guest-0001", "conv-guest-0002"])

    # ---- the switches in .env
    def test_require_login_closes_the_api_but_not_the_sign_in_page(self):
        os.environ["REQUIRE_LOGIN"] = "1"; _, t = self.account()
        self.assertTrue(self.c.get("/api/auth/config").get_json()["required"])
        for path in ("/api/conversations", "/api/videos", "/api/jobs", "/api/connectors", "/api/llm/status"):
            r = self.c.get(path, headers=GUEST); self.assertEqual((r.status_code, r.get_json()["code"]), (401, "login_required"), path)
        self.assertEqual(self.c.post("/ask", headers=GUEST, json={"video_id": VID, "question": "hello there"}).status_code, 401)
        self.assertEqual(self.c.post("/ask/stream", headers=GUEST, json={"video_id": VID, "question": "hello there"}).status_code, 401)
        self.assertEqual(self.c.get("/api/health").status_code, 200)
        self.assertEqual(self.c.options("/api/conversations", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}).status_code, 200)
        for path in ("/api/conversations", "/api/videos", "/api/connectors"): self.assertEqual(self.c.get(path, headers=bearer(t)).status_code, 200, path)
    def test_closing_signups_and_limiting_domains(self):
        os.environ["ALLOW_SIGNUP"] = "0"; r = self.signup(); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "signup_closed"))
        self.assertFalse(self.c.get("/api/auth/config").get_json()["signup_open"])
        os.environ.pop("ALLOW_SIGNUP"); os.environ["SIGNUP_DOMAINS"] = "mcciapune.com, @example.org"
        r = self.signup("someone@gmail.com"); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "domain_not_allowed"))
        self.assertEqual(self.signup(f"ok{os.urandom(3).hex()}@mcciapune.com").status_code, 200)
        self.assertEqual(self.signup(f"ok{os.urandom(3).hex()}@EXAMPLE.org").status_code, 200)
    def test_default_stays_open_for_guests(self):
        self.assertFalse(self.c.get("/api/auth/config").get_json()["required"]); self.assertEqual(self.c.get("/api/conversations", headers=GUEST).status_code, 200)

if __name__ == "__main__":
    unittest.main()
