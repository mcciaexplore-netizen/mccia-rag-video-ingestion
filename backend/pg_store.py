"""Vector store in PostgreSQL + pgvector (same functions as faiss_store.py, so the rest of the app does not change).

Why: FAISS keeps the index in files on one computer. With Postgres the index lives next to the chat history, survives
re-deploys, and several servers can search the same videos. Needs DATABASE_URL and the `vector` extension
(Neon / Supabase / Vercel Postgres all have it).   Switch on with VECTOR_STORE=pg in backend/.env.
Tables:  videos(video_id, file_path, fingerprint, status, detail)
         chunks(video_id, start_sec, meta jsonb, embedding vector(N))   key = (video_id, start_sec)
"""
import json
import os
import threading

import db

EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "384"))
_ready = False
_lock = threading.Lock()


_local = threading.local()


def _c(fresh=False):
    """One connection per thread, reused (opening a new one to a far-away database costs seconds)."""
    if not db.is_pg():
        raise RuntimeError("VECTOR_STORE=pg needs DATABASE_URL to be a postgresql:// string")
    c = getattr(_local, "c", None)
    if fresh or c is None or c.closed:
        if c is not None and not c.closed:
            try:
                c.close()
            except Exception:
                pass
        _local.c = c = db._connect()
    return c


def _retry(fn):
    """Run fn(connection); if the shared connection had gone stale (server closed it), reconnect and run it once more."""
    import psycopg
    c = _c()
    try:
        return fn(c)
    except psycopg.OperationalError:
        return fn(_c(fresh=True))


def init_db():
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        c = _c()
        try:
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
            c.execute("CREATE TABLE IF NOT EXISTS videos (video_id TEXT PRIMARY KEY, file_path TEXT, fingerprint TEXT, "
                      "status TEXT NOT NULL DEFAULT 'processing', detail TEXT)")
            c.execute(f"CREATE TABLE IF NOT EXISTS chunks (video_id TEXT NOT NULL, start_sec DOUBLE PRECISION NOT NULL, "
                      f"meta JSONB NOT NULL, embedding vector({EMBEDDING_DIM}) NOT NULL, PRIMARY KEY (video_id, start_sec))")
            c.execute("CREATE INDEX IF NOT EXISTS idx_videos_fp ON videos(fingerprint)")
            c.commit()
        finally:
            c.rollback()
        _ready = True


def close():
    """Nothing to close (connections are short-lived)."""


def _vec(values):
    if len(values) != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM} dimensions, got {len(values)}")
    return "[" + ",".join(repr(float(x)) for x in values) + "]"


def _q(sql, params=()):
    init_db()

    def go(c):
        try:
            rows = [dict(r) for r in c.execute(sql, params).fetchall()]
            c.rollback()  # end the read transaction
            return rows
        except Exception:
            c.rollback()
            raise
    return _retry(go)


def _w(statements):
    init_db()

    def go(c):
        try:
            for sql, params in statements:
                c.execute(sql, params)
            c.commit()
        except Exception:
            c.rollback()
            raise
    return _retry(go)


# ---------- video records ----------
def add_video(video_id, file_path, fingerprint=None):
    _w([("INSERT INTO videos (video_id, file_path, fingerprint) VALUES (%s,%s,%s) ON CONFLICT (video_id) DO NOTHING",
         (video_id, file_path, fingerprint))])


def find_video_by_fingerprint(fingerprint):
    if not fingerprint:
        return None
    r = _q("SELECT video_id FROM videos WHERE fingerprint=%s LIMIT 1", (fingerprint,))
    return r[0]["video_id"] if r else None


def set_status(video_id, status, detail=None):
    _w([("UPDATE videos SET status=%s, detail=%s WHERE video_id=%s", (status, detail, video_id))])


def list_videos():
    return {r["video_id"]: {"file_path": r["file_path"], "fingerprint": r["fingerprint"], "status": r["status"], "detail": r["detail"]}
            for r in _q("SELECT * FROM videos")}


def get_video(video_id):
    return list_videos_one(video_id)


def list_videos_one(video_id):
    r = _q("SELECT * FROM videos WHERE video_id=%s", (video_id,))
    return {"file_path": r[0]["file_path"], "fingerprint": r[0]["fingerprint"], "status": r[0]["status"], "detail": r[0]["detail"]} if r else None


# ---------- chunks ----------
_UPSERT = ("INSERT INTO chunks (video_id, start_sec, meta, embedding) VALUES (%s,%s,%s::jsonb,%s::vector) "
           "ON CONFLICT (video_id, start_sec) DO UPDATE SET meta=EXCLUDED.meta, embedding=EXCLUDED.embedding")


def _rows(video_id, chunks):
    return [(_UPSERT, (video_id, c["start_sec"], json.dumps({k: v for k, v in c.items() if k != "embedding"}, default=float), _vec(c["embedding"])))
            for c in chunks]


def insert_chunks(video_id, chunks):
    _w(_rows(video_id, chunks))


def replace_chunks(video_id, chunks):
    """Delete and insert in ONE transaction, so readers never see an empty or half-new index."""
    _w([("DELETE FROM chunks WHERE video_id=%s", (video_id,))] + _rows(video_id, chunks))


def search_chunks(video_id, query_embedding, top_k=8):
    v = _vec(query_embedding)
    rows = _q("SELECT meta, 1 - (embedding <=> %s::vector) AS score FROM chunks WHERE video_id=%s "
              "ORDER BY embedding <=> %s::vector LIMIT %s", (v, video_id, v, int(top_k)))
    return [{**r["meta"], "score": float(r["score"])} for r in rows]


def get_chunk_at(video_id, start_sec):
    r = _q("SELECT meta FROM chunks WHERE video_id=%s AND start_sec=%s", (video_id, start_sec))
    return dict(r[0]["meta"]) if r else None


def clear_chunks(video_id):
    _w([("DELETE FROM chunks WHERE video_id=%s", (video_id,))])


def list_chunks(video_id):
    return [dict(r["meta"]) for r in _q("SELECT meta FROM chunks WHERE video_id=%s ORDER BY start_sec", (video_id,))]


def delete_video(video_id):
    _w([("DELETE FROM chunks WHERE video_id=%s", (video_id,)), ("DELETE FROM videos WHERE video_id=%s", (video_id,))])
