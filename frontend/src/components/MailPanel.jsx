import React, { useCallback, useEffect, useRef, useState } from 'react';
import { IoMailOutline, IoMailUnreadOutline, IoCreateOutline, IoLogOutOutline, IoClose, IoChevronBack, IoAttachOutline, IoRefresh } from 'react-icons/io5';
import { mailOverview, mailFolders, mailMessages, mailMessage, mailDraft, mailSend, mailDisconnect } from '../services/api';

// The "/mail" window: read your Zoho Mailbox and write mail without leaving the chat.
//   - List -> click a message to read it (shown as plain text). The search box looks through the whole mailbox.
//   - Writing is always TWO steps: "Review" shows exactly what will go out, and only "Send now" sends it. Change a letter after the review and it must be reviewed again.
const when = (ms) => {
  if (!ms) return '';
  const d = new Date(ms), now = new Date();
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
};
const EMPTY = { to: '', cc: '', subject: '', body: '' };
const memo = { ov: null, folders: null, list: null }; // what the window showed last time (this page load)
const keep = { ov: (o) => { memo.ov = o; }, folders: (f) => { memo.folders = f; }, list: (l) => { memo.list = l; } };

const MailPanel = ({ onClose, onDisconnected }) => {
  const [ov, setOv] = useState(memo.ov);
  const [folders, setFolders] = useState(memo.folders || []);
  const [folder, setFolder] = useState('');
  const [q, setQ] = useState('');
  const [list, setList] = useState(memo.list); // { items, next }
  const [view, setView] = useState('list'); // 'list' | 'read' | 'write' | 'review' | 'sent'
  const [msg, setMsg] = useState(null); // { item, text, truncated }
  const [form, setForm] = useState(EMPTY);
  const [review, setReview] = useState(null); // { confirm_token, preview }
  const [err, setErr] = useState('');
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  const seq = useRef(0);

  const fail = useCallback((e) => {
    if (!alive.current) return;
    setFailed(!e.code || e.code === 'zoho_unreachable' || e.code === 'busy');
    setErr(e.code === 'not_connected' ? 'Zoho Mail is not connected any more. Turn the connector off and on again.' : e.message || 'Something went wrong.');
  }, []);

  const loadList = useCallback(async (f, query, start = 1) => {
    const my = ++seq.current;
    try {
      const d = await mailMessages(f, query, start);
      if (!alive.current || my !== seq.current) return;
      setList((old) => (start > 1 && old ? { ...d, items: [...old.items, ...d.items] } : d));
      if (start === 1 && !query) keep.list(d);
      setErr(''); setFailed(false);
    } catch (e) { if (alive.current && my === seq.current) { setList((old) => old || { items: [], next: 0 }); fail(e); } }
  }, [fail]);

  const openUp = useCallback(async () => {
    try {
      const o = await mailOverview();
      if (!alive.current) return;
      keep.ov(o); setOv(o); setErr(''); setFailed(false);
      if (!o.connected) { setErr('Zoho Mail is not connected any more. Turn the connector off and on again.'); return; }
      loadList('', '');
      mailFolders().then((d) => { if (alive.current) { keep.folders(d.folders); setFolders(d.folders); } }).catch(() => {});
    } catch (e) { fail(e); }
  }, [fail, loadList]);

  useEffect(() => {
    alive.current = true;
    const t = setTimeout(openUp, 0);
    return () => { alive.current = false; clearTimeout(t); };
  }, [openUp]);

  const search = (e) => { e.preventDefault(); setView('list'); setList(null); loadList(folder, q.trim()); };
  const pickFolder = (id) => { setFolder(id); setQ(''); setView('list'); setList(null); loadList(id, ''); };
  const refresh = () => { setList(null); setErr(''); loadList(folder, q.trim()); };
  const retry = () => { setErr(''); setFailed(false); if (!ov || !ov.connected) openUp(); else refresh(); };

  const read = async (item) => {
    setMsg({ item, text: '', truncated: false }); setView('read'); setErr('');
    try {
      const d = await mailMessage(item.folder, item.id);
      if (alive.current) { setMsg({ item, text: d.text, truncated: d.truncated }); setList((o) => (o ? { ...o, items: o.items.map((m) => (m.id === item.id ? { ...m, unread: false } : m)) } : o)); }
    } catch (e) { fail(e); }
  };
  const reply = () => {
    const s = msg.item.subject || '';
    setForm({ to: msg.item.from || '', cc: '', subject: /^re:/i.test(s) ? s : 'Re: ' + s, body: '' });
    setReview(null); setView('write');
  };
  const edit = (k) => (e) => { setForm((f) => ({ ...f, [k]: e.target.value })); setReview(null); };

  const doReview = async (e) => {
    e.preventDefault(); setBusy(true); setErr('');
    try { const d = await mailDraft(form); if (alive.current) { setReview(d); setView('review'); } } catch (x) { fail(x); } finally { if (alive.current) setBusy(false); }
  };
  const doSend = async () => {
    if (busy || !review) return;
    setBusy(true); setErr('');
    try { await mailSend(form, review.confirm_token); if (alive.current) { setView('sent'); setForm(EMPTY); setReview(null); } } catch (x) { fail(x); } finally { if (alive.current) setBusy(false); }
  };
  const disconnect = async () => {
    try { await mailDisconnect(); } catch { /* best effort: the server forgets it either way */ }
    memo.ov = null; memo.folders = null; memo.list = null;
    if (onDisconnected) onDisconnected();
  };

  const items = list ? list.items : [];
  const p = review && review.preview;
  return (
    <div className="vmenu dmenu mini" role="dialog" aria-label="Zoho Mail">
      <div className="dhead">
        <div><strong>/mail</strong> <span className="dsub">{ov && ov.email ? ov.email : 'Zoho Mail'}</span></div>
        <button type="button" className="dico" title="Write a mail" aria-label="Write a mail" onClick={() => { setView('write'); setReview(null); setErr(''); }}><IoCreateOutline /></button>
        <button type="button" className="dico" title="Refresh" aria-label="Refresh" onClick={() => { setView('list'); refresh(); }}><IoRefresh /></button>
        <button type="button" className="dico" title="Disconnect Zoho Mail" aria-label="Disconnect Zoho Mail" onClick={disconnect}><IoLogOutOutline /></button>
        <button type="button" className="dico" title="Close" aria-label="Close" onClick={onClose}><IoClose /></button>
      </div>
      <div className="dbody">
        {err && <div className="derr" role="alert">{err}{failed && <> <button type="button" className="dbtn ghost" style={{ marginLeft: 8 }} onClick={retry}>Try again</button></>}</div>}

        {view === 'list' && (
          <div>
            <form className="mrow" onSubmit={search}>
              <select className="dsearch msel" value={folder} onChange={(e) => pickFolder(e.target.value)} aria-label="Folder">
                <option value="">Inbox</option>
                {folders.filter((f) => f.type.toLowerCase() !== 'inbox').map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
              </select>
              <input className="dsearch" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search all mail..." aria-label="Search mail" maxLength={200} />
            </form>
            {!list && !err && <div className="dhelp">Loading your mail...</div>}
            {list && !items.length && !err && <div className="dhelp">{q ? 'Nothing matched your search.' : 'This folder is empty.'}</div>}
            {items.map((m) => (
              <button key={m.folder + m.id} type="button" className={'drow mail' + (m.unread ? ' unread' : '')} onClick={() => read(m)}>
                <span className="ic">{m.unread ? <IoMailUnreadOutline /> : <IoMailOutline />}</span>
                <div className="dname">
                  <span className="ellipsis msub" title={m.subject}>{m.subject}</span>
                  <span className="dmeta ellipsis">{m.sender}{m.summary ? ' — ' + m.summary : ''}</span>
                </div>
                <span className="dmeta mwhen">{m.attachment && <IoAttachOutline />} {when(m.time)}</span>
              </button>
            ))}
            {list && list.next > 0 && <button type="button" className="dbtn more" onClick={() => loadList(folder, q.trim(), list.next)}>Load more</button>}
          </div>
        )}

        {view === 'read' && msg && (
          <div>
            <div className="dactions"><button type="button" className="dbtn ghost" onClick={() => setView('list')}><IoChevronBack style={{ verticalAlign: '-2px' }} /> Back</button>
              <button type="button" className="dbtn" onClick={reply}>Reply</button></div>
            <div className="msub2">{msg.item.subject}</div>
            <div className="dmeta" style={{ padding: '0 10px 6px' }}>From {msg.item.sender || msg.item.from} · {when(msg.item.time)}</div>
            <pre className="mtext">{msg.text || (err ? '' : 'Loading...')}</pre>
            {msg.truncated && <div className="dmeta" style={{ padding: '0 10px 8px' }}>This message is long, so only the first part is shown.</div>}
          </div>
        )}

        {view === 'write' && (
          <form onSubmit={doReview} className="mform">
            <input className="dsearch" value={form.to} onChange={edit('to')} placeholder="To (separate with commas)" aria-label="To" required maxLength={2000} />
            <input className="dsearch" value={form.cc} onChange={edit('cc')} placeholder="Cc (optional)" aria-label="Cc" maxLength={2000} />
            <input className="dsearch" value={form.subject} onChange={edit('subject')} placeholder="Subject" aria-label="Subject" maxLength={300} />
            <textarea className="dsearch mbody" value={form.body} onChange={edit('body')} placeholder="Write your message..." aria-label="Message" maxLength={100000} />
            <div className="dactions"><button type="submit" className="dbtn" disabled={busy}>{busy ? 'Checking...' : 'Review'}</button>
              <button type="button" className="dbtn ghost" onClick={() => setView('list')}>Cancel</button></div>
            <div className="dmeta" style={{ padding: '2px 10px' }}>Nothing is sent until you press “Send now” on the next screen.</div>
          </form>
        )}

        {view === 'review' && p && (
          <div>
            <div className="dsec">Check before sending</div>
            <div className="mprev">
              <div><b>From</b> {p.from}</div>
              <div><b>To</b> {p.to.join(', ')}</div>
              {p.cc.length > 0 && <div><b>Cc</b> {p.cc.join(', ')}</div>}
              <div><b>Subject</b> {p.subject || '(no subject)'}</div>
              <pre className="mtext">{p.body}</pre>
            </div>
            <div className="dactions"><button type="button" className="dbtn" disabled={busy} onClick={doSend}>{busy ? 'Sending...' : 'Send now'}</button>
              <button type="button" className="dbtn ghost" disabled={busy} onClick={() => setView('write')}>Edit</button></div>
          </div>
        )}

        {view === 'sent' && (
          <div>
            <div className="dhelp">Your mail was sent.</div>
            <div className="dactions"><button type="button" className="dbtn" onClick={() => { setView('list'); refresh(); }}>Back to mail</button></div>
          </div>
        )}
      </div>
      <div className="dfoot">Reads your Zoho Mailbox. Sending always needs your confirmation here.</div>
    </div>
  );
};

export default MailPanel;
