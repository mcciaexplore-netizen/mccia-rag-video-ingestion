import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { API_URL, getToken } from '../services/api';

// Plays one section of the video, from - to, and stops at its end.
// The server decides how: "native" = the original plays as it is and jumps to the second (instant);
// "ready" = the section was cut out of a browser-safe copy of the video (a separate clip, about a second to make, kept for next time);
// "building" = that copy of the whole video is being made, once, in the background (this only happens for formats browsers cannot play).
const tokenQs = () => { const t = getToken(); return t ? 'access_token=' + encodeURIComponent(t) : ''; };
const base = (videoId) => `${API_URL}/api/videos/${encodeURIComponent(videoId)}`;
const withQs = (url, extra) => `${url}?${[extra, tokenQs()].filter(Boolean).join('&')}`;
const mediaUrl = (videoId) => withQs(base(videoId) + '/media', '');
const prepareUrl = (videoId, from, to, force) => withQs(base(videoId) + '/media/clip/prepare', `from=${from}&to=${to}${force ? '&force=1' : ''}`);
const clipUrl = (videoId, from, to) => withQs(base(videoId) + '/media/clip', `from=${from}&to=${to}`);
const gainUrl = (videoId, from, to) => withQs(base(videoId) + '/media/gain', `from=${from}&to=${to}`);

// One audio engine for the whole page, started from the viewer's click (browsers only allow sound after a click).
// It is only used when it is really running: a stopped engine would make the video silent.
let sharedCtx = null;
export const primeAudio = () => {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!sharedCtx || sharedCtx.state === 'closed') sharedCtx = new Ctx();
    if (sharedCtx.state === 'suspended') sharedCtx.resume().catch(() => {});
  } catch { /* no Web Audio: the video plays at its own volume */ }
};

