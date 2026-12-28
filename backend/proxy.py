"""A browser-safe copy ("proxy") of a whole video, made once in the background.

Why: browsers only play some formats. A recording in AV1, HEVC or an unusual container may not play at all, and converting
one section on the spot takes minutes. So the whole video is converted ONCE (H.264 + AAC, a key frame every second, the audio
made louder if the recording is quiet). After that any section is cut out of the proxy without re-encoding, in about a second.

A video that is already H.264 + AAC needs no proxy: the browser plays the original and jumps to any second at once.

The conversion runs as its own low-priority process, so the PC stays usable and it survives a restart of the web server:
    python proxy.py <video_id> <path to the video> [force]
Progress is kept in <WORK_DIR>/<video_id>/proxy.json:  {"state": "building" | "ready" | "error", "progress": 0..1, ...}
"""
import json
import os
import re
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
except ImportError:  # python-dotenv is part of the backend requirements; this only keeps the module importable without it
    pass
WORK_DIR = os.path.abspath(os.getenv("WORK_DIR") or os.path.join(BASE_DIR, "work"))
PROXY_HEIGHT = int(os.getenv("PROXY_HEIGHT", "480"))  # 480 keeps a lecture board readable and converts about 5x faster than real time
TARGET_MEAN_DB = -20.0  # speech that is comfortable on laptop speakers
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # Windows: never open a console window for ffmpeg
PROXY_ALL = os.getenv("PROXY_ALL", "1").strip().lower() not in ("0", "false", "no", "off")  # every upload gets the clean copy, in parallel with processing
STALE_SECONDS = 60  # a build that has not reported for this long is taken as dead


def ffmpeg_exe():
    p = os.getenv("FFMPEG_PATH")
    if p:
        return p
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


CLIP_DIR = os.path.join(WORK_DIR, "_clips")  # every section as its own small MP4


def clip_key(video_id, start, end):
    return re.sub(r"[^A-Za-z0-9._-]", "_", f"{video_id}_{int(start)}_{int(end)}_p{AUDIO_VERSION}")


def clip_path(video_id, start, end):
    return os.path.join(CLIP_DIR, clip_key(video_id, start, end) + ".mp4")


def _safe(video_id):
    return re.sub(r"[^A-Za-z0-9._-]", "_", video_id)


def folder(video_id):
    return os.path.join(WORK_DIR, _safe(video_id))


def proxy_path(video_id):
    return os.path.join(folder(video_id), "proxy.mp4")


def _state_path(video_id):
    return os.path.join(folder(video_id), "proxy.json")


# ---------- what the original is ----------
_PROBE = {}


