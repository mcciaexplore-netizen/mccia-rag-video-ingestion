"""The READ-ONLY operations the MCP server offers (phase 4). Plain functions that return plain dicts, so they can be
tested without MCP. Nothing here writes, deletes, uploads, processes or calls the LLM; it only reads what the pipeline
already produced. File paths on this computer are never returned.

Every function raises ToolError with a short, clear message (the MCP layer shows it to the model as the tool's error)."""
import os

import jobs
import retrieval
import summarize
import vstore as store

MAX_TOP_K = 10
MAX_TRANSCRIPT_CHARS = 20000   # one tool result never floods a model's context; ask again with start/end for the next part
MAX_QUERY_CHARS = 500


class ToolError(Exception):
    pass


def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _parse_time(value, name):
    """'90', '1:30', '01:02:03' or a number of seconds -> seconds."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        if value < 0:
            raise ToolError(f"{name} cannot be negative")
        return float(value)
    parts = str(value).strip().split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ToolError(f"{name} must be seconds or hh:mm:ss, got {value!r}")
    if not 1 <= len(nums) <= 3 or any(n < 0 for n in nums):
        raise ToolError(f"{name} must be seconds or hh:mm:ss, got {value!r}")
    sec = 0.0
    for n in nums:
        sec = sec * 60 + n
    return sec


def _need(video_id):
    if not isinstance(video_id, str) or not video_id.strip():
        raise ToolError("video_id is required. Call list_videos to see the ids.")
    info = store.get_video(video_id.strip())
    if not info:
        raise ToolError(f"No video with id {video_id!r}. Call list_videos to see the ids.")
    return video_id.strip(), info


def _need_ready(video_id):
    vid, info = _need(video_id)
    chunks = store.list_chunks(vid)
    if not chunks:
        raise ToolError(f"Video {vid!r} has no transcript yet (status: {info.get('status')}). Use job_status to see its progress.")
    return vid, info, chunks


def _passage(c, score=None):
    out = {"start": _hms(c["start_sec"]), "end": _hms(c["end_sec"]), "start_sec": c["start_sec"], "end_sec": c["end_sec"],
           "speakers": c.get("speakers") or ([c["speaker_name"]] if c.get("speaker_name") else []), "text": c["text"]}
    if score is not None:
        out["score"] = round(float(score), 3)
    return out


def list_videos():
    """Every video in the library with its id, name and state."""
    out = []
    for vid, info in store.list_videos().items():
        n = len(store.list_chunks(vid)) if info.get("status") == "ready" else 0
        out.append({"video_id": vid, "name": os.path.basename(info.get("file_path") or "") or vid,
                    "status": info.get("status"), "detail": info.get("detail"), "passages": n})
    return {"videos": sorted(out, key=lambda v: v["name"].lower()), "count": len(out)}


def search_video(video_id, query, top_k=5):
    """Find the passages of one video that best match a question or keywords (meaning + keyword search, no LLM).
    A time phrase such as 'first 10 minutes' or 'at 12:40' limits the search to that part."""
    vid, _info, all_chunks = _need_ready(video_id)
    query = (query or "").strip()
    if not query:
        raise ToolError("query is required")
    if len(query) > MAX_QUERY_CHARS:
        raise ToolError(f"query is too long (max {MAX_QUERY_CHARS} characters)")
    try:
        top_k = max(1, min(int(top_k), MAX_TOP_K))
    except (TypeError, ValueError):
        raise ToolError(f"top_k must be a whole number from 1 to {MAX_TOP_K}")
    total = max((c["end_sec"] for c in all_chunks), default=0)
    scope = retrieval.parse_time_scope(query, total)
    if scope:
        found = retrieval.window_chunks(all_chunks, scope["from"], scope["to"], top_k)
        return {"video_id": vid, "route": "time", "window": {"from": _hms(scope["from"]), "to": _hms(scope["to"]), "why": scope["why"]},
                "results": [_passage(c) for c in found]}
    import pipeline  # loads the embedding model, so only when a meaning search is really needed
    vec = store.search_chunks(vid, pipeline.embed_query(query, vid), max(top_k * 2, 10))
    found = retrieval.hybrid(vec, all_chunks, query, k=top_k)
    found.sort(key=lambda c: c["start_sec"])
    return {"video_id": vid, "route": "semantic", "results": [_passage(c, c.get("score")) for c in found]}


def get_transcript(video_id, start=None, end=None):
    """The transcript in time order, optionally only start..end (seconds or hh:mm:ss). Long output is cut at a passage boundary
    and says where to continue."""
    vid, _info, all_chunks = _need_ready(video_id)
    a, b = _parse_time(start, "start"), _parse_time(end, "end")
    if a is not None and b is not None and b <= a:
        raise ToolError("end must be after start")
    # a start that is exactly where a passage begins (what continue_from gives) means "from that passage on";
    # any other start also keeps the passage that is already speaking at that moment
    boundary = a is not None and any(c["start_sec"] == a for c in all_chunks)
    rows = [c for c in all_chunks if (a is None or (c["start_sec"] >= a if boundary else c["end_sec"] > a)) and (b is None or c["start_sec"] < b)]
    out, used, next_start, next_sec = [], 0, None, None
    for c in rows:
        p = _passage(c)
        if out and used + len(p["text"]) > MAX_TRANSCRIPT_CHARS:
            next_start = p["start"]; next_sec = p["start_sec"]
            break
        out.append(p)
        used += len(p["text"])
    res = {"video_id": vid, "passages": out, "count": len(out), "duration": _hms(max((c["end_sec"] for c in all_chunks), default=0))}
    if next_start:
        res["truncated"] = True
        res["continue_from"] = next_start
        res["continue_from_sec"] = next_sec
        res["note"] = f"Output was cut to keep it short. Call get_transcript again with start={next_sec!r} to continue."
    return res


def get_summary(video_id):
    """The overview of the whole video and a summary of each section, made when the video was processed."""
    vid, _info = _need(video_id)
    s = summarize.load(vid)
    if not s or not s.get("overview"):
        raise ToolError(f"Video {vid!r} has no summary yet (it is made as the last processing step).")
    return {"video_id": vid, "overview": s["overview"],
            "sections": [{"start": _hms(x["start_sec"]), "end": _hms(x["end_sec"]), "summary": x.get("summary") or x.get("text")} for x in s.get("sections", [])],
            "up_to_date": summarize.is_current(vid)}


def get_speakers(video_id):
    """Who speaks in the video: names, roles and how sure the matching was."""
    import diarize
    vid, _info = _need(video_id)
    names = diarize.load_names(vid)
    if names is None:
        raise ToolError(f"Video {vid!r} has no speaker names yet.")
    sp = [{"label": k, "name": v.get("name"), "role": v.get("role"), "confidence": v.get("confidence")}
          for k, v in (names.get("speakers") or {}).items()]
    return {"video_id": vid, "speakers": sp, "stale": bool(names.get("stale"))}


def job_status(video_id):
    """Processing progress of a video: its status and its latest job."""
    vid, info = _need(video_id)
    j = jobs.latest(vid)
    return {"video_id": vid, "status": info.get("status"), "detail": info.get("detail"),
            "job": None if not j else {"id": j["id"], "status": j["status"], "stage": j.get("stage"), "detail": j.get("detail"),
                                       "attempts": j.get("attempts"), "error": j.get("error")}}


# ---------- Google Drive (read-only) ----------
# The account is fixed by the server's own setting MCP_DRIVE_OWNER (for example "u:12", the owner id of a signed-in account that has
# connected Drive in the web app). It is NEVER a tool argument, so a model cannot act as somebody else. Only the folders that account
# allowed in the web app ("Allowed places") are visible; every file is checked against them by gdrive.py. Nothing is written,
# changed, shared or deleted in Drive, and nothing is downloaded here (importing a video is done in the web app).
import gdrive

MAX_DRIVE_RESULTS = 30


def _drive_owner():
    owner = (os.getenv("MCP_DRIVE_OWNER") or "").strip()
    if not owner:
        raise ToolError("Google Drive is not enabled for this MCP server. The administrator must set MCP_DRIVE_OWNER in backend/.env.")
    return owner


def _drive(fn, *a, **k):
    try:
        return fn(*a, **k)
    except gdrive.DriveError as e:
        raise ToolError(str(e))


def drive_status():
    """Is Drive configured and connected for this server's account, and which places are allowed."""
    st = gdrive.status(os.getenv("MCP_DRIVE_OWNER", "").strip() or None)
    out = {"enabled": bool((os.getenv("MCP_DRIVE_OWNER") or "").strip()), "configured": st["configured"], "connected": st["connected"],
           "email": st["email"], "allowed_places": []}
    if out["enabled"] and st["connected"]:
        out["allowed_places"] = [{"uri": "gdrive://folder/" + r["id"], "id": r["id"], "name": r["name"]} for r in gdrive.roots(_drive_owner())]
    return out


