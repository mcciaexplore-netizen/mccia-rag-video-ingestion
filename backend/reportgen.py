"""Writes a management-level report from a whole chat, for the "Report" tab and the /report command.

The chat is sent by the browser (it already holds every message), the AI model writes the body of the report as JSON, and this module
adds the parts that must never be invented: the cover facts (video, date, number of messages), the list of questions asked, and the footer.
A very long chat is first condensed piece by piece (so nothing is cut off at the end), then the report is written from those notes.

Drafts are saved per account and chat (table report_drafts), so reopening the tab shows the last report at once, and the model is called again
only when the chat has grown (and never more often than every MIN_GAP seconds for the same chat).
"""
import datetime
import json
import re
import threading
import time

import db
import reportdoc
import llm

MAX_MESSAGES = 600
USER_CHARS, BOT_CHARS = 1500, 2600     # one message is cut to this much before the model reads it
DIRECT_LIMIT = 42_000                  # a chat up to this size goes to the model in one piece
CHUNK_CHARS = 26_000                   # longer chats are condensed in pieces of this size
MAX_CHUNKS = 12
MIN_GAP = 20.0                         # seconds between two writings of the same chat's report (unless forced)
MAX_QUESTIONS = 40
MAX_INSTRUCTIONS = 12                  # standing instructions kept per chat ("write for executives", "focus on costs"...)
MAX_COMMAND_CHARS = 1200

_lock = threading.Lock()
_locks = {}
_ready = {}


def init():
    key = db.url() or db.sqlite_path()
    if _ready.get(key):
        return
    db.init()
    db.execute("CREATE TABLE IF NOT EXISTS report_drafts (owner TEXT NOT NULL, conversation_id TEXT NOT NULL, msg_count INTEGER, report_json TEXT, updated REAL, PRIMARY KEY (owner, conversation_id))")
    _ready[key] = True


def get_draft(owner, conv_id):
    init()
    rows = db.query("SELECT msg_count, report_json, updated FROM report_drafts WHERE owner=? AND conversation_id=?", (owner, conv_id))
    if not rows:
        return None
    try:
        blob = json.loads(rows[0]["report_json"])
    except ValueError:
        return None
    if isinstance(blob, dict) and "report" in blob and "sections" not in blob:  # newer format: the report plus the user's standing instructions
        report, instr = blob["report"], [str(x) for x in (blob.get("instructions") or [])][:MAX_INSTRUCTIONS]
    else:
        report, instr = blob, []
    return {"report": report, "msg_count": rows[0]["msg_count"], "updated": rows[0]["updated"], "instructions": instr}


def _save(owner, conv_id, report, count, instructions=None):
    """instructions=None keeps the ones already saved for this chat."""
    init()
    if instructions is None:
        old = get_draft(owner, conv_id)
        instructions = old["instructions"] if old else []
    blob = json.dumps({"report": report, "instructions": instructions[:MAX_INSTRUCTIONS]}, ensure_ascii=False)
    if db.query("SELECT 1 AS x FROM report_drafts WHERE owner=? AND conversation_id=?", (owner, conv_id)):
        db.execute("UPDATE report_drafts SET msg_count=?, report_json=?, updated=? WHERE owner=? AND conversation_id=?", (count, blob, time.time(), owner, conv_id))
    else:
        db.execute("INSERT INTO report_drafts (owner, conversation_id, msg_count, report_json, updated) VALUES (?,?,?,?,?)", (owner, conv_id, count, blob, time.time()))


# ---------------------------------------------------------------- reading the chat
def clean_messages(messages):
    """Keep real turns only: [{role: 'user'|'assistant', text, times}]. The browser calls the assistant 'bot'."""
    out = []
    for m in (messages or [])[-MAX_MESSAGES:]:
        if not isinstance(m, dict) or m.get("error"):
            continue
        role = "user" if m.get("role") == "user" else "assistant" if m.get("role") in ("assistant", "bot") else None
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if not role or not text:
            continue
        times = []
        for s in (m.get("sources") or [])[:4] if isinstance(m.get("sources"), list) else []:
            if isinstance(s, dict) and s.get("start") and s.get("end"):
                times.append(f"{s['start']}-{s['end']}")
        out.append({"role": role, "text": text[:USER_CHARS if role == "user" else BOT_CHARS], "times": times})
    return out


def _lines(msgs):
    return [("QUESTION: " if m["role"] == "user" else "ANSWER: ") + m["text"] + (f"  [video passages: {', '.join(m['times'])}]" if m["times"] else "") for m in msgs]


