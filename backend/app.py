import os as _os

# numpy's math library reserves memory for every CPU thread it may use (about 450 MB per process on a 16-CPU PC, before any real work).
# Several Python processes run together (web server, workers, MCP servers), so the default is capped. Must be set before numpy loads.
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
import hashlib
import mimetypes
import proxy
import subprocess
import os
import json
import re
import shutil
import urllib.parse
import queue
import threading
import time
import traceback
import uuid
from datetime import datetime

import pandas as pd
from flask import Flask, Response, g, jsonify, redirect, request, send_file, stream_with_context
from flask_cors import CORS
from flasgger import Swagger

import vstore as store  # vector store: faiss files, or Postgres+pgvector when VECTOR_STORE=pg
import jobs
import asr
import diarize
import llm
import memory
import pipeline
import retrieval
import agent
import auth
import chats
import context_manager
import gdrive
import structured
import zmail
import reportdoc
import ytdl
import reportgen
import listing
import summarize

app = Flask(__name__, static_folder=None)
# CORS: the browser app (React dev server or the hosted site) may call this API. CORS_ORIGINS = comma-separated list
# of allowed sites (or *). Default: the React dev/preview server on this computer, on any port.
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()] or [r"http://(localhost|127\.0\.0\.1)(:\d+)?"]
CORS(app, origins=_origins if _origins != ["*"] else "*", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
     allow_headers=["Content-Type", "Authorization", "X-Client-Id"], max_age=600)
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "102400"))  # 100 GB; 0 = no limit
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024 if MAX_UPLOAD_MB else None
app.config["SWAGGER"] = {"title": "MCCIA Video RAG API", "uiversion": 3}
Swagger(app, config={
    "headers": [],
    "specs": [{"endpoint": "apispec", "route": "/api/apispec.json", "rule_filter": lambda r: True, "model_filter": lambda t: True}],
    "static_url_path": "/flasgger_static",
    "swagger_ui": True,
    "specs_route": "/api/docs/",
})

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOADS_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "data"))  # where datasets are downloaded
LEGACY_VIDEOS_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "videos-folder"))  # the first test videos live here
VIDEOS_DIR = os.path.abspath(os.getenv("VIDEOS_DIR") or LEGACY_VIDEOS_DIR)  # where uploads are saved (set VIDEOS_DIR in .env, e.g. a big drive)
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma")  # voice recordings
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".webm") + AUDIO_EXTS  # everything the library accepts (audio-only files are processed like videos)
os.makedirs(VIDEOS_DIR, exist_ok=True)


def list_recent_downloads(limit=10):
    """The one place pandas is used: build a DataFrame of the downloaded
    files and return the most recently downloaded ones (listing only)."""
    rows = []
    for name in os.listdir(DOWNLOADS_DIR):
        path = os.path.join(DOWNLOADS_DIR, name)
        stat = os.stat(path)
        rows.append({
            "name": name,
            "type": "folder" if os.path.isdir(path) else "file",
            "size_mb": round(stat.st_size / (1024 * 1024), 2) if os.path.isfile(path) else None,
            "modified": datetime.fromtimestamp(stat.st_mtime),
        })

    df = pd.DataFrame(rows, columns=["name", "type", "size_mb", "modified"])
    if df.empty:  # nothing downloaded yet
        return []
    df = df.sort_values("modified", ascending=False).head(limit)
    df["modified"] = df["modified"].dt.strftime("%Y-%m-%d %H:%M:%S")
    return df.astype(object).where(df.notna(), None).to_dict(orient="records")


@app.errorhandler(413)
def too_big(_):
    return jsonify(error=f"File is too large (limit {MAX_UPLOAD_MB} MB)"), 413


@app.errorhandler(404)
def not_found(_):
    return jsonify(error="No such endpoint"), 404


@app.errorhandler(405)
def bad_method(_):
    return jsonify(error="Method not allowed for this endpoint"), 405


@app.errorhandler(500)
def server_error(_):
    return jsonify(error="Server error. See the backend log."), 500


@app.get("/api/health")
def health():
    """Check the server is up.
    ---
    responses:
      200:
        description: Server is running
    """
    return jsonify(status="ok", service="MCCIA Video RAG backend")


@app.get("/api/downloads")
def recent_downloads():
    """List the most recently downloaded files (built with pandas).
    ---
    parameters:
      - name: limit
        in: query
        type: integer
        default: 10
    responses:
      200:
        description: Recent downloads, newest first
    """
    limit = request.args.get("limit", default=10, type=int)
    return jsonify(downloads=list_recent_downloads(limit))


@app.post("/upload")
def upload():
    """Upload a video (any size that fits on the disk). It is saved into the videos folder and registered, so POST /api/videos/process can follow at once.
    Big files: send the raw file as the request body (Content-Type application/octet-stream) with ?filename=name.mp4. It is written to disk piece by piece (nothing is held in memory or copied to a temp folder). A normal multipart form with a field called "file" also works, for small files.
    ---
    consumes:
      - application/octet-stream
      - multipart/form-data
    parameters:
      - name: filename
        in: query
        type: string
        required: false
        description: "Name of the file (needed for the raw body way)"
      - name: file
        in: formData
        type: file
        required: false
    responses:
      200:
        description: Saved and registered; returns video_id (also as id)
      400:
        description: No file, not a video file, or the upload was cut off
      413:
        description: File larger than MAX_UPLOAD_MB
      507:
        description: Not enough free disk space in the videos folder
    """
    file = request.files.get("file")
    raw = file is None
    filename = request.args.get("filename", "") if raw else file.filename
    if not filename:
        return jsonify(error="No file provided"), 400
    name = re.sub(r"[^\w.\- ()\[\]]+", "_", os.path.basename(filename)).strip(" .") or "video"
    if not name.lower().endswith(VIDEO_EXTS):
        return jsonify(error="Not a video or audio file. Allowed: " + ", ".join(VIDEO_EXTS)), 400
    size = request.content_length
    if raw and not size:
        return jsonify(error="No file provided"), 400
    os.makedirs(VIDEOS_DIR, exist_ok=True)
    if size and shutil.disk_usage(VIDEOS_DIR).free < size + 2 * 1024 ** 3:  # keep 2 GB free for the rest of the system
        free_gb = shutil.disk_usage(VIDEOS_DIR).free / 1024 ** 3
        return jsonify(error=f"Not enough free disk space for this file ({size / 1024 ** 3:.1f} GB needed, {free_gb:.1f} GB free "
                             f"in {VIDEOS_DIR}). Free some space or set VIDEOS_DIR in backend/.env to a bigger drive."), 507
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(VIDEOS_DIR, name), 1
    while os.path.exists(path):  # never overwrite another video
        n += 1
        path = os.path.join(VIDEOS_DIR, f"{stem} ({n}){ext}")
    tmp = path + ".part"
    try:
        if raw:
            with open(tmp, "wb") as f:
                shutil.copyfileobj(request.stream, f, 8 * 1024 * 1024)
            if os.path.getsize(tmp) != size:
                return jsonify(error="The upload was cut off before the end. Please try again."), 400
        else:
            file.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    out = _register(os.path.basename(path))
    if out["already_registered"]:  # same video uploaded before: keep the first copy only
        os.remove(path)
        out["filename"] = os.path.basename(store.get_video(out["video_id"])["file_path"])
    return jsonify(id=out["video_id"], **out)


# ---------- resumable upload for very big files (the browser sends the file in pieces) ----------
UPLOAD_CHUNK_MB = 64
_UPLOADS = os.path.join(VIDEOS_DIR, ".uploads")


def _upload_paths(upload_id):
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id or ""):
        return None, None
    return os.path.join(_UPLOADS, upload_id + ".part"), os.path.join(_UPLOADS, upload_id + ".json")


def _upload_meta(upload_id):
    part, meta = _upload_paths(upload_id)
    if not meta or not os.path.exists(meta):
        return None, None, None
    with open(meta, encoding="utf-8") as f:
        return part, meta, json.load(f)


def _clean_name(filename):
    return re.sub(r"[^\w.\- ()\[\]]+", "_", os.path.basename(filename)).strip(" .") or "video"


@app.post("/upload/start")
def upload_start():
    """Begin a resumable upload of a very big file. Then PUT the pieces to /upload/{upload_id}?offset=N and call /upload/{upload_id}/finish.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required: [filename, size]
          properties:
            filename: {type: string}
            size: {type: integer, description: "Size of the whole file in bytes"}
    responses:
      200:
        description: upload_id, chunk_bytes (piece size to use) and received (0)
      400:
        description: Bad file name or size
      413:
        description: File larger than MAX_UPLOAD_MB
      507:
        description: Not enough free disk space
    """
    data = request.get_json(silent=True) or {}
    name = _clean_name(data.get("filename") or "")
    size = data.get("size")
    if not name.lower().endswith(VIDEO_EXTS):
        return jsonify(error="Not a video or audio file. Allowed: " + ", ".join(VIDEO_EXTS)), 400
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        return jsonify(error="size must be the file size in bytes"), 400
    if MAX_UPLOAD_MB and size > MAX_UPLOAD_MB * 1024 * 1024:
        return jsonify(error=f"File is too large (limit {MAX_UPLOAD_MB} MB)"), 413
    os.makedirs(_UPLOADS, exist_ok=True)
    for f in os.listdir(_UPLOADS):  # forget uploads nobody finished within a week
        p = os.path.join(_UPLOADS, f)
        if os.path.isfile(p) and time.time() - os.path.getmtime(p) > 7 * 86400:
            os.remove(p)
    free = shutil.disk_usage(VIDEOS_DIR).free
    if free < size + 2 * 1024 ** 3:
        return jsonify(error=f"Not enough free disk space for this file ({size / 1024 ** 3:.1f} GB needed, {free / 1024 ** 3:.1f} GB free "
                             f"in {VIDEOS_DIR}). Free some space or set VIDEOS_DIR in backend/.env to a bigger drive."), 507
    upload_id = uuid.uuid4().hex
    part, meta = _upload_paths(upload_id)
    open(part, "wb").close()
    with open(meta, "w", encoding="utf-8") as f:
        json.dump({"filename": name, "size": size}, f)
    return jsonify(upload_id=upload_id, chunk_bytes=UPLOAD_CHUNK_MB * 1024 * 1024, received=0, filename=name)


@app.get("/upload/<upload_id>")
def upload_state(upload_id):
    """How many bytes of a resumable upload the server already has (use it to continue after a broken connection).
    ---
    parameters:
      - {name: upload_id, in: path, type: string, required: true}
    responses:
      200:
        description: filename, size, received
      404:
        description: No such upload
    """
    part, _, meta = _upload_meta(upload_id)
    if not meta:
        return jsonify(error="No such upload"), 404
    return jsonify(upload_id=upload_id, filename=meta["filename"], size=meta["size"], received=os.path.getsize(part))


@app.put("/upload/<upload_id>")
def upload_piece(upload_id):
    """Send the next piece of a resumable upload (raw bytes). offset must equal the bytes the server already has.
    ---
    consumes:
      - application/octet-stream
    parameters:
      - {name: upload_id, in: path, type: string, required: true}
      - {name: offset, in: query, type: integer, required: true}
    responses:
      200:
        description: received (bytes now on the server)
      404:
        description: No such upload
      409:
        description: offset is not the number of bytes the server has (the reply says how many it has)
    """
    part, _, meta = _upload_meta(upload_id)
    if not meta:
        return jsonify(error="No such upload"), 404
    have = os.path.getsize(part)
    offset = request.args.get("offset", type=int)
    if offset != have:
        return jsonify(error="The server has a different number of bytes. Continue from received.", received=have), 409
    if have + (request.content_length or 0) > meta["size"]:
        return jsonify(error="More data than the file size announced", received=have), 400
    with open(part, "ab") as f:
        shutil.copyfileobj(request.stream, f, 8 * 1024 * 1024)
    return jsonify(received=os.path.getsize(part))


