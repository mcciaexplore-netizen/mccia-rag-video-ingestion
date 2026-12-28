"""Speech to text that picks the right model for every stretch of speech.

  1. The audio is cut at silences into pieces of at most PIECE_MAX_SEC seconds (voice-activity detector).
  2. A tiny multilingual Whisper only LISTENS to each piece and says how likely it is English or Indian
     (it transcribes nothing). Neighbouring pieces are averaged so one unsure piece does not flip the route.
  3. English pieces -> ASR_ENGLISH=groq (default): Whisper hosted on Groq, no GPU or CPU load here, but the audio is
     sent to Groq; many pieces are joined into ~10-minute files per request.  ASR_ENGLISH=local: the light English
     Whisper on this machine. If Groq fails or there is no key, the local one is used automatically.
     Hindi / Marathi / other Indian-language pieces -> IndicConformer 600M (indic_asr.py), told which language.
     The Indian language is decided once per video from all pieces (Hindi and Marathi sound alike to a tiny model).
  4. If IndicConformer cannot be used (no Hugging Face token yet, not enough memory, load error) those pieces go to a
     multilingual Whisper instead (ASR_FALLBACK_MODEL), so the video still gets a transcript.
Set ASR_ROUTING=whisper to skip all this and use the plain English Whisper on the whole audio (the old way).

Output: transcript segments [{start, end, text, lang, model, words?}] in video seconds. IndicConformer gives text
per piece without word times; chunking.py then spreads the words evenly inside the piece.
"""
import json
import os

import resources
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np

ROUTING = os.getenv("ASR_ROUTING", "auto")  # auto | whisper
ENGLISH = os.getenv("ASR_ENGLISH", "groq")  # groq (audio goes to Groq) | local (English Whisper on this machine)
GROQ_BATCH_SEC = float(os.getenv("GROQ_ASR_BATCH_SEC", "600"))  # speech per Groq request
GROQ_PARALLEL = int(os.getenv("GROQ_ASR_PARALLEL", "3"))  # Groq requests in flight at once (they wait on the network, not the CPU)
LID_MODEL = os.getenv("ASR_LID_MODEL", "tiny")  # multilingual, only used to detect the language
FALLBACK_MODEL = os.getenv("ASR_FALLBACK_MODEL", "small")  # multilingual Whisper for Indian pieces if IndicConformer is out
PIECE_MAX_SEC = float(os.getenv("ASR_PIECE_MAX_SEC", "20"))
INDIC_MIN_PROB = float(os.getenv("ASR_INDIC_MIN_PROB", "0.6"))  # smoothed Indian probability needed to take the Indian route
INDIC_MIN_SEC = float(os.getenv("ASR_INDIC_MIN_SEC", "20"))  # less Indian speech than this in a whole video = treat all as English
INDIC_LANGS = ("hi", "mr", "bn", "gu", "kn", "ml", "pa", "ta", "te", "ur", "ne", "sa", "as")  # codes both models share

_models = {}
_lock = threading.Lock()


def _whisper(name, models_dir):
    with _lock:
        if name not in _models:
            from faster_whisper import WhisperModel
            _models[name] = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=resources.threads(8),
                                         download_root=models_dir)
        return _models[name]


