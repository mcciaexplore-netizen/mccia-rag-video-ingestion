"""Saved conversations and their messages (the ChatGPT-style history). Works on SQLite or PostgreSQL via db.py.

Every function takes `owner`, a random id each browser makes for itself, and only ever touches that owner's rows.
(This keeps people's chats apart but is NOT security: anyone who knows an owner id can read those chats. Real
privacy needs login, which is a later phase.)
"""
import json
import re
import uuid

import db

_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def valid_id(x):
    return bool(x) and bool(_ID.match(str(x)))


def make_title(text):
    t = re.sub(r"\s+", " ", text or "").strip()
    return (t[:57] + "...") if len(t) > 60 else (t or "New chat")


def _load(s):
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


def _message(r):
    meta = _load(r.get("meta_json")) or {}
    m = {"id": r["id"], "role": r["role"], "content": r["content"], "at": r["at_ms"]}
    if r.get("sources_json"):
        m["sources"] = _load(r["sources_json"])
    for k_db, k_ui in (("filtered_by", "filteredBy"), ("whole_video", "wholeVideo"), ("retrieval", "retrieval"), ("error", "error"), ("format", "format")):
        if meta.get(k_db) is not None:
            m[k_ui] = meta[k_db]
    return m


def _conv(r, count=None):
    c = {"id": r["id"], "title": r["title"], "video": _load(r.get("video_json")) or ({"video_id": r["video_id"]} if r.get("video_id") else None),
         "sessionId": r["session_id"], "pinned": bool(r["pinned"]), "created": r["created_ms"], "updated": r["updated_ms"]}
    if count is not None:
        c["count"] = count
    return c


def list_conversations(owner, limit=500):
    rows = db.query(
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS n "
        "FROM conversations c WHERE c.owner = ? ORDER BY c.updated_ms DESC LIMIT ?", (owner, limit))
    return [_conv(r, count=r["n"]) for r in rows]


def get(owner, conv_id, messages=True):
    if not messages:
        rows = db.query("SELECT * FROM conversations WHERE id = ? AND owner = ?", (conv_id, owner))
        return _conv(rows[0]) if rows else None
    rows, msgs = db.query_many([("SELECT * FROM conversations WHERE id = ? AND owner = ?", (conv_id, owner)),  # one round trip for both
                                ("SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq", (conv_id,))])
    if not rows:
        return None
    conv = _conv(rows[0])
    conv["messages"] = [_message(r) for r in msgs]
    conv["count"] = len(conv["messages"])
    return conv


def create(owner, conv_id=None, video=None, title=None, session_id=None, created=None):
    """Create a conversation (or return the one that already has this id for this owner). One round trip."""
    conv_id = conv_id or uuid.uuid4().hex
    if not valid_id(conv_id):
        raise ValueError("conversation id must be 8-64 letters, digits, - or _")
    now = db.now_ms()
    _, rows = db.run_ex(
        [("INSERT INTO conversations (id, owner, title, video_id, video_json, session_id, pinned, created_ms, updated_ms) VALUES (?,?,?,?,?,?,0,?,?) "
          "ON CONFLICT (id) DO NOTHING",
          (conv_id, owner, make_title(title) if title else "New chat", (video or {}).get("video_id"),
           json.dumps(video) if video else None, session_id, created or now, created or now))],
        select=("SELECT * FROM conversations WHERE id = ?", (conv_id,)))
    if rows[0]["owner"] != owner:
        raise ValueError("that conversation id belongs to someone else")
    return _conv(rows[0])


def add_message(owner, conv_id, role, content, sources=None, meta=None, at=None, msg_id=None):
    """Append one message. Returns its stored form. The first user question becomes the chat title. One round trip."""
    at = at or db.now_ms()
    msg_id = msg_id or uuid.uuid4().hex
    stmts = [("INSERT INTO messages (id, conversation_id, role, content, sources_json, meta_json, at_ms) "
              "SELECT ?,?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM conversations WHERE id = ? AND owner = ?)",
              (msg_id, conv_id, role, content, json.dumps(sources) if sources else None, json.dumps(meta) if meta else None, at, conv_id, owner)),
             ("UPDATE conversations SET updated_ms = ? WHERE id = ? AND owner = ?", (max(at, db.now_ms()), conv_id, owner))]
    if role == "user":
        stmts.append(("UPDATE conversations SET title = ? WHERE id = ? AND owner = ? AND title = 'New chat'", (make_title(content), conv_id, owner)))
    counts, _ = db.run_ex(stmts)
    if counts[0] == 0:
        raise KeyError("no such conversation")
    return {"id": msg_id, "role": role, "content": content, "at": at}


def update(owner, conv_id, title=None, pinned=None, session_id=None, video=None):
    if not get(owner, conv_id, messages=False):
        return None
    sets, params = [], []
    if title is not None:
        sets.append("title = ?"); params.append(make_title(title))
    if pinned is not None:
        sets.append("pinned = ?"); params.append(1 if pinned else 0)
    if session_id is not None:
        sets.append("session_id = ?"); params.append(session_id)
    if video is not None:
        sets += ["video_id = ?", "video_json = ?"]; params += [video.get("video_id"), json.dumps(video)]
    if sets:  # pinning or renaming does not move the chat in the list: "updated" only changes when a message is added
        db.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ? AND owner = ?", (*params, conv_id, owner))
    return get(owner, conv_id, messages=False)


def delete(owner, conv_id):
    n = db.run([("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE id = ? AND owner = ?)", (conv_id, owner)),
                ("DELETE FROM conversations WHERE id = ? AND owner = ?", (conv_id, owner))])
    return n > 0


def delete_all(owner):
    db.run([("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE owner = ?)", (owner,)),
            ("DELETE FROM conversations WHERE owner = ?", (owner,))])


def import_many(owner, convs):
    """One-time import of chats that so far lived only in the browser (localStorage). Existing ids are skipped,
    so importing twice does nothing. Returns how many conversations were added."""
    added = 0
    for c in convs or []:
        cid = str(c.get("id") or "")
        if not valid_id(cid) or get(owner, cid, messages=False) or db.query("SELECT 1 AS x FROM conversations WHERE id = ?", (cid,)):
            continue
        conv = create(owner, cid, video=c.get("video"), title=c.get("title"), session_id=c.get("sessionId"), created=c.get("created"))
        base = int(c.get("updated") or db.now_ms()) - len(c.get("messages") or [])
        for i, m in enumerate(c.get("messages") or []):
            role = "user" if m.get("role") == "user" else "bot"
            meta = {k_db: m.get(k_ui) for k_db, k_ui in (("filtered_by", "filteredBy"), ("whole_video", "wholeVideo")) if m.get(k_ui) is not None}
            add_message(owner, conv["id"], role, str(m.get("content") or ""), sources=m.get("sources"), meta=meta or None, at=int(m.get("at") or base + i))
        if c.get("pinned"):
            update(owner, conv["id"], pinned=True)
        if c.get("updated"):  # keep the original place in the list
            db.execute("UPDATE conversations SET updated_ms = ? WHERE id = ?", (int(c["updated"]), conv["id"]))
        added += 1
    return added
