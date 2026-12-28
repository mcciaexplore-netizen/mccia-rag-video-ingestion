"""Persistent job queue for video processing (SQLite, standard library only).

Why: processing a video takes minutes to hours. The request must return at once with a job_id, the work must
survive a server restart, and after a crash it must continue at the step that failed, not from the beginning.

How it works
  * enqueue() writes a job row (status queued). One job per video can be active at a time.
  * A worker claims the oldest queued job, marks it running with its process id and keeps a heartbeat.
  * pipeline.run_stages() runs the stages audio -> transcribe -> speakers -> names -> index. Every stage first
    checks whether its result file is already there and valid; if so it is skipped ("resume").
  * If the server or worker dies, the job stays "running" with a dead process id or an old heartbeat. The next
    worker start (or the periodic check) puts it back to queued, and it resumes from its checkpoints.
    After JOB_MAX_ATTEMPTS crashes the job is marked failed.
  * cancel() stops a job between stages. retry() queues a failed or cancelled job again (it resumes too).
The web server starts one worker thread; `python worker.py` runs the same worker as a separate process
(then start the web server with RUN_WORKER=0).
"""
import json
import os
import sqlite3
import threading
import time
import traceback
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("JOBS_DB", os.path.join(BASE_DIR, "jobs.db"))
LEASE_SEC = float(os.getenv("JOB_LEASE_SEC", "90"))  # heartbeat period reference; 10x this with no sign of life = dead
HEARTBEAT_SEC = 10.0
MAX_ATTEMPTS = int(os.getenv("JOB_MAX_ATTEMPTS", "3"))
STAGES = ("audio", "transcribe", "speakers", "names", "index", "summary")
ACTIVE = ("queued", "running")