@app.post("/upload/<upload_id>/finish")
def upload_finish(upload_id):
    """Finish a resumable upload: the file is moved into the videos folder and registered (same reply as POST /upload).
    ---
    parameters:
      - {name: upload_id, in: path, type: string, required: true}
    responses:
      200:
        description: Saved and registered
      400:
        description: Not all bytes have arrived yet (the reply says how many)
      404:
        description: No such upload
    """
    part, meta_path, meta = _upload_meta(upload_id)
    if not meta:
        return jsonify(error="No such upload"), 404
    have = os.path.getsize(part)
    if have != meta["size"]:
        return jsonify(error="The upload is not complete yet", received=have, size=meta["size"]), 400
    stem, ext = os.path.splitext(meta["filename"])
    path, n = os.path.join(VIDEOS_DIR, meta["filename"]), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(VIDEOS_DIR, f"{stem} ({n}){ext}")
    os.replace(part, path)
    os.remove(meta_path)
    out = _register(os.path.basename(path))
    if out["already_registered"]:
        os.remove(path)
        out["filename"] = os.path.basename(store.get_video(out["video_id"])["file_path"])
    return jsonify(id=out["video_id"], **out)


@app.delete("/upload/<upload_id>")
def upload_cancel(upload_id):
    """Cancel a resumable upload and delete what was received.
    ---
    parameters:
      - {name: upload_id, in: path, type: string, required: true}
    responses:
      200:
        description: Cancelled
    """
    part, meta_path = _upload_paths(upload_id)
    for p in (part, meta_path):
        if p and os.path.exists(p):
            os.remove(p)
    return jsonify(upload_id=upload_id, cancelled=True)


def _speakers_in(text, chunks):
    """The speakers of this video (names stored with its chunks) that the text mentions, by full name or by a
    first/last name of 3+ letters. Returns a set of full names, empty if none (or if the video has no names)."""
    names = {n for c in chunks for n in (c.get("speakers") or []) if not re.fullmatch(r"Speaker \d+|Unknown", n)}
    found = set()
    for name in names:
        parts = [name] + [p for p in re.split(r"[\s.]+", name) if len(p) >= 3]
        if any((re.search(r"\b" + re.escape(p) + r"\b", text, re.IGNORECASE) if p.isascii()
                else p.lower() in text.lower()) for p in parts):  # Devanagari etc.: \b is unreliable, use plain match
            found.add(name)
    return found


def _token():
    """The sign-in token the browser sent (Authorization: Bearer ...), or ''."""
    h = request.headers.get("Authorization") or ""
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    if request.path.endswith(("/media", "/media/clip", "/media/clip/prepare", "/media/gain")):  # a <video> tag cannot send headers: the player passes the token in the address (this route only)
        return (request.args.get("access_token") or "").strip()
    return ""


def _user():
    """The signed-in account for this request, or None (looked up once per request)."""
    if "user" not in g:
        g.user = auth.user_for(_token())
    return g.user


def _owner():
    """Who is asking. A signed-in account owns its chats as "u:<id>". Without a sign-in (only allowed while REQUIRE_LOGIN is off)
    the browser's random id (header X-Client-Id) is used: a guest, not a secure identity."""
    if _token():
        u = _user()
        return auth.owner_of(u["id"]) if u else None  # a token that no longer works must not fall back to guest mode
    if auth.settings()["required"]:
        return None
    o = request.headers.get("X-Client-Id") or (request.get_json(silent=True) or {}).get("client_id") or ""
    return o if chats.valid_id(o) else None


@app.before_request
def _login_gate():
    """REQUIRE_LOGIN=1: the API only answers signed-in accounts (sign-in itself, health and CORS preflight stay open)."""
    if request.method == "OPTIONS" or not auth.settings()["required"]:
        return None
    p = request.path
    if p.startswith("/api/auth/") or p == "/api/health" or not (p.startswith("/api/") or p.startswith("/ask")):
        return None
    if not _user():
        return jsonify(error="Please sign in to continue.", code="login_required"), 401
    return None


def _auth_error(e):
    return jsonify(error=str(e), code=e.code), e.status


@app.get("/api/auth/config")
def auth_config():
    """What the sign-in page needs to know: is signing in required, and may new people register.
    ---
    responses:
      200:
        description: required, signup_open
    """
    c = auth.settings()
    return jsonify(required=c["required"], signup_open=c["signup_open"], domains=c["domains"])


@app.post("/api/auth/signup")
def auth_signup():
    """Create an account and sign in. Chats this browser made before (header X-Client-Id) move into the account.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        schema: {type: object, required: [email, password], properties: {email: {type: string}, password: {type: string}, name: {type: string}}}
    responses:
      200: {description: "token and user"}
      400: {description: "invalid e-mail or weak password"}
      403: {description: "sign-ups closed or domain not allowed"}
      409: {description: "e-mail already registered"}
    """
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(**auth.signup(d.get("email"), d.get("password"), d.get("name"), request.headers.get("X-Client-Id")))
    except auth.AuthError as e:
        return _auth_error(e)


@app.post("/api/auth/login")
def auth_login():
    """Sign in with e-mail and password. Returns a token to send as Authorization: Bearer <token>.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        schema: {type: object, required: [email, password], properties: {email: {type: string}, password: {type: string}}}
    responses:
      200: {description: "token and user"}
      401: {description: "wrong e-mail or password"}
      429: {description: "too many wrong attempts"}
    """
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(**auth.login(d.get("email"), d.get("password"), request.remote_addr or "", request.headers.get("X-Client-Id")))
    except auth.AuthError as e:
        return _auth_error(e)


@app.post("/api/auth/logout")
def auth_logout():
    """Sign out: the token stops working on the server at once.
    ---
    responses:
      200: {description: ok}
    """
    auth.logout(_token())
    return jsonify(signed_out=True)


@app.get("/api/auth/me")
def auth_me():
    """Who is signed in (401 if the token is missing, wrong or expired).
    ---
    responses:
      200: {description: user}
      401: {description: not signed in}
    """
    u = _user()
    if not u:
        return jsonify(error="Not signed in.", code="login_required" if not _token() else "session_expired"), 401
    return jsonify(user=u)


def _ensure_conversation(owner, conv_id, video_id, session_id):
    info = store.get_video(video_id) or {}
    video = {"video_id": video_id, "filename": "All videos" if video_id == LIBRARY_ID else os.path.basename(info.get("file_path") or "") or video_id}
    conv = chats.create(owner, conv_id, video=video, session_id=session_id)
    if not conv.get("sessionId"):
        chats.update(owner, conv_id, session_id=session_id)


_PENDING_Q = {}


def _save_question(owner, conv_id, question):
    try:
        chats.add_message(owner, conv_id, "user", question)
    except Exception as e:  # noqa: BLE001
        print("[chats] could not save the question:", e, flush=True)


def _save_answer(owner, conv_id, text, sources=None, meta=None):
    if not conv_id:
        return None
    t = _PENDING_Q.pop((owner, conv_id), None)
    if t is not None:
        t.join(15)  # the question first, then its answer
    try:
        saved = chats.add_message(owner, conv_id, "bot", text, sources=sources, meta=meta)
        context_manager.compact_in_background(owner, conv_id)  # fold the oldest batch into the summary when the chat got long
        return saved
    except Exception as e:  # the answer must still reach the user even if saving fails
        print("[chats] could not save the answer:", e, flush=True)
        return None


def _need_owner():
    o = _owner()
    if o:
        return o, None
    if _token():
        return None, (jsonify(error="Your session has expired. Please sign in again.", code="session_expired"), 401)
    if auth.settings()["required"]:
        return None, (jsonify(error="Please sign in to continue.", code="login_required"), 401)
    return None, (jsonify(error="Missing or invalid X-Client-Id header (8-64 letters, digits, - or _)"), 400)


@app.get("/api/conversations")
def conversations_list():
    """Saved chats of this browser, newest activity first.
    ---
    parameters:
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: The chats (no messages, with a message count)}
    """
    o, err = _need_owner()
    return err or jsonify(conversations=chats.list_conversations(o))


@app.post("/api/conversations")
def conversations_create():
    """Create an empty chat (or return it if the id exists). Body: {id?, video?, title?}
    ---
    parameters:
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: The chat}
    """
    o, err = _need_owner()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(chats.create(o, d.get("id"), video=d.get("video"), title=d.get("title"), session_id=d.get("sessionId")))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/conversations/import")
def conversations_import():
    """One-time import of chats that so far lived only in the browser. Existing ids are skipped.
    ---
    parameters:
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: How many chats were added}
    """
    o, err = _need_owner()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    return jsonify(imported=chats.import_many(o, d.get("conversations")))


@app.get("/api/conversations/resolve")
def conversation_resolve():
    """Go back to an earlier chat without changing the order of the list. ?id=<conversation id> or ?offset=9 (0 = newest, 9 = the 10th most recent).
    Returns the conversation (with its messages) and the memory state: summary, the watermark and how many messages are still replayed."""
    owner, err = _need_owner()
    if err:
        return err
    try:
        offset = request.args.get("offset")
        th = context_manager.resolve_thread(owner, request.args.get("id") or None, int(offset) if offset not in (None, "") else None)
        state = context_manager.rehydrate_thread_state(owner, th.thread_id)
    except context_manager.ThreadNotFound as e:
        return jsonify(error=str(e)), 404
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(conversation=chats.get(owner, th.thread_id), memory={
        "summary": th.pinned_summary, "summary_upto_seq": th.summary_upto_seq, "active_messages": len(state.tail),
        "cited_passages": [{"key": p["key"], "from_index": p["from_store"]} for p in state.cited_chunks]})


@app.get("/api/conversations/<conv_id>")
def conversations_get(conv_id):
    """One chat with all its messages.
    ---
    parameters:
      - {name: conv_id, in: path, type: string, required: true}
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: The chat and its messages}
      404: {description: Not found (or not yours)}
    """
    o, err = _need_owner()
    if err:
        return err
    c = chats.get(o, conv_id)
    return jsonify(c) if c else (jsonify(error="No such conversation"), 404)


@app.patch("/api/conversations/<conv_id>")
def conversations_update(conv_id):
    """Rename or pin a chat. Body: {title?, pinned?}
    ---
    parameters:
      - {name: conv_id, in: path, type: string, required: true}
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: The updated chat}
      404: {description: Not found (or not yours)}
    """
    o, err = _need_owner()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    c = chats.update(o, conv_id, title=d.get("title"), pinned=d.get("pinned"))
    return jsonify(c) if c else (jsonify(error="No such conversation"), 404)


@app.delete("/api/conversations/<conv_id>")
def conversations_delete(conv_id):
    """Delete one chat (and its AI memory).
    ---
    parameters:
      - {name: conv_id, in: path, type: string, required: true}
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: Deleted}
      404: {description: Not found (or not yours)}
    """
    o, err = _need_owner()
    if err:
        return err
    c = chats.get(o, conv_id, messages=False)
    if not c:
        return jsonify(error="No such conversation"), 404
    if c.get("sessionId") and memory.valid_id(c["sessionId"]):
        memory.clear(c["sessionId"])
    chats.delete(o, conv_id)
    return jsonify(deleted=True)


@app.delete("/api/conversations")
def conversations_delete_all():
    """Delete every chat of this browser.
    ---
    parameters:
      - {name: X-Client-Id, in: header, type: string, required: true}
    responses:
      200: {description: Deleted}
    """
    o, err = _need_owner()
    if err:
        return err
    for c in chats.list_conversations(o):
        if c.get("sessionId") and memory.valid_id(c["sessionId"]):
            memory.clear(c["sessionId"])
    chats.delete_all(o)
    return jsonify(deleted=True)


LIBRARY_ID = "__all__"  # the pseudo video id for "ask the whole library"


