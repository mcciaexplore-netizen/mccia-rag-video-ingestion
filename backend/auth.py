"""Accounts and sign-in (phase 6): email + password, stored in the same database as the chats (db.py).

How it works, in plain words:
  * a password is never stored; only a salted, deliberately slow hash of it (scrypt, from Werkzeug, which Flask already installs);
  * signing in gives the browser a long random TOKEN. The server stores only a hash of the token, so a stolen database
    cannot be used to sign in as someone. The browser sends the token on every request (Authorization: Bearer ...);
  * a token expires after AUTH_SESSION_DAYS (default 30) and is renewed while it is used; signing out deletes it on the server;
  * repeated wrong passwords are slowed down (5 tries per 15 minutes for one email + address);
  * a chat belongs to the owner string "u:<user id>"; chats a browser made before signing in (owner = its random id) are moved
    into the account on first sign-in ("claim"), so nothing is lost.
Settings (backend/.env): REQUIRE_LOGIN=1 (everyone must sign in; default off), ALLOW_SIGNUP=0 (nobody new can register; default on),
SIGNUP_DOMAINS=mcciapune.com (only these e-mail domains may register; default any), AUTH_SESSION_DAYS=30."""
import hashlib
import os
import re
import secrets
import threading
import time
import uuid

from werkzeug.security import check_password_hash, generate_password_hash

import chats
import db

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")
COMMON = {"password", "password1", "12345678", "123456789", "1234567890", "qwertyui", "qwerty123", "iloveyou", "admin123", "letmein123", "welcome123"}
MAX_TRIES, WINDOW_S = 5, 15 * 60


