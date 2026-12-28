"""Speech to text on Groq's servers (hosted Whisper). No GPU, no CPU load and no model download on your side.

IMPORTANT: the audio is sent to Groq. Use ASR_ENGLISH=local in backend/.env to keep it on your machine.

Settings (backend/.env, read on every call):
    GROQ_API_KEY            same key as the LLM
    GROQ_ASR_MODEL          default whisper-large-v3-turbo  (whisper-large-v3 is a bit more accurate, slower)
    GROQ_ASR_URL            default https://api.groq.com/openai/v1/audio/transcriptions
    GROQ_ASR_MAX_WAIT_SEC   how long to wait in total when Groq says "too many requests" (default 7200)
Standard library only.
"""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid

from dotenv import load_dotenv

MAX_FILE_BYTES = 24 * 1024 * 1024  # Groq's free tier accepts 25 MB per file


class GroqASRError(Exception):
    pass


def settings():
    load_dotenv(override=True)
    return {
        "key": os.getenv("GROQ_API_KEY") or os.getenv("LLM_API_KEY", ""),
        "model": os.getenv("GROQ_ASR_MODEL", "whisper-large-v3-turbo"),
        "url": os.getenv("GROQ_ASR_URL", "https://api.groq.com/openai/v1/audio/transcriptions"),
        "max_wait": float(os.getenv("GROQ_ASR_MAX_WAIT_SEC", "7200")),
    }


def available():
    return bool(settings()["key"])


def encode_flac(ffmpeg, pcm_s16le):
    """16 kHz mono 16-bit PCM bytes -> FLAC bytes (about half the size, nothing lost)."""
    r = subprocess.run([ffmpeg, "-loglevel", "error", "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "pipe:0",
                        "-c:a", "flac", "-f", "flac", "pipe:1"], input=pcm_s16le, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise GroqASRError("ffmpeg could not make the FLAC file: " + r.stderr.decode("utf-8", "replace")[-200:])
    return r.stdout


def _multipart(fields, file_bytes, filename):
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in fields:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
             "Content-Type: audio/flac\r\n\r\n").encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def transcribe(flac_bytes, language="en", on_wait=None, prompt=None):
    """One audio file -> {'segments': [{start, end, text, ...}], 'words': [{word, start, end}], 'text': ...}.
    Times are seconds from the start of THIS file. Waits and retries when Groq's rate limit is hit."""
    cfg = settings()
    if not cfg["key"]:
        raise GroqASRError("No GROQ_API_KEY in backend/.env")
    if len(flac_bytes) > MAX_FILE_BYTES:
        raise GroqASRError(f"audio file is {len(flac_bytes) // 1048576} MB, over Groq's 25 MB limit")
    fields = [("model", cfg["model"]), ("response_format", "verbose_json"), ("temperature", "0"),
              ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
    if language:
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt[:600]))
    body, ctype = _multipart(fields, flac_bytes, "audio.flac")
    waited, attempt = 0.0, 0
    while True:
        req = urllib.request.Request(cfg["url"], data=body, method="POST", headers={
            "Authorization": "Bearer " + cfg["key"], "Content-Type": ctype,
            "User-Agent": "mccia-video-rag/1.0"})  # Groq blocks the default Python user agent
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
            except Exception:
                pass
            if e.code == 429:  # rate limit: wait as long as Groq says, then try again
                try:
                    wait = float(e.headers.get("retry-after") or 0)
                except ValueError:
                    wait = 0
                wait = max(wait, 20.0)
                if waited + wait > cfg["max_wait"]:
                    raise GroqASRError(f"Groq rate limit; waited {int(waited)} s already. {detail[:160]}")
                if on_wait:
                    on_wait(int(wait))
                time.sleep(wait)
                waited += wait
                continue
            if e.code >= 500 and attempt < 2:
                attempt += 1
                time.sleep(5 * attempt)
                continue
            if e.code in (401, 403):
                raise GroqASRError("Groq rejected the API key. " + detail[:160])
            raise GroqASRError(f"Groq speech-to-text error {e.code}. {detail[:200]}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 2:
                attempt += 1
                time.sleep(5 * attempt)
                continue
            raise GroqASRError("Could not reach Groq: " + str(getattr(e, "reason", e)))
