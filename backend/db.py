"""One database door for chat history: SQLite by default, PostgreSQL when DATABASE_URL is set.

    DATABASE_URL empty                      -> SQLite file backend/chat.db (nothing to install, good for development)
    DATABASE_URL=postgresql://user:pw@host/db?sslmode=require
                                            -> PostgreSQL (Vercel Postgres / Neon / Supabase / any server)

All SQL elsewhere is written once with ? placeholders; this file turns them into %s for PostgreSQL, so the same
code runs on both. PostgreSQL needs the package `psycopg` (pip install "psycopg[binary]"); it is imported only when
DATABASE_URL points at Postgres, so SQLite users never need it.
"""
import os
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_init_lock = threading.Lock()
_ready = {}  # database address -> schema already created in this process


def url():
    # Safety net for the automated tests: while they run (tests/__init__.py sets MCCIA_TESTING) the real database is off limits,
    # even if something reloads backend/.env in the middle of a test. Only a test that sets MCCIA_TEST_PG may use Postgres.
    if os.getenv("MCCIA_TESTING") == "1" and os.getenv("MCCIA_TEST_PG") != "1":
        return ""
    return (os.getenv("DATABASE_URL") or "").strip()


def is_pg():
    return url().startswith(("postgres://", "postgresql://"))


def sqlite_path():
    return os.getenv("CHAT_DB") or os.path.join(BASE_DIR, "chat.db")


def now_ms():
    return int(time.time() * 1000)


def _connect():
    if is_pg():
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:
            raise RuntimeError('DATABASE_URL points at PostgreSQL but the driver is missing. Run: pip install "psycopg[binary]"') from e
        # prepare_threshold=None: pooled hosts (Neon/Supabase pgbouncer) do not allow server-side prepared statements
        return psycopg.connect(url(), row_factory=dict_row, prepare_threshold=None, connect_timeout=15)
    c = sqlite3.connect(sqlite_path(), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    return c


# ---- Postgres: connections are kept and reused. Opening one over the internet (TLS + login) takes about two seconds, and it used to
# be done again for every single request. SQLite (a local file) is cheap to open and stays as it was.
_pool = []
_pool_lock = threading.Lock()
_POOL_MAX = 6


def _acquire():
    if not is_pg():
        return _connect()
    with _pool_lock:
        while _pool:
            c = _pool.pop()
            if not c.closed:
                return c
    return _connect()


def _release(c, broken=False):
    if not is_pg():
        c.close()
        return
    if not broken and not c.closed:
        try:
            c.rollback()  # ends a read transaction: the connection is clean for the next user
            with _pool_lock:
                if len(_pool) < _POOL_MAX:
                    _pool.append(c)
                    return
        except Exception:  # noqa: BLE001 - a connection that cannot even roll back is dropped
            pass
    try:
        c.close()
    except Exception:  # noqa: BLE001
        pass


def _is_conn_error(e):
    """The server closed an idle connection (or the network dropped): open a fresh one and try again."""
    return type(e).__module__.startswith("psycopg") and type(e).__name__ in ("OperationalError", "InterfaceError", "AdminShutdown", "ConnectionTimeout")


_SCHEMA_SQLITE = [
    """CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL DEFAULT 'New chat',
        video_id TEXT, video_json TEXT, session_id TEXT, pinned INTEGER NOT NULL DEFAULT 0,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role TEXT NOT NULL, content TEXT NOT NULL, sources_json TEXT, meta_json TEXT, at_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '', pw_hash TEXT NOT NULL, created_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL)""",
]
_SCHEMA_PG = [
    """CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL DEFAULT 'New chat',
        video_id TEXT, video_json TEXT, session_id TEXT, pinned INTEGER NOT NULL DEFAULT 0,
        created_ms BIGINT NOT NULL, updated_ms BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS messages (
        seq BIGSERIAL PRIMARY KEY, id TEXT NOT NULL UNIQUE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role TEXT NOT NULL, content TEXT NOT NULL, sources_json TEXT, meta_json TEXT, at_ms BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '', pw_hash TEXT NOT NULL, created_ms BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_ms BIGINT NOT NULL, expires_ms BIGINT NOT NULL, last_ms BIGINT NOT NULL)""",
]
_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_conv_owner ON conversations(owner, updated_ms)",
    "CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_sess_user ON sessions(user_id)",
]


