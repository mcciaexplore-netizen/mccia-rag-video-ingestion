"""Quick self-check for qdrant_store.py. Uses a temporary folder, so real data is untouched.
Run from the backend folder with the venv python:  check_store.py  (set STORE=faiss_store to test FAISS)
"""
import os
import random
import tempfile

os.environ["VECTOR_STORE_DIR"] = tempfile.mkdtemp()
import importlib  # noqa: E402
q = importlib.import_module(os.environ.get("STORE", "qdrant_store"))

random.seed(1)
vec = lambda: [random.random() for _ in range(q.EMBEDDING_DIM)]
target = vec()
results = []


def check(name, ok):
    results.append(ok)
    print(("PASS  " if ok else "FAIL  ") + name)


q.init_db()
q.init_db()
check("init_db twice is safe", True)

q.add_video("v1", "E:/a.mp4", "fp1")
q.add_video("v2", "E:/b.mp4", "fp2")
q.insert_chunks("v1", [
    {"start_sec": 0, "end_sec": 45, "text": "intro", "embedding": vec()},
    {"start_sec": 40, "end_sec": 90, "text": "budget approved", "embedding": target},
])
q.insert_chunks("v2", [{"start_sec": 0, "end_sec": 45, "text": "other video", "embedding": target}])

r = q.search_chunks("v1", target, 5)
check("search finds the closest chunk", r[0]["text"] == "budget approved" and r[0]["score"] > 0.99)
check("search stays inside one video", all(x["text"] != "other video" for x in r))
check("lookup by timestamp works", q.get_chunk_at("v1", 40)["text"] == "budget approved")
check("missing timestamp returns None", q.get_chunk_at("v1", 999) is None)

q.insert_chunks("v1", [{"start_sec": 40, "end_sec": 95, "text": "updated", "embedding": target}])
check("same timestamp overwrites (no duplicate)", len(q.search_chunks("v1", target, 10)) == 2 and q.get_chunk_at("v1", 40)["text"] == "updated")

check("fingerprint finds processed video", q.find_video_by_fingerprint("fp1") == "v1" and q.find_video_by_fingerprint("zzz") is None)
q.set_status("v1", "ready")
check("status update works", q.get_video("v1")["status"] == "ready")

try:
    q.insert_chunks("v1", [{"start_sec": 1, "end_sec": 2, "text": "x", "embedding": [0.1] * 5}])
    check("wrong vector size is rejected", False)
except ValueError:
    check("wrong vector size is rejected", True)

q.delete_video("v2")
check("delete removes a video's chunks", q.search_chunks("v2", target, 3) == [])

print("\nALL PASSED" if all(results) else "\nSOME CHECKS FAILED")
