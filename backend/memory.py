"""Chat memory for /ask: a small key-value store plus context-window management.

  key   = session_id
  value = {session_id, video_id, summary, turns: [{question, answer}]}

One JSON file per session in backend/memory/. What goes back into the prompt is limited:
  - the last MEMORY_RECENT_TURNS question/answer pairs are kept word for word
  - older turns (or anything over MEMORY_MAX_CHARS) are folded into a short running summary
  - a follow-up like "what did he say about that?" is rewritten into a stand-alone question
    before searching the video, so retrieval still works.
Settings (env, optional): MEMORY_RECENT_TURNS (default 4), MEMORY_MAX_CHARS (default 6000).
"""
import json
import os
import re
import threading
import uuid

import llm

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEM_DIR = os.path.join(BASE_DIR, "memory")
RECENT_TURNS = int(os.getenv("MEMORY_RECENT_TURNS", "4"))
MAX_CHARS = int(os.getenv("MEMORY_MAX_CHARS", "6000"))
SUMMARY_MAX_CHARS = 1500

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_lock = threading.Lock()


def valid_id(session_id):
    return bool(session_id) and bool(_ID_RE.match(session_id))


def new_id():
    return uuid.uuid4().hex[:16]


def _path(session_id):
    return os.path.join(MEM_DIR, session_id + ".json")


def _empty(session_id, video_id=None):
    return {"session_id": session_id, "video_id": video_id, "summary": "", "turns": []}


def get(session_id, video_id=None):
    """The saved memory of a session. If the session was about another video, start fresh."""
    with _lock:
        try:
            with open(_path(session_id), encoding="utf-8") as f:
                sess = json.load(f)
        except (FileNotFoundError, ValueError):
            return _empty(session_id, video_id)
    if video_id and sess.get("video_id") not in (None, video_id):
        return _empty(session_id, video_id)
    return sess


def _save(sess):
    os.makedirs(MEM_DIR, exist_ok=True)
    tmp = _path(sess["session_id"]) + ".tmp"
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sess, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _path(sess["session_id"]))  # never leaves a half-written file


def clear(session_id):
    with _lock:
        try:
            os.remove(_path(session_id))
            return True
        except FileNotFoundError:
            return False


def _size(sess):
    return len(sess["summary"]) + sum(len(t["question"]) + len(t["answer"]) for t in sess["turns"])


# ---------- what goes into the prompt ----------
def history_messages(sess):
    """Summary + recent turns as chat messages, oldest first."""
    msgs = []
    if sess["summary"]:
        msgs.append({"role": "system", "content": "Summary of the earlier conversation: " + sess["summary"]})
    for t in sess["turns"]:
        msgs.append({"role": "user", "content": t["question"]})
        msgs.append({"role": "assistant", "content": t["answer"]})
    return msgs


def rewrite_question(sess, question):
    """Turn a follow-up into a stand-alone question for searching. Falls back to the original."""
    if not sess["summary"] and not sess["turns"]:
        return question
    recent = "\n".join(f"User: {t['question']}\nAssistant: {t['answer'][:300]}" for t in sess["turns"][-2:])
    context = (("Summary: " + sess["summary"] + "\n") if sess["summary"] else "") + recent
    messages = [
        {"role": "system", "content": (
            "Rewrite the user's last question so it can be understood without the conversation. "
            "Replace words like he, she, it, that, this with the names or topics they refer to. "
            "Return ONLY the rewritten question. If it is already clear, return it unchanged.")},
        {"role": "user", "content": f"Conversation:\n{context}\n\nLast question: {question}"},
    ]
    try:
        # reasoning models think first and that uses tokens too, so leave plenty of room
        text, _ = llm.chat(messages, max_tokens=600, temperature=0, timeout=45)
    except llm.LLMError:
        return question
    text = text.strip().strip('"').strip()
    return text if 0 < len(text) <= 500 else question


# ---------- keeping it inside the context window ----------
def _summarise(old_summary, turns):
    convo = "\n".join(f"User: {t['question']}\nAssistant: {t['answer']}" for t in turns)
    messages = [
        {"role": "system", "content": (
            "Update a short conversation summary. Keep names, topics, video times and what the user cares about. "
            "Maximum 120 words. Return only the summary.")},
        {"role": "user", "content": f"Current summary: {old_summary or '(none)'}\n\nNew turns:\n{convo}"},
    ]
    try:
        text, _ = llm.chat(messages, max_tokens=900, temperature=0.2, timeout=45)
        return text.strip()[:SUMMARY_MAX_CHARS]
    except llm.LLMError:  # no summary available: keep a plain-text trace instead
        plain = " ".join(f"Q: {t['question']} A: {t['answer'][:150]}" for t in turns)
        return (old_summary + " " + plain).strip()[-SUMMARY_MAX_CHARS:]


def remember(session_id, video_id, question, answer):
    """Add one question/answer pair, then fold old turns into the summary if over budget."""
    sess = get(session_id, video_id)
    sess["video_id"] = video_id
    sess["turns"].append({"question": question, "answer": answer})

    folded = []
    while len(sess["turns"]) > RECENT_TURNS or (_size(sess) > MAX_CHARS and len(sess["turns"]) > 1):
        folded.append(sess["turns"].pop(0))
    if folded:
        sess["summary"] = _summarise(sess["summary"], folded)
    _save(sess)
    return sess