def _library_videos(videos):
    return [v for v, i in videos.items() if i.get("status") == "ready" or pipeline.servable(v)]


def _video_title(info, vid):
    return os.path.splitext(os.path.basename((info or {}).get("file_path") or ""))[0] or vid


def _library_search(videos, question, top_k):
    """The best passages from EVERY processed video: each video is searched with its own embedding model (meaning + keywords),
    then all hits are ranked together by meaning score. Each passage carries its video, so answers and timestamps point at the right one."""
    top_k = max(top_k, 8)
    qcache, pool = {}, []
    for vid in _library_videos(videos):
        try:
            model = pipeline.embed_model_for(vid)
            if model not in qcache:
                qcache[model] = pipeline.embed_query(question, vid)
            vec = store.search_chunks(vid, qcache[model], 6)
            cos = {c["start_sec"]: c.get("score", 0.0) for c in vec}
            hits = retrieval.hybrid(vec, store.list_chunks(vid), question, k=4)
        except Exception as e:  # noqa: BLE001 - one broken video must not break the whole library
            print(f"[library] skipped {vid}: {e}", flush=True)
            continue
        title = _video_title(videos[vid], vid)
        for h in hits:
            h = dict(h)
            h.update(video_id=vid, video_title=title, score=cos.get(h["start_sec"], 0.3))  # keyword-only hits get a modest score
            pool.append(h)
    pool.sort(key=lambda c: c["score"], reverse=True)
    best = pool[:top_k]
    best.sort(key=lambda c: (c["video_title"], c["start_sec"]))  # grouped by video, in video order
    return best


def _ask_prepare(data):
    """Everything before the LLM call: validate, save the question, find the passages. Returns a dict of the
    working state, or a ready HTTP response (an error, or the 'no speech there' answer)."""
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify(error="question is required"), 400

    videos = store.list_videos()
    video_id = data.get("video_id") or data.get("document_id")
    library = video_id == LIBRARY_ID  # "All videos": one question searches every processed video
    if library:
        if not _library_videos(videos):
            return jsonify(error="No processed videos yet. Process a video first."), 409
    elif not video_id:  # default: the first processed video
        video_id = next((v for v, i in videos.items() if i["status"] == "ready" or pipeline.servable(v)), None)
    if not library and (not video_id or video_id not in videos):
        return jsonify(error="Video not registered. Use POST /api/videos/select, then POST /api/videos/process."), 404
    if not library and videos[video_id]["status"] != "ready" and not pipeline.servable(video_id):
        return jsonify(error="Video is not processed yet", status=videos[video_id]["status"]), 409

    session_id = data.get("session_id") or memory.new_id()
    if not memory.valid_id(session_id):
        return jsonify(error="session_id must be 1-64 letters, digits, - or _"), 400
    owner = _owner()
    if _token() and not owner:  # a sign-in that no longer works: say so, do not silently act as a guest
        return jsonify(error="Your session has expired. Please sign in again.", code="session_expired"), 401
    conv_id = data.get("conversation_id")
    if conv_id:  # a saved chat: the server keeps the question and the answer itself
        if not (owner and chats.valid_id(conv_id)):
            return jsonify(error="conversation_id needs a valid X-Client-Id header and an id of 8-64 letters, digits, - or _"), 400
        try:
            _ensure_conversation(owner, conv_id, video_id, session_id)
        except ValueError as e:
            return jsonify(error=str(e)), 403
        # the hosted database is slow (about 0.7 s a trip): save the question while the search and the model already work;
        # _save_answer waits for this thread, so the question is always stored before its answer
        t = threading.Thread(target=_save_question, args=(owner, conv_id, question), daemon=True)
        _PENDING_Q[(owner, conv_id)] = t
        t.start()
    if conv_id:  # a saved chat: its memory lives in the database (context_manager.py), the same rows the sidebar shows
        sess = context_manager.session_view(owner, conv_id, video_id)
    else:
        sess = memory.get(session_id, video_id)  # earlier turns of this chat (empty for a new chat)

    try:
        top_k = max(1, min(int(data.get("top_k") or 5), 10))
    except (TypeError, ValueError):
        return jsonify(error="top_k must be a whole number from 1 to 10"), 400
    search_question = memory.rewrite_question(sess, question)  # follow-up -> stand-alone question
    if conv_id:  # exact wording from turns that were already folded into the summary (only when something was folded)
        context_manager.attach_recall(sess, owner, conv_id, search_question + " " + question)
    if library:
        chunks = _library_search(videos, search_question, top_k)
        for c in chunks:
            c["start"], c["end"] = _hms(c["start_sec"]), _hms(c["end_sec"])
        return dict(question=question, video_id=video_id, session_id=session_id, owner=owner, conv_id=conv_id, report=bool(data.get("report")), sess=sess,
                    search_question=search_question, wanted=set(), summ=None, broad=False,
                    kind="analysis" if summarize.is_analysis(search_question) else "factual", route="library", scope=None,
                    chunks=chunks, sections_text=None, all_chunks=[], use_agent=False)
    wanted = _speakers_in(question + " " + search_question, store.list_chunks(video_id))  # "what did Raj say..."
    summ = summarize.load(video_id)  # whole-video overview (None for videos made before it existed)
    broad = bool(summ) and summarize.is_broad(search_question)  # "what is this about", "summarise", "his perspective"...
    analysis = summarize.is_analysis(search_question)  # wants an in-depth, points-first answer (Instruction_prompt.md)
    if broad:
        top_k = min(top_k, 5)  # the section summaries use part of the model's per-minute budget
    all_chunks = store.list_chunks(video_id)
    total_sec = max((c["end_sec"] for c in all_chunks), default=0)
    scope = retrieval.parse_time_scope(question, total_sec) or retrieval.parse_time_scope(search_question, total_sec)  # "first 10 mins"
    sections_text = summarize.shorten(summ["sections"], 1200) if broad else None
    route = "semantic"
    list_request = search_question if listing.is_listing(search_question) else question  # "list every number ..." (also as a follow-up)
    if listing.is_listing(list_request):  # needs EVERY matching passage, not the 5 best: the whole stretch is read in batches (listing.py)
        route = "enumerate"
        chunks = [c for c in all_chunks if not scope or (c["end_sec"] > scope["from"] and c["start_sec"] < scope["to"])]
        for c in chunks:
            c["score"] = 1.0
    elif scope:  # a stretch of the video: take its passages by timestamp (meaning search cannot do this)
        route = "time"
        chunks = retrieval.window_chunks(all_chunks, scope["from"], scope["to"], 12)
        for c in chunks:
            c["score"] = 1.0
        part = retrieval.window_sections(summ["sections"], scope["from"], scope["to"]) if summ else []
        sections_text = summarize.shorten(part, 1200) if part else sections_text
    else:  # meaning search + keyword search, merged
        vec = store.search_chunks(video_id, pipeline.embed_query(search_question, video_id), max(top_k * 2, 10) if not wanted else top_k * 8)
        chunks = retrieval.hybrid(vec, all_chunks, search_question, k=top_k * 8 if wanted else top_k)
        if wanted:  # keep passages where the named person speaks; if there are none, fall back to all
            chunks = [c for c in chunks if wanted & set(c.get("speakers") or [])][:top_k] or chunks[:top_k]
    if scope and not chunks:  # nothing was said there: no need to ask the LLM
        span = f"{_hms(scope['from'])} to {_hms(scope['to'])}"
        saved = _save_answer(owner, conv_id, f"No speech was found between {span} in this video.", meta={"retrieval": {"route": route}})
        return jsonify(session_id=session_id, video_id=video_id, question=question, searched_as=search_question,
                       filtered_by_speaker=None, answer=f"No speech was found between {span} in this video.", model=None,
                       sources=[], whole_video=False, mode="factual",
                       retrieval={"route": route, "window": scope, "escalated": False, "chunks": 0}, message=saved, conversation_id=conv_id)
    for c in chunks:
        c["start"], c["end"] = _hms(c["start_sec"]), _hms(c["end_sec"])
    chunks.sort(key=lambda c: c["start_sec"])  # read the excerpts in video order

    kind = "analysis" if analysis else "factual"
    use_agent = agent.enabled(data)  # tool-calling answers (phase 5), off unless switched on
    report = bool(data.get("report"))  # the Report switch is on: the report follows the chat
    return {k: v for k, v in locals().items() if k != "data"}


_CTX_KEYS = ("question", "video_id", "session_id", "owner", "conv_id", "sess", "search_question", "wanted", "summ", "broad",
             "kind", "route", "scope", "chunks", "sections_text", "all_chunks")


def _ask_listing(c, progress=None):
    """The list-everything route: read the whole stretch in batches, extract every item, write one complete list (listing.py).
    Returns (answer, model, chunks_for_sources, stats)."""
    answer, model, items, stats = listing.run(c["list_request"], c["chunks"], c["scope"], progress)
    return answer, model, listing.chunks_for(items, c["chunks"]), stats


def _ask_messages(c, use_chunks, use_sections):
    return llm.build_messages(c["question"], use_chunks, memory.history_messages(c["sess"]),
                              overview=c["summ"] and c["summ"]["overview"], sections=use_sections, episodic=c["sess"].get("episodic"))


def _source_name(c):
    info = store.get_video(c["video_id"]) or {}
    return os.path.basename(info.get("file_path") or "") or "this video"


def _not_found(c, answer):
    """The model said the video does not contain the answer (structured flag first, then the opening words)."""
    turn = c.get("turn")
    return bool(turn and turn.insufficient) or answer.lstrip("*_# ").lower().startswith("i could not find")


def _ask_llm(c, use_chunks, use_sections):
    sheet = llm.read_sheet()[1]  # temperature and answer length for this kind of question (Instruction_prompt.md)
    c["turn"] = None
    if structured.enabled() and c["route"] != "enumerate":  # lead answer, ordered sections, verified citations (structured.py)
        try:
            tagged, refs = structured.tag_passages(use_chunks, c["video_id"], _source_name(c), c["sess"].get("episodic_items"), c["conv_id"] or "")

            def build(extra):
                return llm.build_messages(c["question"], use_chunks, memory.history_messages(c["sess"]),
                                          overview=c["summ"] and c["summ"]["overview"], sections=use_sections, excerpts=tagged, system_extra=extra)
            turn, used = structured.answer(build, refs, sheet["temperature_" + c["kind"]], sheet["max_tokens_" + c["kind"]])
            c["turn"] = turn
            return turn.markdown, used
        except structured.StructuredFallback as e:  # anything wrong with the structured reply: the old plain-text answer instead
            print("[structured] using the plain-text answer:", e, flush=True)
    text, used = llm.chat(_ask_messages(c, use_chunks, use_sections),
                          temperature=sheet["temperature_" + c["kind"]], max_tokens=sheet["max_tokens_" + c["kind"]])
    return llm.clean_answer(text), used


def _ask_widen(c):
    """A wider search plus the overview, tried when the first answer was 'I could not find this'."""
    video_id, search_question, all_chunks, summ, scope = c["video_id"], c["search_question"], c["all_chunks"], c["summ"], c["scope"]
    wide = retrieval.hybrid(store.search_chunks(video_id, pipeline.embed_query(search_question, video_id), 24),
                            all_chunks, search_question, k=10) if c["route"] == "semantic" else \
        retrieval.window_chunks(all_chunks, max(0, scope["from"] - 120), scope["to"] + 120, 16)
    for ch in wide:
        ch.setdefault("score", 1.0)  # window chunks are chosen by time, not by similarity
        ch["start"], ch["end"] = _hms(ch["start_sec"]), _hms(ch["end_sec"])
    wide.sort(key=lambda ch: ch["start_sec"])
    return wide, (summarize.shorten(summ["sections"], 1200) if summ else None)


