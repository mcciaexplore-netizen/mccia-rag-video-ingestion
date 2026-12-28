"""Persistent chat context: the database is the single source of truth for a conversation ("thread") and its memory.

A thread is a row of `conversations` (id = thread_id, owner = the user); its messages are in `messages`, ordered by `seq`.
Nothing about a chat lives in a loose file any more (memory.py's JSON files stay only for requests that carry no conversation id).

  * pinned_summary + summary_upto_seq   the old part of the chat, folded into a summary in BATCHES (never every turn);
                                        the "active tail" is every message with seq > summary_upto_seq, replayed exactly.
  * Reopening a chat rebuilds the same tail from the watermark (never "the last N messages"), so the start of the prompt is
    byte for byte what it was when the user left, which is what makes provider prefix caching work.
  * Archived turns (seq <= watermark) are still searchable: full-text search (FTS5 on SQLite, tsvector on Postgres) finds an
    exact name, number or identifier from an early turn and puts it at the END of the prompt, only when the question needs it.
  * Every query is limited to the owner and the thread: nothing crosses between users or chats.
  * Reading never changes the order of the chat list: only appending a message moves a chat (conversations.updated_ms).

Settings (env, optional): CTX_COMPACT_AFTER_MSGS (14), CTX_COMPACT_BATCH_MSGS (8), CTX_TAIL_CHARS (24000),
CTX_EPISODIC_CHARS (3000), CTX_RECALL_LIMIT (3).
"""
import json
import os
import re
import threading
from dataclasses import dataclass, field

import db
import llm