_init_lock = threading.Lock()
_inited = False


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)  # autocommit; we use explicit transactions
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init():
    global _inited
    with _init_lock:
        if _inited and os.path.exists(DB_PATH):  # recreate the tables if the file was deleted while the server runs
            return
        c = _conn()
        c.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, video_id TEXT NOT NULL, status TEXT NOT NULL, stage TEXT, detail TEXT,
            params TEXT, stages TEXT, attempts INTEGER DEFAULT 0, error TEXT, owner_pid INTEGER,
            heartbeat REAL, created REAL, started REAL, finished REAL, cancel INTEGER DEFAULT 0)""")
        c.execute("CREATE INDEX IF NOT EXISTS jobs_video ON jobs(video_id, status)")
        c.close()
        _inited = True


def _row(r):
    if r is None:
        return None
    d = dict(r)
    d["params"] = json.loads(d["params"] or "{}")
    d["stages"] = json.loads(d["stages"] or "{}")
    d["cancel"] = bool(d["cancel"])
    return d


def _expand_redo(redo):
    """Redoing a stage also redoes everything after it (new names mean new chunks, and so on)."""
    out = set()
    for s in redo or []:
        if s in STAGES:
            out |= set(STAGES[STAGES.index(s):])
    return [s for s in STAGES if s in out]


# ---------- creating and reading jobs ----------
def enqueue(video_id, num_speakers=None, language=None, redo=None):
    """Returns (job, created). If the video already has a queued or running job, that job is returned and
    created is False."""
    init()
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM jobs WHERE video_id=? AND status IN ('queued','running') ORDER BY created LIMIT 1",
                      (video_id,)).fetchone()
        if r:
            c.execute("COMMIT")
            return _row(r), False
        jid = uuid.uuid4().hex[:12]
        params = {"num_speakers": num_speakers, "language": language, "redo": _expand_redo(redo)}
        c.execute("INSERT INTO jobs (id, video_id, status, stage, detail, params, stages, created) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (jid, video_id, "queued", None, "waiting in the queue", json.dumps(params), "{}", time.time()))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()
    return get(jid), True


def get(job_id):
    init()
    c = _conn()
    try:
        return _row(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    finally:
        c.close()


def active(video_id):
    """The queued or running job of a video, or None."""
    init()
    c = _conn()
    try:
        return _row(c.execute("SELECT * FROM jobs WHERE video_id=? AND status IN ('queued','running') "
                              "ORDER BY created LIMIT 1", (video_id,)).fetchone())
    finally:
        c.close()


def latest(video_id):
    init()
    c = _conn()
    try:
        return _row(c.execute("SELECT * FROM jobs WHERE video_id=? ORDER BY created DESC LIMIT 1", (video_id,)).fetchone())
    finally:
        c.close()


def list_jobs(video_id=None, status=None, limit=50):
    init()
    q, args = "SELECT * FROM jobs WHERE 1=1", []
    if video_id:
        q += " AND video_id=?"
        args.append(video_id)
    if status:
        q += " AND status=?"
        args.append(status)
    q += " ORDER BY created DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    c = _conn()
    try:
        return [_row(r) for r in c.execute(q, args).fetchall()]
    finally:
        c.close()


# ---------- changing jobs ----------
def _update(job_id, **fields):
    for k in ("params", "stages"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k])
    c = _conn()
    try:
        c.execute("UPDATE jobs SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?", [*fields.values(), job_id])
    finally:
        c.close()


def request_cancel(job_id):
    """Queued jobs are cancelled at once; a running job stops at the end of its current stage."""
    init()
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if r is None:
            c.execute("COMMIT")
            return None
        if r["status"] == "queued":
            c.execute("UPDATE jobs SET status='cancelled', finished=?, detail='cancelled before it started' WHERE id=?",
                      (time.time(), job_id))
        elif r["status"] == "running":
            c.execute("UPDATE jobs SET cancel=1, detail='cancelling at the end of the current stage' WHERE id=?", (job_id,))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()
    return get(job_id)


def retry(job_id):
    """Queue a failed or cancelled job again. It resumes from the stages that are already done."""
    init()
    j = get(job_id)
    if j is None:
        return None, "not found"
    if j["status"] not in ("failed", "cancelled"):
        return j, f"only failed or cancelled jobs can be retried (this one is {j['status']})"
    if active(j["video_id"]):
        return j, "this video already has an active job"
    _update(job_id, status="queued", error=None, cancel=0, attempts=0, finished=None, owner_pid=None,
            detail="queued again (resumes from the finished stages)")
    return get(job_id), None


def claim(pid=None):
    """Take the oldest queued job (atomic). Returns the job or None."""
    init()
    pid = pid or os.getpid()
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
        if r is None:
            c.execute("COMMIT")
            return None
        now = time.time()
        c.execute("UPDATE jobs SET status='running', owner_pid=?, heartbeat=?, started=COALESCE(started, ?), "
                  "attempts=attempts+1, detail='starting' WHERE id=?", (pid, now, now, r["id"]))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()
    return get(r["id"])


def recover():
    """Put jobs whose worker died back in the queue. A running job is dead when its worker process no longer exists
    (checked by process id), or when it has shown no sign of life for 10 lease periods (a reused process id).
    Returns (ids queued again, ids given up on)."""
    init()
    import diarize  # for _pid_alive (a check that never touches the process)
    requeued, gave_up = [], []
    now = time.time()
    for j in list_jobs(status="running", limit=200):
        pid = j["owner_pid"]
        alive = bool(pid) and diarize._pid_alive(pid)
        stale = (now - (j["heartbeat"] or 0)) > LEASE_SEC * 10
        if alive and not stale:
            continue
        if j["attempts"] >= MAX_ATTEMPTS:
            _update(j["id"], status="failed", finished=now, detail="failed",
                    error=f"gave up after {j['attempts']} attempts (the worker died each time, last at stage {j['stage']})")
            gave_up.append(j["id"])
        else:
            _update(j["id"], status="queued", owner_pid=None,
                    detail=f"worker died at stage {j['stage']}; queued again, resumes from the finished stages")
            requeued.append(j["id"])
    return requeued, gave_up


# ---------- the worker ----------
class Cancelled(Exception):
    pass


def run_job(job):
    """Run one claimed job to the end (blocking)."""
    import faiss_store as store
    import pipeline
    jid = job["id"]
    stop = threading.Event()

    def beat():
        while not stop.wait(HEARTBEAT_SEC):
            try:
                _update(jid, heartbeat=time.time())
            except Exception:
                pass
    threading.Thread(target=beat, daemon=True).start()

    stages = dict(job["stages"])
    params = dict(job["params"])

    def report(stage, state, detail=None):
        entry = stages.setdefault(stage, {})
        entry["state"] = state
        if detail:
            entry["detail"] = detail
        now = time.time()
        if state == "running":
            entry["started"] = now
        elif state in ("done", "skipped"):
            entry["finished"] = now
            if stage in params.get("redo", []):  # done: a later resume must not redo it
                params["redo"] = [s for s in params["redo"] if s != stage]
        _update(jid, stage=stage, stages=stages, params=params, heartbeat=now,
                detail=f"{stage}: {state}" + (f" ({detail})" if detail else ""))

    def cancelled():
        j = get(jid)
        return bool(j and j["cancel"])

    try:
        store.set_status(job["video_id"], "processing", "starting")
        try:  # the very first thing: the stored copy with clean sound starts now, in its own process, in parallel with every processing stage below
            import proxy
            _info = store.get_video(job["video_id"])
            if _info and _info.get("file_path"):
                proxy.ensure(job["video_id"], _info["file_path"], always=proxy.PROXY_ALL)
        except Exception:  # noqa: BLE001 - never let this fail a job
            traceback.print_exc()
        pipeline.run_stages(job["video_id"], params, report, cancelled)
        _update(jid, status="done", finished=time.time(), error=None, detail="done")
        try:  # a video the browser cannot play as it is gets a browser-safe copy (it starts at upload) and every section is cut out of it in advance
            import proxy
            import summarize
            vid = job["video_id"]
            info = store.get_video(vid)
            if info and info.get("file_path"):
                st = proxy.ensure(vid, info["file_path"], always=proxy.PROXY_ALL)  # normally already running since the upload
                if st["state"] != "not_needed":
                    spans = [(c["start_sec"], c["end_sec"]) for c in store.list_chunks(vid)]
                    summ = summarize.load(vid)
                    spans += [(x["start_sec"], x["end_sec"]) for x in (summ["sections"] if summ else [])]
                    proxy.save_sections(vid, spans)
                    proxy.precut_start(vid)
        except Exception:  # noqa: BLE001 - never let this fail a finished job
            traceback.print_exc()
    except pipeline.Cancelled:
        _update(jid, status="cancelled", finished=time.time(), detail="cancelled")
        pipeline.restore_status(job["video_id"], "cancelled", "the job was cancelled (start it again to resume)")
    except Exception as e:
        msg = str(e)[:400]
        stage = (get(jid) or {}).get("stage")
        stages.setdefault(stage or "?", {})["state"] = "failed"
        stages.setdefault(stage or "?", {})["error"] = msg
        _update(jid, status="failed", finished=time.time(), error=msg, stages=stages,
                detail=f"failed at {stage}: {msg}")
        pipeline.restore_status(job["video_id"], "failed", msg)
        traceback.print_exc()
    finally:
        stop.set()


class Worker:
    def __init__(self):
        self._stop = threading.Event()
        self._thread = None

    def loop(self, poll=2.0):
        init()
        last_check = 0.0
        while not self._stop.is_set():
            if time.time() - last_check > 30:
                try:
                    recover()
                except Exception:
                    traceback.print_exc()
                last_check = time.time()
            job = claim()
            if job is None:
                self._stop.wait(poll)
                continue
            run_job(job)

    def start_thread(self):
        if self._thread and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self.loop, name="job-worker", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self):
        self._stop.set()


worker = Worker()


def start_worker_thread():
    """Called by the web server: recover jobs from before a restart, then work in a background thread."""
    init()
    try:
        recover()
    except Exception:
        traceback.print_exc()
    return worker.start_thread()