def _ask_agent(c):
    """Answer with tools: the model starts from the passages already found and may search again or read a time range.
    Returns (answer, model, chunks_for_sources, tool_trace)."""
    msgs = _ask_messages(c, c["chunks"], c["sections_text"])
    msgs[0] = dict(msgs[0], content=msgs[0]["content"] + "\n\nYou can call tools to look further inside this video. Answer from the excerpts given when they are enough; "
                   "call a tool only when they are not, and only as many times as needed.")
    sheet = llm.read_sheet()[1]
    text, model, extra, trace = agent.run(c["video_id"], msgs, sheet["temperature_" + c["kind"]], sheet["max_tokens_" + c["kind"]])
    seen = {ch["start_sec"] for ch in c["chunks"]}
    merged = list(c["chunks"])
    for p in extra:  # passages the tools found become sources too, so the page can show where the answer came from
        if p.get("start_sec") in seen or "text" not in p:
            continue
        seen.add(p["start_sec"])
        merged.append({"start_sec": p["start_sec"], "end_sec": p.get("end_sec", p["start_sec"]), "start": _hms(p["start_sec"]), "end": _hms(p.get("end_sec", p["start_sec"])),
                       "text": p["text"], "speakers": p.get("speakers"), "score": p.get("score", 0.5), "found_by": "tool"})
    merged.sort(key=lambda ch: ch["start_sec"])
    return llm.clean_answer(text), model, merged, trace


def _ask_finish(c, answer, model, chunks, escalated, tools=None, extra=None):
    """After the LLM: log, remember the turn, save the answer in the chat, build the reply."""
    route, scope, wanted = c["route"], c["scope"], c["wanted"]
    print(f"[ask] video={c['video_id']} route={route} window={scope and scope['why']} chunks={len(chunks)} escalated={escalated} "
          f"found_by={[ch.get('found_by') for ch in chunks]} answered={'not-found' if _not_found(c, answer) else 'yes'} structured={bool(c.get('turn'))}", flush=True)
    if not c["conv_id"]:  # a saved chat is remembered by the database; only anonymous calls still use the JSON memory
        memory.remember(c["session_id"], c["video_id"], c["question"], answer)
    sources = [{"start": ch["start"], "end": ch["end"], "start_sec": ch["start_sec"], "end_sec": ch.get("end_sec"),
                "speaker_name": ch.get("speaker_name"), "speaker_role": ch.get("speaker_role"),
                "speakers": ch.get("speakers"), "turn_id": ch.get("turn_id"),
                "score": round(ch["score"], 3), "text": ch["text"],
                **({"video_id": ch["video_id"], "video_title": ch["video_title"]} if ch.get("video_id") else {})} for ch in chunks]
    turn = c.get("turn")  # a structured answer: stored as Markdown, with the passages that were really cited
    fmt_meta = {"format": "md", "cited_chunk_ids": turn.cited_chunk_ids, "cited_snippets": turn.cited_snippets} if turn else {}
    _live_report = bool(c.get("report") and c["conv_id"])  # the Report switch is on: the report follows the chat (started below, after the answer is saved)
    saved = _save_answer(c["owner"], c["conv_id"], answer, sources=sources, meta={**fmt_meta, "filtered_by": sorted(wanted) or None, "whole_video": c["broad"],
                                                                                  "retrieval": {"route": route, "escalated": escalated, "chunks": len(chunks), **({"tools": tools} if tools else {}), **(extra or {})}})
    if _live_report:
        reportgen.update_async(c["owner"], c["conv_id"], c["session_id"], c["video_id"] if c["video_id"] != LIBRARY_ID else None)
    return dict(session_id=c["session_id"], video_id=c["video_id"], question=c["question"],
                searched_as=c["search_question"], filtered_by_speaker=sorted(wanted) or None,
                answer=answer, model=model, sources=sources, whole_video=c["broad"], mode=c["kind"],
                retrieval={"route": route, "window": scope, "escalated": escalated, "chunks": len(chunks), **({"tools": tools} if tools else {}), **(extra or {})},
                message=saved, conversation_id=c["conv_id"], **({"format": "md"} if turn else {}))


@app.post("/ask")
def ask():
    """Ask a question about a processed video. Finds the closest transcript chunks and has an open-source LLM (Groq) answer from them.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required: [question]
          example: {"video_id": "", "question": "What happened with the criminal case?"}
          properties:
            video_id: {type: string, description: "From /api/videos/select. Leave empty to use the first processed video. (document_id also works.)"}
            question: {type: string}
            top_k: {type: integer, example: 5, description: "How many chunks to send to the LLM"}
            conversation_id: {type: string, description: "Saved chat id (needs the X-Client-Id header): the server stores the question and the answer in that chat."}
            session_id: {type: string, description: "Chat memory key. Leave empty to start a new chat; send back the session_id from the reply to continue it (follow-up questions like 'what did he say about that?' then work)."}
    responses:
      200:
        description: Answer plus the sources (time ranges) it came from, and the session_id
      400:
        description: Missing question or invalid session_id
      404:
        description: Video not registered
      409:
        description: Video is not processed yet
      429:
        description: LLM free-tier rate limit
      503:
        description: LLM API key not set
    """
    ctx = _ask_prepare(request.get_json(silent=True) or {})
    if not isinstance(ctx, dict):
        return ctx  # an error reply, or the 'no speech there' answer
    chunks, escalated, trace, extra = ctx["chunks"], False, None, None
    try:
        if ctx["route"] == "enumerate":
            answer, model, chunks, extra = _ask_listing(ctx)
        elif ctx["use_agent"]:
            try:
                answer, model, chunks, trace = _ask_agent(ctx)
            except llm.LLMError:
                raise
            except Exception:  # anything wrong with the tool route: fall back to the normal answer instead of failing the question
                traceback.print_exc()
                answer, model = _ask_llm(ctx, chunks, ctx["sections_text"])
        else:
            answer, model = _ask_llm(ctx, chunks, ctx["sections_text"])
        if ctx["route"] not in ("enumerate", "library") and not ctx["use_agent"] and _not_found(ctx, answer):
            escalated = True  # do not give up on the first try: widen the search and give the model the overview of the whole video
            chunks, sections = _ask_widen(ctx)
            answer, model = _ask_llm(ctx, chunks, sections)
    except llm.LLMError as e:
        _save_answer(ctx["owner"], ctx["conv_id"], "Error: " + str(e), meta={"error": True})
        return jsonify(error=str(e)), e.status
    return jsonify(**_ask_finish(ctx, answer, model, chunks, escalated, trace, extra))


