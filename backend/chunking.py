"""Turn-aware chunks with speaker names (replaces the fixed 45-second window).

Input : transcript segments (transcript.json), speaker turns (speakers.json), and who is who (names + roles).
Output: chunks whose text starts every line with a header, for example
            [00:04:57 - 00:05:20] Vinh Giang (guest): I started speaking when ...
        plus the facts the search can filter on: speaker_name, speaker_role, speakers, start_sec, end_sec, turn_id.

Rules
  * A chunk never cuts a speaker's turn in the middle: when the speaker changes, the chunk ends.
  * A long turn (over CHUNK_MAX_WORDS words, about 400 tokens) is cut into pieces that overlap by
    CHUNK_OVERLAP_WORDS words. Overlap is used ONLY inside one speaker's monologue.
  * A very short turn ("yes", "right", a one-line question) is too small to search well. It is put in
    front of the next turn's chunk, with its own header line, so the question stays with its answer.
    Set CHUNK_MIN_WORDS=0 to switch this off: then every chunk holds exactly one speaker.
Words come from Whisper's word timestamps when the transcript has them; older transcripts without them get
their words spread evenly over each line, which is accurate enough to place a speaker change.
"""
import bisect
import math
import os

MAX_WORDS = int(os.getenv("CHUNK_MAX_WORDS", "300"))
OVERLAP_WORDS = int(os.getenv("CHUNK_OVERLAP_WORDS", "40"))
MIN_WORDS = int(os.getenv("CHUNK_MIN_WORDS", "12"))
TURN_GAP_SEC = 3.0  # same speaker, silence longer than this = a new turn


