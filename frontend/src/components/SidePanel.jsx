import React, { useCallback, useEffect, useState } from 'react';
import { IoClose } from 'react-icons/io5';
import ReportPanel from './ReportPanel';
import { getTranscript, getSummary, getSpeakers, setSpeakerNames, listJobs, cancelJob, retryJob, recentDownloads } from '../services/api';

const errStyle = { fontSize: 13, color: 'var(--err)', padding: '8px 0' };

const Transcript = ({ videoId, ready }) => {
  const [view, setView] = useState('turns');
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    if (!ready) return;
    let alive = true;
    getTranscript(videoId, { view }).then((d) => { if (alive) { setData(d); setErr(''); } }).catch((e) => { if (alive) { setData(null); setErr(e.message); } });
    return () => { alive = false; };
  }, [videoId, view, ready]);
  if (!ready) return <div style={errStyle}>The video is not processed yet.</div>;
  return (
    <div>
      <select value={view} onChange={(e) => setView(e.target.value)}>
        <option value="turns">Who said what</option>
        <option value="chunks">Search passages</option>
        <option value="segments">Raw lines</option>
      </select>
      {err && <div style={errStyle}>{err}</div>}
      {data && data.items.map((it, i) => (
        <div key={i} style={{ padding: '8px 0', borderBottom: '1px solid var(--line)', fontSize: 14, lineHeight: 1.5 }}>
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>{it.start} - {it.end}{(it.speaker || it.speaker_name) ? ' | ' + (it.speaker || it.speaker_name) : ''}</div>
          {it.text}
        </div>
      ))}
    </div>
  );
};

const Overview = ({ videoId, ready }) => {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    if (!ready) return;
    let alive = true; let timer = null;
    const load = () => getSummary(videoId).then((d) => { if (alive) { setData(d); setErr(''); } }).catch((e) => {
      if (!alive) return;
      setData(null); setErr(e.message);
      if (e.data && e.data.state === 'running') timer = setTimeout(load, 5000); // still being processed: look again by itself
    });
    load();
    return () => { alive = false; clearTimeout(timer); };
  }, [videoId, ready]);
  if (!ready) return <div style={errStyle}>The video is not processed yet.</div>;
  return (
    <div>
      {err && <div style={errStyle}>{err}</div>}
      {data && <p style={{ margin: '0 0 12px', fontSize: 14, lineHeight: 1.6, whiteSpace: 'pre-wrap' }}>{data.overview}</p>}
      {data && data.sections.map((s, i) => (
        <div key={i} style={{ padding: '8px 0', borderTop: '1px solid var(--line)', fontSize: 13.5, lineHeight: 1.5 }}>
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>{s.start} - {s.end}</div>
          {s.summary}
        </div>
      ))}
    </div>
  );
};

const Speakers = ({ videoId, ready }) => {
  const [people, setPeople] = useState(null);
  const [edit, setEdit] = useState({});
  const [msg, setMsg] = useState('');
  useEffect(() => {
    if (!ready) return;
    let alive = true;
    getSpeakers(videoId).then((d) => { if (alive) { setPeople(d.speakers); setEdit({}); setMsg(''); } }).catch((e) => { if (alive) setMsg(e.message); });
    return () => { alive = false; };
  }, [videoId, ready]);
  const save = async () => {
    try { const d = await setSpeakerNames(videoId, edit); setPeople(d.speakers); setEdit({}); setMsg(d.relabeled === null ? 'Saved. Use Rebuild so new answers use these names.' : 'Saved. The transcript and new answers now use these names.'); } catch (e) { setMsg(e.message); }
  };
  if (!ready) return <div style={errStyle}>The video is not processed yet.</div>;
  return (
    <div>
      {people && Object.entries(people).map(([label, p]) => (
        <div key={label} style={{ padding: '8px 0', borderBottom: '1px solid var(--line)', fontSize: 14 }}>
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>{label} | {p.role} | {p.confidence}</div>
          <input value={edit[label] ?? p.name ?? ''} placeholder="No name" onChange={(e) => setEdit({ ...edit, [label]: e.target.value })} />
        </div>
      ))}
      {people && <button className="small" disabled={!Object.keys(edit).length} onClick={save}>Save names</button>}
      {msg && <div style={msg.startsWith('Saved') ? { fontSize: 13, color: 'var(--green)', padding: '8px 0' } : errStyle}>{msg}</div>}
    </div>
  );
};

