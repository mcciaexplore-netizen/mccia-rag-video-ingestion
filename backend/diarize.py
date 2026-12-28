"""Speaker separation ("who spoke when") with sherpa-onnx, plus merging it with the transcript.

Runs locally on the CPU with two small free models (no account, no token, no torch):
  models/diarization/sherpa-onnx-pyannote-segmentation-3-0/model.onnx   finds where speakers change
  models/diarization/wespeaker_en_voxceleb_resnet34.onnx                tells which voice is which
Runs as its own background job so a video that is already transcribed does not have to be
transcribed again. Result files are kept next to the transcript in work/<video_id>/:
  speakers.json     [{start, end, speaker}]   speaker turns in video seconds ("Speaker 1", ...)
  diarization.json  {status, detail}          progress of this job (separate from the video's own status)
Settings (env, optional): DIARIZE_THREADS (default 6), DIARIZE_THRESHOLD (default 0.5; higher = fewer speakers).
"""
import json
import os

import resources
import re
import shutil
import subprocess
import sys
import threading
import time

import faiss_store as store  # same store as pipeline.py: only used to find the video file
import pipeline

MODEL_DIR = os.path.join(pipeline.MODELS_DIR, "diarization")
SEGMENTATION_MODEL = os.path.join(MODEL_DIR, "sherpa-onnx-pyannote-segmentation-3-0", "model.onnx")
EMBEDDING_MODEL = os.path.join(MODEL_DIR, "wespeaker_en_voxceleb_resnet34.onnx")
THREADS = resources.threads(int(os.getenv("DIARIZE_THREADS", "6")))
THRESHOLD = float(os.getenv("DIARIZE_THRESHOLD", "0.5"))
# Long recordings: one pass over the whole audio needs memory and time that grow too fast, so above WHOLE_MAX_SEC the audio is
# done in windows of WINDOW_SEC and the same voice is matched across windows (see _diarize_windowed).
WHOLE_MAX_SEC = int(os.getenv("DIARIZE_WHOLE_MAX_SEC", "10800"))  # up to 3 hours: one pass (best labels)
WINDOW_SEC = int(os.getenv("DIARIZE_WINDOW_SEC", "1800"))  # 30 minutes
WORKERS = max(1, min(int(os.getenv("DIARIZE_WORKERS", "3")), resources.budget() // 2))  # windows done at the same time (long recordings only)
WORKER_RAM_GB = float(os.getenv("DIARIZE_WORKER_RAM_GB", "1.5"))  # memory one parallel window is expected to need
WORKER_THREADS = resources.threads(int(os.getenv("DIARIZE_WORKER_THREADS", "3")))  # CPU threads of each of those
LINK_THRESHOLD = float(os.getenv("DIARIZE_LINK_THRESHOLD", "0.5"))  # cosine distance: closer voices are the same person

_procs = {}  # video_id -> the running subprocess
_running_lock = threading.Lock()


class DiarizeError(Exception):
    pass


def _dir(video_id):
    return os.path.join(pipeline.WORK_DIR, re.sub(r"[^A-Za-z0-9._-]", "_", video_id))


def _read(video_id, name):
    path = os.path.join(_dir(video_id), name)
    if not os.path.exists(path):
        return None
    for attempt in range(10):  # Windows refuses to open a file in the instant it is being swapped by the writer: retry
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except ValueError:  # a file cut off by a crash: treat it as missing
            return None
        except (PermissionError, FileNotFoundError):
            time.sleep(0.1)
    return None


def _write(video_id, name, data):
    os.makedirs(_dir(video_id), exist_ok=True)
    path = os.path.join(_dir(video_id), name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for attempt in range(10):  # Windows refuses the swap while another program is reading the file: retry
        try:
            os.replace(tmp, path)  # the real file is never half-written
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.2)


_PID = None  # set in the separate job process, so its status file says which process is working


def _set_status(video_id, status, detail=None):
    data = {"status": status, "detail": detail}
    if _PID:
        data["pid"] = _PID
    _write(video_id, "diarization.json", data)


def _pid_alive(pid):
    """Is a process with this id still running? (Safe: it only asks, it never stops anything.)"""
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # 259 = STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def get_status(video_id):
    """{status, detail}: 'not started' if it was never run, or 'interrupted' if the server stopped mid-job."""
    st = _read(video_id, "diarization.json")
    if st is None:
        return {"status": "not started", "detail": None}
    if st["status"] not in ("ready", "failed") and not is_running(video_id):
        return {"status": "interrupted", "detail": st.get("detail")}
    return st


def load_speakers(video_id):
    return _read(video_id, "speakers.json")


# ---------- the model ----------
def _get_diarizer(num_speakers=None, threads=None):
    """num_speakers: the exact number if you know it (more accurate), else it is worked out automatically."""
    threads = threads or THREADS
    import sherpa_onnx
    for path in (SEGMENTATION_MODEL, EMBEDDING_MODEL):
        if not os.path.isfile(path):
            raise DiarizeError("Speaker model file is missing: " + path)
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=SEGMENTATION_MODEL),
            num_threads=threads),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=EMBEDDING_MODEL, num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers or -1, threshold=THRESHOLD),
        min_duration_on=0.3, min_duration_off=0.5)
    if not config.validate():
        raise DiarizeError("The speaker model settings are not valid")
    return sherpa_onnx.OfflineSpeakerDiarization(config)


