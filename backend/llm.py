"""LLM access for the MCCIA Video RAG backend.

Talks to any OpenAI-compatible chat API. Default: Groq (free tier, open-source models).
Settings (backend/.env, read on every call so no restart is needed after editing):
    GROQ_API_KEY   your Groq key (or LLM_API_KEY)
    LLM_BASE_URL   default https://api.groq.com/openai/v1
    LLM_MODEL      default openai/gpt-oss-20b (open-weights reasoning model on Groq)
Switching later to vLLM, Ollama or another provider = change these settings only.
Uses only the Python standard library.
"""
import json
import time
import os
import re
import threading
import urllib.error
import urllib.request

from dotenv import load_dotenv

SYSTEM_PROMPT = (
    "You answer questions about a recorded video using ONLY the transcript excerpts provided. "
    "Each excerpt line starts with its time range and the speaker, like: [00:04:57 - 00:05:20] Name (host): text. "
    "Answer clearly and briefly. For every claim give who said it and when, for example (Vinh Giang, guest, 00:04:57-00:05:20). "
    "Attribute a statement only to the speaker shown on its line, and never mix up speakers. "
    "If the excerpts do not contain the answer, reply exactly: I could not find this in the video. "
    "Never use outside knowledge and never invent details. "
    "Earlier messages in the conversation are only there to help you understand follow-up questions; "
    "facts in your answer must still come from the transcript excerpts of the latest message."
)


PROMPT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "Instruction_prompt.md")
SHEET_DEFAULTS = {"temperature_analysis": 0.6, "temperature_factual": 0.2, "max_tokens_analysis": 1800, "max_tokens_factual": 900}
_SETTING = re.compile(r"^\s*@(\w+)\s*=\s*([\d.]+)\s*$")


