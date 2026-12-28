import React, { useCallback, useEffect, useRef, useState } from 'react';
import { IoFolderOutline, IoFilmOutline, IoMusicalNotesOutline, IoOptionsOutline, IoLogoGoogle, IoLogOutOutline, IoClose, IoChevronForward } from 'react-icons/io5';
import { driveConnect, driveOverview, driveBrowse, driveFiles, driveImport, driveImportState, driveImportCancel, driveDisconnect, driveRootAdd, driveRootRemove, driveFolders, drivePicker } from '../services/api';

// The "/drive" mini-drive: a small window that shows ONLY the places you allowed, folder by folder.
//   - Folders open on click; video and voice files have an Import button; the search box looks through all allowed places.
//   - Importing sends the file to the server, which downloads it, registers it and starts processing by itself.
//   - "Places" (the sliders icon) is where you choose which Drive folders the app may use. Nothing outside them can be listed or imported.
// Speed: the window opens from what it showed last time and refreshes quietly behind it; hovering a folder loads it ahead of the click.
const size = (b) => (b >= 1024 ** 3 ? (b / 1024 ** 3).toFixed(1) + ' GB' : b >= 1024 ** 2 ? Math.round(b / 1024 ** 2) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB');
const day = (iso) => { try { return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); } catch { return ''; } };
const PLACES = { id: '', name: 'Places' };
const FRESH_MS = 30000;
const ENDED = ['not_connected', 'reconnect_needed']; // the Google connection is gone: the user must connect again
const ENDED_MSG = 'Your Google Drive connection has ended. Connect again to continue; your allowed places are kept.';

const memo = { ov: null, ls: {}, trail: null }; // what the window showed last time (this page load)
const fresh = (key) => { const h = memo.ls[key]; return !!h && Date.now() - h.t < FRESH_MS; };
const keep = { // the only places that write to the memory above
  ov: (o) => { memo.ov = o; },
  trail: (t) => { memo.trail = t; },
  ls: (key, data) => { memo.ls[key] = { t: Date.now(), data }; },
  reset: () => { memo.ls = {}; memo.trail = null; },
  all: () => { memo.ov = null; memo.ls = {}; memo.trail = null; },
};

let pickerLib = null; // Google's script is loaded once
const loadPicker = () => {
  if (pickerLib) return pickerLib;
  pickerLib = new Promise((resolve, reject) => {
    const ready = () => window.gapi.load('picker', { callback: () => resolve(window.google.picker), onerror: () => reject(new Error('Google\'s file window could not load.')) });
    if (window.gapi) { ready(); return; }
    const s = document.createElement('script');
    s.src = 'https://apis.google.com/js/api.js'; s.async = true; s.onload = ready;
    s.onerror = () => { pickerLib = null; reject(new Error('Google\'s file window could not load. Check your internet connection.')); };
    document.head.appendChild(s);
  });
  return pickerLib;
};

const FileRow = ({ f, job, onImport, onCancel }) => {
  const busy = ['starting', 'downloading', 'finishing'].includes(job.state);
  const audio = String(f.mime || '').startsWith('audio/') || /\.(mp3|wav|m4a|aac|ogg|opus|flac|wma)$/i.test(f.name);
  return (
    <div className="drow file">
      <span className="ic">{audio ? <IoMusicalNotesOutline /> : <IoFilmOutline />}</span>
      <div className="dname"><span className="ellipsis" title={f.name}>{f.name}</span>
        <span className="dmeta">{f.size ? size(f.size) : ''}{f.size && f.modified ? ' · ' : ''}{f.modified ? day(f.modified) : ''}</span>
        {busy && <span className="dbar"><i style={{ width: Math.max(3, job.percent || 0) + '%' }} /></span>}
        {job.state === 'failed' && <span className="dmeta bad">{job.error}</span>}
        {job.state === 'paused' && <span className="dmeta bad">Paused: Google Drive was disconnected. Connect again, then press Import to continue.</span>}
      </div>
      {busy ? <button type="button" className="dbtn ghost" onClick={() => onCancel(f)}>{(job.percent || 0)}% Cancel</button>
        : job.state === 'done' ? <span className="dmeta ok">Imported</span>
          : <button type="button" className="dbtn" onClick={() => onImport(f)}>{job.state === 'paused' ? 'Continue' : 'Import'}</button>}
    </div>
  );
};

