"""Run the job worker as its own process:  python worker.py
Use it when the web server is started with RUN_WORKER=0. It picks up queued jobs, first putting back in the
queue any job whose worker died (they resume from their finished stages)."""
import os as _os

# numpy's math library reserves memory for every CPU thread it may use (about 450 MB per process on a 16-CPU PC, before any real work).
# Several Python processes run together (web server, workers, MCP servers), so the default is capped. Must be set before numpy loads.
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
import time

import jobs

if __name__ == "__main__":
    jobs.init()
    requeued, gave_up = jobs.recover()
    print(f"worker started; queued again: {requeued}; given up: {gave_up}", flush=True)
    jobs.worker.start_thread()
    while True:
        time.sleep(3600)
