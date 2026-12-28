# MCP server (15 tools)

Branch: `MCP_Server`

## Files
- `backend/mcp_server.py`
- `backend/mcp_tools.py`
- `backend/tests/test_mcp.py`
- `backend/tests/test_mcp_drive.py`
- `.mcp.json`

## Settings (backend/.env)
- MCP_PORT (HTTP mode)
- MCP_DRIVE_OWNER (account used by the drive_* tools)

## Notes
Video tools: list_videos, search_video, get_transcript, get_summary, get_speakers, job_status. Drive: drive_status, drive_list_videos, drive_file_info. Mail: mail_status, mail_list_folders, mail_search, mail_read. Reports: report_create, report_command. All read-only except the two report tools, which only create new documents.
