# Google Drive connector

Branch: `Connector_Google_Drive`

A signed-in account links its Google Drive (read-only) and imports video and voice-recording files from the folders it allows.

## Files
- `backend/gdrive.py`: connect flow, encrypted tokens, allowed folders ("roots"), listing, resumable download, import
- `backend/app.py`: routes under `/api/drive/`: `status`, `connect`, `callback`, `disconnect`, `files`, `roots` (GET, POST, DELETE), `folders`, `overview`, `browse`, `picker`, `import` (POST, then GET and DELETE `import/<id>`)
- `frontend/src/components/DrivePanel.jsx`: connect, allowed places, file chooser, import progress
- MCP: `drive_status`, `drive_list_videos`, `drive_file_info` (see `MCP_Server`)
- Tests: `backend/tests/test_gdrive.py`, `backend/tests/test_mcp_drive.py`, `backend/tests/drive_e2e_impl.py`

## Settings (`backend/.env`)
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`
- `GOOGLE_REDIRECT_URI` (default `http://localhost:8000/api/drive/callback`), `FRONTEND_URL`
- `GOOGLE_API_KEY` (optional, Google file picker)
- `DRIVE_TOKEN_KEY` (encrypts stored tokens; generated into `backend/.drive_key` if missing)
- `MCP_DRIVE_OWNER` (account used by the MCP drive tools)

## Safety
- Scope is `drive.readonly`; nothing in Drive is ever changed.
- Every file is checked against the allowed folders on the server, walking up the parent chain (25 levels at most).
- The signed OAuth `state` stops a callback being attached to another account.
- Downloads stream to disk in pieces and resume with a Range request after a broken connection.

## Speed
Tokens, allowed folders and the folder-tree scan are cached briefly, because the database is remote and each call otherwise cost several round trips.

## Notes
- Video and audio files are listed and imported (mp3, wav, m4a, aac, ogg, opus, flac, wma and common video types). A Drive file with no extension gets one from its file type.
- Hosted use needs a real HTTPS address in `GOOGLE_REDIRECT_URI`. Public users need Google's app verification for this scope; in testing mode only listed test users can connect, and the grant lapses after about 7 days.
- The folder chooser works without `GOOGLE_API_KEY`.
