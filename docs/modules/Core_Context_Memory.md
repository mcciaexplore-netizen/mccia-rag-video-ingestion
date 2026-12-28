# Persistent chat context (thread memory)

Branch: `Core_Context_Memory`

The database (Neon Postgres in production, SQLite in tests) is the single source of truth for a chat and its memory. A thread is a row of `conversations`; its messages are in `messages`, ordered by `seq`.

## Files
- `backend/context_manager.py`: `resolve_thread`, `rehydrate_thread_state`, `session_view`, `recall`, `attach_recall`, `compact_if_needed`, `compact_in_background`
- `backend/db.py`: additive migration `_migrate` (new columns, full-text index, append-only trigger)
- `backend/app.py`: `/ask` reads memory from the database for saved chats; the answer saver starts compaction; new route `GET /api/conversations/resolve`
- `backend/llm.py`: `build_messages(..., episodic=)` puts recalled old turns at the end of the prompt
- Tests: `backend/tests/test_context_memory.py`, `backend/tests/test_context_api.py`

## How it works
- `conversations.pinned_summary` holds the folded old part of the chat; `conversations.summary_upto_seq` is the watermark. The active tail is every message with `seq` above the watermark, replayed exactly (never "the last N"), so reopening a chat rebuilds the same prompt prefix.
- Compaction runs in batches, not every turn: when the tail has more than 14 messages (or about 24,000 characters) the oldest 8 are folded into the summary. The watermark moves with one compare-and-set UPDATE, so two workers cannot fold the same batch.
- Old turns stay searchable: FTS5 on SQLite, `to_tsvector` with a GIN index on Postgres. A match from before the watermark is added to the end of the prompt only when the question needs it.
- Every query is limited to the owner and the thread. Reading never changes the chat order; only appending a message moves a chat (`updated_ms`).
- Messages are append-only: a trigger refuses edits to `content`, `sources_json` and `role`.
- `GET /api/conversations/resolve?id=<id>` or `?offset=9` (0 = newest, 9 = the 10th most recent) returns the chat and its memory state without reordering the list.
- Cited passages are fetched from the vector store by video and start time (no re-embedding); a passage that no longer exists falls back to the snippet saved with the message.

## Settings (`backend/.env`, all optional)
`CTX_COMPACT_AFTER_MSGS` (14), `CTX_COMPACT_BATCH_MSGS` (8), `CTX_TAIL_CHARS` (24000), `CTX_EPISODIC_CHARS` (3000), `CTX_RECALL_LIMIT` (3)

## Differences from the original specification
- No new `threads` table and no Chroma: your `conversations` and `messages` tables and your FAISS or pgvector store are used.
- No `pinned_doc_ids`: a chat is already tied to one video (or the whole library).
- Retrieved passages are not de-duplicated against the tail, because the tail holds only questions and answers, not passage text.
- No provider prompt-cache key is sent yet.
- Token budgets are character-based.
- Requests without a `conversation_id` still use the old JSON memory in `backend/memory/`.

## Database change
On first start the app adds `conversations.pinned_summary`, `conversations.summary_upto_seq`, the index `idx_msg_fts` and the trigger `msg_immutable`. Nothing is dropped or rewritten.
