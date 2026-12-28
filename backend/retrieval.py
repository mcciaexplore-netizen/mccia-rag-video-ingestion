"""Finding the right transcript passages for a question (no LLM, no network, standard library only).

Why this file exists: searching by meaning alone cannot answer "what happened in the first 10 minutes" (a position in
time, not a topic) and it misses exact names and numbers. Three tools fix that:

  parse_time_scope()  reads "first 10 mins", "last 5 minutes", "between 10 and 20 minutes", "at 1:05:30", "the
                      beginning/ending" and returns the time window the user means.
  window_chunks()     takes the stored chunks that fall in that window (in time order, thinned if there are many).
  bm25_rank() / hybrid()   keyword search (BM25) merged with the meaning search (reciprocal rank fusion), so exact
                      words such as names, numbers and product names are found too.
"""
import math
import re

# ---------------------------------------------------------------- time scope
_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "fortyfive": 45, "sixty": 60, "ninety": 90}
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(sorted(_WORD_NUM, key=len, reverse=True)) + r")"
_UNIT = r"(sec\w*|s\b|min\w*|m\b|hour\w*|hr\w*|h\b)"
_CLOCK = r"(\d{1,2}:\d{2}(?::\d{2})?)"
_FLAGS = re.IGNORECASE


def _num(s):
    s = s.lower()
    return float(_WORD_NUM[s]) if s in _WORD_NUM else float(s)


def _unit_sec(u):
    u = u.lower()
    return 3600 if u.startswith(("h",)) else 60 if u.startswith("m") else 1


