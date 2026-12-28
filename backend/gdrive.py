"""Google Drive connector: a signed-in account links its Google Drive (read-only) and imports videos from it.

How it works, in plain words:
  * The user presses Connect. We send the browser to Google's approval page; Google sends it back to /api/drive/callback with a
    one-time code. We swap the code for tokens (server to Google, using the client secret that only lives in backend/.env).
  * Only READ access to Drive is asked for (scope drive.readonly). Nothing in the user's Drive is ever changed.
  * The long-lived "refresh token" is stored ENCRYPTED (Fernet) in the same database as the chats (table drive_tokens, one row per account).
    The short-lived access token (about an hour) is renewed automatically when it runs out.
  * The "state" value that travels through Google is signed, so a callback cannot be forged or attached to someone else's account.
  * A video is downloaded in a background thread, streamed to disk in pieces (never held in memory), and resumed with a Range request
    if the connection breaks. Progress is kept in memory; the page asks for it every second.
Settings (backend/.env): GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REDIRECT_URI (default http://localhost:8000/api/drive/callback),
FRONTEND_URL (where to send the browser afterwards, default http://localhost:5173/), DRIVE_TOKEN_KEY (secret used to encrypt tokens;
generated into backend/.drive_key when missing, set it explicitly on a server)."""
import base64
import hashlib
import glob
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
import uuid

import requests
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

import db

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
FILES_URL = "https://www.googleapis.com/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.readonly openid email"
TIMEOUT = 20
RETRY_PAUSE = 1.0  # seconds before the first retry of a busy / failing Google call (doubles each time)
RETRIES = 2
PART_KEEP_SEC = 3 * 24 * 3600  # an interrupted download is kept this long so it can continue
log = logging.getLogger("mccia.drive")
STATE_TTL = 15 * 60
CHUNK = 8 * 1024 * 1024
MAX_PARALLEL_IMPORTS = 2
_AUDIO_EXT = {"audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/mp4": ".m4a",
              "audio/x-m4a": ".m4a", "audio/m4a": ".m4a", "audio/aac": ".aac", "audio/ogg": ".ogg", "audio/opus": ".opus", "audio/flac": ".flac",
              "audio/x-flac": ".flac", "audio/x-ms-wma": ".wma"}
_KNOWN_EXT = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma", ".mp4", ".mkv", ".mov", ".avi", ".webm")


def media_name(name, mime):
    """Drive names a voice recording without an extension sometimes; the file type tells which one to give it."""
    if str(name).lower().endswith(_KNOWN_EXT):
        return name
    return name + _AUDIO_EXT.get(str(mime).lower(), "")

_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".drive_key")
_lock = threading.RLock()
_imports = {}  # import_id -> progress dict (see start_import)
_cache = {}  # (owner, query, page) -> (time, result): a short cache so typing in the search box feels instant
_ready = {}
_tok = {}  # owner -> (valid until, access token): the token row lives in a remote database, so it is not read for every call
_roots_memo = {}  # owner -> (time, roots): same reason, kept 20 seconds and dropped whenever the places change


class DriveError(Exception):
    def __init__(self, message, status=400, code="drive_error"):
        super().__init__(message)
        self.status, self.code = status, code


def settings():
    cid = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    secret = (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    return {
        "client_id": cid, "client_secret": secret, "configured": bool(cid and secret),
        "redirect": (os.getenv("GOOGLE_REDIRECT_URI") or "http://localhost:8000/api/drive/callback").strip(),
        "frontend": (os.getenv("FRONTEND_URL") or "http://localhost:5173/").strip(),
    }


def _secret_bytes():
    """The secret used for encryption and for signing 'state'. From DRIVE_TOKEN_KEY, else a random one kept in backend/.drive_key."""
    env = (os.getenv("DRIVE_TOKEN_KEY") or "").strip()
    if env:
        return env.encode("utf-8")
    with _lock:
        if not os.path.exists(_KEY_FILE):
            with open(_KEY_FILE, "w", encoding="utf-8") as f:
                f.write(secrets.token_urlsafe(48))
        with open(_KEY_FILE, "r", encoding="utf-8") as f:
            return f.read().strip().encode("utf-8")


def _fernet_for(secret):
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"drive-tokens:" + secret).digest()))


