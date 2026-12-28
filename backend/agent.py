"""Phase 5: answers where the model may call tools (search again, read an exact time range, read the summary).

How it works: the model is given the passages the normal search already found, PLUS a few read-only tools. If those
passages are not enough it asks for a tool, we run it, give it the result, and repeat (at most MAX_STEPS rounds), then it writes
the answer. Safety rules:
  * the tools are locked to the video of THIS chat; a video_id chosen by the model is ignored,
  * only read-only functions from mcp_tools are reachable (no list of other videos, nothing that writes),
  * tool results are cut to a size limit, and the number of rounds is capped,
  * if anything about tools goes wrong the caller falls back to the normal answer.
Switch: TOOL_ANSWERS=1 in backend/.env (for every question) or "agent": true in a /ask request (for one question)."""
import json
import os

import llm
import mcp_tools as tools

MAX_STEPS = 4
MAX_RESULT_CHARS = 6000

SPEC = [
    {"type": "function", "function": {
        "name": "search_video", "description": "Search this video again for passages about something (meaning + keyword search). Use when the passages you were given do not contain the answer.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "What to look for"},
                                                        "top_k": {"type": "integer", "description": "How many passages, 1-10"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "get_transcript", "description": "Read the exact words of this video between two times (seconds or hh:mm:ss). Use for 'what was said at 12:40' or a stretch of the video.",
        "parameters": {"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}}, "required": ["start", "end"]}}},
    {"type": "function", "function": {
        "name": "get_summary", "description": "The overview of the whole video and a summary of each time section.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_speakers", "description": "Who speaks in this video (names and roles).", "parameters": {"type": "object", "properties": {}}}},
]


def enabled(data=None):
    return bool((data or {}).get("agent")) or os.getenv("TOOL_ANSWERS", "").strip() == "1"


def run_tool(video_id, name, args):
    """Run one tool for this chat's video. Always returns a JSON-able dict (errors become {"error": ...} the model can read)."""
    args = args if isinstance(args, dict) else {}
    try:
        if name == "search_video":
            return tools.search_video(video_id, args.get("query"), args.get("top_k", 5))
        if name == "get_transcript":
            return tools.get_transcript(video_id, args.get("start"), args.get("end"))
        if name == "get_summary":
            return tools.get_summary(video_id)
        if name == "get_speakers":
            return tools.get_speakers(video_id)
        return {"error": f"Unknown tool {name!r}. Available: search_video, get_transcript, get_summary, get_speakers."}
    except tools.ToolError as e:
        return {"error": str(e)}
    except Exception as e:  # never let a tool crash the answer
        print(f"[agent] tool {name} failed: {e!r}", flush=True)
        return {"error": f"The {name} tool failed. Answer from what you already have."}


def _clip(result):
    """JSON text of a tool result, never longer than MAX_RESULT_CHARS and always valid JSON: too long a list loses its last
    items (and says so) instead of being cut in the middle of a word."""
    text = json.dumps(result, ensure_ascii=False)
    if len(text) <= MAX_RESULT_CHARS:
        return text
    if isinstance(result, dict):
        result = dict(result)
        for key in ("results", "passages"):
            items = result.get(key)
            if isinstance(items, list) and items:
                kept = list(items)
                while kept and len(json.dumps({**result, key: kept, "truncated": True}, ensure_ascii=False)) > MAX_RESULT_CHARS:
                    kept.pop()
                result[key] = kept
                result["truncated"] = True
                result["note"] = f"Only the first {len(kept)} of {len(items)} items fit. Ask for a narrower time range or a more specific query."
                text = json.dumps(result, ensure_ascii=False)
                if len(text) <= MAX_RESULT_CHARS + 300:
                    return text
    return json.dumps({"truncated": True, "note": "The result was too long to show. Ask for something narrower.", "start": text[:MAX_RESULT_CHARS // 2]}, ensure_ascii=False)


def run(video_id, messages, temperature, max_tokens):
    """messages: the normal prompt (system + history + passages + question). Returns (answer_text, model, passages_from_tools, trace).
    passages_from_tools: [{start_sec, end_sec, text, ...}] the tools returned, so the page can show them as sources.
    trace: [{"tool": name, "args": {...}}] for logging and for the UI's 'how I found this'."""
    msgs = list(messages)
    extra, trace = [], []
    for _ in range(MAX_STEPS):
        reply, model = llm.chat(msgs, temperature=temperature, max_tokens=max_tokens, tools=SPEC)
        calls = reply.get("tool_calls") or []
        if not calls:  # the model wrote its answer
            return (reply.get("content") or "").strip(), model, extra, trace
        msgs.append(reply)  # send the model's own message back unchanged (providers need its tool_calls and any signatures)
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            result = run_tool(video_id, name, args)
            trace.append({"tool": name, "args": {k: v for k, v in (args if isinstance(args, dict) else {}).items() if k != "video_id"}})
            if isinstance(result, dict):
                for key in ("results", "passages"):
                    extra += [p for p in result.get(key, []) if isinstance(p, dict)]
            msgs.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": _clip(result)})
    text, model = llm.chat(msgs, temperature=temperature, max_tokens=max_tokens)  # out of rounds: no tools offered, it must answer now
    return text, model, extra, trace
