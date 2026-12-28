# CPU budget and low priority

Branch: `Core_Resource_Limits`

## Files
- `backend/resources.py`
- `backend/asr.py`
- `backend/pipeline.py`
- `backend/diarize.py`
- `backend/app.py`

## Settings (backend/.env)
- MCCIA_CPU_THREADS, MCCIA_LOW_PRIORITY, FLASK_RELOAD, FLASK_DEBUG

## Notes
Keeps transcription and speaker detection from taking over the computer.
