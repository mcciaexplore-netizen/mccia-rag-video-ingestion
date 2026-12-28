import React, { useEffect, useRef, useState } from 'react';
import { IoFolderOpenOutline, IoLogoYoutube } from 'react-icons/io5';

// the browser only checks that it LOOKS like a YouTube link (the server checks again and does the real work)
const looksLikeYouTube = (s) => /^(https?:\/\/)?((www|m|music)\.)?(youtube\.com\/|youtu\.be\/)\S+$/i.test(s.trim());
const mbps = (b) => (b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB/s' : Math.max(1, Math.round(b / 1024)) + ' KB/s');
const left = (s) => (s == null ? '' : s >= 60 ? Math.floor(s / 60) + ' min ' + (s % 60) + ' s left' : s + ' s left');

// "Upload video" opens this window: choose a file, or paste a YouTube link. The link is downloaded on the server and then
// registered and processed exactly like an uploaded file, so nothing else has to be done by hand.
const AddVideoModal = ({ onClose, onPickFile, onYoutube, onCancel, yt }) => {
  const [url, setUrl] = useState('');
  const [err, setErr] = useState('');
  const [starting, setStarting] = useState(false);
  const first = useRef(null);
  useEffect(() => { if (first.current) first.current.focus(); }, []);
  useEffect(() => { const k = (e) => { if (e.key === 'Escape') onClose(); }; window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k); }, [onClose]);
  const active = !!(yt && yt.active);
  const submit = async (e) => {
    e.preventDefault();
    if (!looksLikeYouTube(url) || starting || active) return;
    setErr(''); setStarting(true);
    try { await onYoutube(url.trim()); setUrl(''); } catch (ex) { setErr(ex.message); } finally { setStarting(false); }
  };
  return (
    <div className="authback" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="authcard addvid" role="dialog" aria-modal="true" aria-labelledby="av-title">
        <button type="button" className="auth-close" aria-label="Close" onClick={onClose}>&times;</button>
        <h2 id="av-title">Add a video</h2>
        <p className="auth-sub">Upload a file, or paste a YouTube link. A link is downloaded for you and then processed like any upload.</p>
        <button type="button" className="av-file" onClick={onPickFile}>
          <IoFolderOpenOutline size={22} /><span><b>Choose a file</b><small>Video or audio from this computer</small></span>
        </button>
        <div className="av-or"><span>or</span></div>
        <form onSubmit={submit} className="av-yt">
          <label>YouTube link
            <span className="av-row">
              <IoLogoYoutube size={20} className="av-yicon" />
              <input ref={first} value={url} onChange={(e) => { setUrl(e.target.value); setErr(''); }} placeholder="https://www.youtube.com/watch?v=..." inputMode="url" autoComplete="off" spellCheck="false" disabled={active} />
            </span>
          </label>
          {url.trim() && !looksLikeYouTube(url) && <div className="auth-hint">That does not look like a YouTube link (youtube.com or youtu.be).</div>}
          <button className="auth-go" disabled={!looksLikeYouTube(url) || starting || active}>{starting ? 'Starting...' : 'Import from YouTube'}</button>
        </form>
        {err && <div className="auth-err" role="alert">{err}</div>}
        {yt && (
          <div className={'av-prog' + (yt.state === 'failed' ? ' bad' : '')} aria-live="polite">
            <div className="av-name ellipsis" title={yt.name}>{yt.name || 'Reading the video...'}</div>
            {yt.state === 'failed' ? <div className="auth-err">{yt.error}</div> : (
              <>
                <div className="av-bar"><span style={{ width: (yt.state === 'finishing' ? 100 : yt.percent || 0) + '%' }} /></div>
                <div className="av-meta">
                  {yt.state === 'queued' ? 'Waiting for a free place...' : yt.state === 'starting' ? 'Reading the video...' : yt.state === 'finishing' ? 'Joining video and audio, then adding it to your library...'
                    : <>{yt.percent || 0}%{yt.speed ? ' \u00b7 ' + mbps(yt.speed) : ''}{yt.eta != null ? ' \u00b7 ' + left(yt.eta) : ''}</>}
                </div>
              </>
            )}
            {active && <div className="av-btns"><button type="button" className="small" onClick={onCancel}>Cancel download</button><button type="button" className="small" onClick={onClose}>Hide (keeps downloading)</button></div>}
          </div>
        )}
      </div>
    </div>
  );
};

export default AddVideoModal;