def _pieces(lines):
    pieces, cur, size = [], [], 0
    for ln in lines:
        if cur and size + len(ln) > CHUNK_CHARS:
            pieces.append("\n".join(cur)); cur, size = [], 0
        cur.append(ln); size += len(ln) + 1
    if cur:
        pieces.append("\n".join(cur))
    return pieces


# ---------------------------------------------------------------- the model
NOTES_SYSTEM = ("You condense part of a long conversation between a user and an AI assistant about one or more videos. Write compact notes in plain text: "
                "every concrete fact, figure, name, decision, risk, open question and task that appears, each with its video time (like 00:12:30) when one is given. "
                "Do not add anything that is not in the text. Keep the language of the conversation. Under 450 words.")

REPORT_SYSTEM = """You write a management-level internal report from a conversation between a user and an AI assistant about video(s).
Return ONE JSON object and nothing else:
{"title": "...", "subtitle": "one sentence on what this report covers",
 "sections": [{"heading": "...", "blocks": [ "a paragraph", {"type": "bullets", "items": ["..."]}, {"type": "h2", "text": "subheading"}, {"type": "callout", "text": "..."}, {"type": "numbered", "items": ["..."]}, {"type": "quote", "text": "..."} ]}]}
Block types: a plain string is a paragraph; h2, bullets, numbered, quote, callout as shown. **bold** may be used inside text.
Structure (use only the sections the conversation supports, in this order):
1. "Executive summary": a callout of 3-5 sentences for a busy manager, then bullets with the key takeaways.
2. "Background and scope": what was reviewed and why.
3. "Key findings": group by theme with an h2 subheading for each theme; bullets under each; put the video time in square brackets, like [00:12:30], where the conversation gives one.
4. "Decisions and action items": a numbered list (owner and date ONLY if stated).
5. "Risks and open questions".
6. "Recommended next steps".
STANDING INSTRUCTIONS from the user, when given below, are orders for tone, structure, length or focus: follow every one of them.
Rules: leave out any section the conversation gives nothing for (never write "no decisions were provided" or similar filler). Use ONLY what is in the conversation. Never invent names, numbers, dates or quotes. If the conversation is thin, say so in the executive summary instead of padding. Write in the conversation's language, in a calm, precise management tone, no chat phrases ("as an AI"). At most about 1200 words. Do NOT add an appendix or the list of questions (it is added separately)."""


UPDATE_SYSTEM = """You keep a management-level internal report up to date while a conversation between a user and an AI assistant about video(s) goes on.
You get: (1) the CURRENT REPORT as JSON, (2) the running MEMORY of the whole chat (the system's own summary, which also covers turns that are no longer shown), (3) the NEW MESSAGES since the report was last written.
Return the COMPLETE UPDATED REPORT as ONE JSON object in exactly the same shape as the current report: {"title", "subtitle", "sections": [{"heading", "blocks"}]}.
Rules: keep everything in the current report that is still true; add what the new messages establish (with video times like [00:12:30] where given); correct anything the new messages contradict;
merge new facts into the right section or subheading instead of appending a list of questions; add a section only if the new messages need one; leave out filler. Use ONLY the memory and the messages.
Messages from the user may ALSO be instructions about the report itself (for example "make it shorter", "add a costs section", "write it for executives"): carry them out, and return the full list of STANDING INSTRUCTIONS as "instructions": ["..."] (the previous ones plus any new one, short, merged).
Never invent names, numbers, dates or quotes. Keep the language, the tone and the structure unless an instruction says otherwise. Do NOT add an appendix or the list of questions (it is added separately). At most about 1200 words."""

COMMAND_SYSTEM = """You are the command interface of the Internal Report connector. The user typed an instruction for the report of their chat.
You get the CURRENT REPORT as JSON, the STANDING INSTRUCTIONS so far, the running MEMORY of the chat, and the user's COMMAND.
Carry the command out on the WHOLE report, end to end, and return ONE JSON object:
{"report": {"title": "...", "subtitle": "...", "sections": [{"heading": "...", "blocks": [...]}]}, "instructions": ["..."], "note": "one short sentence telling the user what you changed"}
The command may be about tone or style ("more professional", "for executives", "plain language"), structure ("add a risks section", "merge sections", "put the summary first"), length ("shorter", "one page"), focus ("concentrate on costs") or wording of any part. Apply it everywhere it applies, not only to one paragraph.
"instructions" is the complete list of standing instructions after this command: the previous ones plus this one if it is a lasting preference (short, merged, no duplicates; drop one that the command cancels).
Block format is the same as in the current report (plain string = paragraph; h2, bullets, numbered, quote, callout). Keep **bold** and video times like [00:12:30].
You may rephrase, restructure, reorder, shorten and expand, but use ONLY facts that are in the current report, the memory or the messages. Never invent names, numbers, dates or quotes.
Do NOT add an appendix or the list of questions (it is added separately). If the command is not about the report or cannot be done, return the report unchanged and say so in "note"."""

