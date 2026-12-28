"""MCP server for MCCIA Video RAG (phase 4). READ-ONLY: it lets an AI app (Claude Desktop, Claude Code, any MCP client)
look inside the processed videos. It cannot upload, process, edit or delete anything, and it does not call an LLM.

Run it:
    python mcp_server.py                 # stdio: the AI app starts this itself (see the config in docs below)
    python mcp_server.py --http          # Streamable HTTP on http://127.0.0.1:8765/mcp  (this computer only, NO login yet)

Claude Desktop / Claude Code config (stdio):
    {"mcpServers": {"mccia-video": {"command": "<path>\\backend\\venv\\Scripts\\python.exe", "args": ["<path>\\backend\\mcp_server.py"]}}}
"""

import os as _os

# numpy's math library reserves memory for every CPU thread it may use (about 450 MB per process on a 16-CPU PC, before any real work).
# Several Python processes run together (web server, workers, MCP servers), so the default is capped. Must be set before numpy loads.
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

from dotenv import load_dotenv

load_dotenv(os.path.join(BASE, ".env"))

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as ClientVisibleError  # only this kind of error shows its message to the model
from mcp.types import ToolAnnotations

import mcp_tools as t

WRITE_NEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)  # only creates a new document
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

mcp = MCPServer(
    "mccia-video",
    instructions=("Read-only access to processed meeting/lecture videos (transcripts with speakers and timestamps). "
                  "Start with list_videos to get a video_id. Use search_video to find where something is said, get_summary for the "
                  "overview, get_transcript for exact words in a time range. Always cite the time range you used. "
                  "Google Drive (read-only): drive_status, then drive_list_videos / drive_file_info for videos in the folders the user allowed. "
                  "Zoho Mail (read-only): mail_status, mail_list_folders, mail_search, mail_read. Mail cannot be sent from here; sending needs a person to confirm it in the web app. "
                  "Internal Report: report_create writes a NEW styled Word (.docx) report from a structured report into the reports folder (it never overwrites or deletes anything). report_command applies a plain-words command (\"make it shorter\") to a chat's saved report."),
)


def _guard(fn, *a, **k):
    """Run a tool; a ToolError becomes a clean error message for the model, anything else is hidden behind a generic one."""
    try:
        return fn(*a, **k)
    except t.ToolError as e:
        raise ClientVisibleError(str(e))
    except Exception as e:  # never leak paths or stack traces to the client
        print(f"[mcp] {fn.__name__} failed: {e!r}", file=sys.stderr, flush=True)
        raise ClientVisibleError(f"{fn.__name__} failed on the server. Try again, or check the video with job_status.")


@mcp.tool(annotations=READ_ONLY)
def list_videos() -> dict:
    """List every video in the library: video_id, name, status and how many passages are searchable."""
    return _guard(t.list_videos)


@mcp.tool(annotations=READ_ONLY)
def search_video(video_id: str, query: str, top_k: int = 5) -> dict:
    """Find the passages of one video that best answer a question or match keywords. Returns time ranges, speakers and text.
    Time phrases like 'first 10 minutes' or 'at 12:40' limit the search to that part of the video."""
    return _guard(t.search_video, video_id, query, top_k)


@mcp.tool(annotations=READ_ONLY)
def get_transcript(video_id: str, start: str = "", end: str = "") -> dict:
    """The transcript in time order. Optionally only from start to end (seconds or hh:mm:ss). Long output is cut and tells you where to continue."""
    return _guard(t.get_transcript, video_id, start, end)


@mcp.tool(annotations=READ_ONLY)
def get_summary(video_id: str) -> dict:
    """The overview of the whole video plus a summary of each time section."""
    return _guard(t.get_summary, video_id)


@mcp.tool(annotations=READ_ONLY)
def get_speakers(video_id: str) -> dict:
    """The speakers in the video: names, roles and matching confidence."""
    return _guard(t.get_speakers, video_id)


@mcp.tool(annotations=READ_ONLY)
def job_status(video_id: str) -> dict:
    """Whether a video is processed, and the progress of its latest processing job."""
    return _guard(t.job_status, video_id)


@mcp.tool(annotations=READ_ONLY)
def drive_status() -> dict:
    """Whether Google Drive is connected for this server and which Drive folders (allowed places) can be read."""
    return _guard(t.drive_status)


@mcp.tool(annotations=READ_ONLY)
def drive_list_videos(query: str = "", page_token: str = "") -> dict:
    """Video and voice-recording files in the allowed Google Drive folders, newest first. Optional name filter; pass next_page_token as page_token for more."""
    return _guard(t.drive_list_videos, query, page_token)


@mcp.tool(annotations=READ_ONLY)
def drive_file_info(file_id: str) -> dict:
    """Name, size and type of one Drive video (refused when it is outside the allowed folders)."""
    return _guard(t.drive_file_info, file_id)


@mcp.tool(annotations=READ_ONLY)
def mail_status() -> dict:
    """Whether Zoho Mail is connected for this server and which mailbox."""
    return _guard(t.mail_status)


@mcp.tool(annotations=READ_ONLY)
def mail_list_folders() -> dict:
    """The mailbox folders (Inbox, Sent, ...) with their ids."""
    return _guard(t.mail_list_folders)


@mcp.tool(annotations=READ_ONLY)
def mail_search(query: str = "", folder_id: str = "", start: int = 1) -> dict:
    """Messages of a folder (Inbox when empty) or search results (plain words, or Zoho words such as from:name). Newest first; pass next as start for more."""
    return _guard(t.mail_search, query, folder_id, start)


@mcp.tool(annotations=READ_ONLY)
def mail_read(folder_id: str, message_id: str) -> dict:
    """The plain text of one message, from the folder and id given by mail_search."""
    return _guard(t.mail_read, folder_id, message_id)



@mcp.tool(annotations=WRITE_NEW)
def report_create(report: dict) -> dict:
    """Create a NEW styled Word report (clay headings, serif title) from a structured report:
    {title, subtitle?, meta?: [[label, value], ...], sections: [{heading, blocks: [text | {type: p|h2|bullets|numbered|quote|callout, text | items}]}], footer?}.
    Write the report yourself from what you know; cite times as [00:12:30] where they matter. **bold** works inside text. Returns the saved file path."""
    return _guard(t.report_create, report)


@mcp.tool(annotations=WRITE_NEW)
def report_command(conversation_id: str, instruction: str) -> dict:
    """Command the Internal Report connector in plain words, e.g. "make the report more professional", "add a risks section", "write it for executives".
    It is applied to the saved report of that chat, end to end, and lasting preferences are remembered for every later update."""
    return _guard(t.report_command, conversation_id, instruction)


if __name__ == "__main__":
    import resources

    resources.lower_priority()
    if "--http" in sys.argv:
        port = int(os.getenv("MCP_PORT", "8765"))
        mcp.run("streamable-http", host="127.0.0.1", port=port)
    else:
        mcp.run("stdio")
