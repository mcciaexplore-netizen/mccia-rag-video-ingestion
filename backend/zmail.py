"""Zoho Mail connector: a signed-in account links its Zoho Mailbox, then reads and (after an explicit confirmation) sends mail from the /mail window.

How it works, in plain words:
  * The user presses Connect. We send the browser to Zoho's approval page; Zoho sends it back to /api/mail/callback with a one-time code
    (and the address of the user's Zoho data centre). We swap the code for tokens (server to Zoho, using the secret that only lives in backend/.env).
  * Scopes asked: read accounts, folders and messages, and create (send) messages. Nothing is deleted, moved or marked.
  * The long-lived refresh token is stored ENCRYPTED, in the same database as the chats (table mail_tokens, one row per account). It uses the same
    vault key as Google Drive (DRIVE_TOKEN_KEY). The short-lived access token (one hour) is renewed automatically.
  * The "state" that travels through Zoho is signed and says it is for mail, so a callback cannot be forged or attached to another account.
  * Mail text is turned into PLAIN TEXT on the server before it reaches the browser, so a hostile mail can never run a script in the page.
  * SENDING takes two steps. First "draft": the server checks the addresses and returns exactly what would go out plus a signed confirmation
    that is tied to this account and to this exact text and works once, for ten minutes. Then "send" with that confirmation. Changing one letter
    after the review makes the confirmation invalid. At most 10 mails an hour per account.
Settings (backend/.env): ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_REDIRECT_URI (default http://localhost:8000/api/mail/callback),
ZOHO_ACCOUNTS_URL (the data centre your Zoho app was created in; default https://accounts.zoho.in), FRONTEND_URL."""
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from html.parser import HTMLParser

import requests

import db
import gdrive as _vault  # the same encryption key and signed-state helpers as Google Drive

SCOPE = "ZohoMail.accounts.READ,ZohoMail.folders.READ,ZohoMail.messages.READ,ZohoMail.messages.CREATE"
# The accounts servers of Zoho's data centres (Zoho's multi-DC page). Only these are ever called with a token or a secret.
ACCOUNTS_SERVERS = ("https://accounts.zoho.com", "https://accounts.zoho.eu", "https://accounts.zoho.in", "https://accounts.zoho.com.au",
                    "https://accounts.zoho.jp", "https://accounts.zohocloud.ca", "https://accounts.zoho.sa", "https://accounts.zoho.uk")
TIMEOUT = 25
STATE_TTL = 15 * 60
CONFIRM_TTL = 10 * 60
MAX_RECIPIENTS = 20
MAX_SUBJECT = 300
MAX_BODY = 100_000
MAX_TEXT = 60_000
SENDS_PER_HOUR = 10
PAGE = 25

_lock = threading.RLock()
_ready = {}
_tok = {}  # owner -> (valid until, access token)
_row_memo = {}  # owner -> (time, row or None): the database is far away (about 0.7 s a call)
_cache = {}  # (owner, kind, ...) -> (time, result)
_used = {}  # confirmation nonce -> time: a confirmation works once
_sent = {}  # owner -> [times of recent sends]
ROW_SEC = 20


class MailError(Exception):
    def __init__(self, message, status=400, code="mail_error"):
        super().__init__(message)
        self.status, self.code = status, code


def _testing():
    return os.getenv("MCCIA_TESTING") == "1"


def settings():
    cid = (os.getenv("ZOHO_CLIENT_ID") or "").strip()
    secret = (os.getenv("ZOHO_CLIENT_SECRET") or "").strip()
    acc = (os.getenv("ZOHO_ACCOUNTS_URL") or "https://accounts.zoho.in").strip().rstrip("/")
    return {"client_id": cid, "client_secret": secret, "configured": bool(cid and secret),
            "redirect": (os.getenv("ZOHO_REDIRECT_URI") or "http://localhost:8000/api/mail/callback").strip(),
            "frontend": (os.getenv("FRONTEND_URL") or "http://localhost:5173/").strip(),
            "accounts": acc if acc in ACCOUNTS_SERVERS else "https://accounts.zoho.in"}


def mail_host(accounts_url):
    """Zoho Mail's API lives next to the accounts server of the same data centre (accounts.zoho.in -> mail.zoho.in)."""
    return accounts_url.replace("https://accounts.", "https://mail.", 1)