COMPACT_AFTER = int(os.getenv("CTX_COMPACT_AFTER_MSGS", "14"))   # more unsummarised messages than this -> fold the oldest batch
COMPACT_BATCH = max(2, int(os.getenv("CTX_COMPACT_BATCH_MSGS", "8")) // 2 * 2)  # an even number, so a question never loses its answer
TAIL_CHARS = int(os.getenv("CTX_TAIL_CHARS", "24000"))           # or the tail is bigger than this many characters
EPISODIC_CHARS = int(os.getenv("CTX_EPISODIC_CHARS", "3000"))    # room for recalled old turns in one prompt
RECALL_LIMIT = int(os.getenv("CTX_RECALL_LIMIT", "3"))
SUMMARY_MAX = 2500
MAX_CITED = 24

_compacting = set()
_compact_lock = threading.Lock()


class ThreadNotFound(Exception):
    pass


@dataclass
class ThreadRecord:
    thread_id: str
    user_id: str
    title: str
    video_id: str | None
    pinned_summary: str
    summary_upto_seq: int
    created_ms: int
    last_active_ms: int


@dataclass
class RehydratedState:
    thread: ThreadRecord
    tail: list = field(default_factory=list)          # [{seq, role, content, sources}] in order
    cited_chunks: list = field(default_factory=list)  # [{key, video_id, start_sec, text, from_store}]


def _record(r):
    return ThreadRecord(thread_id=r["id"], user_id=r["owner"], title=r["title"], video_id=r.get("video_id"),
                        pinned_summary=r.get("pinned_summary") or "", summary_upto_seq=int(r.get("summary_upto_seq") or 0),
                        created_ms=r["created_ms"], last_active_ms=r["updated_ms"])


def _own(owner, thread_id):
    rows = db.query("SELECT * FROM conversations WHERE id = ? AND owner = ?", (thread_id, owner))
    if not rows:
        raise ThreadNotFound(f"no such conversation: {thread_id}")
    return rows[0]


# ---------- 1. find a thread (read only) ----------
def resolve_thread(owner, thread_id=None, recency_offset=None):
    """The thread with this id, or the Nth most recent one (0 = newest, 9 = the 10th most recent chat). Never changes anything."""
    if thread_id:
        return _record(_own(owner, thread_id))
    if recency_offset is None or int(recency_offset) < 0:
        raise ValueError("give a thread_id or a recency_offset (0 or more)")
    rows = db.query("SELECT * FROM conversations WHERE owner = ? ORDER BY updated_ms DESC, id DESC LIMIT 1 OFFSET ?",
                    (owner, int(recency_offset)))
    if not rows:
        raise ThreadNotFound(f"you have fewer than {int(recency_offset) + 1} conversations")
    return _record(rows[0])


# ---------- 2. rebuild the saved state ----------
def _loads(s, default):
    try:
        return json.loads(s) if s else default
    except ValueError:
        return default


def tail_messages(owner, thread_id, after_seq=0):
    """The active tail: every message after the watermark, oldest first (owner checked in the same query)."""
    rows = db.query("SELECT m.seq, m.role, m.content, m.sources_json FROM messages m JOIN conversations c ON c.id = m.conversation_id "
                    "WHERE c.id = ? AND c.owner = ? AND m.seq > ? ORDER BY m.seq ASC", (thread_id, owner, int(after_seq)))
    return [{"seq": int(r["seq"]), "role": r["role"], "content": r["content"], "sources": _loads(r.get("sources_json"), [])} for r in rows]


def _cited(video_id, tail):
    """The passages the tail's answers were built from, fetched straight from the vector store by (video, start time): nothing is
    embedded again. A passage that no longer exists falls back to the snippet saved with the message."""
    from vstore import get_chunk_at
    seen, out = set(), []
    for m in tail:
        for s in m["sources"] or []:
            vid = s.get("video_id") or video_id
            if vid is None or s.get("start_sec") is None:
                continue
            key = f"{vid}@{s['start_sec']}"
            if key in seen:
                continue
            seen.add(key)
            try:
                hit = get_chunk_at(vid, s["start_sec"])
            except Exception:  # noqa: BLE001 - a missing index must not break reopening a chat
                hit = None
            out.append({"key": key, "video_id": vid, "start_sec": s["start_sec"], "from_store": bool(hit),
                        "text": (hit or {}).get("text") or s.get("text") or ""})
            if len(out) >= MAX_CITED:
                return out
    return out


def rehydrate_thread_state(owner, thread_id):
    row = _own(owner, thread_id)
    thread = _record(row)
    tail = tail_messages(owner, thread_id, thread.summary_upto_seq)
    return RehydratedState(thread=thread, tail=tail, cited_chunks=_cited(thread.video_id, tail))


def session_view(owner, thread_id, video_id=None):
    """The thread in the shape memory.py uses ({summary, turns}), so the rest of /ask works unchanged. The summary is the pinned
    summary; turns are ALL question/answer pairs after the watermark (no "last N" cut, which keeps the prompt prefix stable).
    A question whose answer is not saved yet (the one being asked right now) is left out."""
    row = _own(owner, thread_id)
    if video_id and row.get("video_id") not in (None, video_id):
        return {"session_id": thread_id, "video_id": video_id, "summary": "", "turns": [], "watermark": 0}  # the chat moved to another video
    msgs = tail_messages(owner, thread_id, row.get("summary_upto_seq") or 0)
    turns, i = [], 0
    while i < len(msgs) - 1:
        if msgs[i]["role"] == "user" and msgs[i + 1]["role"] != "user":
            turns.append({"question": msgs[i]["content"], "answer": msgs[i + 1]["content"]})
            i += 2
        else:
            i += 1
    return {"session_id": thread_id, "video_id": row.get("video_id"), "summary": row.get("pinned_summary") or "", "turns": turns,
            "watermark": int(row.get("summary_upto_seq") or 0)}


# ---------- 3. recall from the folded part of the chat ----------
def _terms(text):
    seen, out = set(), []
    for w in re.findall(r"\w+", text or "", re.UNICODE):
        w = w.lower()
        if len(w) >= 2 and w not in seen:
            seen.add(w)
            out.append(w)
    return out[:12]


def recall(owner, thread_id, query, upto_seq, limit=None):
    """Up to `limit` archived messages (seq <= upto_seq) of THIS thread that best match the words of the query. [] when nothing is archived."""
    limit = limit or RECALL_LIMIT
    terms = _terms(query)
    if not upto_seq or not terms:
        return []
    _own(owner, thread_id)  # the thread must belong to this user before anything is searched
    if db.is_pg():
        rows = db.query("SELECT seq, role, content FROM messages WHERE conversation_id = ? AND seq <= ? "
                        "AND to_tsvector('simple', content) @@ websearch_to_tsquery('simple', ?) "
                        "ORDER BY ts_rank(to_tsvector('simple', content), websearch_to_tsquery('simple', ?)) DESC, seq ASC LIMIT ?",
                        (thread_id, int(upto_seq), " or ".join(terms), " or ".join(terms), limit))
    else:
        try:
            rows = db.query("SELECT seq, content FROM messages_fts WHERE messages_fts MATCH ? AND conversation_id = ? "
                            "AND CAST(seq AS INTEGER) <= ? ORDER BY rank LIMIT ?",
                            (" OR ".join('"' + t + '"' for t in terms), thread_id, int(upto_seq), limit))
        except Exception:  # noqa: BLE001 - no FTS5 in this SQLite: plain search
            like = " OR ".join("lower(content) LIKE ?" for _ in terms)
            rows = db.query(f"SELECT seq, content FROM messages WHERE conversation_id = ? AND seq <= ? AND ({like}) ORDER BY seq LIMIT ?",
                            (thread_id, int(upto_seq), *[f"%{t}%" for t in terms], limit))
    return [{"seq": int(r["seq"]), "content": r["content"]} for r in rows]


def fit_episodic(snippets, budget=None):
    """The recalled turns that fit the budget, in chat order. When there are too many the oldest snippet goes first."""
    budget = budget or EPISODIC_CHARS
    items = [{"seq": s["seq"], "content": s["content"].strip()[:700]} for s in sorted(snippets, key=lambda s: s["seq"])]
    while items and sum(len(i["content"]) + 4 for i in items) > budget:
        items.pop(0)
    return items


def episodic_text(snippets, budget=None):
    """The recalled turns as one block for the END of the prompt (plain-text route)."""
    return "\n".join("- " + i["content"].replace("\n", " ") for i in fit_episodic(snippets, budget))


def attach_recall(sess, owner, thread_id, query):
    """Put the recalled old turns into the session view (sess["episodic"]); does nothing until something has been folded."""
    try:
        found = recall(owner, thread_id, query, sess.get("watermark", 0))
        sess["episodic"] = episodic_text(found)
        sess["episodic_items"] = fit_episodic(found)  # the same turns with their message numbers, for anchor tags (structured.py)
    except Exception as e:  # noqa: BLE001 - recall is a bonus; the answer must still be made
        print("[context] recall skipped:", e, flush=True)
        sess["episodic"], sess["episodic_items"] = "", []
    return sess


# ---------- 4. folding the old part into the summary, in batches ----------
def _summarise(old_summary, messages):
    convo = "\n".join(f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in messages)
    prompt = [{"role": "system", "content": (
        "Update the running summary of a conversation about a video. Keep every concrete detail: names, numbers, dates, decisions, "
        "file or video references, identifiers and open questions. Drop pleasantries. Maximum 220 words. Return only the summary.")},
        {"role": "user", "content": f"Current summary: {old_summary or '(none)'}\n\nNew messages:\n{convo}"}]
    try:
        text, _ = llm.chat(prompt, max_tokens=1200, temperature=0.2, timeout=60)
        text = text.strip()
        if text:
            return text[:SUMMARY_MAX]
    except llm.LLMError:
        pass
    plain = " ".join(f"{'Q' if m['role'] == 'user' else 'A'}: {m['content'][:200]}" for m in messages)  # the messages stay searchable anyway
    return (old_summary + " " + plain).strip()[-SUMMARY_MAX:]


def compact_if_needed(owner, thread_id):
    """Fold the oldest batch into the pinned summary when the tail is too long. Returns True when it did.
    The watermark moves with a compare-and-set in one statement, so two workers can never fold the same batch twice."""
    row = _own(owner, thread_id)
    mark = int(row.get("summary_upto_seq") or 0)
    tail = tail_messages(owner, thread_id, mark)
    if len(tail) <= COMPACT_AFTER and sum(len(m["content"]) for m in tail) <= TAIL_CHARS:
        return False
    batch = tail[:COMPACT_BATCH]
    while batch and batch[-1]["role"] == "user":  # never end on a question whose answer stays behind
        batch = batch[:-1]
    if not batch:
        return False
    summary = _summarise(row.get("pinned_summary") or "", batch)
    n = db.run([("UPDATE conversations SET pinned_summary = ?, summary_upto_seq = ? WHERE id = ? AND owner = ? AND summary_upto_seq = ?",
                 (summary, batch[-1]["seq"], thread_id, owner, mark))])
    return n > 0


def compact_in_background(owner, thread_id):
    """Run compact_if_needed without delaying the answer. One run per thread at a time."""
    key = (owner, thread_id)
    with _compact_lock:
        if key in _compacting:
            return
        _compacting.add(key)

    def work():
        try:
            while compact_if_needed(owner, thread_id):  # a very long backlog is folded batch after batch
                pass
        except Exception as e:  # noqa: BLE001
            print("[context] compaction failed:", e, flush=True)
        finally:
            with _compact_lock:
                _compacting.discard(key)

    threading.Thread(target=work, daemon=True, name="ctx-compact").start()