const SectionPlayer = ({ videoId: baseVideo, spans, start = 0, onClose }) => {
  const [idx, setIdx] = useState(Math.min(start, spans.length - 1));
  const [plan, setPlan] = useState({ mode: 'checking', progress: 0 });  // checking | native | clip | wait
  const [force, setForce] = useState(false);      // the browser could not play the original: use the converted copy
  const [failed, setFailed] = useState('');
  const [ended, setEnded] = useState(false);
  const [free, setFree] = useState(false);        // the viewer chose to keep playing past the end of the section
  const [gainDb, setGainDb] = useState(0);        // how much louder a quiet original is played
  const [boostOn, setBoostOn] = useState(true);
  const [hiccup, setHiccup] = useState(false);
  const ref = useRef(null);
  const audio = useRef(null);                     // Web Audio graph of the current <video>: gain -> limiter -> speakers (native mode only)
  const tries = useRef(0);
  const sec = spans[idx];
  const videoId = sec.video_id || baseVideo;     // an answer from the whole library: each section knows its own video
  const from = Math.max(0, Math.floor(Number(sec.start_sec) || 0));
  const to = Math.max(from + 1, Math.ceil(Number(sec.end_sec) || 0));
  const native = plan.mode === 'native';
  const clip = plan.mode === 'clip';

  // 1) Ask the server how to play this section (and ask again while the one-time conversion runs).
  useEffect(() => {
    let alive = true; let timer = null;
    setPlan({ mode: 'checking', progress: 0 }); setFailed(''); setEnded(false); setFree(false); tries.current = 0;
    const ask = async () => {
      try {
        const r = await fetch(prepareUrl(videoId, from, to, force), { method: 'POST' });
        const d = await r.json();
        if (!alive) return;
        if (!r.ok || d.state === 'error') { setFailed(d.error || 'The server could not get this section ready.'); return; }
        if (d.state === 'native') { setPlan({ mode: 'native', progress: 1 }); return; }
        if (d.state === 'ready') { setPlan({ mode: 'clip', progress: 1 }); return; }
        setPlan({ mode: 'wait', progress: d.progress || 0 });
      } catch { if (alive) { setFailed('The server did not answer. Is the backend running?'); return; } }
      timer = setTimeout(ask, 1500);
    };
    ask();
    return () => { alive = false; clearTimeout(timer); };
  }, [videoId, from, to, force]);

  // 2) A quiet original is played louder (the server measures the section).
  useEffect(() => {
    if (!native) { setGainDb(0); return undefined; }
    let alive = true;
    fetch(gainUrl(videoId, from, to)).then((r) => (r.ok ? r.json() : null)).then((d) => { if (alive && d) setGainDb(Number(d.gain_db) || 0); }).catch(() => {});
    return () => { alive = false; };
  }, [videoId, from, to, native]);

  const wireAudio = () => {
    const v = ref.current;
    if (!v) return;
    v.muted = false; v.volume = 1;
    if (!native) return;
    try {
      if (!audio.current) {
        const ctx = sharedCtx;
        if (!ctx || ctx.state !== 'running') return;  // not allowed to make sound yet: leave the video on its own audio, never route it into a stopped engine
        const src = ctx.createMediaElementSource(v);
        const gain = ctx.createGain();
        const comp = ctx.createDynamicsCompressor();  // a limiter: loud peaks are held back instead of distorting
        comp.threshold.value = -6; comp.knee.value = 6; comp.ratio.value = 20; comp.attack.value = 0.003; comp.release.value = 0.25;
        const out = ctx.createGain(); out.gain.value = 0.8;  // a little headroom after the limiter, so nothing ever clips
        src.connect(gain); gain.connect(comp); comp.connect(out); out.connect(ctx.destination);
        audio.current = { gain, nodes: [src, gain, comp, out] };
      }
      audio.current.gain.gain.value = boostOn ? Math.pow(10, gainDb / 20) : 1;
    } catch { /* no Web Audio: the video simply plays at its own volume */ }
  };
  useEffect(() => { if (gainDb > 0 || audio.current) wireAudio(); }, [gainDb, boostOn]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { if (audio.current) { audio.current.nodes.forEach((n) => { try { n.disconnect(); } catch { /* already gone */ } }); audio.current = null; } }, [plan.mode]);

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow; document.body.style.overflow = 'hidden';
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, [onClose]);

  const seek = (play = true) => {
    const v = ref.current;
    if (!v) return;
    v.currentTime = native ? from : 0;  // a clip is exactly the section: it starts at its own 0
    setEnded(false); setFree(false);
    if (play) v.play().catch(() => {});
  };

  const onError = (e) => {
    const v = e.currentTarget;
    const at = v.currentTime || 0;
    if (v.error && v.error.code === 2 && tries.current < 2) {  // a brief network problem: load again and carry on from the same second
      tries.current += 1; setHiccup(true);
      setTimeout(() => { v.load(); v.currentTime = Math.max(native ? from : 0, at); v.play().catch(() => {}); setHiccup(false); }, 800);
      return;
    }
    if (native && !force) { setForce(true); return; }  // this browser cannot play the original: use the converted copy
    setFailed(native ? 'This browser cannot play this video, and the converted copy is not available.' : 'This section could not be played.');
  };

  const waiting = plan.mode === 'checking' || plan.mode === 'wait';
  const pct = Math.round((plan.progress || 0) * 100);

  return createPortal(
    <div className="vp-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="vp" data-boost={native && boostOn ? gainDb : 0} data-mode={plan.mode} role="dialog" aria-modal="true" aria-label="Video section">
        <div className="vp-head">
          <div className="vp-title">{sec.video_title ? sec.video_title : 'From the video'} <span>{sec.from} &ndash; {sec.to}</span></div>
          {native && gainDb >= 3 && (
            <button type="button" className={'vp-boost' + (boostOn ? ' on' : '')} onClick={() => setBoostOn(!boostOn)} aria-pressed={boostOn}
              title="This recording is quiet. The player makes it louder for you.">Sound boost {boostOn ? 'on' : 'off'} &middot; +{Math.round(gainDb)} dB</button>
          )}
          <button type="button" className="vp-x" onClick={onClose} aria-label="Close">&times;</button>
        </div>
        {spans.length > 1 && (
          <div className="vp-tabs" role="tablist">
            {spans.map((s, k) => (
              <button type="button" role="tab" aria-selected={k === idx} key={k} className={'vp-tab' + (k === idx ? ' on' : '')} onClick={() => setIdx(k)} title={s.video_title || ''}>{s.from} &ndash; {s.to}</button>
            ))}
          </div>
        )}
        <div className="vp-stage">
          {failed ? (
            <div className="vp-fail">{failed}</div>
          ) : waiting ? (
            <div className="vp-prep">
              <div className="vp-spin" aria-hidden="true" />
              {plan.mode === 'wait' && (
                <div className="vp-prep-text">
                  Getting this video ready for playback, one time only&hellip; {pct}%
                  <div className="vp-bar"><i style={{ width: pct + '%' }} /></div>
                  <small>Every section opens instantly after this.</small>
                </div>
              )}
            </div>
          ) : (
            <video ref={ref} key={plan.mode} crossOrigin="anonymous" muted={false} controls autoPlay playsInline preload="auto"
              src={clip ? clipUrl(videoId, from, to) : mediaUrl(videoId)}
              onLoadedMetadata={() => seek()}
              onPlaying={() => { wireAudio(); }}
              onEnded={() => setEnded(true)}
              onTimeUpdate={(e) => { if (native && !free && e.currentTarget.currentTime >= to) { e.currentTarget.pause(); setEnded(true); } }}
              onError={onError} />
          )}
          {hiccup && !failed && <div className="vp-note">Connection hiccup, retrying&hellip;</div>}
          {ended && !failed && !waiting && (
            <div className="vp-end">
              <span>End of this section</span>
              <button type="button" onClick={() => seek()}>Replay</button>
              {native && <button type="button" onClick={() => { setFree(true); setEnded(false); ref.current && ref.current.play().catch(() => {}); }}>Keep playing</button>}
            </div>
          )}
        </div>
        {(sec.speaker_name || sec.summary || sec.text) && (
          <div className="vp-text">
            {sec.speaker_name && <div className="vp-who">{sec.speaker_name}{sec.speaker_role ? ' (' + sec.speaker_role + ')' : ''}</div>}
            {sec.summary || sec.text}
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
};

export default SectionPlayer;


