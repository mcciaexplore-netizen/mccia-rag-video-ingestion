"""Video -> searchable, speaker-labelled chunks. Everything for processing a registered video lives here.

Steps (run in the background, status saved after each step; a step whose result file already exists is skipped):
  1. ffmpeg: audio_16k.wav straight from the original video (mono, 16 kHz, uncompressed)
  2. Speaker detection starts in its own process at the same time (diarize.py)
  3. Speech -> text -> transcript.json: each stretch of speech goes to the right model (asr.py): English Whisper,
     or IndicConformer for Hindi/Marathi/other Indian languages (Whisper small as the stand-in if it is unavailable)
  4. Wait for the speakers, then find who is who (names + host/guest) with the LLM
  5. Turn-aware chunks: one speaker per chunk, each line headed [time - time] Name (Role): text  (chunking.py)
  6. Embeddings (fastembed, local): one 384-number vector per chunk
  7. Save into the vector store (FAISS) together with speaker_name, speaker_role, start_sec, end_sec, turn_id
The index is built only after the names exist, so every stored chunk knows who is speaking.
"""
import json
import math
import os

import resources
import re
import subprocess
import threading
import time
import wave

import numpy as np
from dotenv import load_dotenv

import asr
import audiofile
import chunking
import vstore as store  # vector store: faiss files, or Postgres+pgvector when VECTOR_STORE=pg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))  # HF_HUB_CACHE etc. must be known before any Hugging Face library loads
WORK_DIR = os.path.abspath(os.getenv("WORK_DIR") or os.path.join(BASE_DIR, "work"))  # audio + transcripts of every video (about 120 MB of audio per hour: use a big drive)
MODELS_DIR = os.path.join(BASE_DIR, "models")
WINDOW_SEC = int(os.getenv("WINDOW_SEC", "3600"))
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base.en")
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")  # 384 dimensions, English videos
# used instead when the video has Hindi, Marathi or other Indian-language speech (also 384 dimensions)
EMBED_MODEL_MULTI = os.getenv("EMBED_MODEL_MULTI", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")

_whisper = None
_embedders = {}
_model_lock = threading.Lock()


# ---------- tools ----------
def ffmpeg_exe():
    p = os.getenv("FFMPEG_PATH")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        import shutil
        return shutil.which("ffmpeg") or "ffmpeg"


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def video_duration(path):
    r = _run([ffmpeg_exe(), "-i", path])  # ffmpeg prints the duration on stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    if not m:
        raise RuntimeError("Could not read the video duration (is it a valid video file?)")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def extract_audio(video_path, out_wav, start, length):
    r = _run([ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", str(start), "-t", str(length),
              "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", out_wav])
    if r.returncode != 0 or not os.path.exists(out_wav):
        raise RuntimeError("ffmpeg could not extract the audio: " + r.stderr[-300:])


def _load_wav(path):
    return audiofile.read_part(path)


def _get_whisper():
    global _whisper
    with _model_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            os.makedirs(MODELS_DIR, exist_ok=True)
            _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8",
                                    cpu_threads=resources.threads(8), download_root=MODELS_DIR)
        return _whisper


def _get_embedder(model=None):
    model = model or EMBED_MODEL
    with _model_lock:
        if model not in _embedders:
            from fastembed import TextEmbedding
            os.makedirs(MODELS_DIR, exist_ok=True)
            _embedders[model] = TextEmbedding(model, cache_dir=MODELS_DIR)
        return _embedders[model]


def embed_model_for(video_id):
    """The embedding model a video was indexed with (saved in work/<id>/index.json). Queries must use the same one."""
    try:
        with open(os.path.join(WORK_DIR, _safe_id(video_id), "index.json"), encoding="utf-8") as f:
            return json.load(f).get("embed_model") or EMBED_MODEL
    except (OSError, ValueError):
        return EMBED_MODEL


def embed_texts(texts, model=None):
    return [v.tolist() for v in _get_embedder(model).embed(texts, batch_size=32)]


def embed_query(text, video_id=None):
    return next(iter(_get_embedder(embed_model_for(video_id) if video_id else None).query_embed(text))).tolist()


def _safe_id(video_id):
    return re.sub(r"[^A-Za-z0-9._-]", "_", video_id)


_audio_lock = threading.Lock()