def init():
    key = db.url() or db.sqlite_path()
    if _ready.get(key):
        return
    db.init()
    db.execute("CREATE TABLE IF NOT EXISTS mail_tokens (owner TEXT PRIMARY KEY, refresh_enc TEXT NOT NULL, access_enc TEXT, expires_at REAL, email TEXT, "
               "account_id TEXT, accounts_url TEXT, updated REAL)")
    _ready[key] = True


def _forget(owner):
    with _lock:
        _tok.pop(owner, None)
        _row_memo.pop(owner, None)
        for k in [k for k in _cache if k[0] == owner]:
            _cache.pop(k, None)


def _row(owner):
    init()
    ttl = 0 if _testing() else ROW_SEC
    if ttl:
        with _lock:
            hit = _row_memo.get(owner)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    rows = db.query("SELECT * FROM mail_tokens WHERE owner=?", (owner,))
    row = rows[0] if rows else None
    if ttl:
        with _lock:
            _row_memo[owner] = (time.time(), row)
    return row


def _save(owner, refresh, access, expires_in, email, account_id, accounts_url):
    init()
    now = time.time()
    if db.query("SELECT owner FROM mail_tokens WHERE owner=?", (owner,)):
        db.execute("UPDATE mail_tokens SET refresh_enc=?, access_enc=?, expires_at=?, email=?, account_id=?, accounts_url=?, updated=? WHERE owner=?",
                   (_vault._enc(refresh), _vault._enc(access), now + expires_in - 60, email, account_id, accounts_url, now, owner))
    else:
        db.execute("INSERT INTO mail_tokens (owner, refresh_enc, access_enc, expires_at, email, account_id, accounts_url, updated) VALUES (?,?,?,?,?,?,?,?)",
                   (owner, _vault._enc(refresh), _vault._enc(access), now + expires_in - 60, email, account_id, accounts_url, now))
    with _lock:
        _tok[owner] = (now + expires_in - 60, access)
        _row_memo.pop(owner, None)


