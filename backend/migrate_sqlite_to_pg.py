"""One-off: copy chat history from the old SQLite file (chat.db) into PostgreSQL (DATABASE_URL).
Safe to re-run: rows already in Postgres are skipped.   Usage:  python migrate_sqlite_to_pg.py [path/to/chat.db]"""
import os, sqlite3, sys
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
import db

src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.db")
if not db.is_pg():
    sys.exit("DATABASE_URL is not set to a postgresql:// string - nothing to migrate into.")
if not os.path.exists(src):
    sys.exit(f"No SQLite file at {src}")

s = sqlite3.connect(src); s.row_factory = sqlite3.Row
convs = [dict(r) for r in s.execute("SELECT * FROM conversations ORDER BY created_ms")]
msgs = [dict(r) for r in s.execute("SELECT * FROM messages ORDER BY seq")]
CC = ["id", "owner", "title", "video_id", "video_json", "session_id", "pinned", "created_ms", "updated_ms"]
MC = ["id", "conversation_id", "role", "content", "sources_json", "meta_json", "at_ms"]
stmts = []
for c in convs:
    stmts.append((f"INSERT INTO conversations ({','.join(CC)}) VALUES ({','.join('?'*len(CC))}) ON CONFLICT (id) DO NOTHING", [c.get(k) for k in CC]))
for m in msgs:
    stmts.append((f"INSERT INTO messages ({','.join(MC)}) VALUES ({','.join('?'*len(MC))}) ON CONFLICT (id) DO NOTHING", [m.get(k) for k in MC]))
db.run(stmts)
n_c = db.query("SELECT COUNT(*) AS n FROM conversations")[0]["n"]
n_m = db.query("SELECT COUNT(*) AS n FROM messages")[0]["n"]
print(f"read from SQLite: {len(convs)} chats, {len(msgs)} messages")
print(f"now in Postgres:  {n_c} chats, {n_m} messages")