const DrivePanel = ({ onClose, onImported, onDisconnected }) => {
  const [ov, setOv] = useState(memo.ov); // overview: { connected, email, roots, picker }
  const [trail, setTrail] = useState(memo.trail || [PLACES]);
  const here = trail[trail.length - 1];
  const [list, setList] = useState(() => (memo.ls[here.id + '|'] || {}).data || null); // { folders, files, next }
  const [view, setView] = useState('browse'); // 'browse' | 'places'
  const [q, setQ] = useState('');
  const [found, setFound] = useState(null); // search results
  const [err, setErr] = useState('');
  const [failed, setFailed] = useState(false); // the server could not be reached: show "Try again"
  const [ended, setEnded] = useState(false); // the Google connection ended: show "Connect again"
  const [adding, setAdding] = useState(false); // choosing a new allowed place
  const [ctrail, setCtrail] = useState([{ id: 'root', name: 'My Drive' }]);
  const [fl, setFl] = useState({ id: null, list: [] });
  const [picked, setPicked] = useState(null);
  const [jobs, setJobs] = useState({}); // file id -> { id, percent, state, error }
  const timers = useRef({});
  const alive = useRef(true);
  const seq = useRef(0);

  // ----- folders -----
  const load = useCallback(async (id, page = '') => {
    const my = ++seq.current;
    const hit = memo.ls[id + '|' + page];
    if (hit && !page) { setList(hit.data); if (fresh(id + '|')) return; } // shown at once; older than 30 s: refreshed quietly behind it
    try {
      const d = await driveBrowse(id, page);
      if (!alive.current || my !== seq.current) return;
      if (!page) keep.ls(id + '|', d);
      setList((old) => (page && old ? { ...d, folders: [...old.folders, ...d.folders], files: [...old.files, ...d.files] } : d));
      setErr('');
    } catch (e) {
      if (!alive.current || my !== seq.current) return;
      setList((old) => old || { folders: [], files: [], next: '' });
      if (e.code === 'no_roots') { setView('places'); setAdding(true); return; }
      if (ENDED.includes(e.code)) { setEnded(true); setErr(ENDED_MSG); return; }
      setErr(e.message);
    }
  }, []);
  const prefetch = (id) => {
    if (fresh(id + '|')) return;
    driveBrowse(id).then((d) => keep.ls(id + '|', d)).catch(() => {});
  };
  const goTo = (t) => { keep.trail(t); setTrail(t); setQ(''); setList(null); load(t[t.length - 1].id); };
  const enter = (f) => goTo([...trail, f]);

  // opening: one call for status + places, then the folder (also what "Try again" runs)
  const openUp = useCallback(async () => {
    try {
      const o = await driveOverview();
      if (!alive.current) return;
      keep.ov(o); setOv(o); setErr(''); setFailed(false);
      if (!o.connected) { setEnded(true); setErr(ENDED_MSG); return; }
      setEnded(false);
      if (!o.roots.length) { setView('places'); setAdding(true); return; }
      let t = memo.trail && memo.trail.length > 1 && o.roots.some((r) => r.id === memo.trail[1].id) ? memo.trail : [PLACES];
      if (t.length === 1 && o.roots.length === 1) t = [PLACES, o.roots[0]]; // one place only: open straight into it
      keep.trail(t); setTrail(t); load(t[t.length - 1].id);
    } catch (e) { if (alive.current) { setList((old) => old || { folders: [], files: [], next: '' }); if (ENDED.includes(e.code)) { setEnded(true); setErr(ENDED_MSG); } else { setErr(e.message); setFailed(true); } } }
  }, [load]);
  useEffect(() => {
    alive.current = true;
    const first = setTimeout(openUp, 0); // started right after the window is drawn
    const tm = timers.current;
    return () => { clearTimeout(first); alive.current = false; Object.values(tm).forEach(clearInterval); };
  }, [openUp]);
  const retry = () => { setFailed(false); setErr(''); setList(null); openUp(); };

  useEffect(() => {
    const esc = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [onClose]);

  // search across all allowed places
  useEffect(() => {
    if (!q.trim()) return undefined;
    const t = setTimeout(async () => {
      try { const d = await driveFiles(q.trim(), ''); if (alive.current) { setFound(d.files); setErr(''); } }
      catch (e) { if (alive.current) { setFound([]); setErr(e.message); } }
    }, 250);
    return () => clearTimeout(t);
  }, [q]);
  const searching = q.trim().length > 0;

  // ----- allowed places -----
  const cur = ctrail[ctrail.length - 1];
  useEffect(() => {
    if (!adding) return undefined;
    let live = true;
    driveFolders(cur.id).then((d) => live && setFl({ id: cur.id, list: d.folders })).catch((e) => live && setErr(e.message));
    return () => { live = false; };
  }, [adding, cur.id]);
  const chooser = fl.id === cur.id ? fl.list : [];
  const applyRoots = (rs) => {
    const o = { ...(ov || {}), roots: rs }; keep.ov(o); keep.reset(); setOv(o); setErr(''); setQ('');
    const t = rs.length === 1 ? [PLACES, rs[0]] : [PLACES]; keep.trail(t); setTrail(t); setList(null);
    if (rs.length) { setAdding(false); setCtrail([{ id: 'root', name: 'My Drive' }]); load(t[t.length - 1].id); } else { setAdding(true); setList({ folders: [], files: [], next: '' }); }
  };
  const allow = async (id) => { try { applyRoots((await driveRootAdd(id)).roots); setView('browse'); } catch (e) { setErr(e.message); } };
  const unallow = async (id) => { try { applyRoots((await driveRootRemove(id)).roots); } catch (e) { setErr(e.message); } };

  // ----- importing -----
  const setJob = (fid, patch) => setJobs((j) => ({ ...j, [fid]: { ...(j[fid] || {}), ...patch } }));
  const poll = (fid, id) => {
    timers.current[fid] = setInterval(async () => {
      try {
        const s = await driveImportState(id);
        if (!alive.current) return;
        setJob(fid, { percent: s.percent, state: s.state, error: s.error });
        if (['done', 'failed', 'cancelled', 'paused'].includes(s.state)) {
          clearInterval(timers.current[fid]);
          if (s.state === 'done') onImported(s.video);
        }
      } catch (e) { clearInterval(timers.current[fid]); if (alive.current) { if (ENDED.includes(e.code)) { setEnded(true); setErr(ENDED_MSG); } setJob(fid, { state: ENDED.includes(e.code) ? 'paused' : 'failed', error: e.message }); } }
    }, 1000);
  };
  const start = async (f) => {
    if (['starting', 'downloading', 'finishing'].includes((jobs[f.id] || {}).state)) return; // already on its way (a double click must not download twice)
    setJob(f.id, { state: 'starting', percent: 0, error: '' });
    try { const r = await driveImport(f.id); setJob(f.id, { id: r.import_id, state: 'downloading' }); poll(f.id, r.import_id); }
    catch (e) { if (ENDED.includes(e.code)) { setEnded(true); setErr(ENDED_MSG); setJob(f.id, { state: 'paused', error: e.message }); } else setJob(f.id, { state: 'failed', error: e.message }); }
  };
  // go to Google again (the window reopens by itself when Google sends the browser back)
  const reconnect = async () => {
    try { localStorage.setItem('mccia.driveIntent', '1'); } catch { /* storage blocked */ }
    try { const r = await driveConnect(); window.location.assign(r.url); } catch (e) { setErr(e.message); }
  };
  const cancel = async (f) => { const j = jobs[f.id]; if (j && j.id) { try { await driveImportCancel(j.id); } catch { /* it ends by itself */ } } };
  const disconnect = async () => {
    if (!window.confirm('Disconnect Google Drive from your account? Your allowed places are forgotten too.')) return;
    try { await driveDisconnect(); keep.all(); onDisconnected(); } catch (e) { setErr(e.message); }
  };

  // ----- Google's own file window -----
  const openGoogle = async () => {
    setErr('');
    try {
      const cfg = await drivePicker();
      if (!cfg.available) { setErr('Google\'s file window needs a GOOGLE_API_KEY on the server. Use this window instead.'); return; }
      const g = await loadPicker();
      const view2 = new g.DocsView(g.ViewId.DOCS).setMimeTypes('video/mp4,video/quicktime,video/webm,video/x-matroska,video/x-msvideo,audio/mpeg,audio/mp4,audio/wav,audio/x-wav,audio/aac,audio/ogg,audio/flac,audio/x-m4a')
        .setIncludeFolders(true).setSelectFolderEnabled(false);
      if (here.id) view2.setParent(here.id); else if (cfg.roots.length === 1) view2.setParent(cfg.roots[0].id);
      new g.PickerBuilder().addView(view2).setOAuthToken(cfg.token).setDeveloperKey(cfg.api_key).setAppId(cfg.app_id)
        .setTitle('Choose a video or voice recording').setOrigin(window.location.protocol + '//' + window.location.host)
        .setCallback((d) => {
          if (d.action === g.Action.PICKED && d.docs && d.docs[0]) {
            const f = { id: d.docs[0].id, name: d.docs[0].name, size: d.docs[0].sizeBytes ? Number(d.docs[0].sizeBytes) : 0 };
            setPicked(f); start(f);
          }
        }).build().setVisible(true);
    } catch (e) { setErr(e.message); }
  };

  const fileRow = (f) => <FileRow key={f.id} f={f} job={jobs[f.id] || {}} onImport={start} onCancel={cancel} />;

  const roots = (ov && ov.roots) || [];
  const noRoots = ov && ov.connected && roots.length === 0;
  return (
    <div className="vmenu dmenu mini" role="dialog" aria-label="Google Drive">
      <div className="dhead">
        <div><strong>/drive</strong> <span className="dsub">{ov && ov.email ? ov.email : 'Google Drive'}</span></div>
        {ov && ov.picker && <button type="button" className="dico" title="Open Google's own file window" aria-label="Open Google's own file window" onClick={openGoogle}><IoLogoGoogle /></button>}
        <button type="button" className={'dico' + (view === 'places' ? ' on' : '')} title="Allowed places" aria-label="Allowed places" onClick={() => { setView((v) => (v === 'places' ? 'browse' : 'places')); setAdding(false); }}><IoOptionsOutline /></button>
        <button type="button" className="dico" title="Disconnect Google Drive" aria-label="Disconnect Google Drive" onClick={disconnect}><IoLogOutOutline /></button>
        <button type="button" className="dico" title="Close" aria-label="Close" onClick={onClose}><IoClose /></button>
      </div>
      <div className="dbody">
        {err && <div className="derr" role="alert">{err}{ended && <> <button type="button" className="dbtn" style={{ marginLeft: 8 }} onClick={reconnect}>Connect again</button></>}{failed && !ended && <> <button type="button" className="dbtn ghost" style={{ marginLeft: 8 }} onClick={retry}>Try again</button></>}</div>}

        {view === 'places' && (
          <div>
            <div className="dsec">Allowed places</div>
            {noRoots && !adding && <div className="dhelp">Choose which part of your Drive this app may use. It only reads, and only inside the places you allow.</div>}
            <div className="droots">
              {roots.map((r) => <span key={r.id} className="dchip"><span className="ellipsis" title={r.name}>{r.name}</span><button type="button" aria-label={'Stop allowing ' + r.name} onClick={() => unallow(r.id)}>&times;</button></span>)}
              {!adding && <button type="button" className="dbtn ghost" onClick={() => setAdding(true)}>+ Add a place</button>}
            </div>
            {adding && (
              <div>
                {noRoots && <div className="dhelp">Choose which part of your Drive this app may use. It only reads, and only inside the places you allow.</div>}
                <div className="dcrumb">{ctrail.map((t) => t.name).join(' / ')}</div>
                <div className="dactions">
                  <button type="button" className="dbtn" onClick={() => allow(cur.id)}>{cur.id === 'root' ? 'Allow all of My Drive' : 'Allow this folder'}</button>
                  {ctrail.length > 1 && <button type="button" className="dbtn ghost" onClick={() => setCtrail((t) => t.slice(0, -1))}>Back</button>}
                  {!noRoots && <button type="button" className="dbtn ghost" onClick={() => setAdding(false)}>Cancel</button>}
                </div>
                {chooser.map((f) => <button key={f.id} type="button" className="dfolder" onClick={() => setCtrail((t) => [...t, f])}><IoFolderOutline /><span className="ellipsis">{f.name}</span></button>)}
                {fl.id === cur.id && !chooser.length && <div className="dmeta" style={{ padding: '0 10px 8px' }}>No folders in here.</div>}
              </div>
            )}
            {!adding && roots.length > 0 && <div className="dactions"><button type="button" className="dbtn" onClick={() => setView('browse')}>Done</button></div>}
          </div>
        )}

        {view === 'browse' && !noRoots && (
          <div>
            <div className="dcrumbs" aria-label="Where you are">
              {trail.map((t, i) => (
                <React.Fragment key={t.id + i}>
                  {i > 0 && <IoChevronForward aria-hidden="true" />}
                  <button type="button" disabled={i === trail.length - 1 && !searching} onClick={() => goTo(trail.slice(0, i + 1))}>{t.name}</button>
                </React.Fragment>
              ))}
            </div>
            <input className="dsearch" value={q} onChange={(e) => { setQ(e.target.value); if (!e.target.value.trim()) setFound(null); }} placeholder="Search all allowed places..." aria-label="Search your allowed places" />
            {picked && !(list && list.files.some((f) => f.id === picked.id)) && fileRow(picked)}
            {searching ? (
              <>
                {found === null && <div className="vempty">Searching...</div>}
                {found && found.length === 0 && <div className="vempty">No videos or voice files match that search.</div>}
                {(found || []).map(fileRow)}
              </>
            ) : (
              <>
                {list === null && !err && <div className="vempty">Opening...</div>}
                {list && list.folders.map((f) => (
                  <button key={f.id} type="button" className="drow folder" onMouseEnter={() => prefetch(f.id)} onFocus={() => prefetch(f.id)} onClick={() => enter(f)}>
                    <span className="ic"><IoFolderOutline /></span><span className="dname ellipsis" title={f.name}>{f.name}</span><IoChevronForward aria-hidden="true" style={{ color: 'var(--muted)' }} />
                  </button>
                ))}
                {list && list.files.map(fileRow)}
                {list && !list.folders.length && !list.files.length && !err && <div className="vempty">{here.id ? 'No folders, videos or voice files in here.' : 'No places yet.'}</div>}
                {list && list.next && <button type="button" className="dbtn more" onClick={() => load(here.id, list.next)}>Show more</button>}
              </>
            )}
          </div>
        )}
      </div>
      <div className="dfoot">Read-only. Only your allowed places are shown. Imports start processing by themselves.</div>
    </div>
  );
};

export default DrivePanel;