def probe(path):
    """{"video": codec, "pix_fmt": ..., "audio": codec or None, "seconds": float} read with ffmpeg -i."""
    key = (path, os.path.getmtime(path))
    if key in _PROBE:
        return _PROBE[key]
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW)
    text = r.stderr
    v = re.search(r"Stream #\S+: Video: (\w+)[^\n]*?, (yuv\w+|[a-z]+\d*p?\w*)", text)
    a = re.search(r"Stream #\S+: Audio: (\w+)", text)
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    out = {"video": v.group(1) if v else None, "pix_fmt": v.group(2) if v else None, "audio": a.group(1) if a else None,
           "seconds": (int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else 0.0}
    _PROBE[key] = out
    return out


def browser_safe(path):
    """True if every browser plays the file as it is: H.264 (8 bit) video in an MP4/MOV container, with AAC or MP3 audio, or none."""
    try:
        if os.path.splitext(path)[1].lower() not in (".mp4", ".m4v", ".mov"):
            return False
        p = probe(path)
        return p["video"] == "h264" and (p["pix_fmt"] or "").startswith("yuv420p") and (p["audio"] in (None, "aac", "mp3"))
    except (OSError, subprocess.SubprocessError):
        return False


# ---------- state file ----------
def read_state(video_id):
    try:
        with open(_state_path(video_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_state(video_id, data):
    os.makedirs(folder(video_id), exist_ok=True)
    path = _state_path(video_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    for attempt in range(15):  # the web server may be reading the file at this moment (Windows refuses the swap then)
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))


def status(video_id):
    """{"state": none | building | ready | error, "progress": 0..1, "error": str}"""
    if os.path.isfile(proxy_path(video_id)):
        st = read_state(video_id) or {}
        if st.get("state") in ("ready", None):
            return {"state": "ready", "progress": 1.0}
    st = read_state(video_id)
    if not st:
        return {"state": "none", "progress": 0.0}
    if st.get("state") == "building":
        try:
            age = time.time() - os.path.getmtime(_state_path(video_id))
        except OSError:
            age = 0
        if age > STALE_SECONDS:  # the process died (PC restarted, or it was stopped)
            return {"state": "error", "progress": st.get("progress", 0.0), "error": "The conversion stopped. It will start again."}
    return {"state": st.get("state", "none"), "progress": float(st.get("progress", 0.0)), "error": st.get("error")}


def _errlog(video_id):
    """What the background process prints (if anything goes wrong) is kept next to the proxy, for diagnosis."""
    os.makedirs(folder(video_id), exist_ok=True)
    return open(os.path.join(folder(video_id), "proxy.log"), "w", encoding="utf-8")


AUDIO_ONLY_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma")


def ensure(video_id, path, force=False, always=False):
    """Start the conversion if the video needs one and none is running. Returns status(). Never blocks.
    A copy that exists or is being made is always used. A new one is made when the browser cannot play the original (or force), and for every upload when
    always is set (PROXY_ALL=1, the default for uploads): then every video has clean sound and every section is a ready-made clip."""
    if not os.path.isfile(path):
        return {"state": "error", "progress": 0.0, "error": "The original video file is not available."}
    if os.path.splitext(path)[1].lower() in AUDIO_ONLY_EXTS:  # a voice recording has no picture to convert
        return {"state": "not_needed", "progress": 1.0}
    st = status(video_id)
    if st["state"] in ("ready", "building"):
        return st
    if not (force or always or not browser_safe(path)):
        return {"state": "not_needed", "progress": 1.0}
    os.makedirs(folder(video_id), exist_ok=True)
    _write_state(video_id, {"state": "building", "progress": 0.0, "started": time.time()})
    flags = 0
    if os.name == "nt":  # its own process, not tied to the web server, and gentle with the CPU so the PC stays usable
        flags = 0x00000200 | 0x00004000 | 0x08000000  # NEW_PROCESS_GROUP | BELOW_NORMAL_PRIORITY | NO_WINDOW (a hidden console: its children open no windows)
    subprocess.Popen([sys.executable, os.path.abspath(__file__), video_id, path, "force" if force else ""], cwd=BASE_DIR,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=_errlog(video_id), creationflags=flags, close_fds=True)
    return {"state": "building", "progress": 0.0}


# ---------- the audio: background noise removed, speech made a comfortable level ----------
SAMPLE_RATE = 44100
BLOCK_SECONDS = 60
OVERLAP_SECONDS = 1.0
NOISE_REDUCTION = float(os.getenv("NOISE_REDUCTION", "0.9"))  # 0 = off, 1 = as much as possible; 0.9 takes 16-24 dB of steady noise out and leaves speech as it was
AUDIO_VERSION = 3  # part of every clip's name: clips cut from an older audio version are never used again


def _noise_sample(block):
    """A sample of the background noise: the quietest 50 ms frames of a block, joined (3 s at most). The pauses between words do not have to be
    long. Returns None when there is no clean noise to learn from (speech all the time): then nothing is removed, because a wrong
    sample would damage the voice instead of the noise."""
    import numpy as np
    f = int(0.05 * SAMPLE_RATE)
    n = block.size // f
    if n < 40:
        return None
    frames = block[:n * f].reshape(n, f)
    level = 10 * np.log10((frames ** 2).mean(axis=1) + 1e-12)
    quiet = np.argsort(level)[:max(30, min(60, n // 8))]  # about 1.5 - 3 s of the quietest frames
    if np.percentile(level, 90) - level[quiet].max() < 8.0:  # the quiet frames are not clearly quieter than the speech
        return None
    return np.concatenate([frames[i] for i in np.sort(quiet)])


def clean_audio(src_path, out_m4a, on_progress=None):
    """Decode the audio of src_path, remove steady background noise (hiss, hum, fans, room noise) block by block, then
    filter out rumble and bring speech to a comfortable level (EBU R128 loudness), and write AAC. Speech is mono: that is what speech needs.
    Returns False if the video has no audio. Never needs a GPU (noisereduce is plain NumPy/SciPy)."""
    import numpy as np
    try:
        import noisereduce as nr
    except ImportError:  # the package is optional at run time: ffmpeg's own FFT denoiser does the job instead
        nr = None
    seconds = probe(src_path)["seconds"] or 1.0
    dec = subprocess.Popen([ffmpeg_exe(), "-v", "error", "-i", src_path, "-vn", "-map", "0:a:0?", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    chain = "highpass=f=70," + ("" if nr else "afftdn=nr=18:nf=-45,") + "loudnorm=I=-18:TP=-1.5:LRA=11"  # (nr is None: ffmpeg's own denoiser)
    enc = subprocess.Popen([ffmpeg_exe(), "-v", "error", "-y", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "-", "-af", chain,
                            "-ar", "48000", "-c:a", "aac", "-b:a", "128k", out_m4a], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

    def read_block():
        data = dec.stdout.read(BLOCK_SECONDS * SAMPLE_RATE * 2)
        if len(data) % 2:
            data += dec.stdout.read(1)
        return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0 if data else np.zeros(0, np.float32)

    cur = read_block()
    if cur.size == 0:  # no audio stream
        dec.wait(); enc.stdin.close(); enc.wait()
        return False
    noise = _noise_sample(cur) if (nr and NOISE_REDUCTION > 0) else None
    ov = int(OVERLAP_SECONDS * SAMPLE_RATE)
    prev = np.zeros(0, np.float32)
    done = 0
    try:
        while cur.size:
            nxt = read_block()
            if noise is not None:
                left, right = prev[-ov:], nxt[:ov]
                seg = np.concatenate([left, cur, right])
                y = nr.reduce_noise(y=seg, sr=SAMPLE_RATE, y_noise=noise, stationary=True, prop_decrease=NOISE_REDUCTION, n_fft=1024)
                out = y[left.size:left.size + cur.size]
            else:
                out = cur
            enc.stdin.write((np.clip(out, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())
            done += cur.size
            if on_progress:
                on_progress(min(0.99, done / SAMPLE_RATE / seconds))
            prev, cur = cur, nxt
        enc.stdin.close()
        enc.wait()
        dec.wait()
    except Exception:
        for pr in (dec, enc):
            try:
                pr.kill()
            except OSError:
                pass
        raise
    if enc.returncode != 0 or not os.path.isfile(out_m4a):
        raise RuntimeError("the audio could not be cleaned")
    return True


def _mux(video_file, audio_file, out_file):
    """Video from one file, audio from another, nothing re-encoded."""
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-i", video_file] + (["-i", audio_file] if audio_file else []) + \
          ["-map", "0:v:0"] + (["-map", "1:a:0"] if audio_file else []) + ["-c", "copy", "-movflags", "+faststart", out_file]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600, creationflags=NO_WINDOW)
    if r.returncode != 0 or not os.path.isfile(out_file):
        raise RuntimeError("could not put the picture and the sound together")


def build(video_id, path):
    """Convert the whole video: the picture (H.264, 480p, a key frame every second) and, in parallel, the cleaned sound. Then put them together."""
    import threading
    out = proxy_path(video_id)
    tmp_v, tmp_a, tmp = out + ".video.mp4", out + ".audio.m4a", out + ".part.mp4"
    started = time.time()
    seconds = probe(path)["seconds"] or 1.0
    prog = {"v": 0.0, "a": 0.0}
    last = [0.0]

    def report(force=False):
        if force or time.time() - last[0] >= 2.0:
            last[0] = time.time()
            _write_state(video_id, {"state": "building", "stage": "picture and sound", "progress": round(0.92 * prog["v"] + 0.08 * prog["a"], 4), "started": started})

    audio = {"ok": False, "error": None}

    def do_audio():
        try:
            def cb(p):
                prog["a"] = p; report()
            audio["ok"] = clean_audio(path, tmp_a, cb)
        except Exception as e:  # noqa: BLE001
            audio["error"] = str(e)

    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-i", path, "-map", "0:v:0", "-an",
           "-vf", f"scale=-2:'min({PROXY_HEIGHT},ih)'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-pix_fmt", "yuv420p",
           "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", tmp_v]
    _write_state(video_id, {"state": "building", "stage": "picture and sound", "progress": 0.0, "started": started})
    t = threading.Thread(target=do_audio, daemon=True)
    t.start()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=NO_WINDOW)
        for line in proc.stdout:
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    prog["v"] = min(0.99, float(line.split("=")[1]) / 1e6 / seconds)
                except ValueError:
                    continue
                report()
        proc.wait()
        t.join()
        if proc.returncode != 0 or not os.path.isfile(tmp_v):
            raise RuntimeError("ffmpeg could not convert this video")
        if audio["error"]:
            raise RuntimeError(audio["error"])
        _write_state(video_id, {"state": "building", "stage": "putting it together", "progress": 0.99, "started": started})
        _mux(tmp_v, tmp_a if audio["ok"] else None, tmp)
        os.replace(tmp, out)
        _write_state(video_id, {"state": "ready", "progress": 1.0, "started": started, "finished": time.time(), "height": PROXY_HEIGHT,
                                "audio": "cleaned" if audio["ok"] else "none", "audio_version": AUDIO_VERSION})
    except Exception as e:  # noqa: BLE001 - written to the state file for the player
        _write_state(video_id, {"state": "error", "progress": 0.0, "error": str(e)[:200]})
    finally:
        for f in (tmp_v, tmp_a, tmp):
            try:
                os.remove(f)
            except OSError:
                pass


def refresh_audio(video_id, path):
    """Put freshly cleaned sound into an existing converted copy (its picture is kept as it is, nothing is re-encoded). Used for copies made before the
    noise removal existed. While it runs the copy counts as 'building', so nothing is cut from it half way."""
    out = proxy_path(video_id)
    tmp_a, tmp = out + ".audio.m4a", out + ".refresh.mp4"
    old = read_state(video_id) or {}
    _write_state(video_id, dict(old, state="building", stage="cleaning the sound", progress=0.0, started=time.time()))
    try:
        ok = clean_audio(path, tmp_a, lambda p: _write_state(video_id, dict(old, state="building", stage="cleaning the sound", progress=round(p * 0.95, 3), started=time.time())))
        _mux(out, tmp_a if ok else None, tmp)
        os.replace(tmp, out)
        _write_state(video_id, dict(old, state="ready", progress=1.0, finished=time.time(), audio="cleaned" if ok else "none", audio_version=AUDIO_VERSION))
    except Exception as e:  # noqa: BLE001
        _write_state(video_id, dict(old, state="ready", progress=1.0, error=None, refresh_error=str(e)[:200]))  # the old copy still works
    finally:
        for f in (tmp_a, tmp):
            try:
                os.remove(f)
            except OSError:
                pass


def cut(video_id, start, end, out_path):
    """Cut [start, end] seconds out of the proxy WITHOUT re-encoding (a key frame every second: at most about a second early). Takes about a second."""
    tmp = out_path + ".part.mp4"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-ss", f"{max(0.0, start):.2f}", "-i", proxy_path(video_id), "-t", f"{(end - start) + 1.0:.2f}",
           "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, creationflags=NO_WINDOW)
    if r.returncode != 0 or not os.path.isfile(tmp):
        raise RuntimeError("could not cut this section out of the converted video")
    os.replace(tmp, out_path)


# ---------- every section, cut in advance ----------
def _precut_state_path(video_id):
    return os.path.join(folder(video_id), "precut.json")


def precut_status(video_id):
    try:
        with open(_precut_state_path(video_id), encoding="utf-8") as f:
            st = json.load(f)
        if st.get("state") == "running" and time.time() - os.path.getmtime(_precut_state_path(video_id)) > 600:
            return {"state": "stale", "done": st.get("done", 0), "total": st.get("total", 0)}
        return st
    except (OSError, ValueError):
        return {"state": "none", "done": 0, "total": 0}


def _write_precut(video_id, data):
    path = _precut_state_path(video_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    for attempt in range(15):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))


def section_windows(sections):
    """(from, to) in whole seconds for each (start_sec, end_sec): exactly what the player asks for, so the clip is found by name."""
    import math
    seen, out = set(), []
    for a, b in sections:
        lo = max(0, int(math.floor(float(a))))
        hi = max(lo + 1, int(math.ceil(float(b))))
        hi = min(hi, lo + 20 * 60)
        if (lo, hi) not in seen:
            seen.add((lo, hi)); out.append((lo, hi))
    return out


def save_sections(video_id, sections):
    """Remember which sections of this video the player can ask for (every passage and every overview section)."""
    os.makedirs(folder(video_id), exist_ok=True)
    with open(os.path.join(folder(video_id), "sections.json"), "w", encoding="utf-8") as f:
        json.dump([[a, b] for a, b in section_windows(sections)], f)


def precut_start(video_id):
    """Start cutting every section out of the converted copy, in its own low-priority process. Waits for the copy if it is still being made."""
    if precut_status(video_id).get("state") == "running":
        return
    if not os.path.isfile(os.path.join(folder(video_id), "sections.json")):
        return
    _write_precut(video_id, {"state": "running", "done": 0, "total": 0})
    flags = 0
    if os.name == "nt":
        flags = 0x00000200 | 0x00004000 | 0x08000000
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "precut", video_id], cwd=BASE_DIR, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)


def precut_main(video_id):
    deadline = time.time() + 6 * 3600
    while time.time() < deadline:  # the copy of the whole video may still be converting: wait for it
        st = status(video_id)
        if st["state"] == "ready":
            break
        if st["state"] in ("none", "error"):
            _write_precut(video_id, {"state": "idle", "done": 0, "total": 0, "note": "no converted copy to cut from"})
            return
        _write_precut(video_id, {"state": "running", "done": 0, "total": 0, "waiting_for_copy": st.get("progress", 0.0)})
        time.sleep(10)
    try:
        with open(os.path.join(folder(video_id), "sections.json"), encoding="utf-8") as f:
            wins = [tuple(x) for x in json.load(f)]
    except (OSError, ValueError):
        wins = []
    done = 0
    for lo, hi in wins:
        out = clip_path(video_id, lo, hi)
        if not os.path.isfile(out):
            try:
                cut(video_id, lo, hi, out)
            except (RuntimeError, OSError, subprocess.SubprocessError):
                pass
        done += 1
        if done % 5 == 0 or done == len(wins):
            _write_precut(video_id, {"state": "running" if done < len(wins) else "done", "done": done, "total": len(wins)})
    _write_precut(video_id, {"state": "done", "done": done, "total": len(wins)})


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "precut":
        precut_main(sys.argv[2])
    elif len(sys.argv) >= 4 and sys.argv[1] == "refresh":
        refresh_audio(sys.argv[2], sys.argv[3])
    elif len(sys.argv) >= 3:
        build(sys.argv[1], sys.argv[2])