def _migrate(c):
    """Additive changes for the context memory (context_manager.py). Safe to run again; nothing is dropped or rewritten.
      conversations.pinned_summary    the running summary of the OLD part of a chat
      conversations.summary_upto_seq  messages with seq <= this are folded into the summary; the rest is the "active tail"
      full-text search on messages    SQLite: an FTS5 table kept in step by triggers; Postgres: a GIN index on to_tsvector
      messages are append-only        a trigger refuses any edit of content, sources or role"""
    try:
        if is_pg():
            for stmt in ("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS pinned_summary TEXT NOT NULL DEFAULT ''",
                         "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS summary_upto_seq BIGINT NOT NULL DEFAULT 0",
                         "CREATE INDEX IF NOT EXISTS idx_msg_fts ON messages USING GIN (to_tsvector('simple', content))",
                         "CREATE OR REPLACE FUNCTION mccia_messages_immutable() RETURNS trigger AS $$ BEGIN "
                         "RAISE EXCEPTION 'messages are append-only'; END; $$ LANGUAGE plpgsql"):
                c.execute(stmt)
            if not c.execute("SELECT 1 FROM pg_trigger WHERE tgname = 'msg_immutable'").fetchall():
                c.execute("CREATE TRIGGER msg_immutable BEFORE UPDATE OF content, sources_json, role ON messages "
                          "FOR EACH ROW EXECUTE FUNCTION mccia_messages_immutable()")
        else:
            have = {r[1] for r in c.execute("PRAGMA table_info(conversations)").fetchall()}
            if "pinned_summary" not in have:
                c.execute("ALTER TABLE conversations ADD COLUMN pinned_summary TEXT NOT NULL DEFAULT ''")
            if "summary_upto_seq" not in have:
                c.execute("ALTER TABLE conversations ADD COLUMN summary_upto_seq INTEGER NOT NULL DEFAULT 0")
            c.execute("CREATE TRIGGER IF NOT EXISTS msg_immutable BEFORE UPDATE OF content, sources_json, role ON messages "
                      "BEGIN SELECT RAISE(ABORT, 'messages are append-only'); END")
            new = not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'messages_fts'").fetchall()
            try:
                c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, conversation_id UNINDEXED, seq UNINDEXED)")
                c.execute("CREATE TRIGGER IF NOT EXISTS msg_fts_ai AFTER INSERT ON messages BEGIN "
                          "INSERT INTO messages_fts (content, conversation_id, seq) VALUES (new.content, new.conversation_id, new.seq); END")
                c.execute("CREATE TRIGGER IF NOT EXISTS msg_fts_ad AFTER DELETE ON messages BEGIN "
                          "DELETE FROM messages_fts WHERE CAST(seq AS INTEGER) = old.seq; END")
                if new:  # first time: index the messages that already exist
                    c.execute("INSERT INTO messages_fts (content, conversation_id, seq) SELECT content, conversation_id, seq FROM messages")
            except sqlite3.OperationalError:  # this SQLite has no FTS5: recall falls back to a plain LIKE search
                pass
        c.commit()
    except Exception as e:  # noqa: BLE001 - the app must still start; the memory then works without the new features
        try:
            c.rollback()
        except Exception:  # noqa: BLE001
            pass
        print("[db] context-memory migration skipped:", e, flush=True)



def init():
    """Create the tables if they are not there yet (safe to call many times)."""
    key = url() or sqlite_path()
    if _ready.get(key):
        return
    with _init_lock:
        if _ready.get(key):
            return
        c = _connect()
        try:
            for stmt in (_SCHEMA_PG if is_pg() else _SCHEMA_SQLITE) + _INDEXES:
                c.execute(stmt)
            c.commit()
            _migrate(c)
        finally:
            c.close()
        _ready[key] = True


def _sql(sql):
    return sql.replace("?", "%s") if is_pg() else sql


def query(sql, params=()):
    """Run a SELECT; returns a list of dicts."""
    init()
    for attempt in range(2):
        c = _acquire()
        broken = False
        try:
            cur = c.execute(_sql(sql), tuple(params))
            rows = cur.fetchall()
            return [dict(r) for r in rows]
        except Exception as e:  # noqa: BLE001
            broken = _is_conn_error(e)
            if broken and attempt == 0:
                continue  # a stale connection: try once more with a fresh one
            raise
        finally:
            _release(c, broken)


def run_ex(statements, select=None):
    """Run write statements as ONE transaction and, in the same round trip, an optional final SELECT.
    Returns (row count of every statement, rows of the SELECT or None). Postgres is far away (about 0.65 s per trip): everything travels together."""
    init()
    for attempt in range(2):
        c = _acquire()
        broken = False
        try:
            counts, rows = [], None
            if is_pg():
                with c.pipeline():
                    curs = [c.execute(_sql(sql), tuple(params)) for sql, params in statements]
                    sel = c.execute(_sql(select[0]), tuple(select[1])) if select else None
                counts = [cur.rowcount for cur in curs]
                rows = [dict(r) for r in sel.fetchall()] if sel is not None else None
            else:
                for sql, params in statements:
                    counts.append(c.execute(_sql(sql), tuple(params)).rowcount)
                if select:
                    rows = [dict(r) for r in c.execute(_sql(select[0]), tuple(select[1])).fetchall()]
            c.commit()
            return counts, rows
        except Exception as e:  # noqa: BLE001
            broken = _is_conn_error(e)
            if not broken:
                try:
                    c.rollback()
                except Exception:  # noqa: BLE001
                    broken = True
                raise
            if attempt == 0:
                continue  # nothing was committed on a broken connection: the whole transaction is safe to run again
            raise
        finally:
            _release(c, broken)


def run(statements):
    """Run one or more (sql, params) write statements as ONE transaction (all or nothing). Returns the row count of the last."""
    counts, _ = run_ex(statements)
    return counts[-1] if counts else 0


def query_many(queries):
    """Several SELECTs in ONE round trip. Returns a list with the rows (list of dicts) of each."""
    init()
    for attempt in range(2):
        c = _acquire()
        broken = False
        try:
            if is_pg() and len(queries) > 1:
                with c.pipeline():
                    curs = [c.execute(_sql(q), tuple(p)) for q, p in queries]
                return [[dict(r) for r in cur.fetchall()] for cur in curs]
            return [[dict(r) for r in c.execute(_sql(q), tuple(p)).fetchall()] for q, p in queries]
        except Exception as e:  # noqa: BLE001
            broken = _is_conn_error(e)
            if broken and attempt == 0:
                continue
            raise
        finally:
            _release(c, broken)


def execute(sql, params=()):
    return run([(sql, params)])
