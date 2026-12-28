"""One-off: copy every video and its chunks (text + vectors) from the FAISS files into Postgres + pgvector.
Safe to re-run (same video and timestamp overwrite).   Usage:  python migrate_faiss_to_pg.py"""
import json, os, sys
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
import faiss
import faiss_store as src
import pg_store as dst

dst.init_db()
videos = src.list_videos()
for vid, info in videos.items():
    fpath, jpath = src._paths(vid)
    dst.add_video(vid, info.get("file_path"), info.get("fingerprint"))
    dst.set_status(vid, info.get("status", "processing"), info.get("detail"))
    if not (os.path.exists(fpath) and os.path.exists(jpath)):
        print(f"{vid}: no chunks"); continue
    index = faiss.read_index(fpath)
    meta = json.load(open(jpath, encoding="utf-8"))
    vecs = index.reconstruct_n(0, index.ntotal)
    dst.replace_chunks(vid, [{**m, "embedding": vecs[i].tolist()} for i, m in enumerate(meta)])
    print(f"{vid}: {len(meta)} chunks copied")
print("in Postgres now:", {v: len(dst.list_chunks(v)) for v in dst.list_videos()})