FULL_EVERY = 8  # after this many new turns the report is written again from the whole saved chat, so small drifts cannot build up


def _json(text):
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON")
    return json.loads(text[a:b + 1])


def _ask_json(system, user, what):
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for attempt in range(2):
        text, _ = llm.chat(messages, max_tokens=4500, temperature=0.25, timeout=120, reasoning_effort="low")
        try:
            return _json(text)
        except ValueError:
            messages = messages + [{"role": "assistant", "content": text[:2000]}, {"role": "user", "content": "That was not valid JSON. Return only the JSON object."}]
    raise reportdoc.ReportError("The report could not be " + what + " just now (the AI did not return a readable report). Please try again.", 502, "compose_failed")


def _instr_text(instructions):
    ins = [str(x).strip() for x in (instructions or []) if str(x).strip()]
    return ("\n\nSTANDING INSTRUCTIONS from the user (always follow):\n" + "\n".join("- " + x[:300] for x in ins)) if ins else ""


def _memory_text(summary):
    return ("\n\nMEMORY of the whole chat (kept by the system, covers older turns too):\n" + summary.strip()) if (summary or "").strip() else ""


def _finish(draft, msgs, video_title):
    """The AI's body + the parts that must never be invented (cover facts, questions asked, footer) -> a checked report."""
    users = [m for m in msgs if m["role"] == "user"]
    sections = draft.get("sections") if isinstance(draft, dict) else None
    if not isinstance(sections, list):
        raise reportdoc.ReportError("The AI did not return a usable report. Please try again.", 502, "compose_failed")
    today = datetime.date.today().strftime("%d %B %Y")
    qs = [m["text"][:300] for m in users][:MAX_QUESTIONS]
    sections = [x for x in sections if not (isinstance(x, dict) and str(x.get("heading", "")).lower().startswith("appendix"))]
    sections.append({"heading": "Appendix: questions asked", "blocks": [{"type": "numbered", "items": qs}]})
    meta = [["Subject", video_title or "Chat conversation"], ["Prepared", today], ["Based on", f"{len(msgs)} messages ({len(users)} questions)"]]
    report = {"title": draft.get("title") or ("Report: " + (video_title or "chat conversation")), "subtitle": draft.get("subtitle") or "",
              "meta": meta, "sections": sections, "footer": f"Generated by MCCIA Video RAG on {today} from the chat conversation. Check important facts against the video."}
    return reportdoc.normalize(report)


def _check(msgs):
    if len([m for m in msgs if m["role"] == "user"]) < 1 or len(msgs) < 2:
        raise reportdoc.ReportError("There is not enough conversation yet. Ask a question about your video first, then the report can be written.", 409, "too_short")


def build(messages, video_title="", memory_summary="", instructions=()):
    """Write the report from the whole chat. Returns the normalized report (see reportdoc.normalize). Raises reportdoc.ReportError."""
    msgs = clean_messages(messages)
    _check(msgs)
    lines = _lines(msgs)
    body = "\n".join(lines)
    try:
        if len(body) <= DIRECT_LIMIT:
            source = "\n" + body
        else:  # a long chat: condense piece by piece first, so the end of the chat counts as much as the start
            notes = []
            for i, piece in enumerate(_pieces(lines)[:MAX_CHUNKS], 1):
                t, _ = llm.chat([{"role": "system", "content": NOTES_SYSTEM}, {"role": "user", "content": piece}], max_tokens=1200, temperature=0.1, timeout=90, reasoning_effort="low")
                notes.append(f"--- part {i} ---\n{t.strip()}")
            source = " (condensed notes, in order)\n" + "\n".join(notes)
        user = "Videos: " + (video_title or "not named") + "\nMessages in the conversation: " + str(len(msgs)) + _memory_text(memory_summary) + _instr_text(instructions) + "\n\nCONVERSATION" + source
        draft = _ask_json(REPORT_SYSTEM, user, "written")
    except llm.LLMError as e:
        raise reportdoc.ReportError("The AI service is busy or unavailable (" + str(e)[:120] + "). Please try again in a moment.", 503, "ai_unavailable")
    return _finish(draft, msgs, video_title)


