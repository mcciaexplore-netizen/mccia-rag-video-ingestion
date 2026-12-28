# Turn-aware chunking

Branch: `Core_Chunking`

## Files
- `backend/chunking.py`
- `backend/pipeline.py`
- `backend/faiss_store.py`

## Settings (backend/.env)
- CHUNK_MAX_WORDS (300), CHUNK_OVERLAP_WORDS (40), CHUNK_MIN_WORDS (12)

## Notes
Called from backend/pipeline.py. Chunks never cross a speaker change. Stored in backend/vector_store/faiss/ (or Postgres with VECTOR_STORE=pg).