# ---------- connect / callback / disconnect ----------
def connect_url(owner):
    s = settings()
    if not s["configured"]:
        raise MailError("Zoho Mail is not set up on this server yet. The administrator must add ZOHO_CLIENT_ID and ZOHO_CLIENT_SECRET to backend/.env.", 503, "mail_not_configured")
    state = _vault._sign({"o": owner, "p": "mail", "n": secrets.token_hex(8), "exp": time.time() + STATE_TTL})
    q = {"client_id": s["client_id"], "response_type": "code", "redirect_uri": s["redirect"], "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state}
    return s["accounts"] + "/oauth/v2/auth?" + urllib.parse.urlencode(q)


def _zoho_json(r):
    try:
        return r.json() if r.content else {}
    except ValueError:
        return {}


def finish_connect(code, state, accounts_server=""):
    """Called by Zoho's redirect. Returns the owner that was linked. Raises MailError when anything is wrong."""
    data = _vault._unsign(state or "")
    if not data or not data.get("o") or data.get("p") != "mail":
        raise MailError("This sign-in link is not valid or has expired. Please press Connect again.", 400, "bad_state")
    s = settings()
    acc = (accounts_server or "").strip().rstrip("/")
    acc = acc if acc in ACCOUNTS_SERVERS else s["accounts"]  # never call an address Zoho's list does not contain
    r = requests.post(acc + "/oauth/v2/token", data={"code": code, "client_id": s["client_id"], "client_secret": s["client_secret"], "redirect_uri": s["redirect"],
                                                    "grant_type": "authorization_code"}, timeout=TIMEOUT)
    j = _zoho_json(r)
    if r.status_code != 200 or not j.get("access_token"):  # Zoho can answer 200 with {"error": ...}
        raise MailError("Zoho did not accept the sign-in (" + str(j.get("error") or r.status_code) + "). Please try again.", 400, "zoho_rejected")
    refresh = j.get("refresh_token")
    if not refresh:  # only sent on first consent; reuse the one we already have
        old = _row(data["o"])
        refresh = _vault._dec(old["refresh_enc"]) if old else ""
    if not refresh:
        raise MailError("Zoho did not grant offline access. Remove the app in your Zoho account (Connected apps) and connect again.", 400, "no_refresh")
    ar = requests.get(mail_host(acc) + "/api/accounts", headers={"Authorization": "Zoho-oauthtoken " + j["access_token"]}, timeout=TIMEOUT)
    accounts = (_zoho_json(ar).get("data") or []) if ar.status_code == 200 else []
    if not accounts:
        raise MailError("Connected to Zoho, but no mailbox was found for this account.", 400, "no_mailbox")
    first = accounts[0]
    email = first.get("primaryEmailAddress") or first.get("mailboxAddress") or ""
    _save(data["o"], refresh, j["access_token"], int(j.get("expires_in") or 3600), email, str(first.get("accountId") or ""), acc)
    _forget_cache_only(data["o"])
    return data["o"]


def _forget_cache_only(owner):
    with _lock:
        for k in [k for k in _cache if k[0] == owner]:
            _cache.pop(k, None)


def status(owner):
    s = settings()
    row = _row(owner) if owner else None
    return {"configured": s["configured"], "connected": bool(row), "email": (row or {}).get("email") or ""}


overview = status


def disconnect(owner):
    row = _row(owner)
    if row:
        try:  # best effort: tell Zoho to forget the grant
            requests.post((row.get("accounts_url") or settings()["accounts"]) + "/oauth/v2/token/revoke", data={"token": _vault._dec(row["refresh_enc"])}, timeout=TIMEOUT)
        except Exception:  # noqa: BLE001
            pass
        db.execute("DELETE FROM mail_tokens WHERE owner=?", (owner,))
    _forget(owner)


def _access_token(owner):
    with _lock:
        hit = _tok.get(owner)
    if hit and hit[0] > time.time():
        return hit[1]
    row = _row(owner)
    if not row:
        raise MailError("Zoho Mail is not connected.", 409, "not_connected")
    if row["access_enc"] and (row["expires_at"] or 0) > time.time():
        tok = _vault._dec(row["access_enc"])
        if tok:
            with _lock:
                _tok[owner] = (float(row["expires_at"]), tok)
            return tok
    s = settings()
    acc = row.get("accounts_url") or s["accounts"]
    refresh = _vault._dec(row["refresh_enc"])
    r = requests.post(acc + "/oauth/v2/token", data={"client_id": s["client_id"], "client_secret": s["client_secret"], "refresh_token": refresh,
                                                    "grant_type": "refresh_token"}, timeout=TIMEOUT)
    j = _zoho_json(r)
    if r.status_code != 200 or not j.get("access_token"):
        if j.get("error") in ("invalid_grant", "invalid_code", "invalid_token", "invalid_client_token"):  # the user removed the app in Zoho
            db.execute("DELETE FROM mail_tokens WHERE owner=?", (owner,))
            _forget(owner)
            raise MailError("Zoho Mail access was removed. Please connect again.", 409, "not_connected")
        raise MailError("Could not renew the Zoho Mail access. Please try again.", 502, "zoho_unreachable")
    _save(owner, refresh, j["access_token"], int(j.get("expires_in") or 3600), row.get("email") or "", row.get("account_id") or "", acc)
    return j["access_token"]


def _call(owner, method, path, **kw):
    """One Zoho Mail API call with the owner's token; renews once if Zoho says the token is stale. Returns the parsed JSON."""
    row = _row(owner)
    if not row:
        raise MailError("Zoho Mail is not connected.", 409, "not_connected")
    url = mail_host(row.get("accounts_url") or settings()["accounts"]) + path
    for attempt in (0, 1):
        r = requests.request(method, url, headers={"Authorization": "Zoho-oauthtoken " + _access_token(owner)}, timeout=TIMEOUT, **kw)
        if r.status_code == 401 and attempt == 0:
            with _lock:
                _tok.pop(owner, None)
            db.execute("UPDATE mail_tokens SET expires_at=0 WHERE owner=?", (owner,))
            with _lock:
                _row_memo.pop(owner, None)
            continue
        break
    if r.status_code == 429:
        raise MailError("Zoho Mail is busy. Please try again in a minute.", 429, "busy")
    if r.status_code == 404:
        raise MailError("Zoho Mail could not find that.", 404, "not_found")
    if r.status_code not in (200, 201):
        raise MailError("Zoho Mail could not complete that (" + str(r.status_code) + ").", 502, "zoho_unreachable")
    return _zoho_json(r)


def _account_id(owner):
    row = _row(owner)
    aid = (row or {}).get("account_id")
    if not aid:
        raise MailError("Zoho Mail is not connected.", 409, "not_connected")
    return urllib.parse.quote(str(aid), safe="")


def _cached(key, ttl, fn):
    if _testing():
        return fn()
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    out = fn()
    with _lock:
        _cache[key] = (time.time(), out)
        if len(_cache) > 300:
            _cache.pop(next(iter(_cache)))
    return out


# ---------- reading ----------
_ID = re.compile(r"^[0-9A-Za-z_-]{1,60}$")


def folders(owner):
    """[{id, name, type}] of the mailbox (Inbox, Sent, ...)."""
    def go():
        j = _call(owner, "GET", f"/api/accounts/{_account_id(owner)}/folders")
        return [{"id": str(f.get("folderId")), "name": f.get("folderName") or "", "type": f.get("folderType") or ""} for f in (j.get("data") or []) if f.get("folderId")]
    return _cached((owner, "folders"), 60, go)


def _ms(*vals):
    for v in vals:
        try:
            if v not in (None, ""):
                return int(float(v))
        except (TypeError, ValueError):
            continue
    return 0


def _item(m):
    status = str(m.get("status", "")).lower()
    return {"id": str(m.get("messageId") or ""), "folder": str(m.get("folderId") or ""), "subject": m.get("subject") or "(no subject)",
            "sender": m.get("sender") or m.get("fromAddress") or "", "from": m.get("fromAddress") or "", "summary": (m.get("summary") or "")[:200],
            "time": _ms(m.get("receivedTime"), m.get("receivedtime"), m.get("sentDateInGMT")), "unread": status in ("unread", "0"),
            "attachment": str(m.get("hasAttachment", "0")).lower() in ("1", "true")}


def messages(owner, folder_id="", query="", start=1):
    """One page of messages: a folder (the Inbox when none is given) or the results of a search. Returns {items, next}."""
    start = max(1, min(int(start or 1), 100000))
    query = str(query or "").strip()[:200]
    folder_id = str(folder_id or "").strip()
    if folder_id and not _ID.match(folder_id):
        raise MailError("That folder is not valid.", 400, "bad_request")

    def go():
        aid = _account_id(owner)
        if query:
            key = query if ":" in query else "entire:" + query  # plain words search the whole mail; "from:x" and other Zoho search words are kept
            j = _call(owner, "GET", f"/api/accounts/{aid}/messages/search", params={"searchKey": key, "start": start, "limit": PAGE})
        else:
            fid = folder_id or next((f["id"] for f in folders(owner) if f["type"].lower() == "inbox"), "")
            if not fid:
                raise MailError("The Inbox could not be found.", 404, "not_found")
            j = _call(owner, "GET", f"/api/accounts/{aid}/messages/view", params={"folderId": fid, "start": start, "limit": PAGE, "sortBy": "date", "sortorder": "false"})
        items = [_item(m) for m in (j.get("data") or []) if m.get("messageId")]
        return {"items": items, "next": start + len(items) if len(items) >= PAGE else 0}
    return _cached((owner, "list", folder_id, query, start), 30, go)


class _Text(HTMLParser):
    _SKIP = {"script", "style", "head", "title", "noscript"}
    _BREAK = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def to_text(markup):
    """Mail HTML -> plain text. Scripts, styles and every tag are dropped, so nothing from a mail can run in the page."""
    p = _Text()
    try:
        p.feed(markup or "")
        p.close()
    except Exception:  # noqa: BLE001 - broken markup: fall back to removing tags
        return re.sub(r"<[^>]*>", " ", markup or "")[:MAX_TEXT]
    text = "".join(p.out).replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def message(owner, folder_id, message_id):
    """The text of one message. Returns {id, folder, text, truncated}."""
    folder_id, message_id = str(folder_id or "").strip(), str(message_id or "").strip()
    if not _ID.match(folder_id) or not _ID.match(message_id):
        raise MailError("That message is not valid.", 400, "bad_request")

    def go():
        j = _call(owner, "GET", f"/api/accounts/{_account_id(owner)}/folders/{folder_id}/messages/{message_id}/content")
        text = to_text((j.get("data") or {}).get("content") or "")
        return {"id": message_id, "folder": folder_id, "text": text[:MAX_TEXT], "truncated": len(text) > MAX_TEXT}
    return _cached((owner, "msg", folder_id, message_id), 300, go)


# ---------- sending: draft, then send with the confirmation ----------
_EMAIL = re.compile(r"^[^@\s,;:<>\"'()\[\]\\]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}$")


def _addresses(value, label):
    raw = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))
    out = []
    for a in raw:
        a = str(a).strip()
        if not a:
            continue
        if not _EMAIL.match(a):
            raise MailError(f"“{a[:60]}” is not a valid e-mail address ({label}).", 400, "bad_address")
        if a.lower() not in [x.lower() for x in out]:
            out.append(a)
    return out


