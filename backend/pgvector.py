"""All PostgreSQL + pgvector code for the MCCIA Video RAG backend lives here.

Notes:
- This file is named pgvector.py, so we do NOT use the `pgvector` pip package
  (it would be shadowed). Vectors are sent as text like '[0.1,0.2]' and cast
  with ::vector.
- Driver: pg8000 (pure Python, needs no DLL).

Table design ("dictionary" with the timestamp as the key):
    chunks[(video_id, start_sec)] -> text + embedding vector
"""
import os
from urllib.parse import unquote, urlparse

import pg8000.dbapi
from dotenv import load_dotenv

load_dotenv()  # reads backend/.env if present (keeps passwords out of the code)

EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "384"))  # fixed by the embedding model


def get_connection():
    """Connect using DATABASE_URL (Supabase) if set, else the PG* settings (local)."""
    url = os.getenv("DATABASE_URL")
    if url:
        u = urlparse(url)
        host = u.hostname
        settings = dict(
            host=host,
            port=u.port or 5432,
            database=(u.path or "/postgres").lstrip("/") or "postgres",
            user=unquote(u.username or ""),
            password=unquote(u.password or ""),
        )
    else:
        host = os.getenv("PGHOST", "localhost")
        settings = dict(
            host=host,
            port=int(os.getenv("PGPORT", "5432")),
            database=os.getenv("PGDATABASE", "mccia_rag"),
            user=os.getenv("PGUSER", "postgres"),
            password=os.getenv("PGPASSWORD", "postgres"),
        )
    if host not in ("localhost", "127.0.0.1"):
        settings["ssl_context"] = True  # Supabase requires SSL
    return pg8000.dbapi.connect(**settings)


def _run(sql, params=None, fetch=None, many=False):
    """Run one statement in its own transaction. fetch: None | 'one' | 'all'."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        if many:
            cur.executemany(sql, params)
        else:
            cur.execute(sql, params or ())
        result = None
        if fetch == "one":
            result = cur.fetchone()
        elif fetch == "all":
            result = cur.fetchall()
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _to_vector(values):
    """Python list of floats -> pgvector text literal."""
    if len(values) != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM} dimensions, got {len(values)}")
    return "[" + ",".join(str(float(v)) for v in values) + "]"


def init_db():
    """Create the extension, tables and the cosine HNSW index (safe to run repeatedly)."""
    _run("CREATE EXTENSION IF NOT EXISTS vector")
    _run("""
        CREATE TABLE IF NOT EXISTS videos (
            video_id    TEXT PRIMARY KEY,
            file_path   TEXT NOT NULL,
            fingerprint TEXT UNIQUE,
            status      TEXT NOT NULL DEFAULT 'processing',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")
    _run(f"""
        CREATE TABLE IF NOT EXISTS chunks (
            video_id   TEXT    NOT NULL REFERENCES videos(video_id) ON DELETE CASCADE,
            start_sec  INTEGER NOT NULL,
            end_sec    INTEGER NOT NULL,
            text       TEXT    NOT NULL,
            embedding  vector({EMBEDDING_DIM}) NOT NULL,
            PRIMARY KEY (video_id, start_sec)
        )""")
    _run("""
        CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
        ON chunks USING hnsw (embedding vector_cosine_ops)""")


def add_video(video_id, file_path, fingerprint=None):
    _run(
        "INSERT INTO videos (video_id, file_path, fingerprint) VALUES (%s, %s, %s) "
        "ON CONFLICT (video_id) DO NOTHING",
        (video_id, file_path, fingerprint),
    )


def find_video_by_fingerprint(fingerprint):
    """Return video_id if this video was already processed, else None."""
    row = _run("SELECT video_id FROM videos WHERE fingerprint = %s", (fingerprint,), fetch="one")
    return row[0] if row else None


def set_status(video_id, status):
    _run("UPDATE videos SET status = %s WHERE video_id = %s", (status, video_id))


def insert_chunks(video_id, chunks):
    """chunks: list of dicts {start_sec, end_sec, text, embedding}."""
    rows = [
        (video_id, c["start_sec"], c["end_sec"], c["text"], _to_vector(c["embedding"]))
        for c in chunks
    ]
    _run(
        "INSERT INTO chunks (video_id, start_sec, end_sec, text, embedding) "
        "VALUES (%s, %s, %s, %s, %s::vector) "
        "ON CONFLICT (video_id, start_sec) DO UPDATE "
        "SET end_sec = EXCLUDED.end_sec, text = EXCLUDED.text, embedding = EXCLUDED.embedding",
        rows,
        many=True,
    )


def search_chunks(video_id, query_embedding, top_k=8):
    """Cosine-similarity search inside one video. Highest score = closest."""
    vec = _to_vector(query_embedding)
    rows = _run(
        "SELECT start_sec, end_sec, text, 1 - (embedding <=> %s::vector) AS score "
        "FROM chunks WHERE video_id = %s "
        "ORDER BY embedding <=> %s::vector LIMIT %s",
        (vec, video_id, vec, top_k),
        fetch="all",
    )
    return [{"start_sec": r[0], "end_sec": r[1], "text": r[2], "score": float(r[3])} for r in rows]


def get_chunk_at(video_id, start_sec):
    """Exact 'dictionary' lookup by timestamp key."""
    r = _run(
        "SELECT start_sec, end_sec, text FROM chunks WHERE video_id = %s AND start_sec = %s",
        (video_id, start_sec),
        fetch="one",
    )
    return {"start_sec": r[0], "end_sec": r[1], "text": r[2]} if r else None