# ---------- 1. pieces ----------
def make_pieces(audio, offset_sec):
    """Cut one window of audio at silences. Returns [{start, end}] in video seconds, each at most PIECE_MAX_SEC long."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    opts = VadOptions(min_silence_duration_ms=500, max_speech_duration_s=PIECE_MAX_SEC, speech_pad_ms=200)
    spans = [(t["start"] / 16000.0, t["end"] / 16000.0) for t in get_speech_timestamps(audio, opts)]
    pieces = []
    for s, e in spans:  # join neighbours separated by a short pause while the piece stays short
        if pieces and s - pieces[-1][1] <= 0.7 and e - pieces[-1][0] <= PIECE_MAX_SEC:
            pieces[-1][1] = e
        else:
            pieces.append([s, e])
    return [{"start": round(offset_sec + s, 2), "end": round(offset_sec + e, 2)} for s, e in pieces if e - s >= 0.4]


# ---------- 2. language of every piece ----------
def piece_language(model, audio_piece):
    """{'en': p, 'indic': p, 'by_lang': {code: p}} for one piece (tiny Whisper, language only)."""
    _, _, probs = model.detect_language(audio_piece)
    p = {lang: float(x) for lang, x in probs}
    by_lang = {lang: p.get(lang, 0.0) for lang in INDIC_LANGS}
    return {"en": p.get("en", 0.0), "indic": sum(by_lang.values()), "by_lang": by_lang}


def smooth(pieces):
    """Average the Indian probability of each piece with its neighbours, weighted by length."""
    for i, p in enumerate(pieces):
        num = den = 0.0
        for q in pieces[max(0, i - 1): i + 2]:
            d = q["end"] - q["start"]
            num += q["indic"] * d
            den += d
        p["indic_smooth"] = num / den if den else 0.0


def indian_language(pieces, forced=None):
    """One Indian language for the whole video: the one with the most probability-weighted speech."""
    if forced:
        return forced
    tot = {}
    for p in pieces:
        if p["indic_smooth"] >= INDIC_MIN_PROB:
            for lang, x in p["by_lang"].items():
                tot[lang] = tot.get(lang, 0.0) + x * (p["end"] - p["start"])
    return max(tot, key=tot.get) if tot else None


def route(pieces, forced_lang=None):
    """Set p['route'] = 'en' | 'indic' on every piece. Returns the Indian language or None."""
    smooth(pieces)
    lang = indian_language(pieces, forced_lang)
    indic_sec = sum(p["end"] - p["start"] for p in pieces if p["indic_smooth"] >= INDIC_MIN_PROB)
    use_indic = lang is not None and indic_sec >= INDIC_MIN_SEC
    for p in pieces:
        p["route"] = "indic" if use_indic and p["indic_smooth"] >= INDIC_MIN_PROB else "en"
    return lang if use_indic else None


# ---------- 3. transcribe ----------
def _abs_words(words, offset):
    return [[round(offset + w.start, 2), round(offset + w.end, 2), w.word.strip()] for w in (words or []) if w.word.strip()]


def _transcribe_english(model, audio, piece):
    segs = []
    it, _ = model.transcribe(audio, language="en", word_timestamps=True, condition_on_previous_text=False)
    for s in it:
        if s.text.strip():
            segs.append({"start": round(piece["start"] + s.start, 2), "end": round(piece["start"] + s.end, 2),
                         "text": s.text.strip(), "words": _abs_words(s.words, piece["start"]),
                         "lang": "en", "model": "whisper-english"})
    return segs


def _transcribe_whisper_multilingual(model, audio, piece, lang):
    segs = []
    it, _ = model.transcribe(audio, language=lang, word_timestamps=True, condition_on_previous_text=False)
    for s in it:
        if s.text.strip():
            segs.append({"start": round(piece["start"] + s.start, 2), "end": round(piece["start"] + s.end, 2),
                         "text": s.text.strip(), "words": _abs_words(s.words, piece["start"]),
                         "lang": lang, "model": "whisper-" + FALLBACK_MODEL})
    return segs


def _english_batch_groq(batch, ffmpeg, on_wait):
    """batch: [(piece, audio)] of English pieces in time order -> segments in video seconds.
    The pieces are joined (0.5 s of silence between them) into one file; the times Groq returns are mapped back."""
    import bisect

    import groq_asr
    gap = np.zeros(8000, dtype=np.float32)
    offs, t, parts = [], 0.0, []
    for p, a in batch:
        offs.append(t)
        parts += [a, gap]
        t += len(a) / 16000.0 + 0.5
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype(np.int16).tobytes()
    res = groq_asr.transcribe(groq_asr.encode_flac(ffmpeg, pcm), "en", on_wait)

    def to_video(x, end=False):
        i = max(0, bisect.bisect_right(offs, x - (1e-3 if end else 0.0)) - 1)
        piece = batch[i][0]
        return round(piece["start"] + min(max(0.0, x - offs[i]), piece["end"] - piece["start"]), 2)

    words = [w for w in res.get("words") or [] if str(w.get("word", "")).strip()]
    segs, k = [], 0
    for sg in res.get("segments") or []:
        text = (sg.get("text") or "").strip()
        if not text or sg.get("no_speech_prob", 0) > 0.8 or sg.get("compression_ratio", 0) > 2.4:
            continue  # silence or a looping hallucination
        while k < len(words) and (words[k]["start"] + words[k]["end"]) / 2 < sg["start"] - 0.02:
            k += 1
        mine = []
        while k < len(words) and (words[k]["start"] + words[k]["end"]) / 2 <= sg["end"] + 0.02:
            mine.append([to_video(words[k]["start"]), to_video(words[k]["end"], True), words[k]["word"].strip()])
            k += 1
        segs.append({"start": to_video(sg["start"]), "end": to_video(sg["end"], True), "text": text, "words": mine,
                     "lang": "en", "model": "groq-" + groq_asr.settings()["model"]})
    return segs


def _jload(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _jsave(path, data):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _state_dir(out_dir, duration, window_sec, forced_lang):
    """Folder where every finished window is saved while transcribing (so a crash, a restart or a cancel
    continues at the first unfinished window instead of at hour 0). Cleared if the audio or settings changed."""
    d = os.path.join(out_dir, "asr_state")
    os.makedirs(d, exist_ok=True)
    meta = {"duration": round(duration, 1), "window_sec": window_sec, "lang": forced_lang}
    if _jload(os.path.join(d, "meta.json")) != meta:
        for f in os.listdir(d):
            os.remove(os.path.join(d, f))
        _jsave(os.path.join(d, "meta.json"), meta)
    return d


def transcribe(video_id, wav_path, out_dir, window_sec, load_part, duration, english, models_dir, status,
               forced_lang=None, ffmpeg="ffmpeg"):
    """Routed transcription of the whole audio. Saves language.json (what was found and where it went).
    load_part(path, start, length) -> float32 audio; english() -> the English WhisperModel;
    status(step, detail) reports progress. Returns the segments."""
    import indic_asr
    windows = max(1, int(np.ceil(duration / window_sec)))
    state = _state_dir(out_dir, duration, window_sec, forced_lang)

    # pass 1: pieces + language of each (only the tiny model is busy)
    status("finding languages", "cutting the audio at silences")
    lid = _whisper(LID_MODEL, models_dir)
    pieces = []
    for w in range(windows):
        start = w * window_sec
        saved = _jload(os.path.join(state, f"pieces_{w}.json"))
        if saved is not None:  # this window was finished before the interruption
            pieces.extend(saved)
            status("finding languages", f"window {w + 1} of {windows}: reused ({len(pieces)} pieces)")
            continue
        audio = load_part(wav_path, start, min(window_sec, duration - start))
        mine = []
        for p in make_pieces(audio, start):
            a, b = int((p["start"] - start) * 16000), int((p["end"] - start) * 16000)
            p.update(piece_language(lid, audio[a:b]))
            mine.append(p)
        _jsave(os.path.join(state, f"pieces_{w}.json"), mine)
        pieces.extend(mine)
        status("finding languages", f"window {w + 1} of {windows}: {len(pieces)} pieces")
    indic_lang = route(pieces, forced_lang)

    # pass 2: transcribe every piece with the model its route says
    import groq_asr
    use_indic = None
    use_groq = ENGLISH == "groq" and groq_asr.available()
    segments, errors = [], []
    if ENGLISH == "groq" and not use_groq:
        errors.append("No GROQ_API_KEY: English is transcribed locally")
    en_model = None  # the local English Whisper is only loaded if it is needed

    def local_english(chunk, p):
        nonlocal en_model
        if en_model is None:
            en_model = english()
        return _transcribe_english(en_model, chunk, p)

    pool = ThreadPoolExecutor(max_workers=max(1, GROQ_PARALLEL)) if use_groq else None
    pending = []  # (batch, future) of Groq requests that are still running

    def _local(batch):
        for p, chunk in batch:
            segments.extend(local_english(chunk, p))

    def flush(batch):
        """English pieces collected so far -> a Groq request that runs in the background (the main thread goes on
        with the next pieces, e.g. Indian ones), or the local model if Groq is out."""
        if not batch:
            return
        if use_groq:
            pending.append((batch, pool.submit(
                _english_batch_groq, batch, ffmpeg, lambda sec: status("waiting", f"Groq rate limit, trying again in {sec} s"))))
        else:
            _local(batch)

    def drain():
        """Wait for the running Groq requests; a failed one is redone with the local English Whisper."""
        nonlocal use_groq
        for batch, fut in pending:
            try:
                segments.extend(fut.result())
            except Exception as e:  # Groq down, key wrong, limit reached ... -> local from now on
                use_groq = False
                errors.append("Groq speech-to-text not used, local English Whisper instead: " + str(e)[:200])
                _local(batch)
        pending.clear()

    for w in range(windows):
        start = w * window_sec
        saved = _jload(os.path.join(state, f"segments_{w}.json"))
        if saved is not None:  # this window was transcribed before the interruption
            segments.extend(saved["segments"])
            errors.extend(saved["errors"])
            status("transcribing", f"window {w + 1} of {windows}: reused")
            continue
        seg_from = len(segments)
        audio = load_part(wav_path, start, min(window_sec, duration - start))
        mine = [p for p in pieces if start <= p["start"] < start + window_sec]
        batch, batch_sec = [], 0.0
        for n, p in enumerate(mine):
            a, b = int((p["start"] - start) * 16000), int((p["end"] - start) * 16000)
            chunk = audio[a:b]
            if p["route"] == "indic":
                if use_indic is None:
                    status("loading model", "IndicConformer (first use is slow)")
                    try:
                        use_indic = indic_asr.IndicASR(models_dir)
                    except Exception as e:  # no token, gated, too little memory ... -> Whisper fallback
                        use_indic = False
                        errors.append("IndicConformer not used: " + str(e)[:200])
                if use_indic:
                    try:
                        text = use_indic.transcribe(chunk, indic_lang)
                        if text:
                            segments.append({"start": p["start"], "end": p["end"], "text": text,
                                             "lang": indic_lang, "model": "indic-conformer"})
                        continue
                    except Exception as e:
                        errors.append("IndicConformer failed on a piece: " + str(e)[:200])
                segments += _transcribe_whisper_multilingual(_whisper(FALLBACK_MODEL, models_dir), chunk, p, indic_lang)
            else:
                batch.append((p, chunk))
                batch_sec += len(chunk) / 16000.0
                if (batch_sec >= GROQ_BATCH_SEC) if use_groq else True:  # local: one piece at a time
                    status("transcribing", f"window {w + 1} of {windows}: piece {n + 1} of {len(mine)}")
                    flush(batch)
                    batch, batch_sec = [], 0.0
        flush(batch)
        status("transcribing", f"window {w + 1} of {windows}: waiting for the last English requests")
        drain()
        _jsave(os.path.join(state, f"segments_{w}.json"), {"segments": segments[seg_from:], "errors": errors})
    if pool:
        pool.shutdown(wait=True)
    segments.sort(key=lambda s: s["start"])

    secs = {}
    for p in pieces:
        key = indic_lang if p["route"] == "indic" else "en"
        secs[key] = round(secs.get(key, 0) + p["end"] - p["start"], 1)
    summary = {"indian_language": indic_lang, "seconds_by_language": secs, "pieces": len(pieces),
               "indic_model_used": bool(use_indic), "english_engine": "groq" if use_groq else "local", "notes": sorted(set(errors))[:5],
               "routes": [{"start": p["start"], "end": p["end"], "route": p["route"], "en": round(p["en"], 2),
                           "indic": round(p["indic"], 2)} for p in pieces]}
    tmp = os.path.join(out_dir, "language.json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(out_dir, "language.json"))
    for f in os.listdir(state):  # finished: the checkpoints are not needed any more
        os.remove(os.path.join(state, f))
    os.rmdir(state)
    if use_indic:
        use_indic.close()
    return segments
