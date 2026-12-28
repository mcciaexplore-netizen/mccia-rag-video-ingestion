import React, { useMemo, useState } from 'react';
import {
  IoAdd, IoChatbubbleOutline, IoFilmOutline, IoPinOutline, IoPin, IoTrashOutline,
  IoCloudUploadOutline, IoInformationCircleOutline,
} from 'react-icons/io5';
import PanelIcon from './PanelIcon';

const STATE = {
  ready: { label: 'Ready', cls: 'ok', tip: 'ready to ask' },
  processing: { label: 'Processing', cls: 'warn', tip: 'being processed' },
  failed: { label: 'Failed', cls: 'bad', tip: 'processing failed' },
  nospeech: { label: 'No speech', cls: 'warn', tip: 'no speech found (silent or speechless audio)' },
  cancelled: { label: 'Stopped', cls: 'warn', tip: 'processing was cancelled' },
  new: { label: 'New', cls: '', tip: 'not processed yet' },
};

const DAY = 86400000;
const GROUPS = ['Today', 'Yesterday', 'Previous 7 days', 'Previous 30 days', 'Older'];

const groupOf = (t) => {
  const start = new Date(); start.setHours(0, 0, 0, 0);
  const d = start.getTime() - t;
  if (d <= 0) return GROUPS[0];
  if (d <= DAY) return GROUPS[1];
  if (d <= 7 * DAY) return GROUPS[2];
  if (d <= 30 * DAY) return GROUPS[3];
  return GROUPS[4];
};