def drive_list_videos(query="", page_token=""):
    """Video and voice-recording files inside the allowed places, newest first (30 per page). Pass next_page_token to continue."""
    query = str(query or "")[:MAX_QUERY_CHARS]
    res = _drive(gdrive.list_videos, _drive_owner(), query, str(page_token or "")[:500])
    return {"files": res["files"][:MAX_DRIVE_RESULTS], "count": len(res["files"][:MAX_DRIVE_RESULTS]), "next_page_token": res["next"]}


def drive_file_info(file_id):
    """Name, size and type of one video, only if it is inside the allowed places."""
    file_id = str(file_id or "").strip()
    if not file_id or len(file_id) > 200:
        raise ToolError("Give the file_id of a video from drive_list_videos.")
    return _drive(gdrive.file_info, _drive_owner(), file_id)


# ---------- Zoho Mail (read-only) ----------
# Same rule as Drive: the account is the server's own setting MCP_MAIL_OWNER, never a tool argument. There is deliberately NO send tool here:
# sending a mail needs a person to review and confirm it in the web app (/mail), so a model can never send mail on its own.
import zmail

MAX_MAIL_RESULTS = 25


def _mail_owner():
    owner = (os.getenv("MCP_MAIL_OWNER") or "").strip()
    if not owner:
        raise ToolError("Zoho Mail is not enabled for this MCP server. The administrator must set MCP_MAIL_OWNER in backend/.env.")
    return owner