MIN_SHARE = float(os.getenv("DIARIZE_MIN_SHARE", "0.03"))  # 0 = never merge small speakers


def _merge_small_speakers(turns, min_share=MIN_SHARE):
    """Without a known speaker count the model can split two people into dozens of 'speakers' (92 on the
    2 h 22 min podcast). A speaker who talks for less than min_share of all speech is merged into the nearest
    (in time) main speaker. A real third person who speaks for under 3% would be merged too: lower
    DIARIZE_MIN_SHARE (or give num_speakers) if that matters."""
    if min_share <= 0 or not turns:
        return turns
    total = {}
    for t in turns:
        total[t["speaker"]] = total.get(t["speaker"], 0.0) + (t["end"] - t["start"])
    grand = sum(total.values()) or 1.0
    big = {s for s, v in total.items() if v / grand >= min_share}
    if not big or len(big) == len(total):
        return turns
    anchors = [t for t in turns if t["speaker"] in big]
    for t in turns:
        if t["speaker"] not in big:
            mid = (t["start"] + t["end"]) / 2
            t["speaker"] = min(anchors, key=lambda a: min(abs(a["start"] - mid), abs(a["end"] - mid)))["speaker"]
    return turns


def _speaker_turns(result):
    """sherpa result -> ([{start, end, speaker}] sorted by start, how many speakers the model found).
    Tiny speakers are merged into the main ones; labels are numbered by first appearance."""
    turns = [{"start": round(r.start, 2), "end": round(r.end, 2), "speaker": r.speaker}
             for r in result.sort_by_start_time()]
    detected = len({t["speaker"] for t in turns})
    turns = _merge_small_speakers(turns)
    names = {}  # speaker number 3 -> "Speaker 1", numbered by first appearance
    for t in turns:
        t["speaker"] = names.setdefault(t["speaker"], f"Speaker {len(names) + 1}")
    return turns, detected


def _jload(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _jsave(path, data):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _link_speakers(items, k=None, threshold=LINK_THRESHOLD):
    """items: [(embedding ndarray, seconds)]. Groups the same voice found in different windows (average-linkage
    clustering on cosine distance; stops at k groups if k is given, else when no two groups are closer than threshold).
    Returns a group number for every item."""
    import numpy as np
    n = len(items)
    if n == 0:
        return []
    emb = np.array([e / (np.linalg.norm(e) or 1.0) for e, _ in items])
    w = np.array([max(s, 1.0) for _, s in items])
    groups = [[i] for i in range(n)]

    def dist(a, b):  # weighted average cosine distance between two groups
        d = 1.0 - emb[a] @ emb[b].T
        return float((d * np.outer(w[a], w[b])).sum() / (w[a].sum() * w[b].sum()))

    while len(groups) > 1 and (k is None or len(groups) > k):
        best = None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                d = dist(groups[i], groups[j])
                if best is None or d < best[0]:
                    best = (d, i, j)
        if k is None and best[0] > threshold:
            break
        _, i, j = best
        groups[i] += groups[j]
        del groups[j]
    out = [0] * n
    for g, members in enumerate(groups):
        for m in members:
            out[m] = g
    return out


def _free_ram_gb():
    """Free physical memory in GB (Windows or Linux); a large number if it cannot be read."""
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                        ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong),
                        ("ext", ctypes.c_ulonglong)]
        m = MS()
        m.len = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.avail / 1024 ** 3
    except Exception:
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable"):
                        return int(line.split()[1]) / 1024 ** 2
        except Exception:
            pass
    return 99.0