def ensure_audio(video_id, original):
    """Make audio_16k.wav ONCE, straight from the original video (no video, mono, 16 kHz, uncompressed).
    Transcription and speaker detection both use this one file. If it already exists it is reused."""
    d = os.path.join(WORK_DIR, _safe_id(video_id))
    os.makedirs(d, exist_ok=True)
    wav = os.path.join(d, "audio_16k.wav")
    with _audio_lock:
        if os.path.isfile(wav) and os.path.getsize(wav) > 44:
            return wav
        part = wav + ".part"
        r = _run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", original, "-vn", "-ac", "1", "-ar", "16000",
                  "-c:a", "pcm_s16le", "-rf64", "auto", "-f", "wav", part])  # rf64 auto: files above 4 GB (37 h) stay valid
        if r.returncode != 0 or not os.path.exists(part):
            raise RuntimeError("ffmpeg could not extract the audio: " + r.stderr[-300:])
        os.replace(part, wav)
    return wav


def _load_wav_part(path, start, length):
    """Read only seconds start..start+length of a 16 kHz mono WAV as float32."""
    return audiofile.read_part(path, start, length)


def load_transcript(video_id):
    """The raw transcript segments saved by process_video, or None if not found."""
    path = os.path.join(WORK_DIR, re.sub(r"[^A-Za-z0-9._-]", "_", video_id), "transcript.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- main job ----------
def _transcribe(video_id, wav, out_dir, language=None):
    """Speech -> text with timestamps. By default each stretch of speech goes to the right model (asr.py: English
    Whisper, or IndicConformer for Hindi/Marathi...). ASR_ROUTING=whisper = the plain English Whisper on everything.
    Saves transcript.json."""
    duration = audiofile.duration(wav)
    if asr.ROUTING == "auto":
        segments = asr.transcribe(video_id, wav, out_dir, WINDOW_SEC, _load_wav_part, duration, _get_whisper, MODELS_DIR,
                                  lambda step, detail=None: store.set_status(video_id, step, detail), language, ffmpeg_exe())
        _save_transcript(segments, out_dir)
        return segments
    windows = max(1, math.ceil(duration / WINDOW_SEC))
    model = _get_whisper()
    segments = []
    for w in range(windows):
        start = w * WINDOW_SEC
        length = min(WINDOW_SEC, duration - start)
        tag = f"window {w + 1} of {windows}"
        store.set_status(video_id, "transcribing", tag)
        audio = _load_wav_part(wav, start, length)
        seg_iter, _ = model.transcribe(audio, language="en", vad_filter=True, word_timestamps=True)
        n = 0
        for s in seg_iter:  # a generator: the work happens while we loop
            segments.append({"start": start + s.start, "end": start + s.end, "text": s.text.strip(),
                             "words": [[round(start + x.start, 2), round(start + x.end, 2), x.word.strip()]
                                       for x in (s.words or []) if x.word.strip()]})
            n += 1
            if n % 15 == 0:
                store.set_status(video_id, "transcribing", f"{tag}: {int(s.end)} of {int(length)} s")
    _save_transcript(segments, out_dir)
    return segments


def _save_transcript(segments, out_dir):
    tmp = os.path.join(out_dir, "transcript.json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(segments, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(out_dir, "transcript.json"))


# ---------- the stages (each one skips itself when its result file is already there and valid) ----------
class Cancelled(Exception):
    pass


def _wait_for_speakers(video_id, cancelled=lambda: False):
    """Block until speaker detection has finished; return the speaker turns."""
    import diarize  # imported here: diarize needs this module
    while diarize.is_running(video_id):
        if cancelled():
            raise Cancelled()
        store.set_status(video_id, "waiting", "speaker detection is still running")
        time.sleep(3)
    speakers = diarize.load_speakers(video_id)
    if speakers is None:
        st = diarize.get_status(video_id)
        raise RuntimeError("Speaker detection failed: " + str(st.get("detail") or st.get("status")))
    return speakers


def _file_fp(video_id, name):
    p = os.path.join(WORK_DIR, _safe_id(video_id), name)
    if not os.path.isfile(p):
        return None
    import hashlib
    with open(p, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()[:16]


def _index_marker(video_id):
    try:
        with open(os.path.join(WORK_DIR, _safe_id(video_id), "index.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _wav_ok(wav):
    return audiofile.is_ok(wav)


# checkpoint checks: is the result of this stage already there, valid and current?
def _done_audio(ctx):
    wav = os.path.join(ctx["out_dir"], "audio_16k.wav")
    return os.path.isfile(wav) and _wav_ok(wav)


def _done_transcribe(ctx):
    seg = load_transcript(ctx["video_id"])
    return bool(seg)


def _done_speakers(ctx):
    import diarize
    return diarize.load_speakers(ctx["video_id"]) is not None and not diarize.is_running(ctx["video_id"])


def _done_names(ctx):
    import diarize
    n = diarize.load_names(ctx["video_id"])
    return n is not None and not n["stale"]


def _done_index(ctx):
    vid = ctx["video_id"]
    m = _index_marker(vid)
    if not m:
        return False
    chunks = len(store.list_chunks(vid))
    if chunks == 0:
        return False
    if "inputs" not in m:  # an index made before the job queue existed: trust it (use redo=[index] to rebuild)
        return True
    cur = {"transcript": _file_fp(vid, "transcript.json"), "speakers": _file_fp(vid, "speakers.json"),
           "names": _file_fp(vid, "speaker_names.json")}
    return m["inputs"] == cur and m.get("chunks") == chunks


def relabel_index(video_id):
    """After names were corrected by hand: rewrite the names inside the stored chunks (text, speakers) at once, and
    tell the index marker the names file is now accounted for, so no rebuild is asked for. Returns changed chunks."""
    import diarize
    relabel = getattr(store, "relabel_chunks", None)
    if relabel is None:  # a store that cannot do it: the old way (Rebuild) still works
        return 0
    n = relabel(video_id, diarize.people_map(video_id))
    mp = os.path.join(WORK_DIR, _safe_id(video_id), "index.json")
    try:
        with open(mp, encoding="utf-8") as f:
            marker = json.load(f)
        if "inputs" in marker:
            marker["inputs"]["names"] = _file_fp(video_id, "speaker_names.json")
            tmp = mp + ".part"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(marker, f)
            os.replace(tmp, mp)
    except (OSError, ValueError):
        pass
    return n


def _stage_audio(ctx, params):
    store.set_status(ctx["video_id"], "extracting audio", "from the original video")
    ensure_audio(ctx["video_id"], ctx["info"]["file_path"])


def _kick_speakers(ctx, params, redo):
    """Speaker detection runs in its own process, in parallel with the transcription. Start it unless its result
    is there already; if it is already running (e.g. it survived a server restart) just wait for that one."""
    import diarize
    if ctx.get("kicked"):  # once per job
        return
    ctx["kicked"] = True
    vid = ctx["video_id"]
    if "speakers" in redo or diarize.load_speakers(vid) is None:
        diarize.start_background(vid, params.get("num_speakers"))  # does nothing if one is already running


def _stage_transcribe(ctx, params):
    wav = os.path.join(ctx["out_dir"], "audio_16k.wav")
    segments = _transcribe(ctx["video_id"], wav, ctx["out_dir"], params.get("language"))
    if not segments:
        raise RuntimeError(_why_no_speech(wav))


def _why_no_speech(wav):
    """Say WHY nothing was transcribed: the audio is completely silent (typical for screen recordings made without a
    microphone), or it has sound but no speech was recognised. Samples a few stretches, so it is fast on long files."""
    try:
        import numpy as np
        total = audiofile.duration(wav)
        peak = 0.0
        for i in range(8):
            start = total * i / 8
            part = _load_wav_part(wav, start, min(30.0, max(total / 8, 1.0)))
            if len(part):
                peak = max(peak, float(np.max(np.abs(part))))
        if peak < 0.001:  # about -60 dB: nothing but digital silence
            return "No speech was found: the audio track of this video is silent (no sound at all)."
    except Exception:
        pass
    return "No speech was found in the video (the audio has sound, but no spoken words were recognised)."


def _stage_speakers(ctx, params, cancelled=lambda: False):
    _wait_for_speakers(ctx["video_id"], cancelled)


def _stage_names(ctx, params):
    import diarize
    store.set_status(ctx["video_id"], "naming speakers")
    try:
        diarize.identify_names(ctx["video_id"])
    except Exception as e:  # the LLM is down or found nobody: roles are saved anyway; the chunks use "Speaker N"
        ctx["warning"] = "names not identified: " + str(e)[:150]


def _stage_index(ctx, params):
    import diarize
    vid = ctx["video_id"]
    segments = load_transcript(vid)
    speakers = diarize.load_speakers(vid)
    store.set_status(vid, "chunking", "by speaker turns")
    chunks = chunking.build(segments, speakers, diarize.people_map(vid))
    if not chunks:
        raise RuntimeError("No speech was found in the video")
    indian = any(x.get("lang", "en") != "en" for x in segments)  # any Indian-language speech in the video?
    embed_model = EMBED_MODEL_MULTI if indian else EMBED_MODEL
    store.set_status(vid, "embedding", f"{len(chunks)} chunks ({'multilingual' if indian else 'English'} model)")
    vectors = embed_texts([c["text"] for c in chunks], embed_model)
    for c, v in zip(chunks, vectors):
        c["embedding"] = v
    store.replace_chunks(vid, chunks)
    marker = {"embed_model": embed_model, "indian_language_speech": indian, "chunks": len(chunks),
              "inputs": {"transcript": _file_fp(vid, "transcript.json"), "speakers": _file_fp(vid, "speakers.json"),
                         "names": _file_fp(vid, "speaker_names.json")}}
    tmp = os.path.join(ctx["out_dir"], "index.json.part")
    with open(tmp, "w", encoding="utf-8") as f:  # written LAST: its presence means the chunks above are complete
        json.dump(marker, f)
    os.replace(tmp, os.path.join(ctx["out_dir"], "index.json"))
    named = "with names" if diarize.name_map(vid) else "without names"
    store.set_status(vid, "ready", f"{len(chunks)} chunks stored, {named}")


def _done_summary(ctx):
    import summarize
    return summarize.is_current(ctx["video_id"])


def _stage_summary(ctx, params):
    """Whole-video overview. The video is already searchable (ready) by now, so a failure here only means
    'what is this video about?' questions are answered from passages instead (a warning, not a failed job)."""
    import summarize
    try:
        summarize.build(ctx["video_id"], lambda d, t: ctx.get("progress") and ctx["progress"](f"summary {d + 1} of {t}"))
    except Exception as e:
        ctx["warning"] = "overview not made: " + str(e)[:150]


STAGE_ORDER = ("audio", "transcribe", "speakers", "names", "index", "summary")
_CHECK = {"audio": _done_audio, "transcribe": _done_transcribe, "speakers": _done_speakers,
          "names": _done_names, "index": _done_index, "summary": _done_summary}


def run_stages(video_id, params, report=lambda *a, **k: None, cancelled=lambda: False):
    """Run the stages in order. A stage whose result is already there and valid is skipped, unless it is in
    params['redo']. report(stage, state, detail) is called with state running / done / skipped.
    Raises Cancelled when cancelled() says so (checked between stages)."""
    info = store.get_video(video_id)
    if not info:
        raise RuntimeError("Video is not registered")
    if not os.path.isfile(info["file_path"]):
        raise RuntimeError("Video file not found (is the drive plugged in?)")
    out_dir = os.path.join(WORK_DIR, _safe_id(video_id))
    os.makedirs(out_dir, exist_ok=True)
    ctx = {"video_id": video_id, "info": info, "out_dir": out_dir,
           "progress": lambda detail: report("summary", "running", detail)}
    redo = set(params.get("redo") or [])
    for stage in STAGE_ORDER:
        if cancelled():
            raise Cancelled()
        if stage not in redo and _CHECK[stage](ctx):
            report(stage, "skipped", "result already there")
        else:
            report(stage, "running")
            if stage == "audio":
                _stage_audio(ctx, params)
            elif stage == "transcribe":
                _kick_speakers(ctx, params, redo)  # both run at the same time
                _stage_transcribe(ctx, params)
            elif stage == "speakers":
                _kick_speakers(ctx, params, redo)
                _stage_speakers(ctx, params, cancelled)
            elif stage == "names":
                _stage_names(ctx, params)
            elif stage == "index":
                _stage_index(ctx, params)
            elif stage == "summary":
                _stage_summary(ctx, params)
            report(stage, "done", ctx.pop("warning", None))
        if stage == "audio":  # start the speaker detection as soon as the audio exists, even when transcription is skipped
            _kick_speakers(ctx, params, redo)


def process_video(video_id, num_speakers=None, language=None, redo=None):
    """Run the whole pipeline for one video right now (blocking, no queue). Normally the job queue (jobs.py)
    calls run_stages; this is for scripts and tests."""
    try:
        run_stages(video_id, {"num_speakers": num_speakers, "language": language, "redo": list(redo or [])})
    except Exception as e:  # keep the reason so the user can see it
        store.set_status(video_id, "failed", str(e)[:300])


def servable(video_id):
    """True if the video has a finished index on disk (from an earlier run), whatever its status says now."""
    return os.path.exists(os.path.join(WORK_DIR, video_id, "index.json")) and bool(store.list_chunks(video_id))


def restore_status(video_id, status, detail):
    """After a cancelled or failed run: a video that still has its earlier index goes back to 'ready'
    (the old version keeps answering); otherwise it gets the given status."""
    if servable(video_id):
        store.set_status(video_id, "ready", f"earlier version kept ({detail})")
    else:
        store.set_status(video_id, status, detail)


def is_running(video_id):
    """True while the video has a queued or running job."""
    import jobs
    return jobs.active(video_id) is not None
