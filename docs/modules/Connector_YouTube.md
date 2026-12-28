# YouTube import connector

Branch: `Connector_YouTube`

## Files
- `backend/ytdl.py`

## Settings (backend/.env)
- none

## Notes
Route /api/youtube/import in backend/app.py. Downloads to the videos folder, then the normal processing pipeline runs.
