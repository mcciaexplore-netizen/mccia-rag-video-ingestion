import React, { useEffect, useState } from 'react';
import { processVideo, videoStatus, getJob, cancelJob, retryJob } from '../services/api';

const STAGES = [['audio', 'Audio'], ['transcribe', 'Speech to text'], ['speakers', 'Speakers'], ['names', 'Names'], ['index', 'Search index'], ['summary', 'Overview']];
const LANGS = [['', 'Detect automatically'], ['hi', 'Hindi'], ['mr', 'Marathi'], ['bn', 'Bengali'], ['gu', 'Gujarati'], ['kn', 'Kannada'], ['ml', 'Malayalam'], ['pa', 'Punjabi'], ['ta', 'Tamil'], ['te', 'Telugu'], ['ur', 'Urdu']];

// Shows what the server is doing with the video and lets the user start, cancel, retry or rebuild.
const ProcessPanel = ({ video, status, onStatus, onChooseAnother }) => {
  const [job, setJob] = useState(null);
  const [speakers, setSpeakers] = useState('');
  const [language, setLanguage] = useState('');
  const [err, setErr] = useState('');

  const jobActive = job && ['queued', 'running'].includes(job.status);
  const ready = status && status.status === 'ready';

  // keep the video status (and its job) fresh while something is running
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const s = await videoStatus(video.video_id);
        if (!alive) return;
        onStatus(s);
        setJob(s.job_id ? await getJob(s.job_id) : null);
      } catch (e) { if (alive) setErr(e.message); }
    };
    tick();
    const t = setInterval(() => { if (!document.hidden) tick(); }, 3000);
    return () => { alive = false; clearInterval(t); };
  }, [video.video_id]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (fn) => {
    setErr('');
    try { await fn(); const s = await videoStatus(video.video_id); onStatus(s); setJob(s.job_id ? await getJob(s.job_id) : null); }
    catch (e) { setErr(e.message); }
  };
  const start = (force) => run(() => processVideo(video.video_id, {
    ...(speakers ? { num_speakers: Number(speakers) } : {}), ...(language ? { language } : {}), ...(force ? { force: true } : {}),
  }));

  // "No speech" is a fact about the video, not a crash: retrying the same file cannot change it
  const failedMsg = job && job.status === 'failed' ? String(job.error || '') : '';
  const noSpeech = /no speech/i.test(failedMsg);
  const silent = noSpeech && /silent/i.test(failedMsg);
  const reason = silent ? 'Its audio track is completely silent. This usually happens with screen recordings made without a microphone or system sound.'
    : 'The audio has sound, but no spoken words were recognised. If the speech is in an Indian language, pick it below and process again.';

  return (
    <div className="proc-wrap">
      <div className="proc">
        <div className="proc-head">
          <div className="name">{video.filename}</div>
          <span className={`badge ${ready ? 'ok' : noSpeech ? 'warn' : jobActive ? 'info' : failedMsg ? 'bad' : ''}`}>
            {ready ? 'Ready' : noSpeech ? 'No speech' : jobActive ? 'Processing' : failedMsg ? 'Failed' : 'Not processed'}
          </span>
        </div>

        {noSpeech ? (
          <div className="nospeech" role="alert">
            <div className="ns-title">{silent ? 'This video has no sound to transcribe' : 'No speech was detected in this video'}</div>
            <div className="ns-text">{reason}</div>
            <ul className="ns-tips">
              <li>{silent ? 'Record again with the microphone or system audio turned on.' : 'Check the video really contains talking.'}</li>
              <li>Or choose another video, a processed one can be asked questions straight away.</li>
            </ul>
          </div>
        ) : (
          <div className="state">{ready ? 'Ready. Ask your question below.' : failedMsg || (status && status.detail) || 'Not processed yet.'}</div>
        )}

        {!jobActive && (
          <div className="proc-ctl">
            {!silent && <>
              <input type="number" min="1" max="20" placeholder="Number of speakers" aria-label="Number of speakers" value={speakers} onChange={(e) => setSpeakers(e.target.value)} />
              <select value={language} aria-label="Language" onChange={(e) => setLanguage(e.target.value)}>
                {LANGS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </>}
            {!ready && !silent && <button className="pill brand" onClick={() => start(false)}>{job && ['failed', 'cancelled'].includes(job.status) ? 'Process again' : 'Process video'}</button>}
            {job && job.status === 'failed' && !noSpeech && <button className="pill" onClick={() => run(() => retryJob(job.job_id))}>Retry failed job</button>}
            {job && job.status === 'cancelled' && !ready && <button className="pill" onClick={() => run(() => retryJob(job.job_id))}>Resume</button>}
            {ready && <button className="pill" onClick={() => start(true)}>Rebuild</button>}
            {silent && <button className="pill solid" onClick={onChooseAnother}>Choose another video</button>}
          </div>
        )}

        {job && !silent && (
          <div style={{ marginTop: 14 }}>
            <div className="stages">
              {STAGES.map(([k, label]) => {
                const st = job.stages && job.stages[k];
                const state = st ? st.state : job.stage === k ? 'running' : 'waiting';
                const known = job.stage_percents && typeof job.stage_percents[k] === 'number';
                let pct = known ? job.stage_percents[k] : (state === 'done' || state === 'skipped' ? 100 : 0);
                if (state === 'done' || state === 'skipped') pct = 100;
                const color = state === 'failed' ? 'var(--err)' : pct >= 100 ? '#34c46e' : '#4fb0ea';
                return (
                  <div className="stage" key={k}>
                    <div className="row" style={{ opacity: state === 'waiting' ? .65 : 1 }}>
                      <span>{label}{state === 'skipped' ? ' (reused)' : ''}</span>
                      <b>{state === 'waiting' ? 'waiting' : pct + '%'}</b>
                    </div>
                    <div className="bar" role="progressbar" aria-label={label} aria-valuenow={pct} aria-valuemin="0" aria-valuemax="100"><div style={{ width: pct + '%', background: color }} /></div>
                  </div>
                );
              })}
            </div>
            {!noSpeech && <div className="note" style={{ color: job.status === 'failed' ? 'var(--err)' : 'rgba(255,255,255,.7)' }}>{job.status === 'failed' ? job.error : job.detail}</div>}
            {jobActive && <button className="pill" style={{ marginTop: 10 }} onClick={() => run(() => cancelJob(job.job_id))}>Cancel</button>}
          </div>
        )}
        {err && <div className="note" style={{ color: 'var(--err)' }}>{err}</div>}
      </div>
    </div>
  );
};

export default ProcessPanel;