def _sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.post("/ask/stream")
def ask_stream():
    """Same as /ask, but the answer arrives word by word (Server-Sent Events) so the page shows text at once.
    Events: meta (route and sources, before the first word), token (a piece of the answer), done (the same JSON /ask returns,
    with the cleaned answer), error. Takes the same JSON body and headers as /ask.
    ---
    consumes:
      - application/json
    responses:
      200:
        description: text/event-stream
    """
    ctx = _ask_prepare(request.get_json(silent=True) or {})
    if not isinstance(ctx, dict):
        return ctx  # an error reply (plain JSON) or the 'no speech there' answer

    def events():
        chunks, escalated = ctx["chunks"], False
        try:
            yield _sse("meta", {"route": ctx["route"], "chunks": len(chunks), "conversation_id": ctx["conv_id"]})
            if ctx["route"] == "enumerate":  # a long job (many batches): work in a thread and report progress as status events
                q, box = queue.Queue(), {}

                def work():
                    try:
                        box["v"] = _ask_listing(ctx, progress=lambda stage, d, t: q.put((stage, d, t)))
                    except BaseException as e:  # handed to the generator below, which turns it into an error event
                        box["e"] = e
                    finally:
                        q.put(None)
                threading.Thread(target=work, daemon=True).start()
                while True:
                    step = q.get()
                    if step is None:
                        break
                    stage, d, t = step
                    yield _sse("status", {"text": "Putting the list together..." if stage == "writing" else
                                          (f"Reading the video, part {d} of {t}..." if d else "Reading the whole video..."), "done": d, "total": t})
                if "e" in box:
                    raise box["e"]
                answer, model, used, extra = box["v"]
                yield _sse("done", _ask_finish(ctx, answer, model, used, False, None, extra))
                return
            if structured.enabled():  # a structured answer is JSON until it has been checked: it is sent in one piece, not word by word
                answer, model = _ask_llm(ctx, chunks, ctx["sections_text"])
                if not _not_found(ctx, answer) or ctx["route"] == "library":
                    yield _sse("token", {"text": answer})
            else:
                sheet = llm.read_sheet()[1]
                gen = llm.chat_stream(_ask_messages(ctx, chunks, ctx["sections_text"]),
                                      temperature=sheet["temperature_" + ctx["kind"]], max_tokens=sheet["max_tokens_" + ctx["kind"]])
                text, held, quiet, model = "", True, False, None
                while True:
                    try:
                        piece = next(gen)
                    except StopIteration as stop:
                        model = stop.value
                        break
                    text += piece
                    if held:  # hold the first words back: "I could not find..." must not flash on screen before a retry
                        if len(text.lstrip()) >= 17:
                            held = False
                            quiet = text.lstrip().lower().startswith("i could not find")
                            if not quiet:
                                yield _sse("token", {"text": text})
                    elif not quiet:
                        yield _sse("token", {"text": piece})
                answer = llm.clean_answer(text)
            if _not_found(ctx, answer) and ctx["route"] != "library":
                escalated = True
                yield _sse("status", {"text": "Searching wider..."})
                chunks, sections = _ask_widen(ctx)
                answer, model = _ask_llm(ctx, chunks, sections)
            yield _sse("done", _ask_finish(ctx, answer, model, chunks, escalated))
        except llm.LLMError as e:
            _save_answer(ctx["owner"], ctx["conv_id"], "Error: " + str(e), meta={"error": True})
            yield _sse("error", {"error": str(e), "status": e.status})
        except Exception as e:  # never leave the page waiting on a half-open stream
            traceback.print_exc()
            _save_answer(ctx["owner"], ctx["conv_id"], "Error: " + str(e), meta={"error": True})
            yield _sse("error", {"error": "Something went wrong while answering.", "status": 500})

    return Response(stream_with_context(events()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- Import from a YouTube link ----------
def _yt_space_check(info):
    free = shutil.disk_usage(VIDEOS_DIR).free
    if info["size"] and free < info["size"] + 2 * 1024 ** 3:
        raise ytdl.YtError(f"Not enough free disk space for this video ({info['size'] / 1024 ** 3:.1f} GB needed, {free / 1024 ** 3:.1f} GB free).", 507, "no_space")
    if MAX_UPLOAD_MB and info["size"] > MAX_UPLOAD_MB * 1024 * 1024:
        raise ytdl.YtError(f"The video is too large (limit {MAX_UPLOAD_MB} MB).", 413, "too_large")


@app.post("/api/youtube/import")
def youtube_import():
    """Import a video from a YouTube link: body {url}. Returns {import_id} at once; poll GET /api/youtube/import/<id>.
    The video is downloaded on the server, then registered and queued for processing exactly like an uploaded file.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required: [url]
          properties:
            url: {type: string, example: "https://www.youtube.com/watch?v=jNQXAC9IVRw"}
    responses:
      200: {description: import_id}
      400: {description: Not a YouTube link of one video}
    """
    o, err = _need_owner()
    if err:
        return err
    try:
        iid, st = ytdl.start(o, (request.get_json(silent=True) or {}).get("url"), _UPLOADS, _drive_finish, _yt_space_check)
    except ytdl.YtError as e:
        return jsonify(error=str(e), code=e.code), e.status
    return jsonify(import_id=iid, state=st["state"])


@app.get("/api/youtube/import/<import_id>")
def youtube_import_state(import_id):
    """Progress of a YouTube import: state (queued, starting, downloading, finishing, done, failed, cancelled), percent, speed, eta, and the video when done."""
    o, err = _need_owner()
    if err:
        return err
    st = ytdl.state(import_id, o)
    return jsonify(st) if st else (jsonify(error="No such import", code="not_found"), 404)


@app.delete("/api/youtube/import/<import_id>")
def youtube_import_cancel(import_id):
    o, err = _need_owner()
    if err:
        return err
    return jsonify(ok=True) if ytdl.cancel(import_id, o) else (jsonify(error="No such import", code="not_found"), 404)


# ---------- Google Drive connector ----------
def _drive_user():
    """Drive belongs to a signed-in ACCOUNT (never a guest). Returns (owner, None) or (None, error response)."""
    if _token():
        u = _user()
        if not u:
            return None, (jsonify(error="Your session has expired. Please sign in again.", code="session_expired"), 401)
        return auth.owner_of(u["id"]), None
    return None, (jsonify(error="Please sign in to connect Google Drive.", code="login_required"), 401)


def _drive_err(e):
    return jsonify(error=str(e), code=e.code), e.status


@app.get("/api/drive/status")
def drive_status():
    """Is Google Drive set up on the server, and is this account connected?"""
    owner, err = _drive_user()
    if err:
        return err
    return jsonify(**gdrive.status(owner))


@app.post("/api/drive/connect")
def drive_connect():
    """The Google approval-page address for this account. The browser goes there; Google then returns to /api/drive/callback."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(url=gdrive.connect_url(owner))
    except gdrive.DriveError as e:
        return _drive_err(e)


@app.get("/api/drive/callback")
def drive_callback():
    """Google sends the browser here after the user approves (or refuses). Then on to the web page."""
    back = gdrive.settings()["frontend"]
    sep = "&" if "?" in back else "?"
    if request.args.get("error"):
        return redirect(back + sep + "drive=error&msg=" + urllib.parse.quote("Google Drive access was not allowed."))
    try:
        gdrive.finish_connect(request.args.get("code", ""), request.args.get("state", ""))
    except gdrive.DriveError as e:
        return redirect(back + sep + "drive=error&msg=" + urllib.parse.quote(str(e)))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return redirect(back + sep + "drive=error&msg=" + urllib.parse.quote("Could not finish connecting Google Drive."))
    return redirect(back + sep + "drive=connected")


@app.post("/api/drive/disconnect")
def drive_disconnect():
    owner, err = _drive_user()
    if err:
        return err
    gdrive.disconnect(owner)
    return jsonify(ok=True)


@app.get("/api/drive/files")
def drive_files():
    """Videos in the connected Drive. ?q=words to search by name, ?page=token for more."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(**gdrive.list_videos(owner, (request.args.get("q") or "")[:80], request.args.get("page") or ""))
    except gdrive.DriveError as e:
        return _drive_err(e)


@app.get("/api/drive/roots")
def drive_roots():
    """The places (Drive folders) this account allows the app to use."""
    owner, err = _drive_user()
    if err:
        return err
    return jsonify(roots=gdrive.roots(owner))


@app.post("/api/drive/roots")
def drive_roots_add():
    """Allow one more place: body {folder_id} (use "root" for all of My Drive)."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(roots=gdrive.add_root(owner, (request.get_json(silent=True) or {}).get("folder_id")))
    except gdrive.DriveError as e:
        return _drive_err(e)


@app.delete("/api/drive/roots/<path:folder_id>")
def drive_roots_remove(folder_id):
    owner, err = _drive_user()
    if err:
        return err
    return jsonify(roots=gdrive.remove_root(owner, folder_id))


@app.get("/api/drive/folders")
def drive_folders():
    """Sub-folders of ?parent= (default My Drive), for choosing an allowed place."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(**gdrive.list_folders(owner, request.args.get("parent") or "root"))
    except gdrive.DriveError as e:
        return _drive_err(e)


@app.get("/api/drive/overview")
def drive_overview():
    """One call for everything the mini-drive needs to open: configured, connected, e-mail, allowed places, picker available."""
    owner, err = _drive_user()
    if err:
        return err
    return jsonify(**gdrive.overview(owner))


@app.get("/api/drive/browse")
def drive_browse():
    """The mini-drive: what is inside ?parent= (sub-folders, then video/audio files). No parent = the allowed places. ?page= for more."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(**gdrive.list_children(owner, request.args.get("parent") or "", request.args.get("page") or ""))
    except gdrive.DriveError as e:
        return _drive_err(e)


@app.get("/api/drive/picker")
def drive_picker():
    """What the browser needs to open Google's own Drive file window (available:false when GOOGLE_API_KEY is not set)."""
    owner, err = _drive_user()
    if err:
        return err
    try:
        return jsonify(**gdrive.picker_config(owner))
    except gdrive.DriveError as e:
        return _drive_err(e)


def _drive_finish(part, name):
    """The downloaded file is moved into the videos folder and registered, exactly like a normal upload."""
    stem, ext = os.path.splitext(_clean_name(name))
    if ext.lower() not in VIDEO_EXTS:
        stem, ext = _clean_name(name), ".mp4"
    path, n = os.path.join(VIDEOS_DIR, stem + ext), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(VIDEOS_DIR, f"{stem} ({n}){ext}")
    os.replace(part, path)
    out = _register(os.path.basename(path))
    if out["already_registered"]:
        os.remove(path)
        out["filename"] = os.path.basename(store.get_video(out["video_id"])["file_path"])
    else:  # start processing (audio, transcript, speakers, timestamped sections, index) on the server, so it does not depend on the browser staying open
        try:
            job, created = jobs.enqueue(out["video_id"], None, None, [])
            if created:
                store.set_status(out["video_id"], "queued", "waiting in the job queue")
            out["job_id"] = job["id"]
        except Exception:  # noqa: BLE001 - the Process button still works
            traceback.print_exc()
    return dict(id=out["video_id"], **out)


def _drive_space_check(info):
    free = shutil.disk_usage(VIDEOS_DIR).free
    if info["size"] and free < info["size"] + 2 * 1024 ** 3:
        raise gdrive.DriveError(f"Not enough free disk space for this file ({info['size'] / 1024 ** 3:.1f} GB needed, {free / 1024 ** 3:.1f} GB free).", 507, "no_space")
    if MAX_UPLOAD_MB and info["size"] > MAX_UPLOAD_MB * 1024 * 1024:
        raise gdrive.DriveError(f"File is too large (limit {MAX_UPLOAD_MB} MB).", 413, "too_large")


@app.post("/api/drive/import")
def drive_import():
    """Start importing one Drive video: body {file_id}. Returns {import_id} at once; poll GET /api/drive/import/<id>."""
    owner, err = _drive_user()
    if err:
        return err
    fid = str((request.get_json(silent=True) or {}).get("file_id") or "").strip()
    if not fid or len(fid) > 200:
        return jsonify(error="file_id is required", code="bad_request"), 400
    try:
        iid, info = gdrive.start_import(owner, fid, _UPLOADS, _drive_finish, _drive_space_check)
    except gdrive.DriveError as e:
        return _drive_err(e)
    return jsonify(import_id=iid, name=info["name"], size=info["size"])


@app.get("/api/drive/import/<import_id>")
def drive_import_state(import_id):
    owner, err = _drive_user()
    if err:
        return err
    s = gdrive.import_state(import_id, owner)
    return (jsonify(**s), 200) if s else (jsonify(error="No such import", code="not_found"), 404)


@app.delete("/api/drive/import/<import_id>")
def drive_import_cancel(import_id):
    owner, err = _drive_user()
    if err:
        return err
    return jsonify(ok=gdrive.cancel_import(import_id, owner))


# ---------- Zoho Mail connector (/mail) ----------
def _mail_user():
    """Mail belongs to a signed-in ACCOUNT (never a guest). Returns (owner, None) or (None, error response)."""
    if _token():
        u = _user()
        if not u:
            return None, (jsonify(error="Your session has expired. Please sign in again.", code="session_expired"), 401)
        return auth.owner_of(u["id"]), None
    return None, (jsonify(error="Please sign in to connect Zoho Mail.", code="login_required"), 401)


def _mail_err(e):
    return jsonify(error=str(e), code=e.code), e.status


@app.get("/api/mail/overview")
def mail_overview():
    """One call for everything the /mail window needs to open: configured?, connected?, which mailbox."""
    owner, err = _mail_user()
    if err:
        return err
    return jsonify(**zmail.overview(owner))


@app.post("/api/mail/connect")
def mail_connect():
    """The Zoho approval-page address for this account. The browser goes there; Zoho then returns to /api/mail/callback."""
    owner, err = _mail_user()
    if err:
        return err
    try:
        return jsonify(url=zmail.connect_url(owner))
    except zmail.MailError as e:
        return _mail_err(e)


@app.get("/api/mail/callback")
def mail_callback():
    """Zoho sends the browser here after the user approves (or refuses). Then on to the web page."""
    back = zmail.settings()["frontend"]
    sep = "&" if "?" in back else "?"
    if request.args.get("error"):
        return redirect(back + sep + "mail=error&msg=" + urllib.parse.quote("Zoho Mail access was not allowed."))
    try:
        zmail.finish_connect(request.args.get("code", ""), request.args.get("state", ""), request.args.get("accounts-server", ""))
    except zmail.MailError as e:
        return redirect(back + sep + "mail=error&msg=" + urllib.parse.quote(str(e)))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return redirect(back + sep + "mail=error&msg=" + urllib.parse.quote("Could not finish connecting Zoho Mail."))
    return redirect(back + sep + "mail=connected")


@app.post("/api/mail/disconnect")
def mail_disconnect():
    owner, err = _mail_user()
    if err:
        return err
    zmail.disconnect(owner)
    return jsonify(ok=True)


@app.get("/api/mail/folders")
def mail_folders():
    owner, err = _mail_user()
    if err:
        return err
    try:
        return jsonify(folders=zmail.folders(owner))
    except zmail.MailError as e:
        return _mail_err(e)


@app.get("/api/mail/messages")
def mail_messages():
    """A page of mail: ?folder= (Inbox when empty), ?q= to search, ?start= (1, 26, ...)."""
    owner, err = _mail_user()
    if err:
        return err
    try:
        return jsonify(**zmail.messages(owner, request.args.get("folder") or "", request.args.get("q") or "", request.args.get("start") or 1))
    except zmail.MailError as e:
        return _mail_err(e)
    except ValueError:
        return jsonify(error="start must be a number", code="bad_request"), 400


@app.get("/api/mail/message")
def mail_message():
    """The text of one message: ?folder=&id= ."""
    owner, err = _mail_user()
    if err:
        return err
    try:
        return jsonify(**zmail.message(owner, request.args.get("folder") or "", request.args.get("id") or ""))
    except zmail.MailError as e:
        return _mail_err(e)


@app.post("/api/mail/draft")
def mail_draft():
    """Step 1 of sending: check the mail and get exactly what would go out, plus a one-time confirmation. Nothing is sent."""
    owner, err = _mail_user()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(**zmail.draft(owner, d.get("to"), d.get("cc"), d.get("subject"), d.get("body")))
    except zmail.MailError as e:
        return _mail_err(e)


@app.post("/api/mail/send")
def mail_send():
    """Step 2: send the reviewed mail with the confirmation from /draft. The text must be exactly what was reviewed."""
    owner, err = _mail_user()
    if err:
        return err
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(**zmail.send(owner, d.get("confirm_token"), d.get("to"), d.get("cc"), d.get("subject"), d.get("body")))
    except zmail.MailError as e:
        return _mail_err(e)


@app.get("/api/connectors")
def connectors_list():
    """The tools the chat can be connected to. 'available' is false when a connector cannot work yet (the page shows it greyed out with the reason).
    ---
    responses:
      200:
        description: connectors [{id, name, description, available, tools, note}]
    """
    return jsonify(connectors=[
        {"id": "video-tools", "name": "Video tools", "available": True,
         "description": "Lets the AI look deeper while it answers: search the video again, read an exact time range, open the summary, see who speaks.",
         "tools": ["search_video", "get_transcript", "get_summary", "get_speakers"],
         "note": "Answers can take a few seconds longer."},
        {"id": "google-drive", "name": "Google Drive", "available": True, "needs_login": True,
         "description": "Import videos from your Google Drive. Type /drive in the chat box to browse and pick one.",
         "tools": [], "note": "Needs your sign-in, then read-only access to your Drive."},
        {"id": "zoho-mail", "name": "Zoho Mail", "available": True, "needs_login": True,
         "description": "Read your mail and write new mail. Type /mail in the chat box. Sending always needs your confirmation.",
         "tools": [], "note": "Needs your sign-in, then access to your Zoho Mailbox."},
        {"id": "internal-report", "name": "Internal Report", "available": True,
         "description": "Turns the whole chat into a management report with headings and sections, ready to download as a Word file. Type /report in the chat box.",
         "tools": [], "note": "Nothing leaves this server and no sign-in to another service is needed."},
    ])


@app.get("/api/llm/status")
def llm_status():
    """How busy the LLM gateway is: running, waiting, served, rejected, average seconds."""
    return jsonify(**llm.gateway_status())


@app.get("/api/sessions/<session_id>")
def get_session(session_id):
    """Show the saved chat memory of a session (summary of older turns + recent turns).
    ---
    parameters:
      - name: session_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: The memory
      400:
        description: Invalid session_id
      404:
        description: No memory for this session
    """
    if not memory.valid_id(session_id):
        return jsonify(error="Invalid session_id"), 400
    sess = memory.get(session_id)
    if not sess["turns"] and not sess["summary"]:
        return jsonify(error="No memory for this session"), 404
    return jsonify(sess)


@app.delete("/api/sessions/<session_id>")
def clear_session(session_id):
    """Forget a chat (delete its saved memory).
    ---
    parameters:
      - name: session_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: Deleted (cleared is false if there was nothing to delete)
      400:
        description: Invalid session_id
    """
    if not memory.valid_id(session_id):
        return jsonify(error="Invalid session_id"), 400
    return jsonify(session_id=session_id, cleared=memory.clear(session_id))


def _fingerprint(path):
    """Fast id for huge files: size + first 4 MB + last 4 MB (never reads the whole file)."""
    size = os.path.getsize(path)
    h = hashlib.sha256(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(4 * 1024 * 1024))
        if size > 8 * 1024 * 1024:
            f.seek(-4 * 1024 * 1024, os.SEEK_END)
            h.update(f.read(4 * 1024 * 1024))
    return h.hexdigest()


def _find_video(filename):
    """Full path of a video file in the videos folder (or the first test-videos folder), else None."""
    for d in dict.fromkeys([VIDEOS_DIR, LEGACY_VIDEOS_DIR]):
        p = os.path.join(d, filename)
        if os.path.isfile(p):
            return p
    return None


def _list_videos():
    names = set()
    for d in dict.fromkeys([VIDEOS_DIR, LEGACY_VIDEOS_DIR]):
        if os.path.isdir(d):
            names |= {f for f in os.listdir(d) if f.lower().endswith(VIDEO_EXTS)}
    return sorted(names)


@app.get("/api/videos")
def list_videos():
    """List the downloaded test videos in videos-folder.
    ---
    responses:
      200:
        description: Video file names found in videos-folder
    """
    out = []
    for name in _list_videos():
        path = _find_video(name)
        item = {"filename": name, "size_mb": round(os.path.getsize(path) / (1024 * 1024), 2),
                "video_id": None, "state": "new", "percent": 0, "stage": None, "detail": None}
        try:
            vid = store.find_video_by_fingerprint(_cached_fingerprint(path))
            if vid:
                info = store.get_video(vid) or {}
                job = jobs.latest(vid)
                item.update(video_id=vid, detail=info.get("detail"))
                if info.get("status") == "ready":
                    item["state"] = "ready"
                elif job and job["status"] in jobs.ACTIVE:
                    item.update(state="processing", percent=_percent(job)[0], stage=job["stage"])
                elif job and job["status"] == "failed":
                    err = _refine_error(vid, job.get("error") or item["detail"] or "")
                    # a silent / speechless video is not a crash: it is its own state (retrying cannot help)
                    item.update(state="nospeech" if "no speech" in err.lower() else "failed", detail=err)
                elif job and job["status"] == "cancelled":
                    item["state"] = "cancelled"
        except Exception:  # a status problem must never hide the video list
            pass
        out.append(item)
    return jsonify(videos=out)


_FP_CACHE = {}


def _cached_fingerprint(path):
    """_fingerprint, remembered while the file's size and modified time stay the same (the list is polled often)."""
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime)
    if key not in _FP_CACHE:
        _FP_CACHE[key] = _fingerprint(path)
    return _FP_CACHE[key]


@app.post("/api/videos/select")
def select_video():
    """Select a downloaded video from videos-folder for testing (used in place - nothing is uploaded or copied).
    Leave filename empty to use the only/first video in the folder.
    ---
    consumes:
      - multipart/form-data
    parameters:
      - name: file
        in: formData
        type: file
        required: false
        description: "Click Choose File and pick the downloaded video. Only its NAME is used - the matching video in videos-folder is used in place (the upload is not kept)."
      - name: filename
        in: formData
        type: string
        required: false
        description: "Or type the exact file name (see GET /api/videos). Leave both empty to use the first video."
    responses:
      200:
        description: Video registered (or already registered); returns its video_id
      400:
        description: Bad file name
      404:
        description: Video not found
    """
    upload = request.files.get("file")
    if upload is not None and upload.filename:
        filename = os.path.basename(upload.filename)  # only the name is used; the bytes are discarded
    elif request.is_json:
        data = request.get_json(silent=True)
        if data is None:
            return jsonify(error="Request body must be valid JSON"), 400
        filename = data.get("filename") or ""
    else:
        filename = request.form.get("filename") or ""
    if not filename:
        found = _list_videos()
        if not found:
            return jsonify(error="No videos found in videos-folder"), 404
        filename = found[0]
    # only plain file names inside videos-folder (blocks paths like ..\secret.mp4)
    if filename != os.path.basename(filename) or not filename.lower().endswith(VIDEO_EXTS):
        return jsonify(error="filename must be a video file name inside videos-folder"), 400
    path = _find_video(filename)
    if not path:
        return jsonify(error="Video not found in videos-folder"), 404

    return jsonify(_register(filename))


def _register(filename):
    """Register a file that is in videos-folder (nothing is copied). Same video again -> the same video_id."""
    path = _find_video(filename)
    store.init_db()
    fingerprint = _fingerprint(path)
    existing = store.find_video_by_fingerprint(fingerprint)
    if existing:
        info = store.get_video(existing)
        return dict(video_id=existing, filename=filename, status=info["status"], already_registered=True)
    video_id = re.sub(r"[^A-Za-z0-9]+", "-", os.path.splitext(filename)[0])[-40:].strip("-") + "-" + fingerprint[:8]
    store.add_video(video_id, path, fingerprint)
    try:  # in parallel with processing: a video the browser cannot play as it is gets its browser-safe copy now, so sections are ready when the answers are
        proxy.ensure(video_id, path, always=proxy.PROXY_ALL)
    except Exception:  # noqa: BLE001 - never block an upload
        traceback.print_exc()
    return dict(video_id=video_id, filename=filename, status="processing", already_registered=False,
                size_mb=round(os.path.getsize(path) / (1024 * 1024), 2))


def _hms(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


@app.post("/api/videos/process")
def process_video():
    """Queue a registered video for processing and return at once with a job_id. Stages: audio, transcribe, speakers, names, index. Each stage that already has a valid result file is skipped, so a job that was interrupted (server restart, crash) or failed continues from the stage that did not finish.
    ---
    consumes:
      - application/json
    parameters:
      - name: body
        in: body
        required: false
        schema:
          type: object
          example: {}
          properties:
            video_id: {type: string, example: "", description: "From /api/videos/select. Leave empty to use the first registered video."}
            force: {type: boolean, example: false, description: "true = rebuild the stored chunks even if already ready (same as redo [index])"}
            redo: {type: array, items: {type: string}, example: [], description: "Stages to run again even if their result exists: audio, transcribe, speakers, names, index. A stage also redoes every stage after it."}
            num_speakers: {type: integer, example: 2, description: "How many people talk, if you know (1-20). Strongly recommended: without it speaker detection can split one person into many."}
            language: {type: string, example: "mr", description: "Optional. The Indian language spoken (hi, mr, ...). Leave empty to detect it. English parts are always handled by the English model."}
    responses:
      202:
        description: Queued. Follow it with GET /api/jobs/{job_id} (or GET /api/videos/{video_id}/status)
      200:
        description: Already processed
      400:
        description: Bad num_speakers, language or redo
      404:
        description: Video not registered
      409:
        description: The video already has a queued or running job (its job_id is returned)
    """
    data = request.get_json(silent=True) or {}
    videos = store.list_videos()
    video_id = data.get("video_id") or (next(iter(videos), None))
    if not video_id or video_id not in videos:
        return jsonify(error="Video not registered. Use POST /api/videos/select first."), 404
    running = jobs.active(video_id)
    if running:
        return jsonify(video_id=video_id, job_id=running["id"], status=running["status"], error="Already queued or running"), 409
    redo = data.get("redo") or []
    if data.get("force"):
        redo = list(redo) + ["index"]
    if not isinstance(redo, list) or any(s not in jobs.STAGES for s in redo):
        return jsonify(error="redo must be a list of: " + ", ".join(jobs.STAGES)), 400
    if videos[video_id]["status"] == "ready" and not redo:
        return jsonify(video_id=video_id, status="ready", detail=videos[video_id].get("detail"), message="Already processed. Send force=true or redo to run again.")
    n = data.get("num_speakers")
    if n is not None and not (isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20):
        return jsonify(error="num_speakers must be a whole number from 1 to 20"), 400
    lang = data.get("language")
    if lang is not None and lang not in asr.INDIC_LANGS:
        return jsonify(error="language must be one of: " + ", ".join(asr.INDIC_LANGS)), 400
    job, created = jobs.enqueue(video_id, n, lang, redo)
    if not created:
        return jsonify(video_id=video_id, job_id=job["id"], status=job["status"], error="Already queued or running"), 409
    if not pipeline.servable(video_id):  # a video with an earlier index keeps answering while it is rebuilt
        store.set_status(video_id, "queued", "waiting in the job queue")
    return jsonify(video_id=video_id, job_id=job["id"], status="queued"), 202


# share of the whole job each stage takes (roughly, by time)
_STAGE_WEIGHT = {"audio": 5, "transcribe": 50, "speakers": 15, "names": 2, "index": 8, "summary": 20}


def _fraction(text):
    """'window 2 of 5: piece 3 of 20' -> 0.2 + (2/20)/5 ... i.e. how far inside the stage (0..1); 0 if the text has no 'x of y'."""
    pairs = [(int(a), int(b)) for a, b in re.findall(r"(\d+) of (\d+)", text or "") if int(b) > 0]
    if not pairs:
        return 0.0
    frac = 0.0
    for i in range(len(pairs) - 1, -1, -1):  # innermost 'piece n of m' first, then its window
        n, m = pairs[i]
        frac = min(1.0, (n - 1 + frac) / m) if "reused" not in (text or "") else min(1.0, n / m)
    return frac


def _percent(j):
    """(overall percent of the job, percent of the stage it is in, {stage: percent of each stage})."""
    per = {k: 0 for k in _STAGE_WEIGHT}
    if j["status"] == "done":
        return 100, 100, {k: 100 for k in per}
    total = sum(_STAGE_WEIGHT.values())
    done = 0.0
    stage_pct = 0
    for k, w in _STAGE_WEIGHT.items():
        st = (j["stages"] or {}).get(k) or {}
        if st.get("state") in ("done", "skipped"):
            done += w
            per[k] = 100
        elif k == j.get("stage") and j["status"] in ("running", "failed", "cancelled"):
            text = ""
            if k == "transcribe":
                text = (store.get_video(j["video_id"]) or {}).get("detail") or ""
            elif k == "speakers":
                text = diarize.get_status(j["video_id"]).get("detail") or ""
            text = text or st.get("detail") or ""
            f = _fraction(text)
            stage_pct = per[k] = int(f * 100)
            done += w * f
    return min(99, int(done * 100 / total)), stage_pct, per


_NOSPEECH_CACHE = {}


def _refine_error(video_id, error):
    """Jobs recorded before the silent/speechless distinction only say 'No speech was found in the video'.
    Look at the extracted audio once (remembered) and give the real reason."""
    if not error or error.strip() != "No speech was found in the video":
        return error
    wav = os.path.join(pipeline.WORK_DIR, re.sub(r"[^A-Za-z0-9._-]", "_", video_id or ""), "audio_16k.wav")
    try:
        key = (wav, os.path.getsize(wav))
        if key not in _NOSPEECH_CACHE:
            _NOSPEECH_CACHE[key] = pipeline._why_no_speech(wav)
        return _NOSPEECH_CACHE[key]
    except Exception:
        return error


def _job_json(j):
    out = {k: j[k] for k in ("id", "video_id", "status", "stage", "detail", "error", "attempts", "stages", "cancel")}
    if out["status"] == "failed":
        out["error"] = _refine_error(out["video_id"], out["error"])
        if out["detail"] and "No speech was found" in out["detail"]:
            out["detail"] = "failed at " + str(out["stage"]) + ": " + out["error"]
    out["job_id"] = out.pop("id")
    out["percent"], out["stage_percent"], out["stage_percents"] = _percent(j)
    out["params"] = {k: v for k, v in j["params"].items() if k != "redo"} | {"redo": j["params"].get("redo", [])}
    for k in ("created", "started", "finished"):
        out[k] = datetime.fromtimestamp(j[k]).isoformat(timespec="seconds") if j[k] else None
    return out


@app.get("/api/jobs/<job_id>")
def get_job(job_id):
    """One job: status (queued, running, done, failed, cancelled), the current stage and what happened in each stage (running, done, skipped, failed).
    ---
    parameters:
      - name: job_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: The job
      404:
        description: No such job
    """
    j = jobs.get(job_id)
    return (jsonify(_job_json(j)), 200) if j else (jsonify(error="No such job"), 404)


@app.get("/api/jobs")
def list_jobs():
    """Recent jobs, newest first.
    ---
    parameters:
      - {name: video_id, in: query, type: string, required: false}
      - {name: status, in: query, type: string, required: false, enum: [queued, running, done, failed, cancelled]}
      - {name: limit, in: query, type: integer, required: false, default: 50}
    responses:
      200:
        description: List of jobs
    """
    items = jobs.list_jobs(request.args.get("video_id"), request.args.get("status"), request.args.get("limit", 50, type=int))
    return jsonify(count=len(items), jobs=[_job_json(j) for j in items])


@app.post("/api/jobs/<job_id>/cancel")
def cancel_job(job_id):
    """Cancel a job. A queued job is cancelled at once; a running one stops at the end of its current stage. Finished stages are kept, so a later retry continues from them.
    ---
    parameters:
      - {name: job_id, in: path, type: string, required: true}
    responses:
      200:
        description: The job after the request
      404:
        description: No such job
    """
    j = jobs.request_cancel(job_id)
    if j and j["status"] == "cancelled":  # cancelled before it started: the video gets its earlier status back
        pipeline.restore_status(j["video_id"], "cancelled", "the job was cancelled (start it again to resume)")
    return (jsonify(_job_json(j)), 200) if j else (jsonify(error="No such job"), 404)


@app.post("/api/jobs/<job_id>/retry")
def retry_job(job_id):
    """Queue a failed or cancelled job again. It continues from the stages that are already done.
    ---
    parameters:
      - {name: job_id, in: path, type: string, required: true}
    responses:
      202:
        description: Queued again
      404:
        description: No such job
      409:
        description: The job is not failed or cancelled, or the video has another active job
    """
    j, err = jobs.retry(job_id)
    if j is None:
        return jsonify(error="No such job"), 404
    if err:
        return jsonify(error=err), 409
    if not pipeline.servable(j["video_id"]):
        store.set_status(j["video_id"], "queued", "waiting in the job queue")
    return jsonify(_job_json(j)), 202


@app.get("/api/videos/<video_id>/status")
def video_status(video_id):
    """Progress of a video: processing step, details, whether it is ready, and its latest job.
    ---
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: Current status
      404:
        description: Video not registered
    """
    info = store.get_video(video_id)
    if not info:
        return jsonify(error="Video not registered"), 404
    status = info["status"]
    job = jobs.latest(video_id)
    running = bool(job and job["status"] in jobs.ACTIVE)
    return jsonify(video_id=video_id, status=status, detail=info.get("detail"), running=running,
                   job_id=job["id"] if job else None, job_status=job["status"] if job else None,
                   stage=job["stage"] if job else None,
                   percent=_percent(job)[0] if job else None, stage_percent=_percent(job)[1] if job else None,
                   stage_percents=_percent(job)[2] if job else None)


_STAGE_WORDS = {"audio": "extracting the audio", "transcribe": "speech to text", "speakers": "speaker detection", "names": "finding the speakers' names",
                "index": "building the search index", "summary": "writing the overview"}


def _no_overview(video_id):
    """404 for a video without an overview, in plain words that say WHY: still processing (with the step and percent), stopped, or never started."""
    job = jobs.latest(video_id)
    if job and job["status"] in jobs.ACTIVE:
        word = _STAGE_WORDS.get(job.get("stage") or "", "processing")
        pct = _percent(job)[0]
        msg = ("Still being processed: " + word + (f" ({int(pct)}% of the video done overall)" if pct is not None else "") + ". This page fills in by itself when it is ready.")
        return jsonify(error=msg, state="running", stage=job.get("stage"), percent=pct), 404
    if job and job["status"] == "failed":
        word = _STAGE_WORDS.get(job.get("stage") or "", "processing")
        why = re.sub(r"^failed at \w+:\s*", "", str(job.get("error") or job.get("detail") or "")).strip()
        return jsonify(error="Processing stopped at " + word + (": " + why[:200] if why else ".") + " Open the Jobs tab to try again.", state="failed", stage=job.get("stage")), 404
    return jsonify(error="This video has not been processed yet. Open the Jobs tab to start it.", state="none"), 404


@app.get("/api/videos/<video_id>/summary")
def video_summary(video_id):
    """The whole-video overview and the summary of every section (made once, as the last step of processing).
    ---
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: overview, sections (start_sec, end_sec, summary), current (false if the index was rebuilt since)
      404:
        description: Video not registered, or no overview made yet
    """
    if not store.get_video(video_id):
        return jsonify(error="Video not registered"), 404
    s = summarize.load(video_id)
    if not s:
        return _no_overview(video_id)
    sections = [dict(x, start=_hms(x["start_sec"]), end=_hms(x["end_sec"])) for x in s["sections"]]
    return jsonify(video_id=video_id, overview=s["overview"], sections=sections, current=summarize.is_current(video_id))


@app.get("/api/videos/<video_id>/media")
def video_media(video_id):
    """The original video file, for the player. Supports Range requests, so the player can jump to any second without downloading the whole file.
    ---
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: the video file (206 for a partial range)
      404:
        description: Video not registered, or its file is no longer on disk
    """
    info = store.get_video(video_id)
    path = info and info.get("file_path")
    if not path or not os.path.isfile(path):
        return jsonify(error="The original video file is not available."), 404
    mime = mimetypes.guess_type(path)[0] or "video/mp4"
    return send_file(path, mimetype=mime, conditional=True, max_age=0)


_GAIN_CACHE = {}
_TARGET_MEAN_DB = -20.0  # speech that is comfortable on laptop speakers


def _section_gain(path, a, b):
    """How much louder (in dB, 0 to 24) a section should be played so speech reaches a normal level. Some recordings are very quiet
    (a lecture at -37 dB average sounds like no sound at all). Measured with ffmpeg on the audio of the section only (at most 60 s of it)."""
    key = (path, int(a), int(b))
    if key in _GAIN_CACHE:
        return _GAIN_CACHE[key]
    out = {"gain_db": 0.0, "mean_db": None, "max_db": None}
    try:
        r = subprocess.run([pipeline.ffmpeg_exe(), "-hide_banner", "-ss", f"{max(0.0, a):.2f}", "-t", f"{max(1.0, min(b - a, 60.0)):.2f}", "-i", path,
                            "-vn", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
        peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stderr)
        if mean:
            out["mean_db"] = float(mean.group(1)); out["max_db"] = float(peak.group(1)) if peak else None
            out["gain_db"] = round(max(0.0, min(24.0, _TARGET_MEAN_DB - out["mean_db"])), 1)
    except (OSError, subprocess.SubprocessError):
        pass
    if len(_GAIN_CACHE) > 500:
        _GAIN_CACHE.clear()
    _GAIN_CACHE[key] = out
    return out


@app.get("/api/videos/<video_id>/media/gain")
def video_media_gain(video_id):
    """How much louder a section should be played (dB), so a very quiet recording is still audible. Used by the player.
    ---
    parameters:
      - {name: video_id, in: path, type: string, required: true}
      - {name: from, in: query, type: number, required: true}
      - {name: to, in: query, type: number, required: true}
    responses:
      200: {description: "gain_db (0-24), mean_db and max_db of the section"}
      400: {description: "bad from/to"}
      404: {description: "file not available"}
    """
    info = store.get_video(video_id)
    path = info and info.get("file_path")
    if not path or not os.path.isfile(path):
        return jsonify(error="The original video file is not available."), 404
    try:
        a = float(request.args.get("from", "")); b = float(request.args.get("to", ""))
    except ValueError:
        return jsonify(error="from and to must be numbers (seconds)"), 400
    return jsonify(_section_gain(path, a, b))


_CLIP_DIR = proxy.CLIP_DIR  # every section as its own small MP4: cut in advance after processing, or on the first tap
_CLIP_LOCK = threading.Lock()
_CLIP_KEEP = 3000


def _clip_args(video_id, request_args):
    """(path, from, to, key, error response) for a clip request."""
    info = store.get_video(video_id)
    path = info and info.get("file_path")
    if not path or not os.path.isfile(path):
        return None, 0, 0, None, (jsonify(error="The original video file is not available."), 404)
    try:
        a = max(0.0, float(request_args.get("from", "")))
        b = float(request_args.get("to", ""))
    except ValueError:
        return None, 0, 0, None, (jsonify(error="from and to must be numbers (seconds)"), 400)
    if not b > a:
        return None, 0, 0, None, (jsonify(error="to must be after from"), 400)
    b = min(b, a + 20 * 60)  # a section is at most 20 minutes
    key = proxy.clip_key(video_id, a, b)
    return path, a, b, key, None


@app.route("/api/videos/<video_id>/media/clip/prepare", methods=["GET", "POST"])
def video_media_clip_prepare(video_id):
    """How to play ONE section in the browser. state "native": the original plays as it is (jump to the second). state "building": the video is
    being converted once to a browser-safe copy (progress 0-1; ask again). state "ready": the section is cut out and can be played from /media/clip.
    A video that every browser plays (H.264 + AAC) needs no conversion. Otherwise the whole video is converted once, in the background, as soon as
    it is processed; after that a section is cut out of the copy without re-encoding (about a second).
    ---
    parameters:
      - {name: video_id, in: path, type: string, required: true}
      - {name: from, in: query, type: number, required: true, description: "section start, seconds"}
      - {name: to, in: query, type: number, required: true, description: "section end, seconds (at most 20 minutes after from)"}
      - {name: force, in: query, type: integer, description: "1 = the browser could not play the original: use the converted copy"}
    responses:
      200: {description: "state (native, building, ready or error) and progress 0-1"}
      400: {description: "bad from/to"}
      404: {description: "file not available"}
    """
    path, a, b, key, err = _clip_args(video_id, request.args)
    if err:
        return err
    force = request.args.get("force") == "1"
    st = proxy.ensure(video_id, path, force=force)
    if st["state"] == "not_needed":
        return jsonify(state="native", progress=1.0)
    if st["state"] != "ready":
        return jsonify(state=st["state"], progress=st.get("progress", 0.0), error=st.get("error"))
    out = os.path.join(_CLIP_DIR, key + ".mp4")
    if not os.path.isfile(out):
        with _CLIP_LOCK:
            if not os.path.isfile(out):
                try:
                    proxy.cut(video_id, a, b, out)
                except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                    return jsonify(state="error", progress=0, error=str(e)[:200]), 200
                files = sorted((os.path.join(_CLIP_DIR, f) for f in os.listdir(_CLIP_DIR) if f.endswith(".mp4") and not f.endswith(".part.mp4")), key=os.path.getmtime)
                for old in files[:-_CLIP_KEEP]:  # keep the newest clips only
                    try:
                        os.remove(old)
                    except OSError:
                        pass
    return jsonify(state="ready", progress=1.0)


@app.get("/api/videos/<video_id>/media/clip")
def video_media_clip(video_id):
    """One section cut out of the browser-safe copy by /media/clip/prepare (a normal MP4 that is exactly that section: it has a length and can be sought).
    ---
    parameters:
      - {name: video_id, in: path, type: string, required: true}
      - {name: from, in: query, type: number, required: true}
      - {name: to, in: query, type: number, required: true}
    responses:
      200: {description: "video/mp4 (206 for a partial range)"}
      404: {description: "file not available"}
      409: {description: "not made yet: call /media/clip/prepare first"}
    """
    path, a, b, key, err = _clip_args(video_id, request.args)
    if err:
        return err
    out = os.path.join(_CLIP_DIR, key + ".mp4")
    if not os.path.isfile(out):
        return jsonify(error="This section is not ready yet. Call /media/clip/prepare first."), 409
    return send_file(out, mimetype="video/mp4", conditional=True, max_age=0)


@app.get("/api/videos/<video_id>/transcript")
def video_transcript(video_id):
    """The whole video text in time order, from 00:00:00 to the end. No query and no top_k.
    ---
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
      - name: view
        in: query
        type: string
        enum: [chunks, segments, turns]
        default: chunks
        description: "chunks = the stored passages (one speaker turn each, with name headers; long monologues are cut into overlapping pieces). segments = the raw short transcript lines (no overlap). turns = who spoke what: one item per speaker turn with a speaker label (needs the video to be processed first (POST /api/videos/process))."
      - name: speakers
        in: query
        type: boolean
        default: false
        description: "With view=chunks: also add a 'turns' list to every chunk, splitting its text by speaker (needs the video to be processed first)."
      - name: from_sec
        in: query
        type: integer
        required: false
        description: Only items that start at or after this second
      - name: to_sec
        in: query
        type: integer
        required: false
        description: Only items that start before this second
    responses:
      200:
        description: All items in time order
      404:
        description: Video or raw transcript not found
      409:
        description: Video is not processed yet
    """
    info = store.get_video(video_id)
    if not info:
        return jsonify(error="Video not registered"), 404
    if info["status"] != "ready" and not pipeline.servable(video_id):
        return jsonify(error="Video is not processed yet", status=info["status"]), 409
    view = request.args.get("view", "chunks")
    if view not in ("chunks", "segments", "turns"):
        return jsonify(error="view must be chunks, segments or turns"), 400
    from_sec = request.args.get("from_sec", type=int)
    to_sec = request.args.get("to_sec", type=int)
    want_speakers = view == "turns" or request.args.get("speakers", "").lower() in ("1", "true", "yes")

    raw = pipeline.load_transcript(video_id)
    speakers = diarize.load_speakers(video_id)
    if want_speakers:
        if speakers is None:
            return jsonify(error="Speakers not found yet. Run POST /api/videos/process (speaker detection is one of its steps).",
                           diarization=diarize.get_status(video_id)), 409
        if raw is None:
            return jsonify(error="Raw transcript file not found"), 404

    if view == "chunks":
        items = [{"start_sec": c["start_sec"], "end_sec": c["end_sec"], "text": c["text"],
                  "speaker_name": c.get("speaker_name"), "speaker_role": c.get("speaker_role"),
                  "speakers": c.get("speakers"), "turn_id": c.get("turn_id")} for c in store.list_chunks(video_id)]
        if want_speakers:
            for c in items:  # the transcript lines this chunk was made from, split by speaker
                lines = [s for s in raw if s["start"] >= c["start_sec"] and s["end"] <= c["end_sec"] + 0.01]
                kept, size = [], 0
                for s in lines:
                    if size >= len(c["text"]):
                        break
                    kept.append(s)
                    size += len(s["text"].strip()) + 1
                c["turns"] = [{"speaker": t["speaker"], "start": _hms(t["start"]), "end": _hms(t["end"]), "text": t["text"]}
                              for t in diarize.merge_turns(kept, speakers)]
                diarize.apply_names(video_id, c["turns"])  # real names where they were identified
    elif view == "segments":
        if raw is None:
            return jsonify(error="Raw transcript file not found"), 404
        items = [{"start_sec": round(s["start"], 1), "end_sec": round(s["end"], 1), "text": s["text"]} for s in raw]
    else:  # turns
        items = [{"start_sec": t["start"], "end_sec": t["end"], "speaker": t["speaker"], "text": t["text"]}
                 for t in diarize.merge_turns(raw, speakers)]
        diarize.apply_names(video_id, items)  # real names where they were identified
    if from_sec is not None:
        items = [i for i in items if i["start_sec"] >= from_sec]
    if to_sec is not None:
        items = [i for i in items if i["start_sec"] < to_sec]
    for i in items:
        i["start"], i["end"] = _hms(i["start_sec"]), _hms(i["end_sec"])
    return jsonify(video_id=video_id, view=view, count=len(items), items=items)


@app.get("/api/videos/<video_id>/speakers")
def get_speakers(video_id):
    """The speaker names saved for a video. 'stale' is true if speaker detection was run again since the names were made (names are then not applied; process the video again).
    ---
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: The names
      404:
        description: Video not registered, or no names saved yet
    """
    if not store.get_video(video_id):
        return jsonify(error="Video not registered"), 404
    names = diarize.load_names(video_id)
    if names is None:
        return jsonify(error="No names yet. They are made by POST /api/videos/process."), 404
    return jsonify(video_id=video_id, **names)


@app.put("/api/videos/<video_id>/speakers")
def set_speaker_names(video_id):
    """Correct the names by hand. A manual name always beats the LLM's guess.
    ---
    consumes:
      - application/json
    parameters:
      - name: video_id
        in: path
        type: string
        required: true
      - name: body
        in: body
        required: true
        schema:
          type: object
          example: {"Speaker 1": "Vinh Giang", "Speaker 2": "Raj Shamani"}
    responses:
      200:
        description: Saved
      400:
        description: Body must be a JSON object of speaker label -> name
      404:
        description: Video not registered
      409:
        description: Speaker detection has not been run yet
    """
    if not store.get_video(video_id):
        return jsonify(error="Video not registered"), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        return jsonify(error='Send a JSON object like {"Speaker 1": "Name"}'), 400
    try:
        names = diarize.set_names(video_id, data)
    except diarize.DiarizeError as e:
        return jsonify(error=str(e)), 409 if "speaker detection first" in str(e) else 400
    try:  # the new names go into the stored passages at once, so the transcript and the answers use them without a Rebuild
        relabeled = pipeline.relabel_index(video_id)
    except Exception as e:
        print(f"[speakers] could not update the stored passages: {e}", flush=True)
        relabeled = None
    return jsonify(video_id=video_id, relabeled=relabeled, **names)


# ---------- Internal Report: a management report of the chat, as a Word file ----------
def _report_err(e):
    return jsonify(error=str(e), code=e.code), e.status


@app.get("/api/report/draft")
def report_draft():
    """The last report written for a chat (what the Report tab shows), or null. ?conversation_id="""
    o, err = _need_owner()
    if err:
        return err
    return jsonify(draft=reportgen.get_draft(o, request.args.get("conversation_id", "")))


@app.post("/api/report/compose")
def report_compose():
    """Write (or refresh) the management report of a chat. Body: {conversation_id, messages: [{role, content, sources?}], video_title?, force?}.
    Answers from the saved draft when the chat has not grown, and not more often than every 20 s for one chat."""
    o, err = _need_owner()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("messages"), list):
        return jsonify(error="Send the chat as messages: [{role, content}]", code="bad_request"), 400
    try:
        return jsonify(**reportgen.compose(o, str(data.get("conversation_id") or ""), data["messages"], str(data.get("video_title") or "")[:200], bool(data.get("force")),
                                              data.get("session_id") if memory.valid_id(str(data.get("session_id") or "")) else None))
    except reportdoc.ReportError as e:
        return _report_err(e)


@app.post("/api/report/command")
def report_command():
    """The Internal Report connector's command channel: the user's instruction (typed as "/report make it more professional") is applied to the
    saved report of the chat, end to end, and lasting preferences are remembered for every later update.
    Body: {conversation_id, instruction, messages?, video_title?, session_id?} -> {draft, note}"""
    o, err = _need_owner()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    sid = str(data.get("session_id") or "")
    try:
        return jsonify(**reportgen.command(o, str(data.get("conversation_id") or ""), data.get("instruction"), data.get("messages") if isinstance(data.get("messages"), list) else None,
                                           str(data.get("video_title") or "")[:200], sid if memory.valid_id(sid) else None))
    except reportdoc.ReportError as e:
        return _report_err(e)


@app.get("/api/report/file")
def report_file():
    """Download the report written for a chat as a Word file (.docx). ?conversation_id=
    Uses the saved draft (the Report tab keeps it up to date); nothing is sent to any other service."""
    o, err = _need_owner()
    if err:
        return err
    draft = reportgen.get_draft(o, request.args.get("conversation_id", ""))
    if not draft:
        return jsonify(error="There is no report for this chat yet. Open the Report tab and wait for it to be written.", code="no_draft"), 404
    return Response(reportdoc.build_docx(draft["report"]), mimetype=reportdoc.DOCX_MIME,
                    headers={"Content-Disposition": 'attachment; filename="' + reportdoc.file_name(draft["report"]) + '"'})


for _problem in gdrive.production_problems():  # only when APP_ENV=production: tells the administrator what would break on a hosted site
    print("[config warning] " + _problem, flush=True)

if __name__ == "__main__":
    import resources

    resources.lower_priority()  # processing never makes the rest of the computer slow
    # The debug reloader restarts the server whenever a file changes and watches every file: it is off unless asked for
    # (FLASK_RELOAD=1 for development). The debugger page is also off by default (FLASK_DEBUG=1 turns it on).
    reload_on = os.getenv("FLASK_RELOAD", "0") == "1"
    # the job worker lives in the process that actually serves requests (with the reloader that is the child)
    if os.getenv("RUN_WORKER", "1") == "1" and (not reload_on or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        jobs.start_worker_thread()
    app.run(host=os.getenv("APP_HOST", "127.0.0.1"), port=int(os.getenv("APP_PORT", "8000")), debug=os.getenv("FLASK_DEBUG", "0") == "1", use_reloader=reload_on, threaded=True)