def _old_secrets():
    """Earlier keys (DRIVE_TOKEN_KEY_OLD, comma separated). Tokens saved with them can still be read; new ones use the current key."""
    return [x.strip().encode("utf-8") for x in (os.getenv("DRIVE_TOKEN_KEY_OLD") or "").split(",") if x.strip()]


def _fernet():
    return MultiFernet([_fernet_for(_secret_bytes())] + [_fernet_for(k) for k in _old_secrets()])


def _enc(text):
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def _dec(text):
    try:
        return _fernet().decrypt(text.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def reencrypt_all():
    """After changing DRIVE_TOKEN_KEY (old key moved to DRIVE_TOKEN_KEY_OLD): re-save every stored token with the new key. Returns how many rows."""
    init()
    n = 0
    for row in db.query("SELECT owner, refresh_enc, access_enc FROM drive_tokens"):
        try:
            ref = _fernet().rotate(row["refresh_enc"].encode("ascii")).decode("ascii")
            acc = _fernet().rotate(row["access_enc"].encode("ascii")).decode("ascii") if row["access_enc"] else row["access_enc"]
        except (InvalidToken, ValueError):
            continue
        db.execute("UPDATE drive_tokens SET refresh_enc=?, access_enc=? WHERE owner=?", (ref, acc, row["owner"]))
        n += 1
    return n


def production_problems():
    """Settings that would break or weaken a hosted site. Empty list = fine. Only checked when APP_ENV=production."""
    if (os.getenv("APP_ENV") or "").strip().lower() != "production":
        return []
    s, out = settings(), []
    if not s["configured"]:
        out.append("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set: the Drive connector is off.")
    for name, val in (("GOOGLE_REDIRECT_URI", s["redirect"]), ("FRONTEND_URL", s["frontend"])):
        if not val.startswith("https://"):
            out.append(f"{name} must be an https:// address on a hosted site (now: {val}).")
    key = (os.getenv("DRIVE_TOKEN_KEY") or "").strip()
    if not key:
        out.append("DRIVE_TOKEN_KEY is not set: tokens would be encrypted with a key file on this server's disk, which is lost when the server is rebuilt.")
    elif len(key) < 32:
        out.append("DRIVE_TOKEN_KEY is short: use at least 32 random characters.")
    if not (os.getenv("GOOGLE_API_KEY") or "").strip():
        out.append("GOOGLE_API_KEY is not set: Google's own file window (Picker) is off; the built-in browser still works.")
    return out


def init():
    if _ready.get(db.url() or db.sqlite_path()):
        return
    db.init()
    db.execute("CREATE TABLE IF NOT EXISTS drive_tokens (owner TEXT PRIMARY KEY, refresh_enc TEXT NOT NULL, access_enc TEXT, expires_at REAL, email TEXT, updated REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS drive_roots (owner TEXT NOT NULL, folder_id TEXT NOT NULL, name TEXT, added REAL, PRIMARY KEY (owner, folder_id))")
    _ready[db.url() or db.sqlite_path()] = True


# ---------- signed state ----------
def _sign(payload):
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(_secret_bytes(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return body + "." + sig


def _unsign(state):
    try:
        body, sig = state.rsplit(".", 1)
        good = hmac.new(_secret_bytes(), body.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return data if data.get("exp", 0) > time.time() else None
    except Exception:  # noqa: BLE001 - any malformed value is simply "not valid"
        return None


# ---------- connect / callback / disconnect ----------
def connect_url(owner):
    s = settings()
    if not s["configured"]:
        raise DriveError("Google Drive is not set up on this server yet. The administrator must add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to backend/.env.",
                         503, "drive_not_configured")
    state = _sign({"o": owner, "n": secrets.token_hex(8), "exp": time.time() + STATE_TTL})
    q = {"client_id": s["client_id"], "redirect_uri": s["redirect"], "response_type": "code", "scope": SCOPE, "access_type": "offline",
         "prompt": "consent", "include_granted_scopes": "true", "state": state}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def _save(owner, refresh, access, expires_in, email):
    init()
    enc_refresh = _enc(refresh)
    if db.query("SELECT owner FROM drive_tokens WHERE owner=?", (owner,)):
        db.execute("UPDATE drive_tokens SET refresh_enc=?, access_enc=?, expires_at=?, email=?, updated=? WHERE owner=?",
                   (enc_refresh, _enc(access), time.time() + expires_in - 60, email, time.time(), owner))
    else:
        db.execute("INSERT INTO drive_tokens (owner, refresh_enc, access_enc, expires_at, email, updated) VALUES (?,?,?,?,?,?)",
                   (owner, enc_refresh, _enc(access), time.time() + expires_in - 60, email, time.time()))
    with _lock:
        _tok[owner] = (time.time() + expires_in - 60, access)
        _row_memo.pop(owner, None)


def finish_connect(code, state):
    """Called by Google's redirect. Returns the owner that was linked. Raises DriveError when anything is wrong."""
    data = _unsign(state or "")
    if not data or not data.get("o"):
        raise DriveError("This sign-in link is not valid or has expired. Please press Connect again.", 400, "bad_state")
    s = settings()
    r = requests.post(TOKEN_URL, data={"code": code, "client_id": s["client_id"], "client_secret": s["client_secret"], "redirect_uri": s["redirect"],
                                       "grant_type": "authorization_code"}, timeout=TIMEOUT)
    j = r.json() if r.content else {}
    if r.status_code != 200 or not j.get("access_token"):
        raise DriveError("Google did not accept the sign-in (" + str(j.get("error_description") or j.get("error") or r.status_code) + "). Please try again.", 400, "google_rejected")
    refresh = j.get("refresh_token")
    if not refresh:  # Google only sends it on first consent; reuse the one we already have if any
        old = _row(data["o"])
        refresh = _dec(old["refresh_enc"]) if old else ""
    if not refresh:
        raise DriveError("Google did not grant offline access. Remove the app in your Google account permissions and connect again.", 400, "no_refresh")
    email = ""
    try:
        u = requests.get(USERINFO_URL, headers={"Authorization": "Bearer " + j["access_token"]}, timeout=TIMEOUT).json()
        email = u.get("email") or ""
    except Exception:  # noqa: BLE001 - the e-mail is only a label
        pass
    _save(data["o"], refresh, j["access_token"], int(j.get("expires_in") or 3600), email)
    with _lock:
        for k in [k for k in _cache if k[0] == data["o"]]:
            _cache.pop(k, None)
    return data["o"]


_row_memo = {}  # owner -> (time, row or None): the connection row, kept briefly (the database is far away, about 0.7 s a call)
ROW_SEC = 20


def _row(owner):
    init()
    ttl = 0 if os.getenv("MCCIA_TESTING") == "1" else ROW_SEC  # tests change the database directly
    if ttl:
        with _lock:
            hit = _row_memo.get(owner)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    rows = db.query("SELECT * FROM drive_tokens WHERE owner=?", (owner,))
    row = rows[0] if rows else None
    if ttl:
        with _lock:
            _row_memo[owner] = (time.time(), row)
    return row


def status(owner):
    s = settings()
    row = _row(owner) if owner else None
    return {"configured": s["configured"], "connected": bool(row), "email": (row or {}).get("email") or ""}


def disconnect(owner):
    row = _row(owner)
    if row:
        try:  # best effort: tell Google to forget the grant
            requests.post(REVOKE_URL, data={"token": _dec(row["refresh_enc"])}, timeout=TIMEOUT)
        except Exception:  # noqa: BLE001
            pass
        db.execute("DELETE FROM drive_tokens WHERE owner=?", (owner,))
    db.execute("DELETE FROM drive_roots WHERE owner=?", (owner,))
    _forget(owner)


def _access_token(owner):
    with _lock:
        hit = _tok.get(owner)
    if hit and hit[0] > time.time():
        return hit[1]
    row = _row(owner)
    if not row:
        raise DriveError("Google Drive is not connected.", 409, "not_connected")
    if row["access_enc"] and (row["expires_at"] or 0) > time.time():
        tok = _dec(row["access_enc"])
        if tok:
            with _lock:
                _tok[owner] = (float(row["expires_at"]), tok)
            return tok
    s = settings()
    refresh = _dec(row["refresh_enc"])
    if not refresh:
        log.error("drive token for %s cannot be decrypted (DRIVE_TOKEN_KEY changed?)", owner)
        raise DriveError("The saved Google Drive connection cannot be read. Please connect again.", 409, "reconnect_needed")
    r, j = None, {}
    for attempt in range(RETRIES + 1):  # a network hiccup or a Google 5xx must not look like "access removed"
        try:
            r = requests.post(TOKEN_URL, data={"client_id": s["client_id"], "client_secret": s["client_secret"], "refresh_token": refresh, "grant_type": "refresh_token"}, timeout=TIMEOUT)
            j = r.json() if r.content else {}
        except (requests.RequestException, ValueError):
            r, j = None, {}
        if r is not None and r.status_code < 500 and r.status_code != 429:
            break
        if attempt < RETRIES:
            time.sleep(RETRY_PAUSE * (2 ** attempt))
    if r is None or r.status_code != 200 or not j.get("access_token"):
        err = j.get("error") if isinstance(j, dict) else ""
        if err == "invalid_grant":  # removed in the Google account, unused for 6 months, test-mode expiry, admin policy... the saved places are kept
            log.warning("drive refresh for %s: invalid_grant (user must reconnect)", owner)
            db.execute("DELETE FROM drive_tokens WHERE owner=?", (owner,))
            _forget(owner)
            raise DriveError("Google Drive access has ended. Please connect again.", 409, "reconnect_needed")
        if err in ("invalid_client", "unauthorized_client"):  # the SERVER's Google settings are wrong (for example the secret was rotated); the user's grant is fine
            log.error("drive refresh for %s: %s - check GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET", owner, err)
            raise DriveError("Google Drive is not available right now (server setting). The administrator has been notified in the log.", 503, "server_misconfigured")
        log.warning("drive refresh for %s failed: %s", owner, (r.status_code if r is not None else "network"))
        raise DriveError("Could not renew the Google Drive access. Please try again in a moment.", 502, "google_unreachable")
    _save(owner, refresh, j["access_token"], int(j.get("expires_in") or 3600), row.get("email") or "")
    with _lock:
        _tok[owner] = (time.time() + int(j.get("expires_in") or 3600) - 60, j["access_token"])
    return j["access_token"]


def _get(owner, url, **kw):
    """GET with the owner's token. Renews the token once if Google says it is stale; waits and retries a couple of times when Google is
    busy (429) or failing (5xx), so a short hiccup never reaches the user."""
    extra = kw.pop("headers", {})
    timeout = kw.pop("timeout", TIMEOUT)
    renewed, busy = False, 0
    while True:
        r = requests.get(url, headers={"Authorization": "Bearer " + _access_token(owner), **extra}, timeout=timeout, **kw)
        stale = r.status_code == 401 and not renewed
        wait = r.status_code in (429, 500, 502, 503, 504) and busy < RETRIES
        if not (stale or wait):
            return r
        try:
            r.close()  # free the connection (matters for streamed downloads)
        except Exception:  # noqa: BLE001
            pass
        if stale:
            renewed = True
            with _lock:
                _tok.pop(owner, None)
                _row_memo.pop(owner, None)
            db.execute("UPDATE drive_tokens SET expires_at=0 WHERE owner=?", (owner,))
        else:
            time.sleep(RETRY_PAUSE * (2 ** busy))
            busy += 1


# ---------- roots: the places the user allows ----------
# A "root" is a Drive folder the user chose ("root" = the whole My Drive). Nothing outside the roots is listed or imported,
# even if the user picks it in Google's own file window: every file is checked against the roots on the server.
MAX_ROOTS = 20
MAX_FOLDERS = 300  # folders scanned under the roots when listing
MAX_PARENTS = 2000  # remembered parent chains
_folder_cache = {}  # owner -> (time, [folder ids]) : the folder tree under the roots, rescanned at most once a minute
_parents = {}  # file id -> (time, [parent ids]) : remembered while walking up from a file to its roots
_real_root = {}  # owner -> id of their My Drive
_ok_folders = {}  # owner -> {folder id: time}: folders already seen listed inside the allowed places (so opening them needs no new check)
OK_SEC = 600


def _known_ok(owner, folder_id):
    with _lock:
        t = (_ok_folders.get(owner) or {}).get(folder_id)
    return bool(t and time.time() - t < OK_SEC)


def _remember_ok(owner, ids):
    with _lock:
        d = _ok_folders.setdefault(owner, {})
        if len(d) > 2000:
            d.clear()
        now = time.time()
        for i in ids:
            d[i] = now


def _forget(owner):
    with _lock:
        for k in [k for k in _cache if k[0] == owner]:
            _cache.pop(k, None)
        _parents.clear()
        _tok.pop(owner, None)
        _roots_memo.pop(owner, None)
        _row_memo.pop(owner, None)
        _ok_folders.pop(owner, None)
        _folder_cache.pop(owner, None)
        _real_root.pop(owner, None)


def _my_drive_id(owner):
    if owner not in _real_root:
        r = _get(owner, FILES_URL + "/root", params={"fields": "id"})
        if r.status_code != 200:
            raise DriveError("Google Drive could not be reached (" + str(r.status_code) + ").", 502, "google_unreachable")
        _real_root[owner] = r.json().get("id") or "root"
    return _real_root[owner]


def roots(owner):
    init()
    with _lock:
        hit = _roots_memo.get(owner)
    if hit and time.time() - hit[0] < 20:
        return list(hit[1])
    out = [{"id": r["folder_id"], "name": r["name"] or r["folder_id"]} for r in
           db.query("SELECT folder_id, name FROM drive_roots WHERE owner=? ORDER BY added", (owner,))]
    with _lock:
        _roots_memo[owner] = (time.time(), out)
    return list(out)


def add_root(owner, folder_id, name=""):
    """Allow a folder (or "root" = all of My Drive). The folder is looked up in Google first, so only real folders can be added."""
    init()
    folder_id = str(folder_id or "").strip()
    if not folder_id or len(folder_id) > 200:
        raise DriveError("Choose a folder to allow.", 400, "bad_request")
    if len(roots(owner)) >= MAX_ROOTS:
        raise DriveError(f"You can allow at most {MAX_ROOTS} places.", 400, "too_many_roots")
    if folder_id == "root":
        folder_id, name = _my_drive_id(owner), "My Drive (everything)"
    else:
        r = _get(owner, FILES_URL + "/" + urllib.parse.quote(folder_id, safe=""), params={"fields": "id,name,mimeType", "supportsAllDrives": "true"})
        if r.status_code == 404:
            raise DriveError("That folder was not found in your Google Drive.", 404, "not_found")
        if r.status_code != 200:
            raise DriveError("Google Drive could not open that folder (" + str(r.status_code) + ").", 502, "google_unreachable")
        j = r.json()
        if j.get("mimeType") != "application/vnd.google-apps.folder":
            raise DriveError("Only folders can be allowed, not single files.", 400, "not_folder")
        folder_id, name = j["id"], j.get("name") or folder_id
    if not db.query("SELECT 1 AS x FROM drive_roots WHERE owner=? AND folder_id=?", (owner, folder_id)):
        db.execute("INSERT INTO drive_roots (owner, folder_id, name, added) VALUES (?,?,?,?)", (owner, folder_id, name, time.time()))
    _forget(owner)
    return roots(owner)


def remove_root(owner, folder_id):
    init()
    db.execute("DELETE FROM drive_roots WHERE owner=? AND folder_id=?", (owner, folder_id))
    _forget(owner)
    return roots(owner)


def _need_roots(owner):
    with _lock:
        live = (_tok.get(owner) or (0,))[0] > time.time()
    if not live and not _row(owner):
        raise DriveError("Google Drive is not connected.", 409, "not_connected")
    rs = roots(owner)
    if not rs:
        raise DriveError("Choose the places in your Drive that this app may use first (Allowed places).", 403, "no_roots")
    return rs


def list_folders(owner, parent="root"):
    """Sub-folders of one folder, for the 'add an allowed place' chooser. Returns {parent, folders:[{id,name}]}."""
    parent = (parent or "root").replace("'", "").replace("\\", "")[:200]
    q = "mimeType = 'application/vnd.google-apps.folder' and trashed = false and '" + parent + "' in parents"
    r = _get(owner, FILES_URL, params={"q": q, "pageSize": 100, "orderBy": "name", "fields": "files(id,name)",
                                       "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
    if r.status_code != 200:
        raise DriveError("Google Drive could not list your folders (" + str(r.status_code) + ").", 502, "google_unreachable")
    return {"parent": parent, "folders": [{"id": f["id"], "name": f.get("name", "")} for f in r.json().get("files", [])]}


def _parents_of(owner, file_id):
    with _lock:
        hit = _parents.get(file_id)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
    r = _get(owner, FILES_URL + "/" + urllib.parse.quote(file_id, safe=""), params={"fields": "id,parents", "supportsAllDrives": "true"})
    if r.status_code != 200:
        return []
    par = r.json().get("parents") or []
    with _lock:
        if len(_parents) >= MAX_PARENTS:  # a long session must not grow this without limit
            _parents.clear()
        _parents[file_id] = (time.time(), par)
    return par


def in_roots(owner, file_id, parents=None, rs=None):
    """True when the file sits inside (at any depth) one of the allowed folders. Walks up the folder chain, at most 25 levels."""
    rs = rs or _need_roots(owner)
    allowed = {r["id"] for r in rs}
    seen, frontier = set(), list(parents if parents is not None else _parents_of(owner, file_id))
    for _ in range(25):
        nxt = []
        for p in frontier:
            if p in allowed or _known_ok(owner, p):
                return True
            if p not in seen:
                seen.add(p)
                nxt += _parents_of(owner, p)
        if not nxt:
            return False
        frontier = nxt
    return False


def _folders_under(owner, rs):
    """Ids of the allowed folders and every folder below them (breadth first, capped). The scan is many web calls,
    so the result is kept for a minute per account (it is dropped when the allowed places change)."""
    with _lock:
        hit = _folder_cache.get(owner)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
    ids, seen, frontier = [r["id"] for r in rs], {r["id"] for r in rs}, [r["id"] for r in rs]
    while frontier and len(ids) < MAX_FOLDERS:
        batch, frontier = frontier[:20], frontier[20:]
        q = "mimeType = 'application/vnd.google-apps.folder' and trashed = false and (" + " or ".join(f"'{b}' in parents" for b in batch) + ")"
        r = _get(owner, FILES_URL, params={"q": q, "pageSize": 100, "fields": "files(id)", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
        if r.status_code != 200:
            break
        for f in r.json().get("files", []):
            if f["id"] not in seen:
                seen.add(f["id"])
                ids.append(f["id"])
                frontier.append(f["id"])
    ids = ids[:MAX_FOLDERS]
    with _lock:
        _folder_cache[owner] = (time.time(), ids)
    return ids


# ---------- browsing ----------
def list_videos(owner, query="", page_token=""):
    """Video and audio (voice recording) files inside the allowed places, newest first. Returns {files:[{id,name,size,mime,modified}], next}."""
    rs = _need_roots(owner)
    key = (owner, query.strip().lower(), page_token)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
    q = "(mimeType contains 'video/' or mimeType contains 'audio/') and trashed = false"
    if query.strip():
        q += " and name contains '" + query.strip().replace("\\", "\\\\").replace("'", "\\'")[:80] + "'"
    if any(r["id"] == _my_drive_id(owner) for r in rs):
        q += " and 'me' in owners"  # the whole My Drive is allowed: everything the user owns (not what others shared with them)
    else:
        ids = _folders_under(owner, rs)
        q += " and (" + " or ".join(f"'{i}' in parents" for i in ids[:150]) + ")"
    params = {"q": q, "pageSize": 30, "orderBy": "modifiedTime desc", "fields": "nextPageToken,files(id,name,size,mimeType,modifiedTime)",
              "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
    if page_token:
        params["pageToken"] = page_token
    r = _get(owner, FILES_URL, params=params)
    if r.status_code != 200:
        raise DriveError("Google Drive could not list your files (" + str(r.status_code) + ").", 502, "google_unreachable")
    j = r.json()
    out = {"files": [{"id": f["id"], "name": f.get("name", ""), "size": int(f.get("size") or 0), "mime": f.get("mimeType", ""), "modified": f.get("modifiedTime", "")}
                     for f in j.get("files", [])], "next": j.get("nextPageToken") or ""}
    with _lock:
        _cache[key] = (time.time(), out)
        if len(_cache) > 200:
            _cache.pop(next(iter(_cache)))
    return out


def file_info(owner, file_id):
    """The file's name, size and type. Refuses anything that is not a video or audio file, or is outside the allowed places."""
    rs = _need_roots(owner)
    r = _get(owner, FILES_URL + "/" + urllib.parse.quote(file_id, safe=""), params={"fields": "id,name,size,mimeType,parents", "supportsAllDrives": "true"})
    if r.status_code == 404:
        raise DriveError("That file was not found in your Google Drive.", 404, "not_found")
    if r.status_code != 200:
        raise DriveError("Google Drive could not open that file (" + str(r.status_code) + ").", 502, "google_unreachable")
    j = r.json()
    if not str(j.get("mimeType", "")).startswith(("video/", "audio/")):
        raise DriveError("That file is not a video or an audio recording.", 400, "not_video")
    if not in_roots(owner, j["id"], j.get("parents") or [], rs):
        raise DriveError("That file is outside the places you allowed. Add its folder under Allowed places first.", 403, "outside_roots")
    return {"id": j["id"], "name": j.get("name") or j["id"], "size": int(j.get("size") or 0), "mime": j["mimeType"]}


def list_children(owner, parent="", page_token=""):
    """The mini-drive: what is inside one folder (sub-folders first, then video and audio files). With no parent it is the list of
    allowed places themselves (no web call). A folder outside the allowed places is refused. Returns {parent, folders, files, next}."""
    rs = _need_roots(owner)
    parent = (parent or "").replace("'", "").replace("\\", "")[:200]
    if not parent:
        return {"parent": "", "folders": [{"id": r["id"], "name": r["name"]} for r in rs], "files": [], "next": ""}
    if parent not in {r["id"] for r in rs} and not _known_ok(owner, parent) and not in_roots(owner, parent, None, rs):
        raise DriveError("That folder is outside the places you allowed.", 403, "outside_roots")
    key = (owner, "ls:" + parent, page_token)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
    q = (f"'{parent}' in parents and trashed = false and (mimeType = 'application/vnd.google-apps.folder' or "
         "mimeType contains 'video/' or mimeType contains 'audio/')")
    params = {"q": q, "pageSize": 100, "orderBy": "folder,name", "fields": "nextPageToken,files(id,name,size,mimeType,modifiedTime)",
              "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
    if page_token:
        params["pageToken"] = page_token
    r = _get(owner, FILES_URL, params=params)
    if r.status_code != 200:
        raise DriveError("Google Drive could not open that folder (" + str(r.status_code) + ").", 502, "google_unreachable")
    j = r.json()
    items = j.get("files", [])
    isdir = lambda f: f.get("mimeType") == "application/vnd.google-apps.folder"  # noqa: E731
    out = {"parent": parent, "folders": [{"id": f["id"], "name": f.get("name", "")} for f in items if isdir(f)],
           "files": [{"id": f["id"], "name": f.get("name", ""), "size": int(f.get("size") or 0), "mime": f.get("mimeType", ""), "modified": f.get("modifiedTime", "")}
                     for f in items if not isdir(f)], "next": j.get("nextPageToken") or ""}
    _remember_ok(owner, [parent] + [f["id"] for f in out["folders"]])
    with _lock:
        _cache[key] = (time.time(), out)
        if len(_cache) > 200:
            _cache.pop(next(iter(_cache)))
    return out


def overview(owner):
    """Everything the mini-drive needs to open, in ONE call: set up?, connected?, e-mail, allowed places, is Google's own window available."""
    st = status(owner)
    st["roots"] = roots(owner) if st["connected"] else []
    st["picker"] = bool((os.getenv("GOOGLE_API_KEY") or "").strip())
    return st


def picker_config(owner):
    """What the browser needs to open Google's own file window (Google Picker). The token is the user's own read-only token."""
    s = settings()
    key = (os.getenv("GOOGLE_API_KEY") or "").strip()
    if not key:
        return {"available": False, "roots": roots(owner)}
    return {"available": True, "api_key": key, "app_id": s["client_id"].split("-")[0], "token": _access_token(owner), "roots": roots(owner)}


# ---------- importing ----------
def _download(owner, file_id, dest, size, state):
    """Stream the file into dest; resume with Range after a broken connection (up to 6 tries in a row without progress)."""
    got = os.path.getsize(dest) if os.path.exists(dest) else 0
    if size and got > size:  # a leftover from a different version of the file: start clean
        os.remove(dest)
        got = 0
    state["received"] = got
    fails = 0
    while True:
        if state["cancel"]:
            raise DriveError("Cancelled.", 499, "cancelled")
        if size and got >= size:
            return
        try:
            hdr = {"Range": f"bytes={got}-"} if got else {}
            with _get(owner, FILES_URL + "/" + urllib.parse.quote(file_id, safe=""), params={"alt": "media", "supportsAllDrives": "true"},
                      headers=hdr, stream=True, timeout=60) as r:
                if r.status_code == 416:
                    return
                if r.status_code not in (200, 206):
                    raise DriveError("Google Drive refused the download (" + str(r.status_code) + ").", 502, "google_unreachable")
                if r.status_code == 200 and got:  # server ignored Range: start over
                    got = 0
                with open(dest, "ab" if got else "wb") as f:
                    for piece in r.iter_content(CHUNK):
                        if state["cancel"]:
                            raise DriveError("Cancelled.", 499, "cancelled")
                        if piece:
                            f.write(piece)
                            got += len(piece)
                            state["received"] = got
                            fails = 0
            if not size or got >= size:
                return
        except DriveError:
            raise
        except (requests.RequestException, OSError):
            fails += 1
            if fails > 6:
                raise DriveError("The connection to Google Drive kept breaking. Please try again.", 502, "download_failed")
            time.sleep(min(2 * fails, 10))
            got = os.path.getsize(dest) if os.path.exists(dest) else 0


def start_import(owner, file_id, dest_dir, finish, check=None):
    """Begin importing in a background thread. finish(path, filename) must register the file and return its info dict.
    Returns the import id; poll import_state(id, owner)."""
    with _lock:
        running = [s for s in _imports.values() if s["owner"] == owner and s["state"] in ("starting", "downloading")]
        if len(running) >= MAX_PARALLEL_IMPORTS:
            raise DriveError("Two imports are already running. Please wait for one to finish.", 429, "busy")
        if any(s["file_id"] == file_id for s in running):
            raise DriveError("This file is already being imported.", 409, "busy")
    _clean_parts(dest_dir)
    info = file_info(owner, file_id)
    if check:
        check(info)  # may raise DriveError (for example not enough disk space)
    iid = uuid.uuid4().hex
    state = {"id": iid, "owner": owner, "state": "starting", "name": info["name"], "size": info["size"], "received": 0, "cancel": False,
             "result": None, "error": "", "code": "", "started": time.time(), "updated": time.time(), "file_id": file_id}
    with _lock:
        for k in [k for k, v in _imports.items() if time.time() - v["updated"] > 3600 and v["state"] not in ("starting", "downloading")]:
            _imports.pop(k, None)
        _imports[iid] = state

    def work():
        part = _part_path(dest_dir, owner, file_id)  # same name each time, so an interrupted import continues where it stopped
        try:
            os.makedirs(dest_dir, exist_ok=True)
            state["state"] = "downloading"
            _download(owner, file_id, part, info["size"], state)
            state["state"] = "finishing"
            state["result"] = finish(part, media_name(info["name"], info.get("mime", "")))
            state["state"] = "done"
        except DriveError as e:
            if e.code in ("not_connected", "reconnect_needed"):  # the connection ended mid-way: keep the downloaded part, continue after reconnecting
                state["state"], state["error"], state["code"] = "paused", "Google Drive was disconnected. Connect again, then press Import to continue.", e.code
            else:
                state["state"], state["error"], state["code"] = ("cancelled" if e.code == "cancelled" else "failed"), str(e), e.code
        except Exception as e:  # noqa: BLE001
            state["state"], state["error"], state["code"] = "failed", "The import failed: " + str(e), "import_failed"
        finally:
            state["updated"] = time.time()
            if state["state"] not in ("done", "paused") and os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass

    threading.Thread(target=work, daemon=True, name="drive-import-" + iid[:6]).start()
    return iid, info


def _part_path(dest_dir, owner, file_id):
    return os.path.join(dest_dir, "drive-" + hashlib.sha1((owner + "|" + file_id).encode("utf-8")).hexdigest()[:20] + ".part")


def _clean_parts(dest_dir):
    """Delete interrupted downloads that nobody continued within PART_KEEP_SEC (they can be many GB)."""
    try:
        for f in glob.glob(os.path.join(dest_dir, "drive-*.part")):
            if time.time() - os.path.getmtime(f) > PART_KEEP_SEC:
                os.remove(f)
    except OSError:
        pass


def import_state(iid, owner):
    s = _imports.get(iid)
    if not s or s["owner"] != owner:
        return None
    pct = int(100 * s["received"] / s["size"]) if s["size"] else 0
    return {"id": iid, "state": s["state"], "name": s["name"], "size": s["size"], "received": s["received"], "percent": min(pct, 100),
            "error": s["error"], "code": s["code"], "video": s["result"]}


def cancel_import(iid, owner):
    s = _imports.get(iid)
    if not s or s["owner"] != owner:
        return False
    s["cancel"] = True
    return True
