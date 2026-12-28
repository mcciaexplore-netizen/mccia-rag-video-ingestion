import React, { useEffect, useState } from 'react';
import { getSummary } from '../services/api';
import SectionPlayer, { primeAudio } from './SectionPlayer';

const clock = (t) => (t ? new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '');

// Answer text -> blocks. Plain text (older answers): "Title:" lines become headings, "- " lines become bullets.
// Markdown (structured answers, message.format === 'md'): "### Title", "* item", "1. item" and **bold**.
const parse = (text, md = false) => {
  const blocks = [];
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    const last = blocks[blocks.length - 1];
    if (md && /^#{1,6}\s+/.test(line)) {
      blocks.push({ type: 'title', text: line.replace(/^#{1,6}\s+/, '') });
    } else if (md && /^\d+[.)]\s+/.test(line)) {
      const item = line.replace(/^\d+[.)]\s+/, '');
      if (last && last.type === 'list' && last.ordered) last.items.push(item); else blocks.push({ type: 'list', ordered: true, items: [item] });
    } else if (/^[-*\u2022]\s+/.test(line) && (md || !line.startsWith('*'))) {
      const item = line.replace(/^[-*\u2022]\s+/, '');
      if (last && last.type === 'list' && !last.ordered) last.items.push(item); else blocks.push({ type: 'list', items: [item] });
    } else if (!md && line.endsWith(':') && line.length <= 90) {
      blocks.push({ type: 'title', text: line.slice(0, -1) });
    } else {
      blocks.push({ type: 'p', text: line });
    }
  }
  return blocks;
};

// A long answer is cut into several bubbles, like paragraphs of a conversation:
// every heading starts a new bubble, and a very long run of paragraphs is cut into pieces of three.
const toBubbles = (text, md = false) => {
  const groups = [];
  for (const b of parse(text, md)) {
    if (b.type === 'title' || groups.length === 0) groups.push([b]); else groups[groups.length - 1].push(b);
  }
  const out = [];
  for (const g of groups) {
    const head = g[0].type === 'title' ? [g[0]] : [];
    const body = head.length ? g.slice(1) : g;
    if (body.length <= 4) { out.push(g); continue; }
    for (let i = 0; i < body.length; i += 3) out.push([...(i === 0 ? head : []), ...body.slice(i, i + 3)]);
  }
  return out.length ? out : [[{ type: 'p', text: '' }]];
};

// "Label: point" -> bold label, then the point
const lead = (it) => {
  const m = /^([^:]{1,40}):\s+(.+)$/s.exec(it);
  return m ? <><strong className="lead">{m[1]}</strong>{m[2] ? <span className="sep">: </span> : null}{m[2]}</> : it;
};

// **bold** -> <strong>; everything else stays plain text (never HTML), so an answer can not inject markup
const inline = (t) => String(t).split(/(\*\*[^*]+\*\*)/g).map((p, i) => (/^\*\*[^*]+\*\*$/.test(p) ? <strong key={i}>{p.slice(2, -2)}</strong> : p));

const Blocks = ({ blocks, md }) => (
  <div className={'mtext' + (md ? ' md' : '')}>
    {blocks.map((b, i) => b.type === 'title' ? (
      <div key={i} className="h">{b.text}</div>
    ) : b.type === 'list' ? (
      b.ordered
        ? <ol key={i}>{b.items.map((it, j) => <li key={j}>{inline(it)}</li>)}</ol>
        : <ul key={i}>{b.items.map((it, j) => <li key={j}>{md ? inline(it) : lead(it)}</li>)}</ul>
    ) : (
      <p key={i}>{md ? inline(b.text) : b.text}</p>
    ))}
  </div>
);

// ---- which part of the video each bubble comes from -------------------------------------------------------------
const STOP = new Set('this that with from they them their there have been were what when which will would about into also than then these those some such more most very just your you and the for are was but not can has had its how why who our out all any one two'.split(' '));
const wordsOf = (t) => new Set((String(t || '').toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).filter((w) => w.length > 3 && !STOP.has(w)));
const bubbleText = (blocks) => blocks.map((b) => (b.type === 'list' ? b.items.join(' ') : b.text)).join(' ');
const hms = (sec) => { const s = Math.max(0, Math.round(sec || 0)); return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map((n) => String(n).padStart(2, '0')).join(':'); };
const secOf = (t) => { const p = String(t || '').split(':').map(Number); return p.length === 3 && p.every((x) => !Number.isNaN(x)) ? p[0] * 3600 + p[1] * 60 + p[2] : undefined; };
// older saved answers carry the end only as "HH:MM:SS": turn it into seconds so the player cuts the whole section, not one second
const spanOf = (c) => ({ ...c, from: c.start || hms(c.start_sec), to: c.end || hms(c.end_sec), end_sec: c.end_sec != null ? c.end_sec : secOf(c.end), start_sec: c.start_sec != null ? c.start_sec : secOf(c.start) });

