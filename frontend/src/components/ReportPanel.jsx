import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { IoRefresh, IoDocumentTextOutline, IoCloudDownloadOutline } from 'react-icons/io5';
import { reportDraft, reportCompose, reportDownload } from '../services/api';

// **bold** inside report text
const inline = (text) => String(text).split(/(\*\*[^*]+\*\*)/g).map((p, i) => (p.startsWith('**') && p.endsWith('**') ? <strong key={i}>{p.slice(2, -2)}</strong> : p));

const Block = ({ b }) => {
  if (typeof b === 'string') return <p>{inline(b)}</p>;
  if (b.type === 'h2') return <h4 className="rp-h2">{inline(b.text)}</h4>;
  if (b.type === 'bullets') return <ul>{b.items.map((x, i) => <li key={i}>{inline(x)}</li>)}</ul>;
  if (b.type === 'numbered') return <ol>{b.items.map((x, i) => <li key={i}>{inline(x)}</li>)}</ol>;
  if (b.type === 'quote') return <blockquote className="rp-quote">{inline(b.text)}</blockquote>;
  if (b.type === 'callout') return <div className="rp-callout">{inline(b.text)}</div>;
  return <p>{inline(b.text)}</p>;
};

const clock = (t) => { try { return new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); } catch { return ''; } };

// The "Report" tab: a management-level report of the WHOLE chat that keeps itself up to date while the chat grows, and can be downloaded as a Word file.
const ReportPanel = ({ convId, chat, videoTitle, busy, sessionId, live: liveOn, tick, working, notify }) => {
  const [draft, setDraft] = useState(null);
  const [loaded, setLoaded] = useState(!convId); // the panel is re-created for every chat (key), so no state needs resetting
  const [writing, setWriting] = useState(false);
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  const turns = useMemo(() => chat.filter((m) => m && m.content && !m.error), [chat]);
  const count = turns.length;
  const payload = useCallback(() => chat.map((m) => ({ role: m.role, content: m.content, error: !!m.error,
    sources: (m.sources || []).slice(0, 4).map((s) => ({ start: s.start, end: s.end })) })), [chat]);
  const payloadRef = useRef(payload);
  useEffect(() => { payloadRef.current = payload; });
  const writeRef = useRef(null);
  const timer = useRef(null);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; clearTimeout(timer.current); }; }, []);

  // the saved report of this chat appears at once
  useEffect(() => {
    if (!convId) return undefined;
    let ok = true;
    reportDraft(convId).then((d) => { if (ok) setDraft(d.draft); }).catch(() => {}).finally(() => { if (ok) setLoaded(true); });
    return () => { ok = false; };
  }, [convId]);

  const write = useCallback(async (force) => {
    if (!convId) return;
    setWriting(true); setErr('');
    try {
      const r = await reportCompose(convId, payloadRef.current(), videoTitle || '', !!force, sessionId);
      if (!live.current) return;
      setDraft(r.draft);
      if (r.status === 'throttled') { clearTimeout(timer.current); timer.current = setTimeout(() => writeRef.current && writeRef.current(false), 21000); } // too soon after the last writing: once more shortly
    } catch (e) { if (live.current) setErr(e.message); } finally { if (live.current) setWriting(false); }
  }, [convId, videoTitle, sessionId]);
  useEffect(() => { writeRef.current = write; });

  // a /report command just changed the report: show the new version at once
  useEffect(() => {
    if (!tick || !convId) return;
    reportDraft(convId).then((d) => { if (live.current && d.draft) setDraft(d.draft); }).catch(() => {});
  }, [tick, convId]);

  // The server updates the report by itself after every answer while the Report switch is on (from its saved chat and its context memory),
  // so while this tab is open it just looks for the newest version every few seconds.
  useEffect(() => {
    if (!convId || !loaded) return undefined;
    const id = setInterval(() => {
      if (document.hidden) return;
      reportDraft(convId).then((d) => { if (live.current && d.draft) setDraft((cur) => (!cur || d.draft.updated > cur.updated ? d.draft : cur)); }).catch(() => {});
    }, 6000);
    return () => clearInterval(id);
  }, [convId, loaded]);

  // AUTO UPDATE (fallback): once the chat has a question and an answer, write the report; later, when two or more new messages have arrived, refresh it
  // (after the answer is finished and a few quiet seconds, so it is not rewritten for every message).
  useEffect(() => {
    clearTimeout(timer.current);
    if (!convId || !loaded || busy || count < 2) return undefined;
    if (draft && count - draft.msg_count < 2) return undefined;
    if (err) return undefined; // a failed writing is not repeated by itself; "Refresh" tries again
    timer.current = setTimeout(() => write(false), liveOn ? 14000 : draft ? 6000 : 700); // with the switch on, the server's own update gets a head start
    return () => clearTimeout(timer.current);
  }, [convId, loaded, busy, count, draft, err, write, liveOn]);

  const download = async () => {
    setSaving(true);
    try { await reportDownload(convId); } catch (e) { notify(e.message); } finally { setSaving(false); }
  };

  if (!convId || count < 2) {
    return <div className="rp-empty"><IoDocumentTextOutline size={30} /><b>Your report writes itself here</b>
      <span>Ask a few questions about your video. When the chat has an answer, a management report with headings and sections appears in this tab, and it keeps updating as you chat.</span></div>;
  }
  const rep = draft && draft.report;
  const behind = draft ? count - draft.msg_count : 0;
  return (
    <div className="rp">
      <div className="rp-bar">
        <div className="rp-state" aria-live="polite">
          {working ? <><span className="spin" /> Applying your command...</>
            : writing ? <><span className="spin" /> Writing the report...</>
            : rep ? <>{liveOn ? 'Live' : 'Up to date'} at {clock(draft.updated)} &middot; {draft.msg_count} messages{behind >= 2 ? <em> &middot; {behind} new</em> : null}</>
            : 'Preparing...'}
        </div>
        <button className="small rp-refresh" onClick={() => write(true)} disabled={writing || busy} title="Write the report again from the whole chat"><IoRefresh /> Refresh</button>
      </div>
      {err && <div className="rp-err">{err}</div>}
      {draft && draft.instructions && draft.instructions.length > 0 && (
        <div className="rp-instr"><b>Your standing instructions</b>{draft.instructions.map((x, i) => <span key={i} className="rp-chip">{x}</span>)}<em>Change them with /report ...</em></div>
      )}
      {rep && (
        <article className="rp-doc">
          <h2 className="rp-title">{rep.title}</h2>
          {rep.subtitle && <div className="rp-sub">{rep.subtitle}</div>}
          {rep.meta && rep.meta.length > 0 && <dl className="rp-meta">{rep.meta.map(([k, v]) => <React.Fragment key={k}><dt>{k}</dt><dd>{v}</dd></React.Fragment>)}</dl>}
          {rep.sections.map((s, i) => (
            <section key={i}>
              {s.heading && <h3 className="rp-h1">{s.heading}</h3>}
              {s.blocks.map((b, j) => <Block key={j} b={b} />)}
            </section>
          ))}
          {rep.footer && <div className="rp-foot">{rep.footer}</div>}
        </article>
      )}
      {rep && (
        <div className="rp-actions">
          <button className="small solid" onClick={download} disabled={saving || writing || (behind >= 2 && !err)}
            title={behind >= 2 ? 'The report is being brought up to date' : 'Download this report as a Word document'}>
            {saving ? <span className="spin" /> : <IoCloudDownloadOutline />} Download Word document
          </button>
        </div>
      )}
    </div>
  );
};

export default ReportPanel;