def update(old_report, messages, done_count, video_title="", memory_summary="", instructions=()):
    """Bring an existing report up to date: the current report + the chat memory + only the messages after the first `done_count`."""
    msgs = clean_messages(messages)
    _check(msgs)
    new = msgs[done_count:]
    if not new:
        return old_report, None
    body = {k: old_report[k] for k in ("title", "subtitle", "sections") if k in old_report}
    body["sections"] = [x for x in body.get("sections", []) if not str(x.get("heading", "")).lower().startswith("appendix")]
    user = ("Videos: " + (video_title or "not named") + "\n\nCURRENT REPORT:\n" + json.dumps(body, ensure_ascii=False) + _memory_text(memory_summary) + _instr_text(instructions)
            + "\n\nNEW MESSAGES:\n" + "\n".join(_lines(new)))
    try:
        draft = _ask_json(UPDATE_SYSTEM, user, "updated")
    except llm.LLMError as e:
        raise reportdoc.ReportError("The AI service is busy or unavailable (" + str(e)[:120] + ").", 503, "ai_unavailable")
    new_instr = [str(x).strip()[:300] for x in draft.get("instructions", []) if str(x).strip()][:MAX_INSTRUCTIONS] if isinstance(draft.get("instructions"), list) else None
    return _finish(draft, msgs, video_title), new_instr


# ---------------------------------------------------------------- where the chat comes from: the server's own saved chat + its memory
def saved_chat(owner, conv_id):
    """The whole saved chat (the server writes every question and answer itself) or None if this chat is not saved on the server."""
    import chats
    try:
        c = chats.get(owner, conv_id) if chats.valid_id(conv_id) else None
    except Exception:  # noqa: BLE001 - a database hiccup must not break the Report tab: the browser's copy is used instead
        return None
    return c["messages"] if c and c.get("messages") else None


def memory_summary(session_id):
    """The context memory of the chat (the running summary of older turns). Empty if there is none."""
    if not session_id:
        return ""
    try:
        import memory
        sess = memory.get(session_id)
    except Exception:  # noqa: BLE001
        return ""
    recent = "\n".join(f"Q: {t['question'][:300]}\nA: {t['answer'][:500]}" for t in sess.get("turns", [])[-2:])
    return (sess.get("summary") or "") + (("\nMost recent turns:\n" + recent) if recent else "")


# ---------------------------------------------------------------- drafts: cached, throttled, one writer per chat
def _conv_lock(key):
    with _lock:
        return _locks.setdefault(key, threading.Lock())


def refresh(owner, conv_id, messages, video_title="", session_id=None, force=False):
    """Write or update the saved report of a chat. A first report, a forced one, and every FULL_EVERY turns are written from the whole chat;
    in between, the report is UPDATED from the current report + the chat memory + the new messages only (cheap, and it keeps what was already established)."""
    count = len(clean_messages(messages))
    with _conv_lock((owner, conv_id)):
        old = get_draft(owner, conv_id)
        if old and old["msg_count"] == count and not force:
            return old, "cached"
        mem = memory_summary(session_id)
        instr = old["instructions"] if old else []
        if old and not force and 0 < count - old["msg_count"] <= FULL_EVERY * 2:
            try:
                report, new_instr = update(old["report"], messages, old["msg_count"], video_title, mem, instr)
                if new_instr is not None:
                    instr = new_instr
            except reportdoc.ReportError as e:
                if e.code in ("ai_unavailable",):
                    raise
                report = build(messages, video_title, mem, instr)  # the update was not readable: write it fresh instead
        else:
            report = build(messages, video_title, mem, instr)  # a full rewrite still obeys the standing instructions
        _save(owner, conv_id, report, count, instr)
        return get_draft(owner, conv_id), "fresh"


def compose(owner, conv_id, messages, video_title="", force=False, session_id=None):
    """The Report tab's request. Uses the server's saved chat when there is one (so the tab and the background updates always agree),
    otherwise the messages the browser sent. Returns {draft, status: 'cached'|'fresh'|'throttled'}."""
    if not conv_id or not isinstance(conv_id, str) or len(conv_id) > 80:
        raise reportdoc.ReportError("Open or start a chat first.", 400, "no_chat")
    msgs = saved_chat(owner, conv_id) or messages
    old = get_draft(owner, conv_id)
    if old and not force and old["msg_count"] != len(clean_messages(msgs)) and time.time() - (old["updated"] or 0) < MIN_GAP:
        return {"draft": old, "status": "throttled"}
    draft, status = refresh(owner, conv_id, msgs, video_title, session_id, force)
    return {"draft": draft, "status": status}


