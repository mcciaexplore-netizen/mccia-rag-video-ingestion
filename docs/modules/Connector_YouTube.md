# YouTube import connector

Branch: `Connector_YouTube`

Imports a video from a YouTube link into the library, then the normal processing pipeline runs.

## Files
- `backend/ytdl.py`: the download logic
- `backend/app.py`: routes `POST /api/youtube/import` (body `{url}`, returns an import id at once), `GET /api/youtube/import/<id>` (progress), `DELETE /api/youtube/import/<id>` (cancel)
- `frontend/src/components/AddVideoModal.jsx`, `frontend/src/pages/ChatPage.jsx`, `frontend/src/services/api.js`: the add-video window and its calls
- Tests: `backend/tests/test_ytdl.py`

## Settings
None specific to this module.

## Notes
- The video is downloaded to the server's videos folder, so it uses disk space and bandwidth.
- Progress is polled by the browser; an import can be cancelled.
