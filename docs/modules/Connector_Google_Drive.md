# Google Drive connector

Branch: `Connector_Google_Drive`

## Files
- `backend/gdrive.py`
- `backend/tests/test_gdrive.py`
- `frontend/src/components/DrivePanel.jsx`

## Settings (backend/.env)
- GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REDIRECT_URI, FRONTEND_URL
- GOOGLE_API_KEY (optional, Google file picker)
- DRIVE_TOKEN_KEY (encrypts stored tokens)

## Notes
Read-only (drive.readonly). Routes /api/drive/* live in backend/app.py. Imports video and audio files. Tokens are stored encrypted per account.