def _clock_sec(t):
    parts = [int(p) for p in t.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else parts[0] * 60 + parts[1]


def parse_time_scope(question, total_sec):
    """Return {"from": s, "to": s, "why": text} for a question about a stretch of the video, else None.
    total_sec is the video length (end of its last chunk); windows are clamped to 0..total_sec."""
    q = (question or "").lower()
    total = float(total_sec or 0)
    win = None

    m = re.search(r"\b(?:first|initial|opening|starting|beginning)\s+" + _NUM + r"\s*" + _UNIT, q, _FLAGS)
    if m:
        win = (0, _num(m.group(1)) * _unit_sec(m.group(2)), f"first {m.group(1)} {m.group(2)}")
    if not win:
        m = re.search(r"\b(?:last|final|closing|ending)\s+" + _NUM + r"\s*" + _UNIT, q, _FLAGS)
        if m and total:
            win = (total - _num(m.group(1)) * _unit_sec(m.group(2)), total, f"last {m.group(1)} {m.group(2)}")
    if not win:  # "from 10:00 to 20:00", "between 5 and 10 minutes", "from 5 to 10 mins"
        m = re.search(r"\b(?:from|between)\s+" + _CLOCK + r"\s*(?:to|and|-|until|till)\s*" + _CLOCK, q, _FLAGS)
        if m:
            win = (_clock_sec(m.group(1)), _clock_sec(m.group(2)), f"{m.group(1)} to {m.group(2)}")
    if not win:
        m = re.search(r"\b(?:from|between)\s+" + _NUM + r"\s*(?:to|and|-|until|till)\s*" + _NUM + r"\s*" + _UNIT, q, _FLAGS)
        if m:
            u = _unit_sec(m.group(3))
            win = (_num(m.group(1)) * u, _num(m.group(2)) * u, f"{m.group(1)} to {m.group(2)} {m.group(3)}")
    if not win:  # "at 1:05:30", "around 12:40", "at the 20 minute mark", "minute 15"
        m = re.search(r"\b(?:at|around|near|about|by)\s+(?:the\s+)?" + _CLOCK, q, _FLAGS)
        if m:
            t = _clock_sec(m.group(1))
            win = (t - 90, t + 150, "around " + m.group(1))
    if not win:
        m = re.search(r"\b(?:at|around|near|about|by)?\s*(?:the\s+)?" + _NUM + r"[\s-]*(min\w*)[\s-]*(?:mark|point)\b|\bminute\s+" + _NUM, q, _FLAGS)
        if m:
            t = (_num(m.group(1)) * 60) if m.group(1) else (_num(m.group(3)) * 60)
            win = (t - 90, t + 150, "around minute " + str(int(t // 60)))
    if not win and total:
        if re.search(r"\b(?:at|in|toward|towards|by|near)\s+the\s+(?:very\s+)?(?:end|ending)\b|\b(?:conclusion|closing|wrap[- ]?up|final part)\b", q):
            win = (total - 300, total, "the end")
        elif re.search(r"\b(?:at|in|towards?|from)\s+the\s+(?:very\s+)?(?:beginning|start)\b|\b(?:introduction|intro|opening)\b|\bhow (?:did )?(?:it|the video) (?:begin|start)", q):
            win = (0, 300, "the beginning")
    if not win:
        return None
    a, b, why = win
    a, b = max(0.0, float(a)), float(b)
    if total:
        b = min(b, total)
    if b <= a:
        return None
    return {"from": a, "to": b, "why": why}


def window_chunks(chunks, start, end, max_n=12):
    """Chunks that overlap start..end, in time order. If there are more than max_n they are thinned evenly,
    so the answer still covers the whole window instead of only its first minutes."""
    inside = [c for c in chunks if c["end_sec"] > start and c["start_sec"] < end]
    inside.sort(key=lambda c: c["start_sec"])
    if len(inside) <= max_n:
        return inside
    step = len(inside) / max_n
    return [inside[int(i * step)] for i in range(max_n)]


def window_sections(sections, start, end):
    """The overview sections (summarize.py) that overlap the window."""
    return [s for s in (sections or []) if s["end_sec"] > start and s["start_sec"] < end]


# ------------------------------------------------------------ keyword search
_TOKEN = re.compile(r"[a-z0-9ऀ-ॿঀ-෿]+")  # letters and digits, including Indian scripts
_STOP = frozenset("a an the of to in on at is are was were be been it its this that these those and or but for with as by from "
                  "what which who whom whose when where why how did do does done about into than then there their they them "
                  "he she his her you your i we our us me my video say said tell talk talks talked discuss discussed".split())


def tokens(text):
    return [t for t in _TOKEN.findall((text or "").lower()) if t not in _STOP and len(t) > 1]


def bm25_rank(chunks, query, k=10, k1=1.5, b=0.75):
    """Rank chunks by BM25 for the query. Returns [(score, chunk)] best first, only chunks with a match."""
    q = set(tokens(query))
    if not q or not chunks:
        return []
    docs = [tokens(c.get("text", "")) for c in chunks]
    n = len(docs)
    avg = (sum(len(d) for d in docs) / n) or 1.0
    df = {}
    for d in docs:
        for t in set(d) & q:
            df[t] = df.get(t, 0) + 1
    scored = []
    for c, d in zip(chunks, docs):
        if not d:
            continue
        tf = {}
        for t in d:
            if t in q:
                tf[t] = tf.get(t, 0) + 1
        s = 0.0
        for t, f in tf.items():
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(d) / avg))
        if s > 0:
            scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    return scored[:k]


def hybrid(vector_hits, all_chunks, query, k=8, rrf_k=60):
    """Merge the meaning search (vector_hits, best first) with BM25 keyword search by reciprocal rank fusion.
    A passage found by both lists rises to the top. Returns up to k chunks, each with 'score' (the fused score)
    and 'found_by' ('meaning', 'keywords' or 'both')."""
    fused, seen_by = {}, {}
    for rank, c in enumerate(vector_hits):
        fused[c["start_sec"]] = fused.get(c["start_sec"], 0) + 1 / (rrf_k + rank + 1)
        seen_by.setdefault(c["start_sec"], set()).add("meaning")
    by_start = {c["start_sec"]: c for c in vector_hits}
    for rank, (_, c) in enumerate(bm25_rank(all_chunks, query, k=max(k * 2, 10))):
        fused[c["start_sec"]] = fused.get(c["start_sec"], 0) + 1 / (rrf_k + rank + 1)
        seen_by.setdefault(c["start_sec"], set()).add("keywords")
        by_start.setdefault(c["start_sec"], c)
    out = []
    for start in sorted(fused, key=lambda s: -fused[s])[:k]:
        c = dict(by_start[start])
        c["score"] = fused[start] * (rrf_k + 1) / 2  # about 0..1 so it reads like the old score
        c["found_by"] = "both" if len(seen_by[start]) == 2 else next(iter(seen_by[start]))
        out.append(c)
    return out