class AuthError(Exception):
    def __init__(self, message, status=400, code="bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


_lock = threading.Lock()
_fails = {}  # (email, address) -> [time of each recent failure]
_seen = {}  # token hash -> (valid until, user): the database is far away (about 0.7 s a call), so a token that was just checked is trusted briefly
SEEN_SEC = 30  # a sign-out in this server forgets the token at once; one done elsewhere is noticed within this many seconds


def _seen_ttl():
    return 0 if os.getenv("MCCIA_TESTING") == "1" else SEEN_SEC  # tests change the database directly, so they never use the memo
_DUMMY = generate_password_hash("not-a-real-password", method="scrypt")  # compared when the email is unknown, so timing does not reveal it


def settings():
    return {
        "required": os.getenv("REQUIRE_LOGIN", "").strip() == "1",
        "signup_open": os.getenv("ALLOW_SIGNUP", "1").strip() != "0",
        "domains": [d.strip().lower().lstrip("@") for d in os.getenv("SIGNUP_DOMAINS", "").split(",") if d.strip()],
        "days": max(1, int(os.getenv("AUTH_SESSION_DAYS", "30") or 30)),
    }


def owner_of(user_id):
    return "u:" + user_id


def _hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _public(u):
    return {"id": u["id"], "email": u["email"], "name": u["name"] or u["email"].split("@")[0]}


def _check_email(email):
    email = (email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise AuthError("Enter a valid e-mail address.", 400, "bad_email")
    return email


def _check_password(password, email):
    if not isinstance(password, str) or len(password) < 8:
        raise AuthError("The password must have at least 8 characters.", 400, "weak_password")
    if len(password) > 128:
        raise AuthError("The password is too long (128 characters at most).", 400, "bad_password")
    if password.lower() in COMMON or password.lower() == email or password.lower() == email.split("@")[0]:
        raise AuthError("That password is too easy to guess. Choose another one.", 400, "weak_password")


def _new_session(user_id):
    token = secrets.token_urlsafe(32)
    now = db.now_ms()
    db.execute("INSERT INTO sessions (token_hash, user_id, created_ms, expires_ms, last_ms) VALUES (?,?,?,?,?)",
               (_hash_token(token), user_id, now, now + settings()["days"] * 86400000, now))
    return token


def claim(user_id, client_id):
    """Move the chats this browser made before signing in (owner = its random id) into the account. Returns how many."""
    if not chats.valid_id(client_id or ""):
        return 0
    return db.execute("UPDATE conversations SET owner=? WHERE owner=?", (owner_of(user_id), client_id))


def signup(email, password, name="", client_id=None):
    cfg = settings()
    if not cfg["signup_open"]:
        raise AuthError("New sign-ups are closed. Ask the administrator for an account.", 403, "signup_closed")
    email = _check_email(email)
    if cfg["domains"] and email.rsplit("@", 1)[1] not in cfg["domains"]:
        raise AuthError("Sign-up is limited to " + ", ".join("@" + d for d in cfg["domains"]) + " addresses.", 403, "domain_not_allowed")
    _check_password(password, email)
    name = re.sub(r"\s+", " ", (name or "").strip())[:80]
    if db.query("SELECT 1 AS x FROM users WHERE email=?", (email,)):
        raise AuthError("An account with this e-mail already exists. Sign in instead.", 409, "email_taken")
    uid = uuid.uuid4().hex
    try:
        db.execute("INSERT INTO users (id, email, name, pw_hash, created_ms) VALUES (?,?,?,?,?)",
                   (uid, email, name, generate_password_hash(password, method="scrypt"), db.now_ms()))
    except Exception:  # two sign-ups with the same e-mail at the same moment: the database's UNIQUE rule decides
        if db.query("SELECT 1 AS x FROM users WHERE email=?", (email,)):
            raise AuthError("An account with this e-mail already exists. Sign in instead.", 409, "email_taken")
        raise
    moved = claim(uid, client_id)
    return {"token": _new_session(uid), "user": {"id": uid, "email": email, "name": name or email.split("@")[0]}, "claimed_chats": moved}


def login(email, password, address="", client_id=None):
    email = (email or "").strip().lower()
    key = (email, address)
    now = time.time()
    with _lock:
        recent = [t for t in _fails.get(key, []) if now - t < WINDOW_S]
        _fails[key] = recent
        if len(recent) >= MAX_TRIES:
            wait = int(WINDOW_S - (now - recent[0])) // 60 + 1
            raise AuthError(f"Too many wrong attempts. Try again in about {wait} minute(s).", 429, "too_many_attempts")
    rows = db.query("SELECT * FROM users WHERE email=?", (email,))
    ok = check_password_hash(rows[0]["pw_hash"] if rows else _DUMMY, password if isinstance(password, str) else "")
    if not (rows and ok):
        with _lock:
            _fails.setdefault(key, []).append(time.time())
        raise AuthError("Wrong e-mail or password.", 401, "bad_credentials")
    with _lock:
        _fails.pop(key, None)
    u = rows[0]
    moved = claim(u["id"], client_id)
    return {"token": _new_session(u["id"]), "user": _public(u), "claimed_chats": moved}


def user_for(token):
    """The user behind a token, or None (unknown, expired). A used token is renewed, at most once a day."""
    if not token or not isinstance(token, str) or len(token) > 200:
        return None
    th, now = _hash_token(token), db.now_ms()
    with _lock:
        hit = _seen.get(th)
    if hit and hit[0] > time.time():
        return dict(hit[1])
    rows = db.query("SELECT u.id, u.email, u.name, s.expires_ms, s.last_ms FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=?", (th,))
    if not rows:
        return None
    r = rows[0]
    if r["expires_ms"] < now:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
        return None
    if now - r["last_ms"] > 86400000:
        db.execute("UPDATE sessions SET last_ms=?, expires_ms=? WHERE token_hash=?", (now, now + settings()["days"] * 86400000, th))
    user = _public(r)
    ttl = _seen_ttl()
    if ttl:
        with _lock:
            if len(_seen) > 500:
                _seen.clear()
            _seen[th] = (time.time() + min(ttl, max(0, (r["expires_ms"] - now) / 1000.0)), dict(user))
    return user


def logout(token):
    if token:
        with _lock:
            _seen.pop(_hash_token(token), None)
        db.execute("DELETE FROM sessions WHERE token_hash=?", (_hash_token(token),))