def _mail(fn, *a, **k):
    try:
        return fn(*a, **k)
    except zmail.MailError as e:
        raise ToolError(str(e))


def mail_status():
    """Is Zoho Mail configured and connected for this server's account."""
    st = zmail.status(os.getenv("MCP_MAIL_OWNER", "").strip() or None)
    return {"enabled": bool((os.getenv("MCP_MAIL_OWNER") or "").strip()), "configured": st["configured"], "connected": st["connected"], "email": st["email"]}


def mail_list_folders():
    """The folders of the mailbox (Inbox, Sent, ...) with their ids."""
    return {"folders": _mail(zmail.folders, _mail_owner())}


def mail_search(query="", folder_id="", start=1):
    """Messages of a folder (the Inbox when empty) or the results of a search, newest first, 25 per page. Pass next as start for more."""
    try:
        start = int(start or 1)
    except (TypeError, ValueError):
        raise ToolError("start must be a number.")
    res = _mail(zmail.messages, _mail_owner(), str(folder_id or "")[:60], str(query or "")[:MAX_QUERY_CHARS], start)
    return {"messages": res["items"][:MAX_MAIL_RESULTS], "count": len(res["items"][:MAX_MAIL_RESULTS]), "next": res["next"]}


def mail_read(folder_id, message_id):
    """The plain text of one message (use folder and id from mail_search)."""
    if not str(folder_id or "").strip() or not str(message_id or "").strip():
        raise ToolError("Give folder_id and message_id from mail_search.")
    return _mail(zmail.message, _mail_owner(), folder_id, message_id)


# ---------- Internal Report (writes a NEW Word file) ----------
# report_create builds a styled .docx from a structured report and saves it as a new file in the reports folder (REPORTS_DIR, default
# <WORK_DIR>/reports). It never overwrites or deletes anything: every call makes a new file with a unique name.
import secrets
import reportdoc

REPORTS_DIR = os.getenv("REPORTS_DIR") or os.path.join(os.getenv("WORK_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"), "reports")


def report_create(report):
    """Create a styled Word report. report = {title, subtitle?, meta?: [[label, value]], sections: [{heading, blocks: [text | {type, text|items}]}], footer?}.
    Block types: p, h2, bullets, numbered, quote, callout. **bold** works inside text. Returns the saved file."""
    try:
        rep = reportdoc.normalize(report)
        data = reportdoc.build_docx(rep)
    except reportdoc.ReportError as e:
        raise ToolError(str(e))
    os.makedirs(REPORTS_DIR, exist_ok=True)
    path = os.path.join(REPORTS_DIR, secrets.token_hex(4) + "_" + reportdoc.file_name(rep))
    with open(path, "xb") as f:  # "x": never overwrite an existing file
        f.write(data)
    return {"title": rep["title"], "file": path, "bytes": len(data), "format": "docx"}


def report_command(conversation_id, instruction):
    """Give the Internal Report connector a command in plain words (for example "make it more professional", "add a risks section", "write it for executives").
    It is applied to the saved report of that chat, end to end, and lasting preferences are remembered. The account is the server's own setting MCP_REPORT_OWNER."""
    owner = (os.getenv("MCP_REPORT_OWNER") or "").strip()
    if not owner:
        raise ToolError("Internal Report commands are not enabled for this MCP server. The administrator must set MCP_REPORT_OWNER (for example u:12) in backend/.env.")
    import reportgen
    try:
        out = reportgen.command(owner, str(conversation_id or "")[:80], str(instruction or "")[:1200])
    except reportdoc.ReportError as e:
        raise ToolError(str(e))
    return {"note": out["note"], "title": out["draft"]["report"]["title"], "standing_instructions": out["draft"]["instructions"], "messages_covered": out["draft"]["msg_count"]}
