"""All vector-database code for the MCCIA Video RAG backend lives here (Qdrant, local mode).

Data is saved in backend/vector_store/ - no server needed, nothing leaves this PC.
File is named qdrant_store.py (not qdrant_client.py) so it never hides the real package.

Design ("dictionary" with the timestamp as the key):
    chunk key  = (video_id, start_sec)
    chunk value = vector + payload {video_id, start_sec, end_sec, text}

The function names match the older pgvector.py, so the database can be swapped
later by replacing only this file.
"""
import atexit
import json
import os
import threading
import uuid

from qdrant_client import QdrantClient, models

EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "384"))  # fixed by the embedding model
STORE_DIR = os.getenv("VECTOR_STORE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "vector_store"))
COLLECTION = "chunks"
_VIDEOS_FILE = os.path.join(STORE_DIR, "videos.json")

_client = None
_lock = threading.Lock()


def _get_client():
    """One shared client: local mode locks the folder to a single opener."""
    global _client
    with _lock:
        if _client is None:
            os.makedirs(STORE_DIR, exist_ok=True)
            _client = QdrantClient(path=os.path.join(STORE_DIR, "qdrant"))
        return _client


def close():
    global _client
    with _lock:
        if _client is not None:
            _client.close()
            _client = None


def _point_id(video_id, start_sec):
    """Stable id from the key, so re-saving the same timestamp overwrites it."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{video_id}:{start_sec}"))


def _check_dim(values):
    if len(values) != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM} dimensions, got {len(values)}")
    return [float(v) for v in values]


def init_db():
    """Create the collection (cosine). Safe to repeat."""
    client = _get_client()
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            COLLECTION,
            vectors_config=models.VectorParams(size=EMBEDDING_DIM, distance=models.Distance.COSINE),
        )
    if not os.path.exists(_VIDEOS_FILE):
        _save_videos({})


# ---- video records (small JSON file: id, path, fingerprint, status) ----
def _load_videos():
    if not os.path.exists(_VIDEOS_FILE):
        return {}
    with open(_VIDEOS_FILE, encoding="utf-8") as f:
        return json.load(f)


def _save_videos(data):
    os.makedirs(STORE_DIR, exist_ok=True)
    tmp = _VIDEOS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, _VIDEOS_FILE)


def add_video(video_id, file_path, fingerprint=None):
    with _lock:
        videos = _load_videos()
        videos.setdefault(video_id, {"file_path": file_path, "fingerprint": fingerprint, "status": "processing"})
        _save_videos(videos)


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
            _save_videos(videos)


def list_videos():
    """All registered videos: {video_id: info}."""
    return _load_videos()


def get_video(video_id):
    return _load_videos().get(video_id)


# ---- chunks ----
def insert_chunks(video_id, chunks):
    """chunks: list of dicts {start_sec, end_sec, text, embedding}."""
    points = [
        models.PointStruct(
            id=_point_id(video_id, c["start_sec"]),
            vector=_check_dim(c["embedding"]),
            payload={"video_id": video_id, "start_sec": c["start_sec"], "end_sec": c["end_sec"], "text": c["text"]},
        )
        for c in chunks
    ]
    _get_client().upsert(COLLECTION, points=points)


def search_chunks(video_id, query_embedding, top_k=8):
    """Cosine-similarity search inside one video. Highest score = closest."""
    res = _get_client().query_points(
        COLLECTION,
        query=_check_dim(query_embedding),
        query_filter=models.Filter(must=[models.FieldCondition(key="video_id", match=models.MatchValue(value=video_id))]),
        limit=top_k,
        with_payload=True,
    )
    return [
        {"start_sec": p.payload["start_sec"], "end_sec": p.payload["end_sec"], "text": p.payload["text"], "score": float(p.score)}
        for p in res.points
    ]


def get_chunk_at(video_id, start_sec):
    """Exact 'dictionary' lookup by timestamp key."""
    pts = _get_client().retrieve(COLLECTION, ids=[_point_id(video_id, start_sec)], with_payload=True)
    if not pts:
        return None
    p = pts[0].payload
    return {"start_sec": p["start_sec"], "end_sec": p["end_sec"], "text": p["text"]}


def clear_chunks(video_id):
    """Remove a video's stored chunks but keep its record (used before re-processing)."""
    _get_client().delete(
        COLLECTION,
        points_selector=models.FilterSelector(
            filter=models.Filter(must=[models.FieldCondition(key="video_id", match=models.MatchValue(value=video_id))])
        ),
    )


def list_chunks(video_id):
    """Every stored chunk of a video in time order: [{start_sec, end_sec, text}]."""
    flt = models.Filter(must=[models.FieldCondition(key="video_id", match=models.MatchValue(value=video_id))])
    out, offset = [], None
    while True:
        pts, offset = _get_client().scroll(COLLECTION, scroll_filter=flt, limit=256, offset=offset, with_payload=True)
        out += [{"start_sec": p.payload["start_sec"], "end_sec": p.payload["end_sec"], "text": p.payload["text"]} for p in pts]
        if offset is None:
            break
    return sorted(out, key=lambda m: m["start_sec"])


def delete_video(video_id):
    _get_client().delete(
        COLLECTION,
        points_selector=models.FilterSelector(
            filter=models.Filter(must=[models.FieldCondition(key="video_id", match=models.MatchValue(value=video_id))])
        ),
    )
    with _lock:
        videos = _load_videos()
        videos.pop(video_id, None)
        _save_videos(videos)


atexit.register(close)  # close cleanly when Python exits (avoids a harmless shutdown warning)