def _do_window(video_id, wav, duration, w, threads):
    """Speaker turns + a voice print per speaker for window w; saved to diar_state/win_<w>.json."""
    import numpy as np
    import sherpa_onnx
    import audiofile
    state = os.path.join(_dir(video_id), "diar_state")
    sd = _get_diarizer(None, threads)  # the number of people can differ per window: found automatically, matched later
    ext = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=EMBEDDING_MODEL, num_threads=threads))
    off = w * WINDOW_SEC
    audio = audiofile.read_part(wav, off, min(WINDOW_SEC, duration - off))
    turns = [{"start": round(r.start + off, 2), "end": round(r.end + off, 2), "speaker": int(r.speaker)}
             for r in sd.process(audio).sort_by_start_time()]
    voices = {}
    for spk in {t["speaker"] for t in turns}:  # a voice print from this speaker's longest turns (up to 60 s)
        mine = sorted((t for t in turns if t["speaker"] == spk), key=lambda t: t["start"] - t["end"])
        parts, total = [], 0.0
        for t in mine:
            a, b = int((t["start"] - off) * 16000), int(min(t["end"] - off, t["start"] - off + 20) * 16000)
            parts.append(audio[a:b])
            total += (b - a) / 16000
            if total >= 60:
                break
        stream = ext.create_stream()
        stream.accept_waveform(16000, np.concatenate(parts))
        stream.input_finished()
        voices[str(spk)] = {"emb": [float(x) for x in ext.compute(stream)], "sec": round(total, 1),
                            "talk": round(sum(t["end"] - t["start"] for t in turns if t["speaker"] == spk), 1)}
    _jsave(os.path.join(state, f"win_{w}.json"), {"turns": turns, "voices": voices})