def _hms(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


# ---------- words with a speaker ----------
def words_of(segments):
    """[[start, end, word], ...] in time order."""
    out = []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        if s.get("words"):
            out += [[w[0], w[1], str(w[2]).strip()] for w in s["words"] if str(w[2]).strip()]
            continue
        parts = text.split()
        step = (s["end"] - s["start"]) / len(parts)
        out += [[s["start"] + i * step, s["start"] + (i + 1) * step, p] for i, p in enumerate(parts)]
    return out


def label_words(words, speakers):
    """The speaker label of every word: the speaker turn that contains the middle of the word, or the nearest
    one when the word falls in a gap. A single word that differs from both neighbours is treated as noise."""
    turns = sorted(speakers, key=lambda t: t["start"])
    if not turns:
        return ["Unknown"] * len(words)
    starts = [t["start"] for t in turns]
    labels = []
    for w in words:
        mid = (w[0] + w[1]) / 2
        i = bisect.bisect_right(starts, mid) - 1
        if i >= 0 and mid <= turns[i]["end"]:
            labels.append(turns[i]["speaker"])
            continue
        cands = [turns[j] for j in (i, i + 1) if 0 <= j < len(turns)]
        labels.append(min(cands, key=lambda t: min(abs(t["start"] - mid), abs(t["end"] - mid)))["speaker"])
    for k in range(1, len(labels) - 1):
        if labels[k] != labels[k - 1] and labels[k - 1] == labels[k + 1]:
            labels[k] = labels[k - 1]
    return labels


def build_turns(words, labels, gap_sec=TURN_GAP_SEC):
    """Join neighbouring words of the same speaker: [{speaker, start, end, words:[[s,e,w],..]}]."""
    turns = []
    for w, lab in zip(words, labels):
        last = turns[-1] if turns else None
        if last and last["speaker"] == lab and w[0] - last["end"] <= gap_sec:
            last["words"].append(w)
            last["end"] = w[1]
        else:
            turns.append({"speaker": lab, "start": w[0], "end": w[1], "words": [w]})
    for i, t in enumerate(turns):
        t["turn_id"] = i
    return turns


# ---------- chunks ----------
def _who(people, label):
    p = (people or {}).get(label) or {}
    return p.get("name") or label, p.get("role") if p.get("role") in ("host", "guest") else None


def _piece(turn, words):
    return {"speaker": turn["speaker"], "turn_id": turn["turn_id"], "words": words}


def _chunk(pieces, people):
    lines, speakers, count = [], [], {}
    for p in pieces:
        name, role = _who(people, p["speaker"])
        start, end = p["words"][0][0], p["words"][-1][1]
        text = " ".join(w[2] for w in p["words"])
        head = f"[{_hms(start)} - {_hms(end)}] {name}" + (f" ({role})" if role else "")
        lines.append({"speaker_name": name, "speaker_role": role, "speaker_label": p["speaker"],
                      "start": round(start, 2), "end": round(end, 2), "turn_id": p["turn_id"],
                      "text": text, "line": f"{head}: {text}"})
        if name not in speakers:
            speakers.append(name)
        count[name] = count.get(name, 0) + len(p["words"])
    main = max(count, key=count.get)
    main_line = next(l for l in lines if l["speaker_name"] == main)
    return {
        "start_sec": int(lines[0]["start"]),
        "end_sec": max(int(math.ceil(lines[-1]["end"])), int(lines[0]["start"]) + 1),
        "text": "\n".join(l["line"] for l in lines),
        "speaker_name": main,
        "speaker_role": main_line["speaker_role"],
        "speakers": speakers,
        "turn_id": main_line["turn_id"],
        "turn_ids": [l["turn_id"] for l in lines],
        "lines": [{k: v for k, v in l.items() if k != "line"} for l in lines],
    }


def make_chunks(turns, people=None):
    """turns from build_turns -> chunks (without embeddings). people: {label: {name, role}}."""
    chunks, pending = [], []  # pending = short turns waiting to be put in front of the next chunk

    def emit(pieces):
        chunks.append(_chunk(pieces, people))

    for t in turns:
        n = len(t["words"])
        if n < MIN_WORDS:
            pending.append(_piece(t, t["words"]))
            if sum(len(p["words"]) for p in pending) >= MIN_WORDS:  # quick back-and-forth: enough for a chunk
                emit(pending)
                pending = []
            continue
        if n <= MAX_WORDS:
            emit(pending + [_piece(t, t["words"])])
            pending = []
            continue
        step = max(1, MAX_WORDS - OVERLAP_WORDS)  # a long monologue: overlapping pieces, one speaker only
        i = 0
        while True:
            piece = _piece(t, t["words"][i:i + MAX_WORDS])
            emit(pending + [piece])
            pending = []
            if i + MAX_WORDS >= n:
                break
            i += step
    if pending:
        if chunks and sum(len(l["text"].split()) for l in chunks[-1]["lines"]) + \
                sum(len(p["words"]) for p in pending) <= MAX_WORDS:
            chunks[-1] = _chunk(_pieces_of(chunks[-1], turns) + pending, people)
        else:
            emit(pending)

    last = -1  # the search keys on start_sec: it must be unique and increasing
    for c in chunks:
        c["start_sec"] = max(c["start_sec"], last + 1)
        c["end_sec"] = max(c["end_sec"], c["start_sec"] + 1)
        last = c["start_sec"]
    return chunks


def _pieces_of(chunk, turns):
    """Rebuild the pieces of an already made chunk (only needed to add trailing short turns to the last chunk)."""
    by_id = {t["turn_id"]: t for t in turns}
    out = []
    for l in chunk["lines"]:
        t = by_id[l["turn_id"]]
        words = [w for w in t["words"] if l["start"] - 0.01 <= w[0] <= l["end"] + 0.01]
        out.append(_piece(t, words))
    return out


def build(segments, speakers, people=None):
    """The whole thing: transcript segments + speaker turns + names -> chunks."""
    words = words_of(segments)
    if not words:
        return []
    turns = build_turns(words, label_words(words, speakers))
    return make_chunks(turns, people)
