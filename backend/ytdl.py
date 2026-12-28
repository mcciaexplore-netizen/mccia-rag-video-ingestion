"""Import a video from a YouTube link: download it here (yt-dlp), then hand the file to the same registration + processing path as an upload.

Safety rules (kept on purpose):
  * Only YouTube links are accepted (youtube.com, youtu.be). The link is reduced to its 11-character video id and rebuilt as
    https://www.youtube.com/watch?v=<id>, so nothing else the user typed (another host, a file path, extra options) ever reaches yt-dlp.
  * One video only: playlists are not followed. Live streams are refused. A length limit (YOUTUBE_MAX_MINUTES, default 360) and the
    upload size/disk limits of the app apply.
  * Quality is capped (YOUTUBE_MAX_HEIGHT, default 720 p): the words are what matters here, and a smaller file downloads and processes sooner.
  * At most MAX_PARALLEL downloads at a time; the same video cannot be downloaded twice at once by the same person.
  * Progress, speed and time left are reported while it downloads; it can be cancelled; an interrupted download continues from the part
    already on disk (yt-dlp resumes .part files).
Only use it for videos you are allowed to download.
"""
import glob
import logging
import os
import re
import shutil
import threading
import time
import urllib.parse
import uuid

log = logging.getLogger("ytdl")

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_MINUTES = int(os.getenv("YOUTUBE_MAX_MINUTES", "360"))   # 0 = no limit
MAX_HEIGHT = int(os.getenv("YOUTUBE_MAX_HEIGHT", "720"))
MAX_PARALLEL = 2
PART_KEEP_SEC = 3 * 24 * 3600
STATE_KEEP_SEC = 3600

_lock = threading.RLock()
_jobs = {}  # import id -> state
_slots = threading.BoundedSemaphore(MAX_PARALLEL)


class YtError(Exception):
    def __init__(self, message, status=400, code="youtube_error"):
        super().__init__(message)
        self.status, self.code = status, code


class _Cancelled(Exception):
    pass