def _payload(owner, to, cc, subject, body):
    row = _row(owner)
    if not row:
        raise MailError("Zoho Mail is not connected.", 409, "not_connected")
    to, cc = _addresses(to, "To"), _addresses(cc, "Cc")
    if not to:
        raise MailError("Add at least one recipient in To.", 400, "no_recipient")
    if len(to) + len(cc) > MAX_RECIPIENTS:
        raise MailError(f"At most {MAX_RECIPIENTS} recipients.", 400, "too_many")
    subject, body = str(subject or ""), str(body or "")
    if "\r" in subject or "\n" in subject:
        raise MailError("The subject must be one line.", 400, "bad_subject")
    if len(subject) > MAX_SUBJECT:
        raise MailError(f"The subject is too long (limit {MAX_SUBJECT} characters).", 400, "bad_subject")
    if not subject.strip() and not body.strip():
        raise MailError("Write a subject or a message first.", 400, "empty")
    if len(body) > MAX_BODY:
        raise MailError(f"The message is too long (limit {MAX_BODY} characters).", 400, "too_long")
    return {"from": row.get("email") or "", "to": to, "cc": cc, "subject": subject, "body": body}


def _digest(p):
    return hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()


def draft(owner, to, cc, subject, body):
    """Check a mail and return exactly what would be sent plus a one-time confirmation. Nothing is sent."""
    p = _payload(owner, to, cc, subject, body)
    token = _vault._sign({"o": owner, "p": "mailsend", "h": _digest(p), "n": secrets.token_hex(8), "exp": time.time() + CONFIRM_TTL})
    return {"confirm_token": token, "preview": p, "expires_in": CONFIRM_TTL}