// The video overview (its sections have a start and an end) is fetched once per video; whole-video answers are written from it.
const summaries = new Map();
const loadSections = (videoId) => {
  if (!videoId) return Promise.resolve([]);
  if (!summaries.has(videoId)) summaries.set(videoId, getSummary(videoId).then((d) => (d && d.sections) || []).catch(() => { summaries.delete(videoId); return []; }));
  return summaries.get(videoId);
};

// The passages (overview sections or found passages) that this bubble's words overlap with most, best first.
const matchesFor = (blocks, candidates) => {
  const mine = wordsOf(bubbleText(blocks));
  if (mine.size < 4) return [];
  const scored = candidates.map((c) => {
    const theirs = wordsOf(c.summary || c.text);
    let hit = 0; mine.forEach((w) => { if (theirs.has(w)) hit++; });
    return { c, score: hit / mine.size };
  }).filter((x) => x.score >= 0.12).sort((a, b) => b.score - a.score);
  if (!scored.length) return [];
  return scored.filter((x) => x.score >= scored[0].score * 0.6).slice(0, 3).map((x) => spanOf(x.c)).sort((a, b) => (a.start_sec || 0) - (b.start_sec || 0));
};

// The first transcript section the bubble was built from, then "+N" for the others; a click plays them in the original video.
const Chips = ({ spans, onOpen }) => (
  <button type="button" className="ts-chips" onClick={onOpen} title="Play this part of the original video">
    <span className="ts-chip range">{spans[0].from}<i aria-hidden="true">&ndash;</i>{spans[0].to}</span>
    {spans.length > 1 && <span className="ts-chip more">+{spans.length - 1}</span>}
  </button>
);

const BotBubble = ({ blocks, first, lastOne, message, spans, videoId, md }) => {
  const [open, setOpen] = useState(false);
  return (
    <div className={'bubble' + (first ? ' first' : '') + (lastOne ? ' last' : '')}>
      {first && <div className="who">MCCIA Assistant</div>}
      <Blocks blocks={blocks} md={md} />
      {lastOne && message.wholeVideo && <div className="meta">Based on the overview of the whole video.</div>}
      {lastOne && message.retrieval && message.retrieval.tools && message.retrieval.tools.length > 0 && (
        <div className="meta">Looked deeper with: {[...new Set(message.retrieval.tools.map((t) => t.tool.replace(/_/g, ' ')))].join(', ')}.</div>
      )}
      {lastOne && message.filteredBy && <div className="meta">Only passages where {message.filteredBy.join(', ')} speaks were used.</div>}
      {lastOne && <div className="foot"><span className="mtime">{clock(message.at)}</span></div>}
      {spans.length > 0 && <Chips spans={spans} onOpen={() => { primeAudio(); setOpen(true); }} />}
      {open && spans.length > 0 && <SectionPlayer videoId={videoId} spans={spans} onClose={() => setOpen(false)} />}
    </div>
  );
};

// One message: the user's question on the right (purple), the assistant's answer on the left in one or more bubbles.
// Every bubble that can be traced to a part of the video gets a "from - to" chip over its lower-right edge.
const ChatBubble = ({ message, videoId }) => {
  const [sections, setSections] = useState([]);
  const isBot = message.role !== 'user';
  const wantSections = isBot && !!message.wholeVideo;
  useEffect(() => {
    let alive = true;
    if (wantSections) loadSections(videoId).then((x) => { if (alive) setSections(x); });
    return () => { alive = false; };
  }, [wantSections, videoId]);

  if (!isBot) {
    return (
      <div className="msg me">
        <div className="bubble">
          <div className="mtext"><p>{message.content}</p></div>
          <div className="mtime">{clock(message.at)}</div>
        </div>
      </div>
    );
  }

  const sources = message.sources || [];
  const md = message.format === 'md';
  const bubbles = toBubbles(message.content, md);
  const pool = [...sections, ...sources];
  return (
    <div className="msg bot">
      <span className="mav" aria-hidden="true">M</span>
      <div className="stack">
        {bubbles.map((blocks, i) => {
          const lastOne = i === bubbles.length - 1;
          let spans = pool.length ? matchesFor(blocks, pool) : [];
          if (!spans.length && lastOne && sources.length) spans = [...sources].sort((a, b) => (b.score || 0) - (a.score || 0)).slice(0, 3).map(spanOf).sort((a, b) => (a.start_sec || 0) - (b.start_sec || 0));  // a short answer: its found passages
          return <BotBubble key={i} blocks={blocks} first={i === 0} lastOne={lastOne} message={message} spans={spans} videoId={videoId} md={md} />;
        })}
      </div>
    </div>
  );
};

export default ChatBubble;








