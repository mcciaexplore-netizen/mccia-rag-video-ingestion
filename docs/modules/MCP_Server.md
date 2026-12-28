# MCP server

Branch: `MCP_Server`

Lets AI apps (Claude Desktop, Claude Code, any MCP client) look inside the processed videos and connected services. Runs over stdio, or over HTTP with `--http` on `127.0.0.1:8765` (this computer only, no login yet).

## Files
- `backend/mcp_server.py`: server and tool registration
- `backend/mcp_tools.py`: the plain functions behind the tools
- `.mcp.json`: Claude Code connection config
- Tests: `backend/tests/test_mcp.py`, `backend/tests/test_mcp_drive.py`, `backend/tests/test_mcp_mail.py`, `backend/tests/test_reportdoc.py`

## Tools (15)
| Group | Tools | Access |
|---|---|---|
| Video library | `list_videos`, `search_video`, `get_transcript`, `get_summary`, `get_speakers`, `job_status` | read-only |
| Google Drive | `drive_status`, `drive_list_videos`, `drive_file_info` | read-only |
| Zoho Mail | `mail_status`, `mail_list_folders`, `mail_search`, `mail_read` | read-only |
| Reports | `report_create`, `report_command` | create a new document only |

## Settings (`backend/.env`)
- `MCP_PORT` (HTTP mode, default 8765)
- `MCP_DRIVE_OWNER`, `MCP_MAIL_OWNER`, `MCP_REPORT_OWNER`: the account each group of tools acts for
- `REPORTS_DIR` (where new reports are saved; default inside the work folder)

## Safety
- The account is fixed by these server settings, never by a tool argument, so a model cannot act as another user.
- Drive tools see only the folders the account allowed in the web app.
- Unexpected errors are hidden behind a generic message, so paths and stack traces never reach the model.
- Output is size-limited; long transcripts are cut with a note on where to continue.

## Notes
- HTTP mode has no authentication; keep it on localhost until login is added.
- Importing a Drive file and sending mail are done in the web app, not through MCP.
