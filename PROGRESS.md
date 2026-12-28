# MCCIA Video RAG – Progress Notes (plain language)

> **Latest status: see the section "UPDATE 16-18 DEC 2026" at the END of this file (answer model is now Gemini, accounts, saved chats, MCP, Google Drive, Zoho Mail, interface fixes). The notes below are the history up to 15 Dec.**

Source: frontend copied from github.com/snahanku/Ask-Docs-AI (React + Vite). Backend (Python/Flask/FastAPI) is NOT built, as requested.
MCCIA colours (taken from mcciapune.com): navy #003a69, blue #006bb6, green #1fa855.

## Ph1 – Setup  (DONE)
- Cloned the repo and read all the frontend files.
- Found: React (JSX) + Vite + react-icons + axios. Features: upload button, chat bubbles, message box, auto-scroll, "upload first" check.
- Created a fresh `frontend` folder with the latest React (19.3.1) and Vite.

## Ph2 – MCCIA colours + WhatsApp look  (in progress)
- Made the WhatsApp-style screen: navy header (like WhatsApp's top bar), beige chat area, white/green bubbles, round send button.
- All words changed to MCCIA wording ("MCCIA Video Assistant", "Upload Video", "Ask MCCIA a question about your video...").
- Fonts/colours use MCCIA navy, blue and green. Page font is Candara (same as mcciapune.com).
## Ph2 DONE (later reset: WhatsApp look removed)

## Ph3 – Chat + upload behaviour (DONE)
- Kept the original button rules: Send ignores empty text; "Please upload a video first!" if no video; "+" picks a file; Upload button checks file type and shows "Uploaded"; chat auto-scrolls; errors appear as a reply bubble.
- Only change: file check now accepts video files (the original accepted PDF) because this is a Video RAG app.
- Backend not built: `src/services/api.js` has placeholders that return a "backend not connected" reply.

## Ph4 – Build check (DONE)
- `npm run build` and `npm run lint` run to check the app compiles.

## Ph5 – Back to the original React look (DONE)
- Removed the WhatsApp styling, the fixed-width layout and the "ai" logo.
- Restored the original repo's components, inline styles and colours: #f5f5f5 / #fafafa page, #DCF8C6 user bubble, #E5E4E2 reply bubble, #28a745 Send button, white top bar with black-outlined Upload button.
- Text colour is MCCIA navy (#003a69). The original repo's logo is replaced by the "MCCIA" name.
- Wording is MCCIA-style; the upload now accepts video files.

## Ph6 – Perplexity-style look + Anthropic-style fonts (DONE)
- New layout: big centred heading and one rounded question box on the first screen. After a question, the question shows as a large heading and the reply as plain text under "MCCIA ANSWER" (no chat bubbles).
- Fonts: Newsreader (serif, for headings) and Inter (sans, for body) are used. Anthropic's own fonts (Tiempos, Styrene) are paid, so these free fonts are the nearest look-alikes.
- Same button rules as before; Enter sends, Shift+Enter makes a new line.

## Ph7 – Flask backend (DONE)
- New `backend/` folder with `app.py` (Flask). Run: `backend\venv\Scripts\python app.py` → http://127.0.0.1:8000 (same port as the original repo; the Django app that used it was stopped).
- Pandas is used in ONE function only: `list_recent_downloads()` — it builds a DataFrame of the files in `data/`, sorts them by newest and lists them. Nothing else.
- Endpoints: GET /api/health, GET /api/downloads (the pandas list), POST /upload (saves the video), POST /ask (placeholder; real video search not built yet).
- The frontend is not connected to this backend yet.

## Ph8 – API docs page (DONE)
- Added a Swagger page (flasgger) at http://127.0.0.1:8000/api/docs/ (also reachable via /docs). Lists all four endpoints and lets you try them in the browser.

## Ph9 – Vector database code (DONE, now Qdrant)
- Created `backend/pgvector.py` — ALL database code is in this one file: connect, create tables (`videos`, `chunks`), cosine search (HNSW), insert chunks, exact lookup by timestamp.
- Uses the `pg8000` driver (pure Python) because Windows blocked the DLL that `psycopg` needs.
- The file name `pgvector.py` hides the pip package called `pgvector`, so the code never imports that package.
- NOT yet tested against a real database: PostgreSQL is not installed on this PC (Docker is available).
- Switched database plan from Docker to **Supabase** (hosted Postgres with pgvector). `pgvector.py` now reads `DATABASE_URL` from `backend/.env` (template: `backend/.env.example`) and uses SSL. `.env` is git-ignored so the password stays private.
- Final choice: **Qdrant, local mode** (FAISS and psycopg were blocked by Windows Smart App Control; Docker had a disk-full problem). All vector code is in `backend/qdrant_store.py`; data is saved in `backend/vector_store/`. No server, nothing leaves the PC.
- Tested: create store, insert chunks, cosine search filtered by video, exact lookup by timestamp, overwrite, reopen from disk, delete, wrong-size vector rejected.
- `pgvector.py` is kept but unused. To switch databases later, replace `qdrant_store.py` (same function names).
- MELD dataset deleted at the user's request to free disk space.

## Ph9b – FAISS vector store (DONE)
- Windows Smart App Control was turned off by the user, so FAISS now loads (faiss-cpu 1.16.1).
- Built `backend/faiss_store.py`: per video, a `.faiss` file (vectors, exact cosine search) + a `.json` file (text and start/end seconds for each vector), saved in `backend/vector_store/faiss/`.
- Same function names as `qdrant_store.py`, so either can be used. `check_store.py` passes 10/10 on both (`set STORE=faiss_store` to test FAISS).
- Nothing in the app uses either store yet.

## Test video downloaded (DONE)
- Folder `videos-folder/` created in the project root for downloaded videos.
- Downloaded one test video with yt-dlp: "Ursula Mariani interviews Lungelo KM" (1 h 03 min, 360p, ~134 MB). Its YouTube licence is Creative Commons Attribution (reuse allowed), channel "Engineer Your Life". A `.info.json` with its details sits beside it.
- Installed `yt-dlp` and `imageio-ffmpeg` (a private copy of ffmpeg) in `backend/venv`. These are tools only and are not in requirements.txt.

## Ph10 (test version) – Select the downloaded video (DONE)
- Two new Flask endpoints (also listed on /api/docs/):
  - `GET /api/videos` – lists the videos in `videos-folder`.
  - `POST /api/videos/select` – picks a video from `videos-folder` (give `filename`, or leave empty to use the first one). The video is used in place: nothing is uploaded or copied. It gets a `video_id` and a fingerprint, is saved in the FAISS store's video list with status "processing", and is not registered twice.
- Safety: only plain video file names inside `videos-folder` are accepted (paths like `..\app.py` are rejected); invalid JSON returns an error.
- Next: audio extraction (ffmpeg) for this video, then speech-to-text.
- `POST /api/videos/select` now shows a **Choose File** button in Swagger. Pick the downloaded video from `videos-folder`; only its name is used to find the same video in the folder (nothing is saved from the upload). You can still type a `filename`, leave both empty, or send JSON `{}`.

## Ph11–Ph13 – Process the video and store it in the vector database (DONE)
- New file `backend/pipeline.py` does the whole job in the background: ffmpeg cuts 1-hour windows and extracts audio → Whisper (`base.en`, local, CPU) writes the text with timestamps → text is cut into ~45 s chunks with ~10 s overlap → embeddings (`BAAI/bge-small-en-v1.5`, 384 numbers each, local) → saved in the FAISS store.
- New endpoints (on /api/docs/): `POST /api/videos/process`, `GET /api/videos/{video_id}/status`, `POST /api/videos/{video_id}/search`.
- Ran it on the downloaded interview (1 h 03 min): finished in ~15 minutes, **99 chunks stored**. Search works and returns timestamps.
- Files: transcript in `backend/work/<video_id>/transcript.json`; vectors in `backend/vector_store/faiss/`; models cached in `backend/models/` (~200 MB).
- Not done yet: the LLM answer in `/ask`, and connecting the frontend.
- New endpoint `GET /api/videos/{video_id}/transcript` returns the whole video text in time order (00:00:00 to the end), with no query and no top_k. `view=chunks` (default, the 99 stored passages) or `view=segments` (1,683 raw transcript lines); optional `from_sec` / `to_sec` to see only a time range.

## Second test video downloaded (DONE)
- Downloaded "Why People Ignore You: The Communication Mistakes You Need To Fix | Vinh Giang" (Raj Shamani channel, 2 h 22 min, 360p, ~366 MB) into `videos-folder/`. Standard YouTube licence (not Creative Commons) - private testing only.
- Not selected or processed yet. At the earlier speed (~4x real time) processing would take about 35 minutes.

## Endpoint clean-up (DONE)
- Audited all routes. Kept every route that is used now or needed later (health, downloads, videos list/select/process/status/search/transcript, ask, upload, and the Swagger docs routes).
- Removed two unwanted routes: `GET /docs` (a duplicate redirect to `/api/docs/`) and Flask's default `GET /static/<path>` (no static files exist).
- Fixed a crash in `GET /api/downloads` when the `data` folder is empty (it now returns an empty list).

## LLM answers with Groq (DONE and tested end to end)
- Model: **`openai/gpt-oss-20b`** (open-weights, on Groq). The first choice `llama-3.1-8b-instant` was no longer available on our key (404), so the model list was read from Groq and this one was chosen. Other models the key can use: `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`.
- It is a reasoning model: it thinks before answering and that uses tokens, so the token limits are generous (answers 1500, question rewrite 600, summaries 900). Too small a limit gives an empty answer.
- Tested: "What is the video all about?" on the podcast returned a correct answer with timestamps and 5 sources; a follow-up question was rewritten and answered using the chat memory.
- New file `backend/llm.py` sends the best-matching passages and the question to Groq and returns the answer. Settings (`GROQ_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`) live in `backend/.env`, so the provider can be changed later (vLLM, Ollama, another host) without code changes.
- `POST /ask` now does: question -> embedding -> search the video's chunks -> Groq -> answer plus the timestamped sources. If the video is not ready it returns 409; if there is no key it returns 503.
- A local model (Qwen3-4B) was downloaded to `D:\mccia-models\llm` but is **not used**: the prebuilt `llama-cpp-python` crashes on this CPU.
- Not tested yet: a real question answered by Groq end to end.

## Chat memory + context window (code DONE, tested offline)
- "KV memory" here means a **key-value chat memory**: key = `session_id`, value = the chat history. (The model's own KV cache is a server speed feature and cannot be built in the app.)
- New file `backend/memory.py`, one JSON file per session in `backend/memory/` (ignored by git).
- Context-window control: the last 4 question/answer pairs are kept word for word; older turns (or anything over ~6000 characters) are folded into a short running summary written by the LLM (falls back to a plain-text trace if the LLM is unavailable). Settings: `MEMORY_RECENT_TURNS`, `MEMORY_MAX_CHARS`.
- Follow-up questions ("what did he say about that?") are rewritten into stand-alone questions before searching the video. The reply shows both `question` and `searched_as`.
- `POST /ask` takes an optional `session_id` and always returns one; send it back to continue the chat. Changing the video starts a fresh memory. New endpoints: `GET /api/sessions/{session_id}` (view) and `DELETE /api/sessions/{session_id}` (forget).
- Tested: 10-point offline test with a fake LLM, plus the new routes on the running server. **Not tested yet with real Groq answers.** A follow-up question costs 2 Groq calls (rewrite + answer), plus one more when old turns are summarised, which matters for the free-tier rate limit.

## Podcast processing and GPU check
- The Vinh Giang podcast finished processing on the CPU: **221 chunks, status ready** (about 35 minutes for 2 h 22 min).
- GPU check: RTX 3050 Laptop (4 GB) is usable for Whisper, but the NVIDIA libraries cuBLAS 12 and cuDNN 9 are not installed yet. Plan: `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`, add a `WHISPER_DEVICE` setting, use `small.en` first. **Not started.**

## Speaker separation (diarization) - DONE and tested on the interview
- Result on the 1 h interview: **2 speakers, 460 turns**, finished in about 15 minutes. `view=turns` reads correctly (host and guest alternate; the first minutes are a teaser clip). Also run on the 2 h 22 min podcast (told it there are 2 speakers): finished, **2 speakers, 1,130 speaker segments, 228 merged turns**; Speaker 2 = the host (about 24 min of talking), Speaker 1 = the guest (about 115 min). It fit in the RAM available. The job's status now survives a server reload (its process id is saved in the status file).
- Update: `diarize.py` now uses **sherpa-onnx** (no pyannote, no token). It runs as a **separate process** (`python diarize.py <video_id>`), because the speaker model holds Python's lock and froze the whole web server when it ran inside a thread. A 4-minute test clip found both speakers; speed is about 1/4 of the video length on the CPU (1 h video about 15 min).
- New endpoints: `POST /api/videos/{id}/diarize` (optional `num_speakers`), `GET /api/videos/{id}/diarize/status`, and on `/transcript`: `view=turns` (who spoke what, one item per speaker turn) and `view=chunks&speakers=true` (each chunk's text split by speaker).
- Speaker names are only "Speaker 1", "Speaker 2" (numbered by first appearance); the model cannot know real names.
- Not yet used for search: the stored chunk text and the `/ask` answers do not contain speaker labels yet.
- (Older notes below, written before the switch, are kept for history.)

### Real names for the speakers (DONE, tested on both videos)
- Three steps: (1) the Groq model (`gpt-oss-20b`, low reasoning effort) reads the **plain transcript + video title** and lists who takes part; this starts at the same time as speaker detection. (2) Detection gives "Speaker 1/2". (3) When both exist, a small Groq call matches each person to a speaker. Step 3 runs by itself at the end of `POST /diarize`; `POST /api/videos/{id}/speakers/identify` redoes it (`?refresh=true` also redoes step 1).
- Names show in `view=turns` and `view=chunks&speakers=true` (the original label stays in `label`). `GET /api/videos/{id}/speakers` shows them; `PUT /api/videos/{id}/speakers` sets them by hand (manual beats the model).
- Names are tied to a fingerprint of `speakers.json`: if detection is run again they are marked `stale` and not applied until matched again. Saved in `work/<id>/participants.json` and `speaker_names.json`.
- Results: interview = Speaker 1 Lungelo K.M. (guest), Speaker 2 Ursula Mariani (host), correct. Podcast = Speaker 1 Vinh Giang, Speaker 2 Raj, names correct, **but the model labelled the roles the wrong way round (Vinh "host", Raj "guest")**; the role field is not trusted.
- Groq free tier allows only 8,000 tokens per minute for this model, so several calls close together get a 429 (wait a minute).

## Audio taken straight from the original video (DONE, replaces the half-size video)
- The half-size video feature was **removed** (`shrink.py`, its two endpoints, the automatic start in `/select`, and the generated `video_small.mp4` files). Reason: it made the pipeline wait minutes and passed 32 kb/s audio to the speaker detection.
- Now `pipeline.ensure_audio` makes ONE file per video, `work/<id>/audio_16k.wav` (no video, mono, 16 kHz, uncompressed), straight from the original with ffmpeg. Transcription and speaker detection both read it; if it already exists it is reused.
- Test on the 1-hour interview: the WAV was made in **6.1 seconds** (116 MB; about 0.6 GB for a 5-hour video). Second call reused it instantly.
- Transcription reads the WAV one 1-hour window at a time (memory stays low). Speaker detection still loads it whole.
- Not yet re-run end to end after this change (the backend was not started); old transcripts and speakers were made from the half-size copy and were not redone.

## P0 + P2: speaker names inside the stored chunks, turn-aware chunking (DONE, tested on both videos)
- New `backend/chunking.py`. Every chunk now follows speaker turns instead of a fixed 45-second window. Each line starts with a header, e.g. `[00:01:54 - 00:02:07] Raj (host): ...`. A chunk ends when the speaker changes. A long monologue (over 300 words, about 400 tokens) is cut into pieces that overlap by 40 words; overlap is used nowhere else.
- Very short turns (under 12 words, e.g. "right", a one-line question) are placed in front of the next chunk with their own header line, so a question stays with its answer. That means some chunks hold two speakers: **73% (interview) and 79% (podcast) of chunks have one speaker**. `CHUNK_MIN_WORDS=0` makes every chunk exactly one speaker (211 and 317 chunks, some as small as 7-8 words).
- Each stored chunk carries `speaker_name`, `speaker_role`, `speakers`, `start_sec`, `end_sec`, `turn_id` (and `lines`). `faiss_store` now keeps and returns these extra fields.
- Order changed: `/api/videos/process` now makes audio, starts speaker detection in its own process AND transcribes at the same time, waits for the speakers, matches the names, and only then builds, embeds and stores the chunks. Steps whose result file exists (audio, transcript, speakers) are reused, so `force=true` rebuilds the chunks without re-transcribing. New optional `num_speakers` on `/process`. Transcription now saves word timestamps (new videos only), so speaker changes are placed exactly; old transcripts spread words evenly inside each line.
- `/ask`: if the question names a speaker of that video (full, first or last name), only chunks where that person speaks are used (falls back to all chunks if none). The reply has `filtered_by_speaker` and every source has speaker fields. The system prompt now requires "who said it and when" for every claim, and the excerpts carry the name and role.
- Both videos were rebuilt from their existing transcript, speakers and names (interview 162 chunks, 34 s; podcast 259 chunks, 65 s; no re-transcribing).
- Tests: "Who is the guest in this video?" now answers **Vinh Giang** (before: Raj, wrong). "What did Raj say about lip movements?" used only chunks where Raj speaks and cited (Raj, host, 00:01:54-00:02:07). The answer still paraphrased a quote loosely, so answer quality needs a proper test set.
- Not done: word timestamps for the two existing videos (needs re-transcribing); the architecture picture is out of date (still shows the shrink step and the gap).

## Bilingual speech to text: English + Hindi/Marathi (code DONE, IndicConformer NOT yet tested with the real model)
- New `backend/asr.py` routes every stretch of speech to the right model: (1) the audio is cut at silences into pieces of at most 20 s; (2) a tiny multilingual Whisper only detects the language of each piece (it transcribes nothing); neighbouring pieces are averaged; (3) English pieces -> the English Whisper (word timestamps); Hindi/Marathi/other Indian pieces -> IndicConformer 600M (`backend/indic_asr.py`), told the language. The Indian language is chosen once per video from all pieces (or forced with `language` on `/process`).
- Guards: less than 20 s of Indian speech in a video = everything stays English; a piece needs a smoothed Indian probability of 0.6. `language.json` in `work/<id>/` shows what was found and where each piece went.
- If IndicConformer cannot be used (no token, load error, no memory) those pieces go to a multilingual Whisper (`small`, `ASR_FALLBACK_MODEL`), so the video still gets a transcript. `ASR_ROUTING=whisper` turns the routing off (old plain English way).
- Embeddings: a video with Indian-language speech is indexed with the multilingual `paraphrase-multilingual-MiniLM-L12-v2` (384 dims); English videos keep `bge-small-en`. The choice is saved per video (`work/<id>/index.json`) and `/ask` and `/search` use the same model for the question.
- Tested: real English audio (3 min, 529 words in 30 s, language detection cost about 5.5 s per 3 min, all pieces English); routing with Marathi pieces faked (language chosen, order kept, correct models); no-token path (falls back with a clear note); both existing videos still index and answer.
- NOT tested: the real IndicConformer. It is gated on Hugging Face and no `HF_TOKEN` is in `.env`. Its loading code (`AutoModel.from_pretrained(..., trust_remote_code=True)` and `model(wav, lang, "ctc")`) is written from memory of the model card and could need a small fix (it may also want `torchaudio`, which is not installed). No Hindi/Marathi audio has been tested either.
- To switch it on: accept the terms on the model page, put `HF_TOKEN=...` in `backend/.env` yourself, then process a Hindi/Marathi video.

## Name matching fix: a name is only used if the text supports it (DONE, tested)
- Problem found in the end-to-end test: on a 4-minute clip the guest was labelled "Nellie" with high confidence. Nellie was only mentioned in a story ("when you told Nellie and I the story"), not a speaker.
- Fix 1 (step 1, who is in the talk): the model must mark `takes_part`; people who are only mentioned are dropped.
- Fix 2 (step 3, which speaker is who): the model only PROPOSES a name. The code then checks the whole transcript: the name must be one of the participants; the speaker must introduce themself ("I'm X", "you're watching X") and/or another speaker must greet, thank, welcome or introduce that name ("Raj, thank you so much", "welcome X"); a speaker who mostly greets or thanks X is not X; one name cannot go to two speakers. Spelling differences are tolerated ("Lungello" = "Lungelo"). No support = no name (the speaker stays "Speaker N") and the reason is saved in `speaker_names.json`.
- Confidence: high = introduced AND addressed (or 3+ supporting turns), medium = one of them; only high/medium are applied.
- Results: the 4-minute clip now gives Ursula Mariani (host, medium) and leaves the guest as Speaker 1 instead of a wrong name. Both full videos are unchanged and correct: interview = Lungelo K.M. (guest) + Ursula Mariani (host), both high; podcast = Vinh Giang (guest) + Raj (host), both high.
- Limit: a guest who is never introduced or thanked by name stays unnamed. That is intended; use `PUT /api/videos/{id}/speakers` to set it by hand.

## English speech to text on Groq (DONE, tested end to end) - no GPU needed
- New `backend/groq_asr.py`. English pieces (found by the language routing) are joined into files of about 10 minutes (0.5 s of silence between pieces), compressed to FLAC and sent to Groq's hosted Whisper (`whisper-large-v3-turbo`, setting `GROQ_ASR_MODEL`). Word and segment times come back and are mapped to the real video time. On a rate limit (429) it waits as long as Groq says (up to `GROQ_ASR_MAX_WAIT_SEC`, default 2 h).
- Setting `ASR_ENGLISH=groq` (default) or `local` (English Whisper `base.en` on this machine). If there is no key, or Groq fails (outage, key rejected, limit), the local Whisper is used automatically for the rest of the video; the reason is saved in `work/<id>/language.json` (`english_engine`, `notes`).
- **The audio is sent to Groq.** Use `ASR_ENGLISH=local` for recordings that must stay private.
- Hindi/Marathi still go to IndicConformer (local, untested), unchanged. Language detection (tiny Whisper) still runs locally.
- Tests: 3-minute English clip: 519 words, 8-10 s in total including language detection (the local model took 30 s), better spelling than local (e.g. "episode takeover"); 50 of 51 segments have word times; times are ordered and inside the clip. Simulated Groq outage: switched to local with a clear note. Full chain on a 4-minute clip: 60 s from register to ready; names and speaker-filtered answer correct.
- Seen in the response headers: 100 requests per window, resetting in about an hour; no audio-seconds limit shown, so a very long video on the free tier may hit a hidden limit (handled by waiting, then the local fallback).

## IndicConformer tested on real Marathi; names made simpler; model moved off C: (DONE)
- Tested on a 4:40 Marathi news clip (TV9 Marathi): language detected as Marathi (all 23 pieces), IndicConformer transcribed it (461 words), clearly better than Groq's hosted Whisper on the same audio (which was garbled). About 2.4-2.9 s per 15 s piece on this CPU (about 6x real time), model load about 25 s once the files are on disk. Multilingual embeddings worked and an English question about the Marathi news was answered correctly with the right names and time range. Default decoder is now `rnnt` (`INDIC_DECODER=ctc` is a little faster).
- The 2.4 GB model files were only on C: (the model's own code ignores `cache_dir`), so I moved them to `D:\mccia-models\hf` and set `HF_HUB_CACHE` in `.env` (`pipeline.py` loads `.env` first). Checked it loads from D: with downloads switched off, then deleted the C: copy. (Earlier I wrongly said it was stored twice.)
- Simple naming rule: a speaker gets a name only if the text supports it: they say it themselves ("I'm X", "you're watching X", "my name is X"; Marathi "मी X", Hindi "मैं X / मेरा नाम X") or another speaker greets / thanks / welcomes / introduces them. Otherwise they stay "Speaker N", and when the host/guest role is known they are shown as "Speaker 2 (host)" (also when nobody is named in the whole recording; that case needs no LLM call). "I'm teaching Raj" no longer counts as an introduction; a name said by another speaker as "I'm X" cannot be given to a different speaker.
- Checked after the change: interview = Lungelo K.M. (guest) + Ursula Mariani (host); podcast = Vinh Giang (guest) + Raj (host); no-name recording = "Speaker 1 (guest)", "Speaker 2 (host)".
- Not tested: Hindi audio, and Marathi/Hindi self-introductions on real audio (only checked with sample sentences).

## Job queue and resume (DONE)
- Processing is now a saved job (`backend/jobs.db`, SQLite, no extra install). `POST /api/videos/process` returns a `job_id` (202); a second request while one is active gets 409. Follow it with `GET /api/jobs/<id>` (stage by stage: audio, transcribe, speakers, names, index), `GET /api/jobs`, `POST /api/jobs/<id>/cancel`, `POST /api/jobs/<id>/retry`. The status route also shows `job_id`, `job_status`, `stage`.
- A worker picks jobs up. By default it runs inside the web server; for hosting set `RUN_WORKER=0` and run `python worker.py` as a separate process.
- Resume: each step skips itself if its result is already on disk ("result already there"). The index step is only trusted if it matches the current transcript, speakers and names. If the worker dies, the job goes back in the queue (dead process, or no heartbeat for 15 min) and continues at the unfinished step; it gives up after 3 tries (`JOB_MAX_ATTEMPTS`).
- Tested: queued, running, done in 64 s; duplicate request refused; "force" rebuilds only the index; bad `redo` rejected. Crash test: killed the worker during the speakers step, started it again; it skipped audio and transcribe, finished speakers, names and index, and the job ended done (attempt 2). Test clip and data removed afterwards.
- Not tested: cancel and retry routes, the 3-tries give-up, the Flask debug reloader starting the worker.

## Endpoints removed (DONE)
- Removed `POST /api/videos/<id>/diarize`, `GET /api/videos/<id>/diarize/status` and `POST /api/videos/<id>/speakers/identify`. The job queue already does speaker detection and naming as steps of `POST /api/videos/process` (progress in `GET /api/jobs/<id>`). Calling them by hand changed speakers or names without rebuilding the index, so answers kept the old names. Nothing in the frontend used them. Earlier notes above that mention them describe the older design.
- Kept: `/upload` (the React Upload button will need it), `/api/downloads` (the one pandas function), `GET`/`PUT .../speakers` (read and hand-correct names), `search`, `status`.
- Endpoint test (62 checks through Flask's test client, with a 70 s clip and a real worker): 58 passed. Failed: (1) cancelling a queued job leaves the video status at "queued"; (2) `top_k="abc"` gives a 500 on `/ask` (and did on search); (3) after `force` the video answers 409 for the whole rebuild even though the old index is on disk. 

### Fixed afterwards (DONE, re-tested: 11 of 11 passed)
- A video that already has an index now keeps answering (`/ask`, `/transcript`) while it is rebuilt, and goes back to "ready" if the rebuild is cancelled or fails ("earlier version kept"). `force` no longer sets it to "queued". The old chunks are swapped for the new ones in one step (`replace_chunks`).
- Cancelling a queued job now resets the video status: "ready" if an earlier index exists, otherwise "cancelled" (no longer stuck on "queued").
- A bad `top_k` on `/ask` (text, list) now gives 400 instead of 500.
- Also removed `POST /api/videos/<id>/search`: `/ask` already returns the same ranked passages with timestamps (in `sources`), and search had no frontend use.
- 17 API routes remain: health, downloads, upload, videos, select, process, status, jobs (list, get, cancel, retry), transcript, speakers (get, put), ask, sessions (get, delete).

## Still left to implement in the backend (updated 15 Dec)
Working end to end today: audio from the original, language routing, English on Groq (local fallback), Marathi on IndicConformer (tested), speaker detection, rule-checked names with host/guest fallback, turn-aware chunks with name headers, English or multilingual embeddings, speaker-filtered answers with citations. Nothing needs a GPU.
Left:
1. **Hindi and mixed speech.** Hindi audio and Marathi mixed with English are untested. Names written by the LLM in Latin letters are not yet matched to a Devanagari transcript. English acronyms written in Devanagari (GST, MSME) need a replacement list.
2. **Word times** for IndicConformer pieces (spread evenly now) and for the two older videos (needs re-transcribing). A glossary / initial prompt for names (Groq's Whisper already accepts a prompt; not wired).
3. **Long recordings (2-5 hours).** Groq free-tier audio limits are unknown beyond the 100-requests-per-window header; IndicConformer takes about 10 minutes per hour of speech on this CPU; the longest video tested is 2 h 22 min (English).
4. **Many users.** Login and per-user access, a real database instead of FAISS files, Docker, deployment on CPU workers, a Groq paid tier or your own LLM server (free tier: 8,000 tokens per minute).
5. **Quality checks.** A retrieval test set (answer quality is unmeasured). Speaker detection is only reliable when `num_speakers` is given. The `/upload` route is unfinished.
6. **Housekeeping.** `requirements.txt` is incomplete; about 1.2 GB of unused NVIDIA libraries in the venv; unused Qdrant and pgvector modules; rotate the Groq key and the Hugging Face token.
Outside the backend: the React frontend is not connected to it. Optional later: an MCP wrapper over the API.

### Earlier notes (before the switch to sherpa-onnx)
- Goal: the transcript shows who spoke what, grouped as turns (`start`, `end`, `speaker`, `text`).
- Decision: no Hugging Face form or token. The pyannote.audio route was dropped because its models need an account and a form. Using **sherpa-onnx** instead (free, CPU, no torch needed).
- Done: `backend/diarize.py` written (own background job, saves `speakers.json` and `diarization.json` in `backend/work/<video_id>/`, and a merge function that gives each transcript line to the speaker who talks most during it). It still contains the **pyannote** model-loading code, which must be replaced with sherpa-onnx.
- Done: models downloaded into `backend/models/diarization/`:
  - `sherpa-onnx-pyannote-segmentation-3-0/` (finds where the speaker changes, ~7 MB)
  - `wespeaker_en_voxceleb_resnet34.onnx` (tells which voice is which, ~26 MB)
- Not done: install `sherpa-onnx`, switch `diarize.py` to it, add `POST /api/videos/{id}/diarize`, `GET /api/videos/{id}/diarize/status` and `view=turns` on `/transcript`, test on the interview video.

## Planned: native languages (Hindi, Marathi) - not started
- Needs a multilingual Whisper model (`small` or `medium`) instead of `base.en`, and a multilingual embedding model (for example `multilingual-e5-small`) so questions in those languages match.
- Videos already processed would have to be processed again. No paid API is required; Bhashini (free, government) is only an option if local accuracy is not enough.

## Frontend connected to the backend (DONE)
- **Backend changes first:** `/upload` is finished: the file goes into `videos-folder` (never overwrites; a repeat of the same video keeps one copy), is registered, and returns `video_id` so `process` can follow (size limit `MAX_UPLOAD_MB`, default 4096; non-video files get 400). CORS is now explicit: `CORS_ORIGINS` (comma list or `*`; default = the React dev/preview server on this computer, any port), methods GET/POST/PUT/DELETE/OPTIONS, headers Content-Type/Authorization. Errors (404, 405, 413, 500) now come back as JSON. Checked with real preflight requests: allowed origin gets the headers (also on error responses), a foreign origin gets none.
- **Frontend:** `services/api.js` has one function for each of the 17 endpoints (`VITE_API_URL`, default `http://127.0.0.1:8000`). Screens: header (server light from `/api/health`, Library = `GET /api/videos` + `select`, Upload Video = `/upload`), process panel (number of speakers, language, Process / Rebuild / Cancel / Retry / Resume, five-step progress from the job), chat (`/ask` with a saved session per video, "Show N sources" with time, speaker, score; "New chat" = delete session; the chat comes back after a page reload), and a Details panel with Transcript (turns / passages / raw lines), Speakers (edit names, save) and Jobs (list, cancel, retry, recent downloads).
- **Tested one endpoint after another:** every API function through the API layer against the live server (32 checks, all passed), then in a real Chrome browser from the dev server on port 5173: server light, library, select, ask with sources, transcript, speakers edit (PUT), jobs, reload restoring the chat, new chat (DELETE), and an upload with progress to "ready". No console errors. Test videos and data were removed afterwards.
- Run it: backend `cd backend; .\venv\Scripts\python.exe app.py`, frontend `cd frontend; npm run dev`.
- Not covered: login, a "no GPU" hosting setup, production CORS value for the hosted site (set `CORS_ORIGINS`), the language list in the UI is fixed (hi, mr, bn, gu, kn, ml, pa, ta, te, ur).

## Whole-video questions and the Instruction sheet (DONE)
- **Why:** a normal question only reads about 5 matching passages, so "what is this about?" or "his perspective over the 2 hour talk" was answered from a few random lines.
- **Overview (new last step of the job, `summary`, in `summarize.py`):** the whole video is read once in sections of about 1400 words; each section gets a short summary, then one overview is written from them. Saved in `work/<id>/summary.json`. Finished sections are kept, so an interrupted run continues. A failure here is only a warning: the video is already searchable. Made for the Vinh Giang video (23 sections, about 7 minutes). The Ursula/Lungelo video has no overview yet (run `process` with `redo: ["summary"]`). New endpoint: `GET /api/videos/<id>/summary`. The Details panel has an Overview tab.
- **/ask:** the overview is always added to the prompt; for whole-video questions (summary, main points, "what is this", perspective, "2 hr", very short questions) the section summaries are added too. The reply says `whole_video` and `mode` (analysis or factual).
- **Instruction sheet:** `backend/prompts/Instruction_prompt.md` (replaces A_instruction.txt). Points of instruction for the model: how to tell an analysis or summary from a fact question, in-depth points-first answers in the Perplexity style (opening line, 2-5 titled sections with 3-6 descriptive bullets, "Overall:" line), short answers for facts, plain text, no timestamps, speaker rules, not-found line. Settings at the top of the sheet (`@temperature_analysis = 0.6`, `@temperature_factual = 0.2`, `@max_tokens_analysis`, `@max_tokens_factual`) set the temperature and length per type of question. Edit and save; no restart. Version log at the bottom of the sheet.
- **Screen:** answers are shown with titles and bullets (lines ending with ":" become headings, "- " lines become bullets).
- Tested: the 2 hour question gives a 396-word points answer covering the whole talk; a fact question ("when does Raj mention Taekwondo") gives a short answer.
- Not done: more types of question detection than keyword rules; overview for videos made before today must be generated once each.

## Big uploads (22 GB) and the D: drive (DONE)
- Cause of the failure: the upload limit was 4 GB, and C: had only 13 GB free (a 22 GB file cannot be stored there; a multipart upload also copies the file to a temp folder first).
- Fix: uploads now go to `VIDEOS_DIR` (set in `backend/.env` to `D:\mccia-videos`; 178 GB free). The old `videos-folder` is still listed in the Library, so earlier videos keep working. The browser sends the raw file as the request body (streamed from disk, with a % progress shown in the header and in the input), and the server writes it to disk in 8 MB pieces: no memory use, no temp copy. Limit is now 100 GB (`MAX_UPLOAD_MB`, 0 = none). Before saving, the server checks free space (file size + 2 GB) and answers 507 with a clear message otherwise; a cut-off upload is detected and removed.
- Tested: a 1.5 GB file uploaded in 7 seconds straight into `D:\mccia-videos` (about 22 GB in 2 minutes on this computer), plus the 413 / 400 / not-a-video checks. A real 22 GB file was not tried (it would also need a few hours of processing).
- The running backend must be restarted after changing `.env`.


---
# UPDATE 16-18 DEC 2026 - everything built after the notes above (plain language)
Read this part for the CURRENT state. Where it disagrees with the notes above, this part wins (for example the answer model is now Gemini, not Groq; chats now live on the server and in an account).

## At a glance - how the whole app works today
1. A person signs in (optional), uploads a video or audio file, or imports it from Google Drive with `/drive`.
2. The server makes one 16 kHz audio file with ffmpeg, then a background job runs these steps: audio -> transcribe -> speakers -> names -> index -> overview. Each step saves its result and is skipped if it is already done, so a crash resumes where it stopped.
3. Speech to text: English on Groq Whisper, Hindi/Marathi on the local IndicConformer. Speaker detection and naming are local (sherpa-onnx). The text is cut into speaker-aware chunks and stored in the FAISS vector store.
4. A question goes to `/ask`: the server finds the matching passages (meaning search + keyword search + time windows like "first 10 minutes"), and Gemini writes the answer with timestamps and speaker names. Whole-video questions use the overview; "list all ..." questions read every passage in batches.
5. Chats, accounts and Drive/Mail connections are saved in a Neon Postgres database, so they survive restarts.
6. Our own read-only MCP server exposes the videos (and Drive / Mail reading) to AI tools such as Claude Code.

## 16 Dec - Answer model moved from Groq to Gemini (DONE)
- Only the ANSWER model changed: free Gemini API through its OpenAI-compatible address, model `gemini-3.5-flash-lite`, with a fallback chain (`LLM_FALLBACK_MODELS`) and retries on busy/overloaded replies. Settings only: `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` in `backend/.env`.
- Speech to text still uses Groq (`groq_asr.py`); moving it to Gemini was asked about but is NOT done.
- Rough cost on the paid tier: about Rs 0.13-0.20 per question.

## Phase 0-1 - Measuring and better retrieval (DONE)
- `retrieval.py`: understands time windows ("first 10 mins"), keyword search (BM25) and fuses it with meaning search. If nothing is found it retries wider before saying "not found". The reply carries a `retrieval` trace.
- Root cause of the old "I could not find this in the video": meaning-only search cannot answer time questions. That is fixed by the time-window route.

## Phase 2 - Saved chats on the server (DONE)
- Chats are ChatGPT-style: a sidebar of past conversations that reopen in full, several chats can run at the same time, each with its own AI memory.
- `db.py` (SQLite locally, Postgres through `DATABASE_URL`), `chats.py`, `/api/conversations` endpoints. The live database is a Neon Postgres (US East); old browser chats were migrated once.
- Test safety rule: tests never touch the real database (`MCCIA_TESTING=1`).

## Phase 3 - Scale (DONE)
- LLM gateway: at most 4 questions at once, otherwise a clean "busy" reply; `GET /api/llm/status`.
- Streaming answers (`/ask/stream`): words appear live.
- Separate worker process (`RUN_WORKER=0` + `python worker.py`) for hosting.
- Optional Postgres vector store (`VECTOR_STORE=pg`); FAISS stays the default because the database is far away (each call about 0.7 s) until the backend runs near it.

## Phase 4 - Our MCP server (DONE)
- `mcp_tools.py` + `mcp_server.py`: read-only tools `list_videos`, `search_video`, `get_transcript`, `get_summary`, `get_speakers`, `job_status`. Nothing writes. Runs over stdio or `--http` on 127.0.0.1:8765. `.mcp.json` connects Claude Code to it.

## Phase 5 - Tool-calling answers (DONE, off by default)
- `agent.py`: the model may call those tools itself (up to 4 rounds, locked to the chat's video). Switch: `TOOL_ANSWERS=1` or the "Video tools" connector. Falls back to the normal answer on any failure.

## Login (DONE)
- Self-built email + password (`auth.py`): scrypt hashes, hashed random tokens, 30-day sessions, lock after 5 wrong tries, signup/login/logout. Guest chats move into the account at first sign-in. `.env` switches: `REQUIRE_LOGIN`, `ALLOW_SIGNUP`, `SIGNUP_DOMAINS`.
- Limits: no "forgot password" (no e-mail sending), videos are shared by all accounts (only chats are private), needs HTTPS in production.

## Answer style and whole-video lists (DONE)
- `prompts/Instruction_prompt.md` rewritten (v2): detailed, research-style answers; complete counted lists; speaker named once per section; plain text.
- `listing.py`: "list all numbers..." reads every passage in batches and merges the items in code. On a long video: 84 of 90 distinct numbers found (before: 5).

## PC hang fix (DONE)
- The app once froze the PC: too many threads at normal priority. `resources.py` caps threads to half the CPUs and runs workers at below-normal priority. Flask now starts without the debug reloader.
- Later found a second cause: numpy's math library reserved about 450 MB of memory per process. All entry points now default `OPENBLAS_NUM_THREADS=2` (backend memory about 2.5 GB -> about 250 MB).

## Connectors menu (DONE)
- The puzzle button in the chat box lists connectors with switches (`GET /api/connectors`): Video tools, Google Drive, Zoho Mail. Video tools ON = tool-calling answers. The Drive and Mail switches open their windows. The list scrolls inside itself.

## Google Drive connector (DONE and tested; real import still to be tried by the user)
- Type `/drive` in the chat box. Steps: sign in -> connect to Google (OAuth, read-only scope) -> a small "mini-drive" window opens -> pick an audio/video file -> **Import** downloads it on the server in 8 MB pieces (resumable), registers it (duplicates are detected) and starts processing by itself -> timestamp sections are cut from the finished transcript.
- **Roots ("allowed places")**: the user chooses which Drive folders the app may see. Everything is checked on the server by walking the file's parent folders; a file outside the roots is refused (`outside_roots`), no roots = nothing is visible (`no_roots`).
- Google's own file window (Picker) is available when a `GOOGLE_API_KEY` is set; the server still enforces the roots.
- Security: the Google secret stays in `backend/.env`; each user's refresh token is stored encrypted (key `DRIVE_TOKEN_KEY`); the sign-in `state` is signed and expires.
- Speed work (the database is remote): short in-memory memos, one `/api/drive/overview` call to open the window, one folder per `/api/drive/browse` call, window opens from the last view and refreshes quietly, folders load ahead when hovered, a "Try again" button when the server cannot be reached.
- Google Cloud was set up by the user: project, Drive API, consent screen (Testing, test user added), OAuth web client, restricted API key. Keys are in `.env`.
- MCP: `drive_status`, `drive_list_videos`, `drive_file_info` (read-only; the account comes from `MCP_DRIVE_OWNER`, never from the caller).
- Tests: Drive 35 tests plus a virtual end-to-end run (11 steps: connect, roots, browse, import, queue, process, sections) against a fake Google with a real ffmpeg video. The real data folders were checked identical before and after.
- Production notes: redirect addresses and `FRONTEND_URL` must become the real site; Google needs app verification before more than test users can sign in; keep the encryption key backed up.

## Zoho Mail connector (code DONE and tested with a fake Zoho; ON HOLD, never run against real Zoho)
- Type `/mail`: a mail window opens above the chat box (folders, search, read, reply, write). Sending is always two steps: Review (shows exactly what will go out) then Send now.
- `zmail.py`, routes `/api/mail/*`: Zoho sign-in with encrypted tokens; read access to accounts, folders and messages plus permission to send. Mail text is converted to plain text on the server. A confirmation is tied to the account and the exact text, works once, expires in 10 minutes; at most 10 mails an hour; only Zoho's own servers are ever called; invalid addresses (including `bcc:` tricks) are refused.
- MCP: read-only `mail_status`, `mail_list_folders`, `mail_search`, `mail_read` (account from `MCP_MAIL_OWNER`). There is deliberately NO send tool.
- Tests: 19 mail tests + 4 MCP mail tests. Not checked against real Zoho: the mail address per data centre, whether Zoho returns `state`, and the reply shape after sending.
- Status: **on hold at the user's request.** The code stays inactive without `ZOHO_CLIENT_ID` / `ZOHO_CLIENT_SECRET`; the card in the menu just says "not set up".

## Interface fixes (DONE, 18 Dec)
- The video picker and Connectors menu stopped opening after the mail window was added (a second child made the "a window is open" check always true). Fixed.
- The top bar was removed; its buttons now float over the page.
- On the welcome screen the pop-ups open downward (the box is mid-page); in a running chat they open upward.

## Found but NOT fixed yet
- `voice_test.ogg` was transcribed in the wrong language (auto-detect chose Gujarati for what is probably Hindi/Marathi), so the chat cannot answer about it. Needs the spoken language, then a re-run with `language` set.
- Parts of the audio can be missing in the transcript. Likely cause: the silence detector (threshold 0.5, minimum piece 0.4 s) and Groq's "no speech" filter. A more sensitive setting was proposed, not applied.
- Language router sometimes labels accented English as another language; Hindi and mixed Hindi/English speech are untested.
- Open from earlier: videos and uploads are shared by all accounts; the job queue is still SQLite (several servers cannot share it); no "forgot password".

## Waiting on the user
- Rotate the Google client secret and API key (they were pasted in chat); delete `Downloads\mccia-video-rag.json`; back up `DRIVE_TOKEN_KEY`.
- Try one real small Drive import.
- Zoho: create the app and add the keys when the hold is lifted.
- Free memory: close stale MCP server processes started by other sessions; a duplicate Vite dev server runs on port 5174.

## How to run and test
- Backend: `cd backend; .\venv\Scripts\python.exe app.py` (http://localhost:8000, Swagger at `/api/docs/`). Frontend: `cd frontend; npm run dev` (http://localhost:5173).
- Run targeted tests only, never the whole suite at once on this PC, for example: `python -X utf8 -W ignore -m unittest tests.test_gdrive tests.test_zmail tests.test_mcp tests.test_mcp_drive tests.test_mcp_mail`.

## 28 Dec 2026 - Google Drive hardened for production (DONE, tested)
Why: the saved Google connection had ended ("Google Drive access was removed"). In Google's Testing mode a refresh token expires after 7 days; in production it can still end (user removes the app, 6 months unused, admin policy). The app now treats "reconnect" as a normal state.
- **Reconnect flow:** the /drive window shows "Connect again" (goes straight to Google and reopens by itself). The allowed places (Roots) are kept. New error code `reconnect_needed`.
- **Honest errors:** only Google's `invalid_grant` means "connection ended". A network error or Google 5xx/429 is retried (2 retries, waits 1 s then 2 s) and then reported as "try again", without touching the saved connection. A wrong server secret (`invalid_client`) shows "not available (server setting)" and does NOT blame the user or delete anything. A token that cannot be decrypted (key changed) asks to reconnect.
- **Imports survive:** if access ends mid-download the import is "paused", the downloaded part is kept (same file name each time), and Import/"Continue" after reconnecting downloads only the missing rest. The same file cannot be imported twice at once; a leftover part from a different version of the file starts clean; unused parts older than 3 days are deleted.
- **Key rotation:** `DRIVE_TOKEN_KEY_OLD` lets old tokens be read while the new key is used; `gdrive.reencrypt_all()` re-saves everything with the new key, so changing the key no longer forces everyone to reconnect.
- **Production checks:** with `APP_ENV=production` the server prints `[config warning]` lines for: redirect/frontend addresses not https, `DRIVE_TOKEN_KEY` missing or short, no Google API key, Google keys missing. `APP_HOST` / `APP_PORT` settings added. `backend/.env.production.example` lists every setting for a hosted site.
- **Tests:** 12 new tests (55 in the Drive/MCP set pass; the 11-step end-to-end run passes). Run the end-to-end file on its own, not in the same process as the others.
- **Still the owner's job (Google side):** set the consent screen to Internal (if all users are in the mcciapune.com Workspace) or publish it and complete Google's verification; add the real https redirect address and website restrictions; rotate the secret and API key that were pasted in chat; back up `DRIVE_TOKEN_KEY`.
- **Still not done for multi-server hosting:** the job queue is SQLite (`jobs.db`), uploads and work files need shared storage, and in-memory import progress / memos are per process (use one web process or sticky sessions until moved to the database).
- Current architecture drawing (all models, stores, connectors): docs/architecture/ARCHITECTURE_CURRENT.svg and .png (28 Dec 2026). The older ARCHITECTURE.svg in the project root is from 15 Dec and is out of date.
- Simplified drawing: docs/architecture/ARCHITECTURE_SIMPLE.svg and .png (fewer boxes, same models and stores).


---
# 28 Dec 2026 - Internal Report: a management report of the chat, as a Word file (no Google)
First built as a Google Docs connector, then changed on request to Word documents only: nothing leaves the server, no sign-in to another service.
- `/report` in the chat box (or the "Internal Report" switch in the Connectors menu) turns it on, shows "Report connected" (a message at the top and a green chip in the chat box) and opens the Details panel on the new **Report** tab (after Speakers; with no video selected it is the only tab).
- The tab shows a management report of the WHOLE chat: executive summary, background, key findings with sub-headings, decisions, risks, next steps and an appendix of the questions asked (empty sections are left out). It writes itself once the chat has a question and an answer, and refreshes by itself when 2+ new messages arrive (after the answer ends and a few quiet seconds; at most every 20 s per chat). Refresh rewrites it at once. Drafts are saved per chat (table `report_drafts`), so reopening shows it at once.
- **Download Word document** gives a styled .docx: serif title and headings (Georgia), clean body (Calibri), clay-orange headings with a kraft rule, ivory page, callout box, quote bar, bullet and numbered lists, page numbers. Fonts: `REPORT_FONT_HEADING` / `REPORT_FONT_BODY`.
- Code: `backend/reportgen.py` (writes the report with the Gemini model; cover facts, question list and footer are added by code; long chats are condensed in pieces first), `backend/reportdoc.py` (checks the report and writes the .docx by hand, no extra packages). Routes: `GET /api/report/draft`, `POST /api/report/compose`, `GET /api/report/file`. MCP tool: `report_create` (writes a new .docx into REPORTS_DIR, never overwrites). Frontend: `ReportPanel.jsx`, `SidePanel.jsx`, `ChatInput.jsx`, `ChatPage.jsx`.
- **Live update (server side):** while the Report switch is on, every answer the server saves also updates the report in the background (the browser sends `report: true` with the question). The update reads the server's own saved chat AND the chat's context memory (`memory.py`: the running summary of older turns), and it works from the CURRENT report + the memory + only the new messages, so it is cheap and keeps what was already established; every 8 turns (or on Refresh) it is written again from the whole chat so drift cannot build up. Updates are coalesced (one running, one waiting) and never slow or break an answer. The Report tab just looks for the newest version every 6 s. Costs one extra small AI call per answered question while the switch is on.
- Tests: `tests.test_reportdoc` (19) pass; the real Gemini model was tried once on a sample chat. The .docx is checked as a well-formed package, but it has NOT been opened in Word itself.
- **Command channel (28 Dec):** with the Report switch on, the words after `/report` (also `/ report`) are a COMMAND for the connector, not a question about the video: `/report make the report more professional end to end` changes the whole report; the connector replies with a note of what it changed and remembers lasting preferences as **standing instructions** (shown as chips in the Report tab, obeyed by every later update and full rewrite). Normal chat messages that contain a report instruction ("keep the report short") are picked up by the live update too. Route `POST /api/report/command`; MCP tool `report_command(conversation_id, instruction)` (needs `MCP_REPORT_OWNER`). Tests: `tests.test_reportdoc` (24) + `tests.test_mcp` pass; tried live with Gemini on the MIT video.

## 28 Dec 2026 - Upload video: file OR YouTube link
- The **Upload video** buttons (top bar, input box "+", sidebar) now open an "Add a video" window: choose a file, or paste a YouTube link.
- A link is downloaded ON THE SERVER with yt-dlp (`backend/ytdl.py`): H.264 + AAC, up to 720 p (`YOUTUBE_MAX_HEIGHT`), at most 6 hours (`YOUTUBE_MAX_MINUTES`), one video per link (playlists, channels and live streams are refused), only youtube.com / youtu.be (the link is reduced to its 11-character id and rebuilt, so nothing else reaches yt-dlp), 2 downloads at once, cancellable, resumes a half-finished download. It then goes through the same registration + job queue as an upload (`_drive_finish`), so audio, transcript, speakers, index and summary run by themselves, and the video opens in the chat. Progress (percent, speed, time left) shows in the window and, if hidden, in the top-bar progress bar.
- Routes: `POST /api/youtube/import {url}`, `GET /api/youtube/import/<id>`, `DELETE /api/youtube/import/<id>`. Tests: `tests.test_ytdl` (11, with a fake yt-dlp). A real download of a 19-second public video was checked end to end (download, joining with ffmpeg, H.264 + AAC MP4); the full flow through the web page was not run so that no test video lands in the library (there is no delete-video route).
- Known limits: YouTube sometimes asks servers to "prove they are not a robot" or limits a network; the window then says so in plain words. Only download videos you are allowed to download.
