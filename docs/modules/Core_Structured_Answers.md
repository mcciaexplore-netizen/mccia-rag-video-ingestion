# Structured answers (ordered, cited, Markdown)

Branch: `Core_Structured_Answers` (built on `Core_Context_Memory`; merge that one first)

Every normal answer follows one fixed order: lead answer, ordered sections, verified citations. The order is enforced by the model's output format, not by asking nicely.

## Files
- `backend/structured.py`: the contract, the schema, anchor tags, validation, Markdown rendering
- `backend/llm.py`: `chat(..., response_format=)`; `build_messages(..., excerpts=, system_extra=)`
- `backend/app.py`: `_ask_llm` tries the structured route first; `_not_found`; stream sends one piece; `format` in the reply and the saved message
- `backend/chats.py`: the saved message exposes `format`
- `backend/context_manager.py`: recalled old turns also get anchor tags
- `frontend/src/components/ChatBubble.jsx`, `frontend/src/index.css`, `frontend/src/pages/ChatPage.jsx`: draw Markdown answers
- Tests: `backend/tests/test_structured.py` (14)

## How it works
1. Slot 1 = the instruction sheet + a constant contract (`STATIC_SLOT_1_SYSTEM`). No ids, dates or per-request values, so it is byte for byte the same for every user, chat and turn.
2. The model must reply with JSON in this order: `[plan]`, `insufficient_context`, `direct_answer`, `sections`, `cited_anchors` (strict schema, registered identically every time). `plan` exists only for models that do not plan internally.
3. Slot 4 tags each passage and each recalled old turn: `[C1] (source=<file>, chunk_id=<video@second>) text`.
4. `finalize_structured_response` drops unknown or repeated anchors, empties the list when `insufficient_context` is true, renders Markdown (`###` headings, `*` bullets, `1.` steps, `### Sources`) and returns the chunk ids and 240-character snippets.
5. The chat stores the rendered Markdown (never the JSON). `meta_json` carries `format: "md"`, `cited_chunk_ids` and `cited_snippets`. The page draws `format: "md"` messages as Markdown and older messages as plain text.

## Fallbacks
- `STRUCTURED_ANSWERS=0`: the old plain-text answer.
- The list-everything route and the tool agent: unchanged, plain text.
- The provider rejects the schema (HTTP 400, 404, 422), the reply is not JSON, or it has no `direct_answer`: the question is asked again the old way.
- A reply missing only optional fields is repaired; code fences around the JSON are removed.
- Unknown anchors (for example `C99`) are removed and counted in `structured.METRICS`; `insufficient_context` always clears the citations.
- "Not found" (the flag or the opening words) still triggers the wider second search.
- Rate-limit (429) and API-key errors are reported, not retried.
- The streaming endpoint sends the checked answer as one piece, because JSON cannot be shown word by word.

## Settings (`backend/.env`)
`STRUCTURED_ANSWERS` (1 on; off by default only while the automated tests run), `STRUCTURED_REASONING_MODELS` (default `gpt-oss,thinking,reasoning`: those models get the schema without `plan`).

## Differences from the specification
- Neon Postgres and FAISS or pgvector, not SQLite and Chroma.
- Cited ids and snippets are in `meta_json`, not in new `messages` columns; `sources_json` still holds every retrieved passage for the time chips.
- The `### Sources` line shows the file name, because the app shows times as chips.