def read_sheet():
    """The sheet prompts/Instruction_prompt.md, read on every call so edits apply at once.
    Returns (instruction text for the model, settings). Lines starting with @ are settings (e.g. @temperature_analysis = 0.6)
    and are not sent to the model. If the file is missing or empty the built-in prompt and default settings are used."""
    settings = dict(SHEET_DEFAULTS)
    try:
        with open(PROMPT_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return SYSTEM_PROMPT, settings
    text = []
    for ln in lines:
        m = _SETTING.match(ln)
        if m and m.group(1) in settings:
            try:
                settings[m.group(1)] = float(m.group(2)) if "temperature" in m.group(1) else int(float(m.group(2)))
            except ValueError:
                pass
        elif not m:
            text.append(ln)
    return ("\n".join(text).strip() or SYSTEM_PROMPT), settings


def system_prompt():
    return read_sheet()[0]


def clean_answer(text):
    """Remove markdown symbols so they never show as stray characters in the plain-text answer."""
    text = re.sub(r"\*\*|__|`", "", text or "")
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^(\s*)[*\u2022]\s+", r"\1- ", text)  # "* item" and bullets -> "- item"
    return text.strip()


class LLMError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def settings():
    load_dotenv(override=True)
    return {
        "base_url": os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/"),
        "model": os.getenv("LLM_MODEL", "openai/gpt-oss-20b"),
        "api_key": os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY", ""),
    }


def build_messages(question, chunks, history=None, overview=None, sections=None, episodic=None, excerpts=None, system_extra=""):
    """chunks: [{start, end, text}] (start/end already formatted as HH:MM:SS).
    history: earlier chat messages (summary + recent turns) from memory.py, placed before the new question.
    The fixed system prompt stays first so a server with prefix caching can reuse it."""
    # chunks made with speakers already carry "[time - time] Name (role): text" on every line
    def one(c):
        t = c["text"] if c.get("lines") else f"[{c['start']} - {c['end']}] {c['text']}"
        return f"(Video: {c['video_title']})\n{t}" if c.get("video_title") else t  # the whole library is searched: say which video this is from
    excerpts = excerpts if excerpts is not None else "\n\n".join(one(c) for c in chunks)  # structured answers pass their own anchor-tagged text
    context = ""
    if overview:  # made once for the whole video (summarize.py)
        context += f"Overview of the whole video:\n{overview}\n\n"
    if sections:  # for questions about the video as a whole
        context += f"Summaries of the relevant parts of the video, in order:\n{sections}\n\n"
    if episodic:  # exact wording from older turns of this chat (context_manager.recall): dynamic, so it goes last, right before the question
        context_tail = f"Earlier in this conversation (exact wording from older turns):\n{episodic}\n\n"
    else:
        context_tail = ""
    user = f"{context}Transcript excerpts:\n\n{excerpts}\n\n{context_tail}Question: {question}"
    return [{"role": "system", "content": system_prompt() + system_extra}, *(history or []), {"role": "user", "content": user}]


def _chat(messages, max_tokens=1500, temperature=0.2, timeout=60, reasoning_effort=None, tools=None, response_format=None):
    """max_tokens: reasoning models spend part of it on thinking, so leave room.
    reasoning_effort: 'low' | 'medium' | 'high' to make a gpt-oss model think less (faster, fewer tokens);
    only sent to gpt-oss models, ignored for others."""
    cfg = settings()
    local = any(h in cfg["base_url"] for h in ("localhost", "127.0.0.1"))
    if not cfg["api_key"] and not local:
        raise LLMError("No API key set. Add GROQ_API_KEY=... to backend/.env", status=503)

    models = [cfg["model"]] + [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip() and m.strip() != cfg["model"]]
    headers = {"Content-Type": "application/json", "User-Agent": "mccia-video-rag/1.0"}  # Groq blocks the default Python user agent
    if cfg["api_key"]:
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    last = None
    for mi, model in enumerate(models):  # the main model first; if the provider is overloaded, the next one is tried
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        if reasoning_effort and "gpt-oss" in model:
            payload["reasoning_effort"] = reasoning_effort
        if tools:
            payload["tools"] = tools  # the model may answer with tool_calls instead of text
        if response_format:
            payload["response_format"] = response_format  # structured answers (structured.py): a strict JSON schema
        req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        attempts = 2 if mi < len(models) - 1 else 3  # fewer waits on a model that has a fallback behind it
        data, last = None, None
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                last = _http_error(e)
                if e.code not in (429, 500, 502, 503, 504):
                    raise last  # a wrong key or a bad request will not get better on another try or model
                if attempt < attempts - 1:
                    try:
                        wait = float(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        wait = 0.0
                    time.sleep(min(20.0, wait) if wait else (2.0, 5.0)[attempt])
            except (urllib.error.URLError, TimeoutError, OSError) as e:  # no answer in time / network problem
                reason = getattr(e, "reason", e)
                last = LLMError("The LLM provider did not answer in time" if isinstance(reason, TimeoutError) or "timed out" in str(reason)
                                else "Could not reach the LLM provider: " + str(reason), status=502)
        if data is not None:
            try:
                msg = data["choices"][0]["message"]
                if tools:
                    return msg, model  # the whole message: text and/or tool_calls (callers send it back unchanged)
                return (msg["content"] or "").strip(), model
            except (KeyError, IndexError, TypeError):
                last = LLMError("Unexpected reply from the LLM provider", status=502)
    raise last or LLMError("The LLM provider is not available", status=502)


# ---- the gateway: every LLM call goes through here -------------------------------------------------
# At most LLM_MAX_CONCURRENCY calls run at once; the rest wait in line up to LLM_QUEUE_TIMEOUT seconds, then get a clear
# "busy" answer instead of piling onto a provider that is already overloaded (which is what made answers fail before).
_lock = threading.Lock()
_gate = None
_gate_size = 0
_stats = {"active": 0, "waiting": 0, "served": 0, "rejected": 0, "failed": 0, "total_s": 0.0}


def _get_gate():
    global _gate, _gate_size
    try:
        n = max(1, int(os.getenv("LLM_MAX_CONCURRENCY", "4")))
    except ValueError:
        n = 4
    with _lock:
        if _gate is None or n != _gate_size:  # a changed .env value applies to new calls
            _gate, _gate_size = threading.BoundedSemaphore(n), n
        return _gate


class _Slot:
    """Context manager: wait for a free slot, hold it while the provider works, record timing."""
    def __enter__(self):
        try:
            wait = float(os.getenv("LLM_QUEUE_TIMEOUT", "45"))
        except ValueError:
            wait = 45.0
        self.gate = _get_gate()
        with _lock:
            _stats["waiting"] += 1
        ok = self.gate.acquire(timeout=wait)
        with _lock:
            _stats["waiting"] -= 1
            if not ok:
                _stats["rejected"] += 1
        if not ok:
            raise LLMError(f"Many questions are being answered right now ({_stats['active']} running, {_stats['waiting']} waiting). Please try again in a moment.", status=429)
        with _lock:
            _stats["active"] += 1
        self.t0 = time.time()
        return self

    def __exit__(self, et, ev, tb):
        with _lock:
            _stats["active"] -= 1
            _stats["total_s"] += time.time() - self.t0
            _stats["served" if et is None else "failed"] += 1
        self.gate.release()
        return False


def gateway_status():
    with _lock:
        done = _stats["served"] + _stats["failed"]
        return {"max_concurrency": _gate_size or int(os.getenv("LLM_MAX_CONCURRENCY", "4") or 4), "active": _stats["active"], "waiting": _stats["waiting"],
                "served": _stats["served"], "failed": _stats["failed"], "rejected": _stats["rejected"],
                "avg_seconds": round(_stats["total_s"] / done, 2) if done else None}


def chat(messages, max_tokens=1500, temperature=0.2, timeout=60, reasoning_effort=None, tools=None, response_format=None):
    """Same as before, but queued by the gateway. Returns (text, model_used).
    With tools=[...] it returns (message_dict, model_used) instead: message_dict has "content" and maybe "tool_calls"."""
    with _Slot():
        return _chat(messages, max_tokens, temperature, timeout, reasoning_effort, tools, response_format)


def chat_stream(messages, max_tokens=1500, temperature=0.2, timeout=60, reasoning_effort=None):
    """Generator of text pieces as the model writes them; its return value is the model name used.
    The model chain still applies, but only before the first piece: once words are sent, no switching."""
    cfg = settings()
    local = any(h in cfg["base_url"] for h in ("localhost", "127.0.0.1"))
    if not cfg["api_key"] and not local:
        raise LLMError("No API key set. Add GROQ_API_KEY=... to backend/.env", status=503)
    models = [cfg["model"]] + [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip() and m.strip() != cfg["model"]]
    headers = {"Content-Type": "application/json", "User-Agent": "mccia-video-rag/1.0"}
    if cfg["api_key"]:
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    last = None
    with _Slot():
        for model in models:
            payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature, "stream": True}
            if reasoning_effort and "gpt-oss" in model:
                payload["reasoning_effort"] = reasoning_effort
            req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            sent = False
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    for raw in r:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        body = line[5:].strip()
                        if body == "[DONE]":
                            break
                        try:
                            piece = (json.loads(body)["choices"][0].get("delta") or {}).get("content") or ""
                        except (KeyError, IndexError, ValueError, TypeError):
                            continue
                        if piece:
                            sent = True
                            yield piece
                return model
            except urllib.error.HTTPError as e:
                last = _http_error(e)
                if e.code not in (429, 500, 502, 503, 504):
                    raise last
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = LLMError("Could not reach the LLM provider: " + str(getattr(e, "reason", e)), status=502)
            if sent:  # words were already shown; cannot restart on another model
                raise last
        raise last or LLMError("The LLM provider is not available", status=502)


def _http_error(e):
    """An LLMError from an HTTP error. Some providers (Gemini) send the error inside a list, so both shapes are read."""
    detail = ""
    try:
        body = json.loads(e.read().decode("utf-8"))
        if isinstance(body, list) and body:
            body = body[0]
        detail = (body.get("error", {}) or {}).get("message", "") if isinstance(body, dict) else ""
    except Exception:
        pass
    if e.code in (401, 403):
        return LLMError("The LLM provider rejected the API key. " + detail[:200], status=502)
    if e.code == 429:
        return LLMError("Free-tier rate limit reached. Please wait a bit and try again. " + detail[:200], status=429)
    if e.code in (500, 502, 503, 504):
        return LLMError(f"The LLM provider is busy right now ({e.code}). {detail[:160]}", status=503)
    return LLMError(f"LLM provider error {e.code}. {detail[:200]}", status=502)