const Jobs = ({ videoId }) => {
  const [jobs, setJobs] = useState(null);
  const [downloads, setDownloads] = useState([]);
  const [err, setErr] = useState('');
  const load = useCallback(() => listJobs({ video_id: videoId, limit: 20 }).then((d) => { setJobs(d.jobs); setErr(''); }).catch((e) => setErr(e.message)), [videoId]);
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, [load]);
  useEffect(() => { recentDownloads(5).then((d) => setDownloads(d.downloads)).catch(() => {}); }, []);
  const act = (fn, id) => fn(id).then(load).catch((e) => setErr(e.message));
  return (
    <div>
      {err && <div style={errStyle}>{err}</div>}
      {jobs && jobs.length === 0 && <div style={{ fontSize: 14, color: 'var(--muted)' }}>No jobs for this video yet.</div>}
      {jobs && jobs.map((j) => (
        <div key={j.job_id} style={{ padding: '8px 0', borderBottom: '1px solid var(--line)', fontSize: 13 }}>
          <b>{j.status}</b> | {j.created}{j.attempts > 1 ? ` | attempt ${j.attempts}` : ''}
          <div style={{ color: 'var(--muted)' }}>{j.status === 'failed' ? j.error : j.detail}</div>
          {['queued', 'running'].includes(j.status) && <button className="small" onClick={() => act(cancelJob, j.job_id)}>Cancel</button>}
          {['failed', 'cancelled'].includes(j.status) && <button className="small" onClick={() => act(retryJob, j.job_id)}>Retry</button>}
        </div>
      ))}
      {downloads.length > 0 && (
        <div style={{ marginTop: 16, fontSize: 13 }}>
          <div style={{ fontWeight: 600, color: 'var(--strong)' }}>Recent downloads (data folder)</div>
          {downloads.map((d) => <div key={d.name} style={{ color: 'var(--muted)' }}>{d.name} | {d.modified}</div>)}
        </div>
      )}
    </div>
  );
};

const SidePanel = ({ video, status, onClose, openTab, report }) => {
  const [tab, setTab] = useState(video ? 'overview' : 'report');
  const ready = status && status.status === 'ready';
  const [seen, setSeen] = useState(openTab);
  if (openTab !== seen) { setSeen(openTab); if (openTab && openTab.name) setTab(openTab.name); } // /report or "Report connected" opens the Report tab
  const active = video ? tab : 'report'; // without a video only the report makes sense
  const tabs = video ? [['overview', 'Overview'], ['transcript', 'Transcript'], ['speakers', 'Speakers'], ['report', 'Report'], ['jobs', 'Jobs']] : [['report', 'Report']];
  return (
    <aside className="details" aria-label="Details">
      <div className="d-head">
        <div className="d-tabs" role="tablist">
          {tabs.map(([k, l]) => (
            <button key={k} role="tab" aria-selected={active === k} className={'d-tab' + (active === k ? ' on' : '')} onClick={() => setTab(k)}>{l}</button>
          ))}
        </div>
        <button className="ico-btn" aria-label="Close details" title="Close" onClick={onClose}><IoClose /></button>
      </div>
      <div className="d-body">
        {video && active === 'overview' && <Overview videoId={video.video_id} ready={ready} />}
        {video && active === 'transcript' && <Transcript videoId={video.video_id} ready={ready} />}
        {video && active === 'speakers' && <Speakers videoId={video.video_id} ready={ready} />}
        {active === 'report' && report && <ReportPanel key={report.convId || 'none'} {...report} />}
        {video && active === 'jobs' && <Jobs videoId={video.video_id} />}
      </div>
    </aside>
  );
};

export default SidePanel;