def send(owner, confirm_token, to, cc, subject, body):
    """Send a mail that was reviewed. The confirmation must belong to this account and to exactly this text, and works once."""
    p = _payload(owner, to, cc, subject, body)
    data = _vault._unsign(confirm_token or "")
    if not data or data.get("p") != "mailsend" or data.get("o") != owner:
        raise MailError("This confirmation is not valid or has expired. Review the mail again.", 400, "bad_confirmation")
    if data.get("h") != _digest(p):
        raise MailError("The mail was changed after it was reviewed. Review it again.", 400, "changed")
    now = time.time()
    with _lock:
        for k in [k for k, t in _used.items() if now - t > CONFIRM_TTL * 2]:
            _used.pop(k, None)
        if data.get("n") in _used:
            raise MailError("This mail was already sent.", 409, "already_sent")
        recent = [t for t in _sent.get(owner, []) if now - t < 3600]
        if len(recent) >= SENDS_PER_HOUR:
            raise MailError(f"Limit reached: at most {SENDS_PER_HOUR} mails an hour from here.", 429, "rate_limited")
        _used[data["n"]] = now  # spent before the attempt, so a retry can never send twice
        _sent[owner] = recent + [now]
    body = {"fromAddress": p["from"], "toAddress": ",".join(p["to"]), "subject": p["subject"], "content": p["body"], "mailFormat": "plaintext"}
    if p["cc"]:
        body["ccAddress"] = ",".join(p["cc"])
    try:
        _call(owner, "POST", f"/api/accounts/{_account_id(owner)}/messages", json=body)
    except MailError:
        with _lock:
            _sent[owner] = [t for t in _sent.get(owner, []) if t != now]
        raise
    _forget_cache_only(owner)
    return {"sent": True, "to": p["to"], "cc": p["cc"], "subject": p["subject"]}
