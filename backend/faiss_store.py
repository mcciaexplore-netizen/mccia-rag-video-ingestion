"""All vector-database code for the MCCIA Video RAG backend (FAISS version).

FAISS stores only vectors, so each video gets TWO files in backend/vector_store/faiss/:
    <video_id>.faiss  -> the vectors (exact cosine search, IndexFlatIP on normalised vectors)
    <video_id>.json   -> row n = {start_sec, end_sec, text} for vector n
Video records (path, fingerprint, status) live in videos.json in the same folder.

Design ("dictionary" with the timestamp as the key):  (video_id, start_sec) -> text + vector

Function names match qdrant_store.py, so either file can be used by the rest of the app.
File is named faiss_store.py (not faiss.py) so it never hides the real faiss package.
"""
import atexit  # noqa: F401  (kept for symmetry; FAISS needs no explicit close)
import json
import time
import os
import re
import threading

import faiss
import numpy as np

EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "384"))  # fixed by the embedding model
_BASE = os.getenv("VECTOR_STORE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "vector_store"))
STORE_DIR = os.path.join(_BASE, "faiss")
_VIDEOS_FILE = os.path.join(STORE_DIR, "videos.json")
_lock = threading.RLock()


# ---------- helpers ----------
def _safe(video_id):
    """Make a video id safe to use as a file name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", video_id)


def _paths(video_id):
    base = os.path.join(STORE_DIR, _safe(video_id))
    return base + ".faiss", base + ".json"


def _prepare(values):
    """Check size, return a normalised float32 row (cosine = inner product of unit vectors)."""
    if len(values) != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM} dimensions, got {len(values)}")
    v = np.asarray(values, dtype="float32").reshape(1, -1)
    faiss.normalize_L2(v)
    return v


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    for attempt in range(15):  # Windows refuses the swap while any program (antivirus, indexer, editor) has the file open: wait and try again
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 14:
                raise
            time.sleep(0.1 * (attempt + 1))


def _load(video_id):
    """Return (vectors ndarray n x dim, meta list). Empty if the video has no chunks yet."""
    fpath, jpath = _paths(video_id)
    if not (os.path.exists(fpath) and os.path.exists(jpath)):
        return np.empty((0, EMBEDDING_DIM), dtype="float32"), []
    index = faiss.read_index(fpath)
    with open(jpath, encoding="utf-8") as f:
        meta = json.load(f)
    vecs = index.reconstruct_n(0, index.ntotal) if index.ntotal else np.empty((0, EMBEDDING_DIM), dtype="float32")
    return vecs, meta


def _save(video_id, vecs, meta):
    fpath, jpath = _paths(video_id)
    index = faiss.IndexFlatIP(EMBEDDING_DIM)
    if len(vecs):
        index.add(np.ascontiguousarray(vecs, dtype="float32"))
    tmp = fpath + ".tmp"
    faiss.write_index(index, tmp)
    os.replace(tmp, fpath)
    _write_json(jpath, meta)


# ---------- setup ----------
def init_db():
    """Create the store folder. Safe to repeat."""
    os.makedirs(STORE_DIR, exist_ok=True)
    if not os.path.exists(_VIDEOS_FILE):
        _write_json(_VIDEOS_FILE, {})


def close():
    """Nothing to close for FAISS (kept so it matches qdrant_store.py)."""


# ---------- video records ----------
def _load_videos():
    with _lock:  # readers share the writers' lock: on Windows a file that is open for reading cannot be replaced
        if not os.path.exists(_VIDEOS_FILE):
            return {}
        with open(_VIDEOS_FILE, encoding="utf-8") as f:
            return json.load(f)


def add_video(video_id, file_path, fingerprint=None):
    with _lock:
        init_db()
        videos = _load_videos()
        videos.setdefault(video_id, {"file_path": file_path, "fingerprint": fingerprint, "status": "processing"})
        _write_json(_VIDEOS_FILE, videos)


def find_video_by_fingerprint(fingerprint):
    """Return video_id if this video was already processed, else None."""
    for vid, info in _load_videos().items():
        if fingerprint and info.get("fingerprint") == fingerprint:
            return vid
    return None


def set_status(video_id, status, detail=None):
    with _lock:
        videos = _load_videos()
        if video_id in videos:
            videos[video_id]["status"] = status
            videos[video_id]["detail"] = detail
            _write_json(_VIDEOS_FILE, videos)


def list_videos():
    """All registered videos: {video_id: info}."""
    return _load_videos()


def get_video(video_id):
    return _load_videos().get(video_id)


# ---------- chunks ----------
def insert_chunks(video_id, chunks):
    """chunks: list of dicts {start_sec, end_sec, text, embedding, ...}. Any extra keys (speaker_name, speaker_role,
    speakers, turn_id, lines) are stored with the chunk. Same start_sec overwrites."""
    with _lock:
        init_db()
        vecs, meta = _load(video_id)
        rows = {m["start_sec"]: (vecs[i], m) for i, m in enumerate(meta)}
        for c in chunks:
            rows[c["start_sec"]] = (
                _prepare(c["embedding"])[0],
                {k: v for k, v in c.items() if k != "embedding"},  # start/end/text + speaker facts, if any
            )
        order = sorted(rows)
        _save(video_id, np.vstack([rows[k][0] for k in order]), [rows[k][1] for k in order])


def replace_chunks(video_id, chunks):
    """Swap a video's chunks for new ones in one step, so readers never see an empty or half-new index."""
    with _lock:
        clear_chunks(video_id)
        insert_chunks(video_id, chunks)


def search_chunks(video_id, query_embedding, top_k=8):
    """Cosine-similarity search inside one video. Highest score = closest."""
    q = _prepare(query_embedding)
    fpath, jpath = _paths(video_id)
    if not (os.path.exists(fpath) and os.path.exists(jpath)):
        return []
    with _lock:
        index = faiss.read_index(fpath)
        with open(jpath, encoding="utf-8") as f:
            meta = json.load(f)
    if index.ntotal == 0:
        return []
    scores, ids = index.search(q, min(top_k, index.ntotal))
    return [
        {**meta[i], "score": float(s)}
        for s, i in zip(scores[0], ids[0])
        if i != -1
    ]


def get_chunk_at(video_id, start_sec):
    """Exact 'dictionary' lookup by timestamp key."""
    _, jpath = _paths(video_id)
    if not os.path.exists(jpath):
        return None
    with open(jpath, encoding="utf-8") as f:
        meta = json.load(f)
    for m in meta:
        if m["start_sec"] == start_sec:
            return dict(m)
    return None


def clear_chunks(video_id):
    """Remove a video's stored chunks but keep its record (used before re-processing)."""
    with _lock:
        for p in _paths(video_id):
            if os.path.exists(p):
                os.remove(p)


def relabel_chunks(video_id, people):
    """Put new speaker names into the stored chunks WITHOUT touching the vectors (no re-embedding).
    people: {label: {name, role}}. Each chunk keeps its lines with the original label, so its text, speaker list
    and main speaker are rebuilt from them. Returns how many chunks changed."""
    import chunking
    _, jpath = _paths(video_id)
    with _lock:
        if not os.path.exists(jpath):
            return 0
        with open(jpath, encoding="utf-8") as f:
            meta = json.load(f)
        changed = 0
        for m in meta:
            lines = m.get("lines")
            if not lines or not all(l.get("speaker_label") for l in lines):
                continue
            out, speakers, count = [], [], {}
            for l in lines:
                name, role = chunking._who(people, l["speaker_label"])
                l["speaker_name"], l["speaker_role"] = name, role
                head = f"[{chunking._hms(l['start'])} - {chunking._hms(l['end'])}] {name}" + (f" ({role})" if role else "")
                out.append(f"{head}: {l['text']}")
                if name not in speakers:
                    speakers.append(name)
                count[name] = count.get(name, 0) + len(l["text"].split())
            main = max(count, key=count.get)
            new = {"text": "\n".join(out), "speaker_name": main, "speakers": speakers,
                   "speaker_role": next(l["speaker_role"] for l in lines if l["speaker_name"] == main)}
            if any(m.get(k) != v for k, v in new.items()):
                m.update(new)
                changed += 1
        if changed:
            _write_json(jpath, meta)
        return changed


def list_chunks(video_id):
    """Every stored chunk of a video in time order: [{start_sec, end_sec, text}]."""
    _, jpath = _paths(video_id)
    if not os.path.exists(jpath):
        return []
    with open(jpath, encoding="utf-8") as fh:
        meta = json.load(fh)
    return sorted((dict(m) for m in meta), key=lambda m: m["start_sec"])


def delete_video(video_id):
    with _lock:
        for p in _paths(video_id):
            if os.path.exists(p):
                os.remove(p)
        videos = _load_videos()
        videos.pop(video_id, None)
        _write_json(_VIDEOS_FILE, videos)