// Left bar: logo, New chat, Pinned, Videos, Recent chats (grouped by day), Quick actions, server status.
const ConversationSidebar = ({
  items, activeId, locked, pendingIds = {}, onToggle, onNew, onOpen, onDelete, onPin,
  videos, currentVideo, loadingVideo, onPickVideo, onUpload, onDetails, onClearAll, online, hasVideo, user, onSignIn, onSignOut,
}) => {
  const [q, setQ] = useState('');

  const { pinned, groups } = useMemo(() => {
    const s = q.trim().toLowerCase();
    const list = s ? items.filter((c) => c.title.toLowerCase().includes(s) || c.messages.some((m) => m.content && m.content.toLowerCase().includes(s))) : items;
    const out = {};
    list.filter((c) => !c.pinned).forEach((c) => { (out[groupOf(c.updated)] ||= []).push(c); });
    return { pinned: list.filter((c) => c.pinned), groups: GROUPS.filter((g) => out[g]).map((g) => [g, out[g]]) };
  }, [items, q]);

  const confirmDelete = (e, id) => { e.stopPropagation(); if (window.confirm('Delete this conversation?')) onDelete(id); };
  const open = (id) => { if (!locked) onOpen(id); };
  const keyOpen = (id) => (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(id); } };

  const Row = (c) => {
    const active = c.id === activeId;
    return (
      <div key={c.id} role="button" tabIndex={0} className={`sb-row${active ? ' on' : ''}${locked ? ' locked' : ''}`}
        onClick={() => open(c.id)} onKeyDown={keyOpen(c.id)} title={c.video ? c.video.filename : ''}>
        <span className="ri"><IoChatbubbleOutline /></span>
        <span className="ellipsis" style={{ flex: 1 }}>{c.title}</span>
        {pendingIds[c.id] && <span className="spin" role="status" aria-label="Answer is being prepared" title="Answer is being prepared" style={{ marginRight: 0 }} />}
        {!locked && <>
          <button className="ico-btn pin" title={c.pinned ? 'Unpin' : 'Pin'} aria-label={c.pinned ? 'Unpin chat' : 'Pin chat'} onClick={(e) => { e.stopPropagation(); onPin(c.id); }}>{c.pinned ? <IoPin /> : <IoPinOutline />}</button>
          <button className="ico-btn del" title="Delete chat" aria-label="Delete chat" onClick={(e) => confirmDelete(e, c.id)}><IoTrashOutline /></button>
        </>}
      </div>
    );
  };

  return (
    <aside className="sidebar" aria-label="Chats and videos">
      <div className="sb-head">
        <span className="logo-sq">M</span>
        <span className="brand-name ellipsis">MCCIA Video RAG</span>
        <button className="ico-btn" title="Close sidebar" aria-label="Close sidebar" onClick={onToggle}><PanelIcon /></button>
      </div>

      <div className="sb-top">
        <button className="sb-new" onClick={onNew} disabled={locked}><IoAdd size={18} /> New chat</button>
        <input className="sb-filter" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter chats..." aria-label="Filter chats" type="search" />
      </div>

      <nav className="sb-nav">
        {pinned.length > 0 && (
          <>
            <div className="sb-label">Pinned</div>
            {pinned.map((c) => (
              <div key={c.id} role="button" tabIndex={0} className={`sb-pinned${c.id === activeId ? ' on' : ''}`} onClick={() => open(c.id)} onKeyDown={keyOpen(c.id)}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="t ellipsis">{c.title}</div>
                  <div className="m ellipsis">{c.messages.length} messages{c.video ? ` · ${c.video.filename}` : ''}</div>
                </div>
                {pendingIds[c.id] && <span className="spin" role="status" aria-label="Answer is being prepared" style={{ marginRight: 0 }} />}
                {!locked && <button className="ico-btn" title="Unpin" aria-label="Unpin chat" onClick={(e) => { e.stopPropagation(); onPin(c.id); }}><IoPin /></button>}
              </div>
            ))}
          </>
        )}

        {videos && videos.length > 0 && (
          <>
            <div className="sb-label">Videos</div>
            {(videos || []).map((v) => {
              const on = currentVideo && currentVideo.filename === v.filename;
              const st = STATE[v.state] || STATE.new;
              const loading = loadingVideo === v.filename;
              return (
                <button key={v.filename} className={`sb-row${on ? ' on' : ''}${locked ? ' locked' : ''}${loading ? ' busy' : ''}`} onClick={() => !locked && !loading && onPickVideo(v.filename)}
                  title={`${v.filename} (${v.size_mb} MB) - ${st.tip}${v.detail ? ': ' + v.detail : ''}`}>
                  <span className="ri"><IoFilmOutline /></span>
                  <span className="ellipsis" style={{ flex: 1 }}>{v.filename.replace(/\.[^.]+$/, '')}</span>
                  {loading ? <span className="spin" aria-label="Opening" /> : <span className={`vstat ${st.cls}`}>{v.state === 'processing' ? v.percent + '%' : st.label}</span>}
                </button>
              );
            })}
          </>
        )}

        <div className="sb-label">Recent</div>
        {groups.length === 0 && pinned.length === 0 && <div className="sb-empty">{q ? 'No chats match your filter.' : 'Your chats will appear here.'}</div>}
        {groups.map(([name, list]) => (
          <div key={name}>
            {(groups.length > 1 || name !== 'Today') && <div className="sb-sub">{name}</div>}
            {list.map(Row)}
          </div>
        ))}

        <div className="sb-label">Quick actions</div>
        <button className="sb-row" onClick={onUpload}><span className="ri"><IoCloudUploadOutline /></span><span style={{ flex: 1 }}>Upload video</span></button>
        <button className="sb-row" onClick={onDetails} disabled={!hasVideo} style={{ opacity: hasVideo ? 1 : .5 }}><span className="ri"><IoInformationCircleOutline /></span><span style={{ flex: 1 }}>Video details</span></button>
        <button className="sb-row" onClick={onClearAll} disabled={locked || items.length === 0} style={{ opacity: items.length ? 1 : .5 }}><span className="ri"><IoTrashOutline /></span><span style={{ flex: 1 }}>Clear history</span></button>
      </nav>

      <div className="sb-foot">
        <span className="avatar">{user ? (user.name || user.email).slice(0, 2).toUpperCase() : 'MC'}</span>
        <div style={{ minWidth: 0, flex: 1 }}>
          <div className="who ellipsis" title={user ? user.email : undefined}>{user ? user.name : 'Assistant'}</div>
          <div className="st ellipsis"><span className={`dot ${online === false ? 'bad' : online ? 'ok' : ''}`} style={{ display: 'inline-block', width: 7, height: 7, marginRight: 6 }} />{online === false ? 'Server offline' : user ? user.email : online ? 'Online, replies instantly' : 'Connecting...'}</div>
        </div>
        {user
          ? <button type="button" className="sb-auth" onClick={onSignOut}>Sign out</button>
          : <button type="button" className="sb-auth primary" onClick={onSignIn}>Sign in</button>}
      </div>
    </aside>
  );
};

export default ConversationSidebar;