def _diarize_windowed(video_id, wav, duration, num_speakers, progress):
    """Speaker turns for a very long recording. Each window of WINDOW_SEC is done on its own (bounded memory, and
    finished windows are saved, so an interruption continues at the first unfinished window). Speakers found in the
    windows are matched by their voice (embedding of their longest speech) into global speakers."""
    import numpy as np
    import sherpa_onnx
    import audiofile
    state = os.path.join(_dir(video_id), "diar_state")
    os.makedirs(state, exist_ok=True)
    meta = {"duration": round(duration, 1), "window": WINDOW_SEC, "n": num_speakers}
    if _jload(os.path.join(state, "meta.json")) != meta:
        for f in os.listdir(state):
            os.remove(os.path.join(state, f))
        _jsave(os.path.join(state, "meta.json"), meta)
    windows = max(1, int(np.ceil(duration / WINDOW_SEC)))
    todo = []
    for w in range(windows):
        if os.path.exists(os.path.join(state, f"win_{w}.json")):
            progress(w + 1, windows, "reused")
        else:
            todo.append(w)
    done = windows - len(todo)
    if todo:
        workers = max(1, min(WORKERS, len(todo), int(_free_ram_gb() // WORKER_RAM_GB)))  # never more than the memory allows
        if workers > 1:  # several windows at the same time, each in its own process with its own models
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor, as_completed
            try:
                with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"), initializer=resources.lower_priority) as pool:
                    futures = {pool.submit(_do_window, video_id, wav, duration, w, WORKER_THREADS): w for w in todo}
                    for fut in as_completed(futures):
                        fut.result()
                        done += 1
                        progress(done, windows, "")
            except Exception:  # e.g. out of memory in a worker: finished windows are saved, the rest is done one by one
                pass
        for w in todo:  # one at a time (also what is left after a failed parallel run)
            if not os.path.exists(os.path.join(state, f"win_{w}.json")):
                _do_window(video_id, wav, duration, w, THREADS)
                done += 1
                progress(done, windows, "")
    # match the voices of all windows
    keys, items = [], []
    for w in range(windows):
        d = _jload(os.path.join(state, f"win_{w}.json"))
        for spk, v in d["voices"].items():
            keys.append((w, int(spk)))
            items.append((np.array(v["emb"], dtype="float32"), v["sec"]))
    sure = [i for i, (_, s) in enumerate(items) if s >= 3.0]  # a voice print from under 3 s is not reliable
    link = _link_speakers([items[i] for i in sure], num_speakers) if sure else []
    group = {keys[i]: g for i, g in zip(sure, link)}
    if group:  # unreliable voices go to the nearest group
        import numpy as np  # noqa: F811
        cents = {}
        for i, g in zip(sure, link):
            cents.setdefault(g, []).append(items[i][0] / (np.linalg.norm(items[i][0]) or 1.0))
        cents = {g: np.mean(v, axis=0) for g, v in cents.items()}
        for i, key in enumerate(keys):
            if key not in group:
                e = items[i][0] / (np.linalg.norm(items[i][0]) or 1.0)
                group[key] = max(cents, key=lambda g: float(e @ cents[g]))
    turns = []
    for w in range(windows):
        for t in _jload(os.path.join(state, f"win_{w}.json"))["turns"]:
            turns.append({"start": t["start"], "end": t["end"], "speaker": group.get((w, t["speaker"]), 0)})
    turns.sort(key=lambda t: t["start"])
    detected = len(set(group.values()))
    turns = _merge_small_speakers(turns)
    names = {}
    for t in turns:
        t["speaker"] = names.setdefault(t["speaker"], f"Speaker {len(names) + 1}")
    for f in os.listdir(state):
        os.remove(os.path.join(state, f))
    os.rmdir(state)
    return turns, detected


def diarize_video(video_id, num_speakers=None):
    """Blocking. Saves speakers.json; progress goes to diarization.json."""
    try:
        info = store.get_video(video_id)
        if not info:
            raise DiarizeError("Video is not registered")
        if not os.path.isfile(info["file_path"]):
            raise DiarizeError("Video file not found (is the drive plugged in?)")
        _set_status(video_id, "loading model")
        sd = _get_diarizer(num_speakers)

        # the speaker labels must stay the same over the whole video, so the audio goes in as ONE piece
        _set_status(video_id, "extracting audio")
        shared = pipeline.ensure_audio(video_id, info["file_path"])  # shared audio_16k.wav, from the original
        import audiofile
        duration = audiofile.duration(shared)

        def progress(done, total):
            try:
                _set_status(video_id, "finding speakers", f"step {done} of {total}")
            except OSError:
                pass  # a missed progress update must never stop the job
            return 0  # 0 = keep going

        if duration > WHOLE_MAX_SEC:  # very long: windows, with the voices matched across them
            def win_progress(done, total, note):
                _set_status(video_id, "finding speakers", f"window {done} of {total}" + (f" ({note})" if note else ""))
            turns, detected = _diarize_windowed(video_id, shared, duration, num_speakers, win_progress)
        else:  # the speaker labels must stay the same over the whole video: the audio goes in as ONE piece
            audio = audiofile.read_part(shared)  # float32, mono, 16 kHz (the shared file is never deleted)
            turns, detected = _speaker_turns(sd.process(audio, callback=progress))
        if not turns:
            raise DiarizeError("No speech was found in the audio")
        current = os.path.join(_dir(video_id), "speakers.json")
        if os.path.exists(current):  # keep the previous result: a bad re-run can then be undone
            shutil.copy2(current, os.path.join(_dir(video_id), "speakers.prev.json"))
        _write(video_id, "speakers.json", turns)
        n = len({t["speaker"] for t in turns})
        note = ""
        try:  # step 3: put the names into the speaker slots (step 1 is repeated here if it is missing)
            _set_status(video_id, "naming speakers")
            identify_names(video_id)
        except Exception as e:  # the speakers are still usable without names
            note = " (names not identified: " + str(e)[:120] + ")"
        merged = f" ({detected} found, small ones merged)" if detected != n else ""
        asked = f", asked for {num_speakers}" if num_speakers else ", count not given"
        _set_status(video_id, "ready", f"{n} speakers{merged}{asked}, {len(turns)} turns{note}")
    except Exception as e:
        _set_status(video_id, "failed", str(e)[:300])


def start_background(video_id, num_speakers=None):
    """Start the job in its OWN process. (The speaker model holds Python's lock while it computes, so
    inside a thread it would freeze the whole web server. A separate process also gives its memory back.)"""
    with _running_lock:
        if is_running(video_id):
            return False
        os.makedirs(_dir(video_id), exist_ok=True)
        log = open(os.path.join(_dir(video_id), "diarize.log"), "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), video_id, str(num_speakers or 0)],
            cwd=pipeline.BASE_DIR, stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        log.close()
        _procs[video_id] = proc
        _write(video_id, "diarization.json", {"status": "starting", "detail": None, "pid": proc.pid})
    start_participant_extraction(video_id)  # step 1 of the names runs at the same time as the detection
    return True


def is_running(video_id):
    """True while the job process is alive. Also true after the web server restarted (reload), because
    the process id is read back from the status file."""
    p = _procs.get(video_id)
    if p is not None and p.poll() is None:
        return True
    st = _read(video_id, "diarization.json")
    return bool(st) and st.get("status") not in ("ready", "failed") and _pid_alive(st.get("pid"))


# ---------- merging with the transcript ----------
def _overlap(a_start, a_end, b_start, b_end):
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def merge_turns(segments, speakers, gap_sec=1.5):
    """Give every transcript segment the speaker who talks most during it, then join neighbouring
    segments of the same speaker into one turn: [{start, end, speaker, text}]."""
    labelled = []
    for s in segments:
        if not s["text"].strip():
            continue
        best, best_ov = None, 0.0
        for t in speakers:
            if t["start"] >= s["end"]:
                break
            ov = _overlap(s["start"], s["end"], t["start"], t["end"])
            if ov > best_ov:
                best, best_ov = t["speaker"], ov
        if best is None and speakers:  # speech the speaker model skipped: use the closest turn
            mid = (s["start"] + s["end"]) / 2
            best = min(speakers, key=lambda t: min(abs(t["start"] - mid), abs(t["end"] - mid)))["speaker"]
        labelled.append({**s, "speaker": best or "Unknown"})

    turns = []
    for s in labelled:
        last = turns[-1] if turns else None
        if last and last["speaker"] == s["speaker"] and s["start"] - last["end"] <= gap_sec:
            last["end"] = s["end"]
            last["text"] += " " + s["text"].strip()
        else:
            turns.append({"start": s["start"], "end": s["end"], "speaker": s["speaker"], "text": s["text"].strip()})
    for t in turns:
        t["start"], t["end"] = round(t["start"], 2), round(t["end"], 2)
    return turns


# ---------- real names instead of "Speaker 1" ----------
# Three steps; the first two can run at the same time:
#   1. extract_participants: the LLM reads the PLAIN transcript and the video title and lists who takes
#      part (name + host/guest). It needs no speaker labels, so it runs while speaker detection is busy.
#   2. speaker detection gives "Speaker 1", "Speaker 2", ... (speakers.json).
#   3. match_names: when both exist, a small LLM call decides which person is which speaker.
# The list of people only depends on the transcript, so it stays valid if the speakers are detected again.
# The final speaker -> name mapping is tied to a fingerprint of speakers.json: if the speakers are detected
# again (labels may be renumbered) the old mapping is marked stale and not applied until matched again.
_NAME_CUES = re.compile(
    r"\b(?:thank(?:s| you)|welcome|hi|hello|hey|dear|please welcome|joining us|my name is|I'm|I am)\s*,?\s+([A-Z][a-z]{2,})")
_NAME_CONFIDENT = ("high", "medium", "manual")


def _fingerprint(video_id, filename="speakers.json"):
    path = os.path.join(_dir(video_id), filename)
    if not os.path.exists(path):
        return None
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()[:16]


def load_names(video_id):
    """{speakers: {label: {name, role, confidence, evidence}}, model, stale} or None if never matched."""
    data = _read(video_id, "speaker_names.json")
    if data is None:
        return None
    data["stale"] = data.get("fingerprint") != _fingerprint(video_id)
    return data


def name_map(video_id):
    """{ 'Speaker 1': 'Vinh Giang', ... } for names that are trusted and still match the speakers."""
    data = load_names(video_id)
    if not data or data["stale"]:
        return {}
    return {label: v["name"] for label, v in data["speakers"].items()
            if v.get("name") and v.get("confidence") in _NAME_CONFIDENT}


def people_map(video_id):
    """{ 'Speaker 1': {'name': 'Vinh Giang' or None, 'role': 'guest'}, ... } from the saved match. Empty if the
    speakers were never matched or were detected again since (stale). Used to label the stored chunks."""
    data = load_names(video_id)
    if not data or data["stale"]:
        return {}
    return {label: {"name": v["name"] if v.get("name") and v.get("confidence") in _NAME_CONFIDENT else None,
                    "role": v.get("role")} for label, v in data["speakers"].items()}


def apply_names(video_id, items):
    """Replace 'speaker' by the real name in a list of turns (keeps the original in 'label').
    A speaker without a name is shown as 'Speaker 2 (guest)' when the host/guest role is known."""
    names = name_map(video_id)
    roles = {l: p["role"] for l, p in people_map(video_id).items() if p.get("role") in ("host", "guest")}
    for it in items:
        it["label"] = it["speaker"]
        label = it["speaker"]
        it["speaker"] = names.get(label) or (f"{label} ({roles[label]})" if label in roles else label)
    return bool(names)


def _hms(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _excerpt(turns, with_speaker=True, first=25, last=10, cues=25, max_chars=420):
    """A short extract with the places where names are most likely: the start, the end, and every turn
    where someone is greeted, thanked or introduced."""
    keep = set(range(min(first, len(turns)))) | set(range(max(0, len(turns) - last), len(turns)))
    cue_hits = [i for i, t in enumerate(turns) if _NAME_CUES.search(t["text"])]
    keep |= set(cue_hits[:cues])
    lines = []
    for i in sorted(keep):
        t = turns[i]
        text = t["text"]
        if len(text) > max_chars:
            m = _NAME_CUES.search(text)
            a = max(0, (m.start() if m else 0) - 150)
            text = ("..." if a else "") + text[a:a + max_chars] + "..."
        who = f" {t['speaker']}:" if with_speaker else ""
        lines.append(f"[{_hms(t['start'])}]{who} {text}")
    return "\n".join(lines)


def _parse_json_object(text):
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise DiarizeError("The model did not return JSON. It said: " + (text.strip()[:200] or "(nothing)"))
    try:
        return json.loads(text[a:b + 1])
    except ValueError:
        raise DiarizeError("The model returned JSON that could not be read: " + text[a:a + 200])


def _video_title(video_id):
    info = store.get_video(video_id) or {}
    return os.path.splitext(os.path.basename(info.get("file_path", "")))[0] or "unknown"


def _clean_name(name):
    if isinstance(name, str) and name.strip().lower() not in ("", "null", "none", "unknown"):
        return name.strip()[:60]
    return None


# step 1
def extract_participants(video_id, force=False):
    """Who takes part in the conversation? Reads only the plain transcript + title (no speaker labels needed).
    Saved in participants.json and reused until the transcript changes. One LLM call."""
    import llm
    raw = pipeline.load_transcript(video_id)
    if raw is None:
        raise DiarizeError("The video has no transcript yet (process it first).")
    fp = _fingerprint(video_id, "transcript.json")
    cached = _read(video_id, "participants.json")
    if cached and not force and cached.get("transcript_fp") == fp:
        return cached

    plain = merge_turns(raw, [], gap_sec=0.8)  # no speakers known: just readable paragraphs
    messages = [
        {"role": "system", "content": (
            "You find the people who take part in a recorded conversation, from its transcript and video title. "
            "Use ONLY the text and the title: introductions, greetings, thanks and names spoken to or about a person. "
            "Give a full name when the text or title supports it. Do not guess names that are not supported. "
            "Do not decide who is host or guest. "
            "List ONLY people who themselves speak in this recording (host, guest, panelists). A person who is only "
            "mentioned, quoted or talked about (a friend, a relative, someone in a story) is NOT a participant: "
            "set takes_part to false for them or leave them out. "
            'Reply with JSON only: {"people":[{"name":"full name","takes_part":true,"evidence":"a short quote or the title"}]}')},
        {"role": "user", "content": f"Video title: {_video_title(video_id)}\n\n"
                                    f"Transcript excerpt (time, text):\n{_excerpt(plain, with_speaker=False)}"},
    ]
    text, model = llm.chat(messages, max_tokens=1500, temperature=0, timeout=90, reasoning_effort="low")
    people = []
    for p in _parse_json_object(text).get("people", []):
        name = _clean_name(p.get("name"))
        if name and p.get("takes_part") is not False:
            people.append({"name": name, "evidence": str(p.get("evidence") or "")[:300]})
    data = {"transcript_fp": fp, "model": model, "people": people}
    _write(video_id, "participants.json", data)
    return data


def start_participant_extraction(video_id):
    """Run step 1 in a background thread (a web request to the LLM, so it does not block). Errors are ignored:
    step 3 repeats it if the result is missing."""
    def _job():
        try:
            extract_participants(video_id)
        except Exception:
            pass
    threading.Thread(target=_job, daemon=True).start()


def _roles_from_facts(turns):
    """Host or guest from numbers, not from a guess. In a two-person conversation the host talks less and speaks
    in shorter turns. Only when both signals agree; otherwise 'unknown'. Three or more speakers are 'participant'
    (we cannot tell). (The number of questions was tried and dropped: a guest who is a speaking coach asks many
    rhetorical questions.)"""
    stats = {}
    for t in turns:
        st = stats.setdefault(t["speaker"], {"sec": 0.0, "words": 0, "turns": 0})
        st["sec"] += t["end"] - t["start"]
        st["words"] += len(t["text"].split())
        st["turns"] += 1
    labels = sorted(stats)
    if len(labels) != 2:
        return {label: "participant" for label in labels}
    a, b = labels
    host_by_talk = a if stats[a]["sec"] < stats[b]["sec"] else b
    host_by_turn_length = a if stats[a]["words"] / stats[a]["turns"] < stats[b]["words"] / stats[b]["turns"] else b
    if host_by_talk != host_by_turn_length:
        return {a: "unknown", b: "unknown"}
    guest = b if host_by_talk == a else a
    return {host_by_talk: "host", guest: "guest"}



# ---------- checking the model's evidence (a name is only used if the text really supports it) ----------
_ADDRESS_CUES = ("thank you", "thanks", "welcome", "hi", "hello", "hey", "dear", "joining us", "please welcome",
                 "with", "interviews", "interviewing", "talking to", "speaking with", "speaking to", "my guest",
                 "our guest", "guest today is", "today we have", "meet", "introducing", "joined by",
                 "\u0928\u092e\u0938\u094d\u0915\u093e\u0930", "\u0928\u092e\u0938\u094d\u0924\u0947",  # namaskar, namaste
                 "\u0938\u094d\u0935\u093e\u0917\u0924", "\u0927\u0928\u094d\u092f\u0935\u093e\u0926",  # welcome, thank you
                 "\u0906\u092d\u093e\u0930", "\u0938\u094b\u092c\u0924", "\u0938\u093e\u0925")  # thanks, with (Marathi), with (Hindi)
_SELF_CUES = ("i'm", "i am", "my name is", "this is", "you're watching", "you are watching", "it's me",
              "\u092e\u0940", "\u092e\u093e\u091d\u0947 \u0928\u093e\u0935", "\u092e\u093e\u091d\u0902 \u0928\u093e\u0935",  # Marathi: I / my name
              "\u092e\u0948\u0902", "\u092e\u0947\u0930\u093e \u0928\u093e\u092e")  # Hindi: I / my name


def _words(text):
    """Lower-case words. Splits on spaces and punctuation (not on \\w, which would cut Devanagari words at their vowel signs)."""
    return re.findall(r"[^\s.,;:!?()\[\]\"\u201c\u201d\u2018\u2019\u0964\u0965|/\\\u2014\u2013-]+",
                      (text or "").lower().replace("\u2019", "'"))


def _same_word(a, b):
    import difflib
    return a == b or (len(a) >= 4 and len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def _name_after_cue(words, name, cues, window=4):
    """True if a cue phrase is directly followed (within a few words) by the name (spelled a little differently is ok)."""
    tokens = [t for t in _words(name) if len(t) >= 3]
    for cue in cues:
        c = cue.split()
        for i in range(len(words) - len(c) + 1):
            if words[i:i + len(c)] == c and any(_same_word(w, t) for w in words[i + len(c): i + len(c) + window] for t in tokens):
                return True
    return False


def _name_before_cue(words, name, cues=("thank you", "thanks", "welcome", "\u0927\u0928\u094d\u092f\u0935\u093e\u0926", "\u0906\u092d\u093e\u0930"), window=2):
    """'Raj, thank you so much': the name comes just before the cue."""
    tokens = [t for t in _words(name) if len(t) >= 3]
    for cue in cues:
        c = cue.split()
        for i in range(len(words) - len(c) + 1):
            if words[i:i + len(c)] == c and any(_same_word(w, t) for w in words[max(0, i - window): i] for t in tokens):
                return True
    return False


def _addresses(words, name):
    """Does this text greet, thank, welcome or introduce `name`?"""
    return _name_after_cue(words, name, _ADDRESS_CUES) or _name_before_cue(words, name)


def _support(label, name, turns_words):
    """What the WHOLE transcript says about 'speaker <label> is <name>' (not just the model's quote):
      self      : how many of this speaker's turns say who they are ("I'm X", "you're watching X")
      other     : how many turns of other speakers greet / thank / welcome / introduce X
      against   : how many of this speaker's own turns greet / thank X (a person who thanks X is not X)
      elsewhere : how many turns of other speakers say "I'm X" (then X is that speaker, not this one)
    A turn that is itself an "I'm X" counts as an introduction, never as greeting X."""
    own = other = against = elsewhere = 0
    for lab, words in turns_words:
        intro = _name_after_cue(words, name, _SELF_CUES, window=1)  # "I'm X": the name comes right after (not "I'm teaching X")
        if lab == label:
            own += intro
            against += (not intro) and _addresses(words, name)
        else:
            elsewhere += intro
            other += (not intro) and _addresses(words, name)
    return own, other, against, elsewhere


def _check_match(label, entry, people_names, turns_words, title):
    """The model proposes (label -> name); the text decides. Returns (name, confidence, note)."""
    name = _clean_name(entry.get("name"))
    if not name:
        return None, "low", "no name"
    listed = next((p for p in people_names if set(_words(p)) & set(_words(name))
                   or _same_word(" ".join(_words(p)), " ".join(_words(name)))), None)
    if listed is None:
        return None, "low", f"'{name}' is not one of the participants"
    name = listed
    own, other, against, elsewhere = _support(label, name, turns_words)
    if elsewhere and not own:  # another speaker says "I'm <name>"
        return None, "low", f"another speaker introduces themself as {name}"
    if against > own + other:  # this speaker mostly greets or thanks the name: they are probably talking TO that person
        return None, "low", f"{label} greets or thanks {name} more often than others do, so is probably not {name}"
    if (own and other) or own + other >= 3:
        return name, "high", ""
    if own or other:
        return name, "medium", ""
    kind = str(entry.get("evidence_type") or "").lower()
    tokens = [t for t in _words(name) if len(t) >= 3]
    if kind == "title" and tokens and all(any(_same_word(w, t) for w in _words(title)) for t in tokens):
        return name, "medium", ""
    return None, "low", "nobody introduces, greets or thanks this person in the transcript"

# step 3
def match_names(video_id):
    """Decide which person is which speaker. Needs the people (step 1) and the speakers (step 2)."""
    import llm
    raw = pipeline.load_transcript(video_id)
    speakers = load_speakers(video_id)
    people = (_read(video_id, "participants.json") or {}).get("people")
    if raw is None or speakers is None:
        raise DiarizeError("Run speaker detection first (POST /api/videos/process).")
    turns = merge_turns(raw, speakers)
    labels = sorted({t["speaker"] for t in turns})
    if not people:  # nobody is named in the talk: no LLM needed, the speakers stay "Speaker N" but still get host/guest
        roles = _roles_from_facts(turns)
        _write(video_id, "speaker_names.json", {"fingerprint": _fingerprint(video_id), "model": None, "people": [],
               "speakers": {l: {"name": None, "role": roles.get(l, "unknown"), "confidence": "low",
                                "evidence": "no name is spoken in the recording"} for l in labels}})
        return load_names(video_id)

    messages = [
        {"role": "system", "content": (
            "You are given the people in a conversation and an excerpt where every line is tagged with a speaker "
            "label. The labels come from voice detection and are numbered arbitrarily. Decide which person each label "
            "is. Evidence: greetings and thanks (a person who says 'Thank you X' is talking TO X, so is NOT X); the host "
            "welcomes and introduces; the guest is introduced and talks about their own life and work. "
            "Someone who is only mentioned in a story is not a speaker. If you are not sure, use null. Do not guess. "
            "evidence_type must be one of: self_intro (the speaker says who they are), addressed (another speaker "
            "greets, thanks or welcomes them by name), title (only the video title says it), inferred (anything else). "
            "evidence must be a SHORT QUOTE copied word for word from the excerpt. "
            'Reply with JSON only: {"speakers":[{"label":"Speaker 1","name":"one of the given names or null",'
            '"confidence":"high|medium|low","evidence_type":"self_intro|addressed|title|inferred","evidence":"a short quote"}]}')},
        {"role": "user", "content": (
            f"Video title: {_video_title(video_id)}\nPeople: {json.dumps(people, ensure_ascii=False)}\n"
            f"Speaker labels: {', '.join(labels)}\n\nExcerpt (time, speaker, text):\n"
            f"{_excerpt(turns, first=14, last=8, cues=14, max_chars=320)}")},
    ]
    text, model = llm.chat(messages, max_tokens=1500, temperature=0, timeout=90, reasoning_effort="low")

    roles = _roles_from_facts(turns)
    turns_words = [(t["speaker"], _words(t["text"])) for t in turns]
    names = [p["name"] for p in people]
    title = _video_title(video_id)
    result = {}
    for s in _parse_json_object(text).get("speakers", []):
        label = s.get("label")
        if label not in labels:
            continue
        name, conf, note = _check_match(label, s, names, turns_words, title)
        evidence = str(s.get("evidence") or "")[:300]
        if note:  # the model's guess was not supported by the text: keep why, do not use the name
            evidence = f"rejected ({note}): {evidence}"[:300]
        result[label] = {"name": name, "role": roles.get(label, "unknown"), "confidence": conf, "evidence": evidence}
    used = {}
    for label, r in result.items():  # one person cannot be two speakers
        if r["name"]:
            used.setdefault(r["name"], []).append(label)
    for name, ls in used.items():
        if len(ls) > 1:
            for label in ls:
                result[label].update(name=None, confidence="low", evidence="rejected (same name given to two speakers): " + result[label]["evidence"])
    for label in labels:
        result.setdefault(label, {"name": None, "role": roles.get(label, "unknown"), "confidence": "low", "evidence": ""})
    _write(video_id, "speaker_names.json",
           {"fingerprint": _fingerprint(video_id), "model": model, "people": people, "speakers": result})
    return load_names(video_id)


def identify_names(video_id, refresh=False):
    """Steps 1 and 3 in a row (step 1 is skipped if its result is already saved).
    If step 1 fails (LLM unreachable ...) the host/guest roles are still saved, then the error is raised."""
    err = None
    try:
        extract_participants(video_id, force=refresh)
    except Exception as e:
        err = e
    data = match_names(video_id)
    if err and not (_read(video_id, "participants.json") or {}).get("people"):
        raise err
    return data


def set_names(video_id, mapping):
    """Set names by hand: {'Speaker 1': 'Vinh Giang', ...}. A manual name beats the LLM's guess."""
    speakers = load_speakers(video_id)
    if speakers is None:
        raise DiarizeError("Run speaker detection first (POST /api/videos/process).")
    labels = {t["speaker"] for t in speakers}
    current = _read(video_id, "speaker_names.json") or {"speakers": {}, "model": None}
    for label, name in mapping.items():
        if label not in labels:
            raise DiarizeError(f"Unknown speaker label '{label}'. Known: {', '.join(sorted(labels))}")
        name = (name or "").strip()[:60]
        old = current["speakers"].get(label, {})
        current["speakers"][label] = {"name": name or None, "role": old.get("role", "unknown"),
                                      "confidence": "manual", "evidence": "set by hand"}
    current["fingerprint"] = _fingerprint(video_id)
    _write(video_id, "speaker_names.json", current)
    return load_names(video_id)


if __name__ == "__main__":  # the separate process: python diarize.py <video_id> [num_speakers]
    _PID = os.getpid()
    diarize_video(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 and int(sys.argv[2]) > 0 else None)
