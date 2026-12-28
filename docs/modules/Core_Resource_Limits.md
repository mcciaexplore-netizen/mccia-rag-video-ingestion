# CPU budget and low priority

Branch: `Core_Resource_Limits`

Keeps transcription, speaker detection and the web server from taking over the whole computer. Added after heavy processing made the PC hang.

## Files
- `backend/resources.py`: `budget()`, `threads(wanted)`, `lower_priority()`
- Used by: `backend/asr.py` and `backend/pipeline.py` (Whisper threads), `backend/diarize.py` (speaker-detection threads, worker count, worker processes), `backend/app.py` (server start), `backend/mcp_server.py`
- Tests: `test_resources_budget` in `backend/tests/test_mcp_drive.py`

## Behaviour
- The thread budget is half of the logical CPUs by default (at least 2). `threads(n)` never returns more than the budget.
- Processing runs at below-normal priority, including the speaker-detection worker processes, so the desktop stays responsive.
- `app.py` now starts with the auto-reloader and debug mode off by default.

## Settings (`backend/.env`)
- `MCCIA_CPU_THREADS` (maximum CPU threads; default half the CPUs)
- `MCCIA_LOW_PRIORITY` (`0` = run at normal priority)
- `FLASK_RELOAD=1`, `FLASK_DEBUG=1` (development only)
