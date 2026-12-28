"""Whole-video overview, made once per video (a step of the job after the index).

Why: a normal question only reads the 5 or so passages that match it, so "what is this video about?" or "what was his
perspective over the whole talk?" cannot be answered well. Here the entire video is read once, section by section, and
saved as short summaries (work/<video_id>/summary.json):
    sections: [{start_sec, end_sec, summary}, ...]   one per ~1400 words of speech, in video order
    overview: one summary of the whole video built from the sections
/ask then adds the overview (always) and the section summaries (for broad questions) to the prompt.
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import llm
import pipeline
import faiss_store as store

SECTION_WORDS = int(os.getenv("SUMMARY_SECTION_WORDS", "1400"))  # about 2k tokens: fits the Groq free tier per call
PARALLEL = int(os.getenv("SUMMARY_PARALLEL", "4"))  # sections summarised at the same time
BROAD = re.compile(
    r"summar|overview|overall|in short|\bgist\b|tl;?dr|main (point|idea|message|theme|topic)|key (point|takeaway|idea|lesson|message)|"
    r"takeaway|(whole|entire|full|complete) (video|talk|conversation|convo|interview|podcast|discussion|recording|session)|"
    r"what('s| is| was| are| were)? (this|the) (video|talk|conversation|convo|interview|podcast|discussion|session)\b|"
    r"\bperspective|\bthroughout\b|from start to (end|finish)|\b\d+ ?(hr|hrs|hour|hours|min|minutes)\b|"
    r"what (is|was) (it|this) (all )?about|what (did|do) (they|he|she|we) (talk|discuss)|topics? (covered|discussed)|"
    r"(talk|talked|discuss|discussed) about",
    re.IGNORECASE)


def is_broad(question):
    """True for questions about the video as a whole (summary, main points, 'what is this', very short questions)."""
    q = (question or "").strip()
    return bool(BROAD.search(q)) or len(re.findall(r"\w+", q)) <= 4


ANALYSIS = re.compile(
    r"analy[sz]|in[- ]depth|in detail|detailed|elaborate|explain|compare|comparison|contrast|\bwhy\b|\bhow (does|do|did|can|could|should|would|is|are|was|were)\b|"
    r"evaluate|critique|review|insight|implication|pros and cons|advantage|lesson|opinion|\bview\b|\bstance\b|\bthink(s|ing)? about|"
    r"\badvice\b|\btips?\b|\bsteps?\b|\bframework\b|\bstrateg", re.IGNORECASE)


def is_analysis(question):
    """True when the user wants an analysis or summary (in-depth, points-first answer), not one fact."""
    return is_broad(question) or bool(ANALYSIS.search(question or ""))


def _path(video_id):
    return os.path.join(pipeline.WORK_DIR, pipeline._safe_id(video_id), "summary.json")


def load(video_id):
    try:
        with open(_path(video_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def is_current(video_id):
    s = load(video_id)
    return bool(s) and s.get("index") == pipeline._file_fp(video_id, "index.json") and bool(s.get("overview"))


def _hms(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _ask(system, user, max_tokens=700, tries=8):
    """One LLM call that waits and retries when the free-tier rate limit says 'later'."""
    for attempt in range(tries):
        try:
            text, _ = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                               max_tokens=max_tokens + 800, reasoning_effort="low")  # + room for the model's thinking
            text = llm.clean_answer(text)
            if text:
                return text
        except llm.LLMError as e:
            if e.status != 429 or attempt == tries - 1:
                raise
            m = re.search(r"try again in (?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", str(e))
            wait = (int(m.group(1) or 0) * 60 + float(m.group(2) or 0) + 2) if m and (m.group(1) or m.group(2)) else 25
            time.sleep(min(max(wait, 5), 120))
    raise llm.LLMError("The model returned no text for a summary", status=502)


SECTION_SYSTEM = (
    "You summarise one part of a recorded video from its transcript. Write plain text only (no markdown, no timestamps, "
    "no numbered references). 4 to 7 short sentences, at most 110 words: what is discussed, the main claims or advice, "
    "and who says what (use the speaker names or roles shown on the lines, for example 'Raj asks...', 'Vinh Giang explains...'). "
    "Use only the transcript. Do not invent anything."
)
OVERVIEW_SYSTEM = (
    "You write the overview of a whole recorded video from summaries of its consecutive parts. Plain text only (no markdown, "
    "no timestamps). Start with one sentence saying what the video is and who speaks. Then give the main ideas of each "
    "speaker and how the talk develops, in at most 200 words. Use only the summaries. Do not invent anything."
)


def _groups(chunks):
    """Consecutive chunks grouped to about SECTION_WORDS words. Overlap between chunks is dropped from the count."""
    groups, cur, words = [], [], 0
    for c in chunks:
        n = len(c["text"].split())
        if cur and words + n > SECTION_WORDS:
            groups.append(cur)
            cur, words = [], 0
        cur.append(c)
        words += n
    if cur:
        groups.append(cur)
    return groups


def build(video_id, progress=lambda done, total: None):
    chunks = store.list_chunks(video_id)
    if not chunks:
        raise RuntimeError("No chunks to summarise")
    groups = _groups(chunks)
    part = _path(video_id) + ".part"  # finished sections are kept, so an interrupted run continues where it stopped
    done = {}
    try:
        with open(part, encoding="utf-8") as f:
            saved = json.load(f)
        if saved.get("index") == pipeline._file_fp(video_id, "index.json"):
            done = {(s["start_sec"], s["end_sec"]): s for s in saved["sections"]}
    except (OSError, ValueError, KeyError):
        pass
    fp = pipeline._file_fp(video_id, "index.json")
    results = {}  # group number -> finished section
    lock = threading.Lock()
    todo = []
    for i, g in enumerate(groups):
        key = (g[0]["start_sec"], g[-1]["end_sec"])
        if key in done:
            results[i] = done[key]
        else:
            todo.append(i)

    def save():  # called with the lock held: finished sections are kept in video order
        with open(part, "w", encoding="utf-8") as f:
            json.dump({"index": fp, "sections": [results[k] for k in sorted(results)]}, f, ensure_ascii=False)

    def one(i):
        g = groups[i]
        start, end = g[0]["start_sec"], g[-1]["end_sec"]
        text = "\n\n".join(c["text"] for c in g)
        summary = _ask(SECTION_SYSTEM, f"Transcript of the part from {_hms(start)} to {_hms(end)}:\n\n{text}", max_tokens=300)
        with lock:
            results[i] = {"start_sec": start, "end_sec": end, "summary": summary}
            save()
            progress(len(results), len(groups) + 1)

    progress(len(results), len(groups) + 1)
    if todo:  # several sections at the same time: each waits on the network, not on this machine
        with ThreadPoolExecutor(max_workers=max(1, min(PARALLEL, len(todo)))) as pool:
            for fut in [pool.submit(one, i) for i in todo]:
                fut.result()  # a failure is raised here; the finished sections stay saved in the .part file
    sections = [results[i] for i in range(len(groups))]
    progress(len(groups), len(groups) + 1)
    parts = [f"[{_hms(s['start_sec'])} - {_hms(s['end_sec'])}] {s['summary']}" for s in sections]
    while sum(len(p.split()) for p in parts) > 2600 and len(parts) > 1:  # very long video: shorten in steps first
        merged = []
        for k in range(0, len(parts), 6):
            merged.append(_ask(OVERVIEW_SYSTEM.replace("whole recorded video", "stretch of a recorded video"),
                               "\n\n".join(parts[k:k + 6]), max_tokens=350))
        parts = merged
    overview = _ask(OVERVIEW_SYSTEM, "\n\n".join(parts), max_tokens=450)
    data = {"overview": overview, "sections": sections, "index": pipeline._file_fp(video_id, "index.json"),
            "created": time.time(), "model": llm.settings()["model"]}
    path = _path(video_id)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)
    if os.path.exists(part):
        os.remove(part)
    return data


def shorten(sections, max_words=1500):
    """Section summaries as prompt text; for very long videos cut sentences so the prompt stays small."""
    sents = [re.split(r"(?<=[.!?])\s+", s["summary"]) for s in sections]
    keep = [len(x) for x in sents]
    while sum(len(" ".join(x[:k]).split()) for x, k in zip(sents, keep)) > max_words and max(keep) > 2:
        j = keep.index(max(keep))
        keep[j] -= 1
    return "\n".join(f"[{_hms(s['start_sec'])} - {_hms(s['end_sec'])}] {' '.join(x[:k])}" for s, x, k in zip(sections, sents, keep))
