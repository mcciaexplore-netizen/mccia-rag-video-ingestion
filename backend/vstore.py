"""Picks the vector store: VECTOR_STORE=pg (Postgres + pgvector) or the default faiss (files on this computer)."""
import os

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))  # VECTOR_STORE is read at import time

if (os.getenv("VECTOR_STORE") or "faiss").strip().lower() in ("pg", "postgres", "pgvector"):
    from pg_store import *  # noqa: F401,F403
    from pg_store import init_db, close  # noqa: F401
else:
    from faiss_store import *  # noqa: F401,F403
    from faiss_store import init_db, close  # noqa: F401