# ---------------------------------------------------------------- the link
def video_id(url):
    """The 11-character id of the YouTube video in this link, or raise YtError."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 400 or any(c in raw for c in "\r\n\t "):
        raise YtError("Paste one YouTube link, for example https://www.youtube.com/watch?v=...", 400, "bad_link")
    if "://" not in raw:
        raw = "https://" + raw
    try:
        u = urllib.parse.urlparse(raw)
    except ValueError:
        raise YtError("That does not look like a link.", 400, "bad_link")
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or host not in HOSTS:
        raise YtError("Only YouTube links can be imported here (youtube.com or youtu.be).", 400, "not_youtube")
    parts = [p for p in u.path.split("/") if p]
    vid = None
    if host.endswith("youtu.be"):
        vid = parts[0] if parts else None
    elif parts and parts[0] == "watch":
        vid = (urllib.parse.parse_qs(u.query).get("v") or [None])[0]
    elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
        vid = parts[1]
    if not vid or not ID_RE.match(vid):
        if parts and parts[0] in ("playlist", "channel", "c", "user", "@") or (parts and parts[0].startswith("@")):
            raise YtError("That is a playlist or a channel. Paste the link of one video.", 400, "not_a_video")
        raise YtError("I could not find a video in that link. Paste the link of one YouTube video.", 400, "bad_link")
    return vid


def canonical(vid):
    return "https://www.youtube.com/watch?v=" + vid


# ---------------------------------------------------------------- explaining yt-dlp's errors
def explain(e):
    m = str(e)
    low = m.lower()
    if "private video" in low:
        return YtError("This video is private, so it cannot be imported.", 403, "private")
    if "members-only" in low or "members only" in low or "join this channel" in low:
        return YtError("This video is for channel members only, so it cannot be imported.", 403, "members_only")
    if "confirm your age" in low or "age-restricted" in low or "age restricted" in low:
        return YtError("This video is age-restricted, so it cannot be imported without signing in to YouTube.", 403, "age_restricted")
    if "not a bot" in low or "sign in to confirm" in low:
        return YtError("YouTube is asking this server to prove it is not a robot (this happens on some networks). Try again later, or download the video and upload the file.", 503, "bot_check")
    if "429" in low or "too many requests" in low:
        return YtError("YouTube is limiting requests from this server right now. Please try again in a few minutes.", 503, "rate_limited")
    if "unavailable" in low or "removed" in low or "does not exist" in low or "no longer available" in low:
        return YtError("This video is not available (removed, private, or blocked in this country).", 404, "unavailable")
    if "copyright" in low:
        return YtError("YouTube blocked this video for copyright reasons.", 403, "copyright")
    if "is live" in low or "live event" in low or "premiere" in low:
        return YtError("This is a live stream or a premiere that has not ended. Import it after it has finished.", 409, "live")
    if any(w in low for w in ("urlopen error", "timed out", "connection", "getaddrinfo", "network is unreachable")):
        return YtError("Could not reach YouTube from this server. Check the internet connection and try again.", 502, "network")
    if "ffmpeg" in low:
        return YtError("The video was downloaded in parts but could not be joined (ffmpeg problem on the server).", 500, "ffmpeg")
    return YtError("YouTube could not be read just now (" + re.sub(r"\s+", " ", re.sub(r"\x1b\[[0-9;]*m", "", m))[:140] + "). Please try again.", 502, "youtube_failed")


# ---------------------------------------------------------------- jobs
def _options(dest_dir, vid, hook=None, attempt=0):
    import pipeline
    h = f"[height<={MAX_HEIGHT}]"  # prefer H.264 + AAC (plays in every browser and player); fall back to whatever YouTube has
    opts = {"format": f"bv*{h}[vcodec^=avc1]+ba[ext=m4a]/bv*{h}+ba/b{h}/b", "merge_output_format": "mp4",
            "outtmpl": os.path.join(dest_dir, f"yt_{vid}.%(ext)s"), "noplaylist": True, "quiet": True, "no_warnings": True, "noprogress": True,
            "ffmpeg_location": pipeline.ffmpeg_exe(), "socket_timeout": 30, "retries": 5, "fragment_retries": 5, "continuedl": True,
            "concurrent_fragment_downloads": 4, "windowsfilenames": True, "overwrites": False, "ignoreconfig": True, "cachedir": False}
    if shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}  # lets yt-dlp solve YouTube's speed-check puzzle; without it some downloads end in HTTP 403
    if attempt >= 1:  # YouTube sometimes refuses the first kind of stream: retry as a different player, one piece at a time
        opts["extractor_args"] = {"youtube": {"player_client": ["android_vr"]}}
        opts["concurrent_fragment_downloads"] = 1
    if hook:
        opts["progress_hooks"] = [hook]
    return opts


def _clean_old(dest_dir):
    try:
        for f in glob.glob(os.path.join(dest_dir, "yt_*")):
            if time.time() - os.path.getmtime(f) > PART_KEEP_SEC:
                os.remove(f)
    except OSError:
        pass


def _forget_old():
    now = time.time()
    with _lock:
        for k in [k for k, s in _jobs.items() if s["state"] in ("done", "failed", "cancelled") and now - s["ended"] > STATE_KEEP_SEC]:
            _jobs.pop(k, None)


def start(owner, url, dest_dir, finish, check=None):
    """Begin importing one YouTube video. Returns (import_id, state). finish(path, name) -> dict is called with the downloaded file
    (the app registers it and queues its processing, exactly like an upload). check(info) may raise YtError (disk space, size limit)."""
    vid = video_id(url)
    _forget_old()
    with _lock:
        for iid, s in _jobs.items():  # the same video twice at once: just follow the one already running
            if s["owner"] == owner and s["vid"] == vid and s["state"] in ("queued", "starting", "downloading", "finishing"):
                return iid, s
        if sum(1 for s in _jobs.values() if s["state"] in ("queued", "starting", "downloading", "finishing")) >= MAX_PARALLEL * 3:
            raise YtError("Too many YouTube imports are waiting. Please try again in a few minutes.", 429, "busy")
        iid = uuid.uuid4().hex[:16]
        s = {"owner": owner, "vid": vid, "state": "queued", "name": "", "size": 0, "received": 0, "speed": 0, "eta": None, "error": "", "code": "",
             "result": None, "cancel": False, "started": time.time(), "ended": 0, "duration": 0}
        _jobs[iid] = s
    os.makedirs(dest_dir, exist_ok=True)
    _clean_old(dest_dir)
    threading.Thread(target=_run, args=(iid, vid, dest_dir, finish, check), name="youtube-" + iid, daemon=True).start()
    return iid, s


def _end(s, state, error="", code=""):
    s.update(state=state, error=error, code=code, ended=time.time(), speed=0, eta=None)


def _run(iid, vid, dest_dir, finish, check):
    s = _jobs[iid]
    import yt_dlp
    got_slot = False
    try:
        while not got_slot:  # wait for a free place, but give up on cancel
            if s["cancel"]:
                raise _Cancelled()
            got_slot = _slots.acquire(timeout=0.5)
        s["state"] = "starting"
        url = canonical(vid)
        with yt_dlp.YoutubeDL(_options(dest_dir, vid)) as y:  # 1) look at the video first: title, length, size, live?
            info = y.extract_info(url, download=False)
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
            raise YtError("This is a live stream or a premiere that has not ended. Import it after it has finished.", 409, "live")
        dur = int(info.get("duration") or 0)
        if MAX_MINUTES and dur > MAX_MINUTES * 60:
            raise YtError(f"This video is {dur // 60} minutes long. The limit is {MAX_MINUTES} minutes.", 413, "too_long")
        size = 0
        for f in info.get("requested_formats") or [info]:
            size += int(f.get("filesize") or f.get("filesize_approx") or 0)
        s.update(name=str(info.get("title") or "YouTube video")[:200], size=size, duration=dur)
        if check:
            check({"size": size, "name": s["name"]})
        if s["cancel"]:
            raise _Cancelled()

        done_bytes = {}  # 2) download (video and audio are two streams, joined at the end)

        def hook(d):
            if s["cancel"]:
                raise yt_dlp.utils.DownloadCancelled()
            if d.get("status") == "downloading":
                done_bytes[d.get("filename")] = int(d.get("downloaded_bytes") or 0)
                tot = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
                if not s["size"] and tot:
                    s["size"] = tot
                s["received"] = sum(done_bytes.values())
                s["speed"] = int(d.get("speed") or 0)
                s["eta"] = d.get("eta")
                s["state"] = "downloading"
            elif d.get("status") == "finished":
                done_bytes[d.get("filename")] = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
                s["received"] = sum(done_bytes.values())
        s["state"] = "downloading"
        out = None
        for attempt in range(3):
            try:
                with yt_dlp.YoutubeDL(_options(dest_dir, vid, hook, attempt)) as y:
                    out = y.extract_info(url, download=True)
                break
            except (_Cancelled, getattr(yt_dlp.utils, "DownloadCancelled", _Cancelled)):
                raise
            except Exception as e:  # noqa: BLE001
                if attempt < 2 and re.search(r"403|forbidden|unable to download video data", str(e), re.I) and not s.get("cancel"):
                    done_bytes.clear()
                    for f in glob.glob(os.path.join(dest_dir, f"yt_{vid}.*")):  # a half-finished piece can itself cause the 403 when resumed: start clean
                        try:
                            os.remove(f)
                        except OSError:
                            pass
                    time.sleep(1.5)
                    continue
                raise
        path = ((out.get("requested_downloads") or [{}])[0]).get("filepath")
        if not path or not os.path.isfile(path):
            cands = [p for p in glob.glob(os.path.join(dest_dir, f"yt_{vid}.*")) if not p.endswith((".part", ".ytdl"))]
            path = max(cands, key=os.path.getmtime) if cands else None
        if not path:
            raise YtError("The download finished but the file was not found on the server.", 500, "no_file")
        s["state"], s["received"] = "finishing", max(s["received"], s["size"])
        name = re.sub(r"\s+", " ", s["name"]).strip() + os.path.splitext(path)[1]
        s["result"] = finish(path, name)  # registers the video and queues its processing, like an upload
        _end(s, "done")
    except (_Cancelled, getattr(yt_dlp.utils, "DownloadCancelled", _Cancelled)):
        for f in glob.glob(os.path.join(dest_dir, f"yt_{vid}.*")):
            try:
                os.remove(f)
            except OSError:
                pass
        _end(s, "cancelled")
    except YtError as e:
        _end(s, "failed", str(e), e.code)
    except Exception as e:  # noqa: BLE001 - yt-dlp raises many kinds; every one becomes a readable message
        ex = explain(e)
        log.warning("youtube import %s failed: %s", vid, str(e)[:300])
        _end(s, "failed", str(ex), ex.code)
    finally:
        if got_slot:
            _slots.release()


def state(iid, owner):
    s = _jobs.get(iid)
    if not s or s["owner"] != owner:
        return None
    pct = int(100 * s["received"] / s["size"]) if s["size"] else 0
    if s["state"] in ("queued", "starting", "downloading") and pct >= 100:
        pct = 99  # the last bit (joining video and audio) is not counted
    return {"id": iid, "state": s["state"], "name": s["name"], "size": s["size"], "received": s["received"], "percent": 100 if s["state"] == "done" else min(pct, 100),
            "speed": s["speed"], "eta": s["eta"], "duration": s["duration"], "error": s["error"], "code": s["code"], "video": s["result"]}


def cancel(iid, owner):
    s = _jobs.get(iid)
    if not s or s["owner"] != owner:
        return False
    s["cancel"] = True
    return True
