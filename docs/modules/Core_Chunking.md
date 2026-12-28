# Turn-aware chunking

Branch: `Core_Chunking`

Splits a transcript into searchable pieces (chunks) that keep who said what and when.

## Files
- `backend/chunking.py`: the splitting (`words_of`, `label_words`, `build_turns`, `make_chunks`, `build`)
- `backend/pipeline.py`: calls `chunking.build(segments, speakers, people)` as step 5 of processing
- `backend/asr.py`: produces the transcript pieces and word times that chunking uses
- `backend/faiss_store.py`: saves chunk vectors (default); `backend/pg_store.py` does the same in Postgres
- Tests: no test file targets chunking directly

## Settings (`backend/.env`)
- `CHUNK_MAX_WORDS` (300), `CHUNK_OVERLAP_WORDS` (40), `CHUNK_MIN_WORDS` (12)

## Rules
- A chunk never cuts a speaker's turn: when the speaker changes, the chunk ends. Same speaker after more than 3 seconds of silence starts a new turn.
- A turn over 300 words is cut into pieces that overlap by 40 words (overlap only inside one speaker's monologue).
- A turn under 12 words is put in front of the next chunk so a question stays with its answer. `CHUNK_MIN_WORDS=0` makes every chunk hold exactly one speaker.
- Every line starts with a header such as `[00:04:57 - 00:05:20] Name (role): text`.

## Where chunks are stored
- Default (FAISS): `backend/vector_store/faiss/<video_id>.faiss` (vectors) and `<video_id>.json` (text, speaker, times), plus `videos.json`. The two files of a video belong together.
- With `VECTOR_STORE=pg`: the `chunks` table in Postgres (`video_id`, `start_sec`, `meta`, `embedding`).