def command(owner, conv_id, instruction, messages=None, video_title="", session_id=None):
    """The connector's COMMAND channel: the user's words ("/report make it more professional") are applied to the saved report of the chat.
    A lasting preference is remembered (standing instruction) and obeyed by every later update. Returns {draft, note}."""
    instruction = re.sub(r"\s+", " ", str(instruction or "")).strip()[:MAX_COMMAND_CHARS]
    if not conv_id or not isinstance(conv_id, str) or len(conv_id) > 80:
        raise reportdoc.ReportError("Open or start a chat first.", 400, "no_chat")
    if not instruction:
        raise reportdoc.ReportError("Tell the report what to do, for example: /report make it shorter.", 400, "no_instruction")
    msgs = saved_chat(owner, conv_id) or messages or []
    with _conv_lock((owner, conv_id)):
        old = get_draft(owner, conv_id)
        mem = memory_summary(session_id)
        count = len(clean_messages(msgs))
        if not old:  # no report yet: write it from the chat first, then apply the command to it
            base = build(msgs, video_title, mem)
            _save(owner, conv_id, base, count, [])
            old = get_draft(owner, conv_id)
        body = {k: old["report"][k] for k in ("title", "subtitle", "sections") if k in old["report"]}
        body["sections"] = [x for x in body.get("sections", []) if not str(x.get("heading", "")).lower().startswith("appendix")]
        user = ("Videos: " + (video_title or "not named") + "\n\nCURRENT REPORT:\n" + json.dumps(body, ensure_ascii=False) + _instr_text(old["instructions"])
                + _memory_text(mem) + "\n\nCOMMAND from the user:\n" + instruction)
        try:
            out = _ask_json(COMMAND_SYSTEM, user, "changed")
        except llm.LLMError as e:
            raise reportdoc.ReportError("The AI service is busy or unavailable (" + str(e)[:120] + "). Please try again in a moment.", 503, "ai_unavailable")
        new_body = out.get("report") if isinstance(out, dict) else None
        if not isinstance(new_body, dict):
            raise reportdoc.ReportError("The report could not be changed just now. Please try again.", 502, "compose_failed")
        instr = [str(x).strip()[:300] for x in out.get("instructions", []) if str(x).strip()][:MAX_INSTRUCTIONS] if isinstance(out.get("instructions"), list) else old["instructions"]
        report = _finish(new_body, clean_messages(msgs), video_title)
        _save(owner, conv_id, report, count, instr)
        return {"draft": get_draft(owner, conv_id), "note": str(out.get("note") or "The report was updated.").strip()[:300]}


# ---------------------------------------------------------------- the live update: after every answer, in the background
_live = {}  # (owner, conv) -> {"running": bool, "again": bool}


def _video_title(video_id):
    try:
        import vstore as store
        info = store.get_video(video_id) or {}
        return re.sub(r"\.[A-Za-z0-9]{2,4}$", "", info.get("filename") or "")
    except Exception:  # noqa: BLE001
        return ""


def update_async(owner, conv_id, session_id=None, video_id=None):
    """Called by the server right after an answer is saved (when the Report switch is on). Updates the report without making the user wait.
    If an update is already running for this chat, one more is done when it ends, so the final report always includes the last answer."""
    key = (owner, conv_id)
    with _lock:
        st = _live.setdefault(key, {"running": False, "again": False})
        if st["running"]:
            st["again"] = True
            return
        st["running"] = True

    def work():
        try:
            while True:
                try:
                    msgs = saved_chat(owner, conv_id)
                    if msgs:
                        refresh(owner, conv_id, msgs, _video_title(video_id) if video_id else "", session_id)
                except Exception as e:  # noqa: BLE001 - a failed background update must never disturb the chat; the Report tab can still write it
                    print(f"[report] background update failed: {e!r}", flush=True)
                with _lock:
                    if not st["again"]:
                        st["running"] = False
                        return
                    st["again"] = False
        finally:
            with _lock:
                st["running"] = False
    threading.Thread(target=work, name="report-live", daemon=True).start()
