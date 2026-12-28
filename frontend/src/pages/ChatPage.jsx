import React, { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { IoDocumentTextOutline, IoListOutline, IoPeopleOutline, IoSearchOutline } from 'react-icons/io5';
import Header from '../components/Header';
import BackdropFX from '../components/BackdropFX';
import BlurText from '../components/BlurText';
import ProcessPanel from '../components/ProcessPanel';
import SidePanel from '../components/SidePanel';
import Thinking from '../components/Thinking';
import ChatBubble from '../components/ChatBubble';
import AddVideoModal from '../components/AddVideoModal';
import ChatInput from '../components/ChatInput';
import Toast from '../components/Toast';
import AuthModal from '../components/AuthModal';
import DrivePanel from '../components/DrivePanel';
import MailPanel from '../components/MailPanel';
import ConversationSidebar from '../components/ConversationSidebar';
import { authConfig, meApi, getToken, askQuestion, askQuestionStream, listConnectors, driveStatus, driveConnect, mailOverview, mailConnect, reportCommand, youtubeImport, youtubeState, youtubeCancel, processVideo, clearSession, videoStatus, uploadVideo, listVideos, selectVideo, health, deleteConversationApi, deleteAllConversationsApi, patchConversationApi } from '../services/api';
import { whenSynced, syncFromServer } from '../services/sync';
import { signOut } from '../services/account';
import {
  listConversations, getConversation, saveConversation, deleteConversation,
  newId, makeTitle, getActive, setActive, togglePin,
} from '../services/conversations';

const MOBILE = '(max-width: 899px)';
const useMedia = (q) => {
  const [m, setM] = useState(() => window.matchMedia(q).matches);
  useEffect(() => {
    const mq = window.matchMedia(q);
    const f = () => setM(mq.matches);
    f(); mq.addEventListener('change', f);
    return () => mq.removeEventListener('change', f);
  }, [q]);
  return m;
};

const dayLabel = (t) => {
  const d = new Date(t); const now = new Date();
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  return days === 0 ? 'Today' : days === 1 ? 'Yesterday' : d.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' });
};

const SUGGESTIONS = [
  { icon: IoDocumentTextOutline, label: 'Summarise the video', text: 'Give me a short summary of this video.' },
  { icon: IoListOutline, label: 'List the key takeaways', text: 'What are the key takeaways from this video?' },
  { icon: IoPeopleOutline, label: 'Who is speaking?', text: 'Who are the speakers in this video and what are their roles?' },
  { icon: IoSearchOutline, label: 'Find a topic', text: 'Where in the video do they talk about ' },
];

const load = (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };

// what the page shows on the first load: the conversation that was open last time, exactly as it was
const first = (() => {
  let cache;
  return () => {
    if (!cache) {
      const id = getActive();
      const conv = id && getConversation(id);
      cache = conv
        ? { video: conv.video, chat: conv.messages, sessionId: conv.sessionId, convId: conv.id }
        : { video: load('mccia.video'), chat: [], sessionId: null, convId: null };
    }
    return cache;
  };
})();

// The text of a streamed answer arrives in pieces of a sentence or so; this types it out smoothly and always catches up quickly.
const Typed = ({ text }) => {
  const [n, setN] = useState(0);
  const target = useRef(text.length);
  target.current = text.length;
  useEffect(() => {
    let raf;
    const tick = () => {
      setN((cur) => {
        if (cur > target.current) return target.current; // a wider search restarted the answer
        const gap = target.current - cur;
        return gap > 0 ? cur + Math.max(2, Math.ceil(gap / 6)) : cur;
      });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);
  return <ChatBubble message={{ role: 'bot', content: text.slice(0, Math.min(n, text.length)).replace(/\*\*|__|`/g, '') }} />;
};

const ALL_VIDEOS = { video_id: '__all__', filename: 'All videos' }; // asks every processed video at once

const ChatPage = () => {
  const [video, setVideo] = useState(() => first().video);
  const [statusMap, setStatusMap] = useState({}); // video id -> last known status, so switching chats never blanks it
  const [panel, setPanel] = useState(false);
  const [chat, setChat] = useState(() => first().chat);
  const [sessionId, setSessionId] = useState(() => first().sessionId);
  const [convId, setConvId] = useState(() => first().convId);
  const [convos, setConvos] = useState(() => listConversations());
  const [sidebar, setSidebar] = useState(() => !window.matchMedia(MOBILE).matches && localStorage.getItem('mccia.sidebar') !== 'closed');
  const [videos, setVideos] = useState([]);
  // accounts: who is signed in (null = a guest), whether the server demands sign-in, and the sign-in window
  const [authCfg, setAuthCfg] = useState(null);
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(!getToken()); // false while a stored sign-in is being checked
  const [authOpen, setAuthOpen] = useState(false);
  const [driveOpen, setDriveOpen] = useState(() => { try { return new URLSearchParams(window.location.search).get('drive') === 'connected'; } catch { return false; } }); // coming back from Google
  const [mailOpen, setMailOpen] = useState(() => { try { return new URLSearchParams(window.location.search).get('mail') === 'connected'; } catch { return false; } }); // coming back from Zoho
  const [mailOn, setMailOn] = useState(false); // true once the mailbox is known to be connected
  const [reportBusy, setReportBusy] = useState(false); // a /report command is being applied
  const [reportTick, setReportTick] = useState(0); // goes up when a command changed the report, so the Report tab shows it at once
  const [panelTab, setPanelTab] = useState(null); // which Details tab to open ({name, n}); /report opens "report"
  const [authReason, setAuthReason] = useState('');
  const [connectors, setConnectors] = useState([]); // what the chat can be connected to (from the server)
  const [enabled, setEnabled] = useState(() => { try { return JSON.parse(localStorage.getItem('mccia.connectors') || '[]'); } catch { return []; } }); // the ones switched on
  const [phase, setPhase] = useState({}); // conversation id -> what the server says it is doing now (e.g. reading part 3 of 6)
  const [live, setLive] = useState({}); // conversation id -> the answer so far, while it is being written
  const [pending, setPending] = useState({}); // conversation id -> true while its answer is being made (each chat has its own)
  const convIdRef = useRef(first().convId);   // the conversation that is open right now (read by answers that arrive later)
  const deletedRef = useRef(new Set());       // conversations deleted while an answer was still coming: that answer is dropped
  const [notice, setNoticeState] = useState({ text: '', err: false });
  const [online, setOnline] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [loadingVideo, setLoadingVideo] = useState(null);
  const [upload, setUpload] = useState(null); // { name, pct } while a file is going up
  const prevStates = useRef({});
  const [prefill, setPrefill] = useState(null);
  const isMobile = useMedia(MOBILE);
  const fileRef = useRef(null);
  const setNotice = useCallback((text, err = true, ok = false) => setNoticeState({ text, err, ok }), []);
  const chatRef = useRef(null);
  useEffect(() => {
    authConfig().then(setAuthCfg).catch(() => {});
    if (getToken()) meApi().then((r) => setUser(r.user)).catch(() => {}).finally(() => setAuthReady(true));
    // several requests can fail together; keep the most specific reason ("your session ended" must not be replaced by a plain "sign in")
    const need = (e) => { setAuthReason((prev) => (prev === 'session_expired' ? prev : e.detail || '')); setAuthOpen(true); setUser(null); };
    window.addEventListener('mccia:auth-needed', need);
    return () => window.removeEventListener('mccia:auth-needed', need);
  }, []);
  // after the sign-in reload, or the return from Google: carry on where the user was; also tidy the address bar
  const openDriveRef = useRef(null);
  useEffect(() => { openDriveRef.current = openDrive; });
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const d = p.get('drive');
    if (d) {
      window.history.replaceState({}, '', window.location.pathname);
      if (d === 'connected') { try { localStorage.removeItem('mccia.driveIntent'); } catch { /* */ } setTimeout(() => setEnabled((prev) => saveEnabled(prev.includes('google-drive') ? prev : [...prev, 'google-drive'])), 0); }
      else setTimeout(() => setNotice(p.get('msg') || 'Google Drive could not be connected.'), 0);
    } else {
      let go = false;
      try { go = !!getToken() && localStorage.getItem('mccia.driveIntent') === '1'; } catch { /* */ }
      if (go) setTimeout(() => openDriveRef.current && openDriveRef.current(), 0);
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // Zoho Mail: return from Zoho (?mail=connected|error) or carry on after the sign-in reload
  const openMailRef = useRef(null);
  useEffect(() => { openMailRef.current = openMail; });
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const m = p.get('mail');
    if (m) {
      window.history.replaceState({}, '', window.location.pathname);
      if (m === 'connected') { try { localStorage.removeItem('mccia.mailIntent'); } catch { /* */ } setTimeout(() => setMailOn(true), 0); }
      else setTimeout(() => setNotice(p.get('msg') || 'Zoho Mail could not be connected.'), 0);
    } else {
      let go = false;
      try { go = !!getToken() && localStorage.getItem('mccia.mailIntent') === '1'; } catch { /* */ }
      if (go) setTimeout(() => openMailRef.current && openMailRef.current(), 0);
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // is the mailbox already connected? (so the Mail switch shows the truth after a page reload)
  useEffect(() => {
    if (!authReady || !getToken()) return undefined;
    let live = true;
    mailOverview().then((o) => { if (live) setMailOn(!!(o.configured && o.connected)); }).catch(() => {});
    return () => { live = false; };
  }, [authReady, user]);
  const mustSignIn = !!(authCfg && authCfg.required && authReady && !user);
  useEffect(() => { listConnectors().then((d) => setConnectors(d.connectors || [])).catch(() => {}); }, []);
  const saveEnabled = (next) => { try { localStorage.setItem('mccia.connectors', JSON.stringify(next)); } catch { /* storage full or blocked */ } return next; };
  // The Drive switch is remembered in this browser, but the real connection lives on the server and can disappear (signed out, access
  // removed in Google, Google's 7-day limit for apps in testing). Once the sign-in check is done, a switch that is ON without a working
  // connection is turned OFF, so it never promises something that will not work.
  useEffect(() => {
    if (!authReady || !enabled.includes('google-drive')) return undefined;
    let live = true;
    (async () => {
      let ok = false;
      if (getToken()) { try { const st = await driveStatus(); ok = !!(st.configured && st.connected); } catch { ok = false; } }
      if (live && !ok) setEnabled((prev) => saveEnabled(prev.filter((x) => x !== 'google-drive')));
    })();
    return () => { live = false; };
  }, [authReady, user]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggleConnector = (id) => {
    if (id === 'internal-report') { if (reportShown) setEnabled((prev) => saveEnabled(prev.filter((x) => x !== id))); else openReport(); return; } // the Report switch turns it on (and opens the report) or off
    if (id === 'zoho-mail') { if (mailOpen) setMailOpen(false); else { setDriveOpen(false); openMail(); } return; } // the Mail switch opens or closes the /mail window
    if (id === 'google-drive' && !enabled.includes(id)) { openDrive(); return; } // switching Drive on = sign in if needed, connect if needed, then open /drive
    if (id === 'google-drive') setDriveOpen(false);
    setEnabled((prev) => saveEnabled(prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };
  // "/report <words>": the words are a command for the Internal Report connector. It changes the whole report and remembers lasting preferences.
  const runReportCommand = async (instruction) => {
    const turns = chat.filter((m) => m && m.content && !m.error);
    if (!convId || turns.length < 2) { setNotice('Ask a question about your video first, then tell the report what to change.'); return; }
    if (!enabled.includes('internal-report')) setEnabled((prev) => saveEnabled(prev.includes('internal-report') ? prev : [...prev, 'internal-report']));
    setMailOpen(false); setDriveOpen(false); setPanel(true); setPanelTab({ name: 'report', n: Date.now() }); closeOnMobile();
    setReportBusy(true);
    try {
      const msgs = chat.map((m) => ({ role: m.role, content: m.content, error: !!m.error, sources: (m.sources || []).slice(0, 4).map((x) => ({ start: x.start, end: x.end })) }));
      const r = await reportCommand(convId, instruction, sessionId, msgs, realVideo ? (video.filename || '') : '');
      setReportTick((t) => t + 1);
      setNotice(r.note || 'The report was updated.', false, true);
    } catch (err) { setNotice(err.message); } finally { setReportBusy(false); }
  };
  // /report (or the Report switch): turn Internal Report on in this chat, say so, and open the Report tab. The report needs no other service and no sign-in.
  const openReport = () => {
    if (!enabled.includes('internal-report')) { setEnabled((prev) => saveEnabled(prev.includes('internal-report') ? prev : [...prev, 'internal-report'])); setNotice('Report connected. Your chat is written up as a report in the Report tab.', false, true); }
    setMailOpen(false); setDriveOpen(false); setPanel(true); setPanelTab({ name: 'report', n: Date.now() }); closeOnMobile();
  };
  // Google Drive: sign in (if not yet) -> connect to Google (if not yet) -> the /drive window. Each step continues by itself after the page reloads or returns from Google.
  const openDrive = async () => {
    try { localStorage.setItem('mccia.driveIntent', '1'); } catch { /* storage blocked */ }
    if (!getToken()) { setAuthReason('drive'); setAuthOpen(true); return; }
    try {
      const st = await driveStatus();
      if (!st.configured) { try { localStorage.removeItem('mccia.driveIntent'); } catch { /* */ } setNotice('Google Drive is not set up on this server yet. The administrator needs to add the Google credentials (see backend/.env.example).'); return; }
      if (!st.connected) { const r = await driveConnect(); window.location.assign(r.url); return; }
      try { localStorage.removeItem('mccia.driveIntent'); } catch { /* */ }
      setEnabled((prev) => saveEnabled(prev.includes('google-drive') ? prev : [...prev, 'google-drive']));
      setDriveOpen(true);
    } catch (err) { if (!['login_required', 'session_expired'].includes(err.code)) { try { localStorage.removeItem('mccia.driveIntent'); } catch { /* */ } setNotice(err.message); } }
  };
  // Zoho Mail: sign in (if not yet) -> connect to Zoho (if not yet) -> the /mail window
  async function openMail() {
    try { localStorage.setItem('mccia.mailIntent', '1'); } catch { /* storage blocked */ }
    if (!getToken()) { setAuthReason('mail'); setAuthOpen(true); return; }
    try {
      const st = await mailOverview();
      if (!st.configured) { try { localStorage.removeItem('mccia.mailIntent'); } catch { /* */ } setNotice('Zoho Mail is not set up on this server yet. The administrator needs to add the Zoho credentials (see backend/.env.example).'); return; }
      if (!st.connected) { const r = await mailConnect(); window.location.assign(r.url); return; }
      try { localStorage.removeItem('mccia.mailIntent'); } catch { /* */ }
      setMailOn(true); setDriveOpen(false); setMailOpen(true);
    } catch (err) { if (!['login_required', 'session_expired'].includes(err.code)) { try { localStorage.removeItem('mccia.mailIntent'); } catch { /* */ } setNotice(err.message); } }
}
  const mailDisconnected = () => { setMailOpen(false); setMailOn(false); setNotice('Zoho Mail was disconnected.', false); };
  // a video that arrived from Google Drive or YouTube: open it and make sure its processing runs (like an upload)
  const importedVideo = async (v, from) => {
    try {
      const sel = await selectVideo(v.filename);
      chooseVideo(sel); closeOnMobile();
      if (!v.already_registered) { try { await processVideo(v.video_id || v.id); } catch { /* the Process button is still there */ } }
      setNotice(v.already_registered ? v.filename + ' was already in your library, so the existing copy is open.' : 'Imported ' + v.filename + ' from ' + from + '. Processing has started.', false, true);
    } catch (err) { setNotice(err.message); }
    refreshVideos();
  };
  const driveImported = (v) => { setDriveOpen(false); return importedVideo(v, 'Google Drive'); };
  // YouTube link: downloaded on the server while this page shows the progress (in the window, and in the top bar if the window is hidden)
  const [addOpen, setAddOpen] = useState(false);
  const [yt, setYt] = useState(null); // {id, active, state, name, percent, speed, eta, error}
  const ytTimer = useRef(null);
  useEffect(() => () => clearInterval(ytTimer.current), []);
  const startYoutube = async (url) => {
    const r = await youtubeImport(url);
    setYt({ id: r.import_id, active: true, state: r.state || 'starting', name: '', percent: 0 });
    setUpload({ name: 'YouTube video', pct: 0 });
    clearInterval(ytTimer.current);
    ytTimer.current = setInterval(async () => {
      try {
        const s = await youtubeState(r.import_id);
        const running = !['done', 'failed', 'cancelled'].includes(s.state);
        setYt({ id: r.import_id, active: running, state: s.state, name: s.name, percent: s.percent, speed: s.speed, eta: s.eta, error: s.error });
        if (running) { setUpload({ name: s.name || 'YouTube video', pct: s.percent || 0 }); return; }
        clearInterval(ytTimer.current); setUpload(null);
        if (s.state === 'done') { setAddOpen(false); setYt(null); importedVideo(s.video, 'YouTube'); }
        else if (s.state === 'cancelled') { setYt(null); setNotice('The YouTube download was cancelled.', false); }
        else { setNotice(s.error || 'The YouTube download failed.'); }
      } catch (err) { clearInterval(ytTimer.current); setUpload(null); setYt({ id: r.import_id, active: false, state: 'failed', error: err.message }); setNotice(err.message); }
    }, 1000);
  };
  const cancelYoutube = async () => { if (yt && yt.id) { try { await youtubeCancel(yt.id); } catch { /* it ends by itself */ } } };
  const driveDisconnected = () => { setDriveOpen(false); setEnabled((prev) => saveEnabled(prev.filter((x) => x !== 'google-drive'))); setNotice('Google Drive was disconnected.', false); };
  const pendingRef = useRef({});   // latest "pending" for timers and listeners
  const chatStateRef = useRef(chat); // latest open chat messages for the same reason

  const videoKey = video && video.video_id;
  const status = (videoKey && statusMap[videoKey]) || null;
  const putStatus = useCallback((id, s) => setStatusMap((m) => ({ ...m, [id]: s })), []);
  const asking = !!(convId && pending[convId]); // the OPEN chat is waiting for its answer
  const ready = status && status.status === 'ready';
  const working = !!(status && ['queued', 'running'].includes(status.job_status));

  useEffect(() => { pendingRef.current = pending; }, [pending]);
  useEffect(() => { chatStateRef.current = chat; }, [chat]);

  // the video changed: remember it and fetch its status (the open conversation is not touched)
  useEffect(() => {
    if (!video) return;
    const id = video.video_id;
    localStorage.setItem('mccia.video', JSON.stringify(video));
    if (id === ALL_VIDEOS.video_id) { putStatus(id, { status: 'ready' }); return; }
    // refreshed in the background; the last known status stays on screen meanwhile (no blank / panel flash)
    videoStatus(id).then((s) => putStatus(id, s)).catch(() => localStorage.removeItem('mccia.video'));
  }, [videoKey]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let alive = true;
    const ping = () => health().then(() => alive && setOnline(true)).catch(() => alive && setOnline(false));
    ping();
    const t = setInterval(ping, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  // the drawer closes by itself when the screen becomes narrow
  useEffect(() => { if (isMobile) setSidebar(false); }, [isMobile]);

  // Escape closes the drawer / details sheet
  useEffect(() => {
    const f = (e) => { if (e.key === 'Escape') { if (panel) setPanel(false); else if (isMobile) setSidebar(false); } };
    window.addEventListener('keydown', f);
    return () => window.removeEventListener('keydown', f);
  }, [panel, isMobile]);

  // the video library is live: refreshed every few seconds, when the tab comes back, and after an upload
  const refreshVideos = useCallback(() => listVideos().then((d) => {
    setVideos(d.videos);
    d.videos.forEach((v) => {
      if (prevStates.current[v.filename] === 'processing' && v.state === 'ready') setNotice(v.filename + ' is ready. You can ask questions now.', false);
      if (prevStates.current[v.filename] === 'processing' && v.state === 'failed') setNotice(v.filename + ' failed: ' + (v.detail || 'processing error'));
      if (prevStates.current[v.filename] === 'processing' && v.state === 'nospeech') setNotice(v.filename + ' has no speech to transcribe.');
      prevStates.current[v.filename] = v.state;
    });
  }).catch(() => {}), [setNotice]);
  useEffect(() => {
    refreshVideos();
    const t = setInterval(() => { if (!document.hidden) refreshVideos(); }, 4000);
    const f = () => { if (!document.hidden) refreshVideos(); };
    document.addEventListener('visibilitychange', f); window.addEventListener('focus', f);
    return () => { clearInterval(t); document.removeEventListener('visibilitychange', f); window.removeEventListener('focus', f); };
  }, [refreshVideos, videoKey]);

  // chats saved in another tab show up here too
  useEffect(() => {
    const f = (e) => { if (e.key === null || (e.key && e.key.startsWith('mccia.convos'))) setConvos(listConversations()); };
    window.addEventListener('storage', f);
    return () => window.removeEventListener('storage', f);
  }, []);


  // The server keeps the chats. On load, and every few seconds, bring in anything added, changed or deleted elsewhere
  // (another tab or device). A chat that is waiting for its answer is never touched.
  const syncNow = useCallback(async () => {
    try {
      if (!(await syncFromServer(pendingRef.current))) return;
      setConvos(listConversations());
      const open = convIdRef.current;
      if (open && !pendingRef.current[open]) {
        const cur = getConversation(open);
        if (cur && cur.messages.length !== chatStateRef.current.length) { setChat(cur.messages); setSessionId(cur.sessionId); }
      }
    } catch { /* server offline: the browser copy keeps working, we try again later */ }
  }, []);
  useEffect(() => {
    const t0 = setTimeout(syncNow, 0);
    const t = setInterval(() => { if (!document.hidden) syncNow(); }, 8000);
    const f = () => { if (!document.hidden) syncNow(); };
    document.addEventListener('visibilitychange', f); window.addEventListener('focus', f);
    return () => { clearTimeout(t0); clearInterval(t); document.removeEventListener('visibilitychange', f); window.removeEventListener('focus', f); };
  }, [syncNow]);

  // Every message is written to its OWN conversation (by id) at the moment it is added, so an answer that arrives
  // while another chat is open is saved in the chat where the question was asked, and only shown if that chat is open.
  const showConv = (id) => { convIdRef.current = id; setConvId(id); };
  const addMessage = (cid, vid, sid, msg) => {
    if (deletedRef.current.has(cid)) return;
    const stored = getConversation(cid);
    const messages = [...(stored ? stored.messages : []), msg];
    const firstQ = messages.find((m) => m.role === 'user');
    saveConversation({ id: cid, video: vid, sessionId: sid, messages, title: makeTitle(firstQ ? firstQ.content : 'New chat') });
    setConvos(listConversations());
    if (convIdRef.current === cid) { setChat(messages); setSessionId(sid); }
  };

  // scrolled to the bottom BEFORE the browser paints, so a switched chat never shows at the top and then jumps
  useLayoutEffect(() => { if (chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight; }, [chat, asking, convId, live]);

  const toggleSidebar = () => setSidebar((o) => { if (!isMobile) localStorage.setItem('mccia.sidebar', o ? 'closed' : 'open'); return !o; });
  const closeOnMobile = () => { if (isMobile) setSidebar(false); };

  // empty conversation (the video is left as it is)
  const resetChat = () => { setChat([]); setSessionId(null); showConv(null); setActive(null); setPrefill(null); };

  // New chat: nothing carries over, including the video. The user attaches one from the input (or the sidebar).
  const startNew = () => {
    resetChat();
    setVideo(null); setPanel(false);
    localStorage.removeItem('mccia.video');
    closeOnMobile();
  };

  // a different video starts a fresh conversation (the old one stays in the sidebar)
  const chooseVideo = (v) => {
    if (video && v && v.video_id === video.video_id) { setVideo(v); return; }
    resetChat();
    setVideo(v);
  };

  const pickVideo = async (filename) => {
    if (filename === ALL_VIDEOS.video_id) { chooseVideo(ALL_VIDEOS); closeOnMobile(); return; }
    setLoadingVideo(filename);
    try { chooseVideo(await selectVideo(filename)); closeOnMobile(); refreshVideos(); }
    catch (err) { setNotice(err.message); }
    finally { setLoadingVideo(null); }
  };

  const openConversation = (id) => {
    const c = getConversation(id);
    if (!c) return;
    setVideo(c.video); setChat(c.messages); setSessionId(c.sessionId); showConv(c.id); setActive(c.id); closeOnMobile();
  };

  const removeConversation = async (id) => {
    const c = getConversation(id);
    deletedRef.current.add(id);
    deleteConversationApi(id).catch(() => {}); // the server copy goes too
    if (c && c.sessionId) { try { await clearSession(c.sessionId); } catch { /* already gone */ } }
    deleteConversation(id);
    setConvos(listConversations());
    if (id === convId) startNew();
  };

  // returns false when the question cannot be sent yet, so the text stays in the box
  const handleSend = (question) => {
    if (!video) { setNotice('Please upload or choose a video first.'); return false; }
    if (!ready) {
      alert(working
        ? 'The video is still being processed. Please wait until it is ready.'
        : 'This video has not been processed yet. Click "Process video" above first, then ask your question.');
      return false;
    }
    if (asking) return false;
    if (Object.keys(pending).length >= 3) { setNotice('Three answers are already being prepared. Please wait for one to finish.'); return false; }
    send(question);
    return true;
  };

  const send = async (question) => {
    let cid = convId;
    if (!cid) { cid = newId(); showConv(cid); setActive(cid); }
    const vid = video, sid = sessionId; // this question belongs to THIS chat, this video and this session, whatever is opened later
    addMessage(cid, vid, sid, { role: 'user', content: question, at: Date.now() });
    setPending((p) => ({ ...p, [cid]: true }));
    let reply, newSid = sid;
    try {
      await whenSynced(); // old browser chats are on the server before the server starts saving this one
      // "Video tools" switched on: the AI may call tools while answering (not streamed). Otherwise the answer streams word by word.
      const useTools = enabled.includes('video-tools') && connectors.some((c) => c.id === 'video-tools' && c.available);
      const d = useTools
        ? await askQuestion(vid.video_id, question, sid, undefined, cid, { agent: true, report: enabled.includes('internal-report') })
        : await askQuestionStream(vid.video_id, question, sid, undefined, cid, {
          report: enabled.includes('internal-report'),
          onToken: (t) => setLive((l) => ({ ...l, [cid]: (l[cid] || '') + t })),
          onStatus: (t) => { setPhase((p) => ({ ...p, [cid]: t })); setLive((l) => { const r = { ...l }; delete r[cid]; return r; }); }, // a wider search restarts the answer
        });
      newSid = d.session_id;
      reply = { role: 'bot', at: Date.now(), content: d.answer, sources: d.sources, filteredBy: d.filtered_by_speaker, wholeVideo: d.whole_video, retrieval: d.retrieval, format: d.format };
    } catch (err) {
      reply = { role: 'bot', at: Date.now(), content: 'Error: ' + err.message };
    }
    setLive((l) => { const r = { ...l }; delete r[cid]; return r; });
    setPhase((p) => { const r = { ...p }; delete r[cid]; return r; });
    setPending((p) => { const rest = { ...p }; delete rest[cid]; return rest; });
    addMessage(cid, vid, newSid, reply);
  };

  // one upload path for every Upload button (top bar, input, sidebar)
  const openPicker = () => { if (uploading) return; if (yt && !yt.active) setYt(null); setAddOpen(true); }; // the window offers a file or a YouTube link
  const pickFile = () => { setAddOpen(false); if (fileRef.current) fileRef.current.click(); };
  const handleFile = async (e) => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    if (!/^(video|audio)\//.test(file.type)) { setNotice('Unsupported file type. Please upload a video or audio file.'); return; }
    setUploading(true);
    setUpload({ name: file.name, pct: 0 });
    setNotice('');
    try {
      const v = await uploadVideo(file, (p) => setUpload({ name: file.name, pct: p }));
      chooseVideo(v); closeOnMobile();
      if (v && v.already_registered) setNotice(`${file.name} is already in your library, so the existing copy is used. Press Process video if it is not processed yet.`, false);
      else setNotice(`Upload complete: ${file.name} was uploaded successfully. Press Process video to start.`, false, true);
    }
    catch (err) { setNotice('Upload failed: ' + err.message); }
    finally { setUploading(false); setUpload(null); refreshVideos(); }
  };

  const clearAll = async () => {
    if (!window.confirm('Delete all conversations? This cannot be undone.')) return;
    deleteAllConversationsApi().catch(() => {});
    for (const c of listConversations()) {
      deletedRef.current.add(c.id);
      if (c.sessionId) { try { await clearSession(c.sessionId); } catch { /* already gone */ } }
      deleteConversation(c.id);
    }
    setConvos([]); startNew();
  };

  const pin = (id) => {
    const was = !!(getConversation(id) || {}).pinned;
    togglePin(id); setConvos(listConversations());
    patchConversationApi(id, { pinned: !was }).catch(() => {});
  };
  // the soft light that follows the pointer inside a card (ReactBits "SpotlightCard" idea)
  const spot = (e) => { const r = e.currentTarget.getBoundingClientRect(); e.currentTarget.style.setProperty('--mx', (e.clientX - r.left) + 'px'); e.currentTarget.style.setProperty('--my', (e.clientY - r.top) + 'px'); };
  const suggest = (text) => setPrefill({ text, n: Date.now() });
  const openDetails = () => { if (video) { setPanel(true); closeOnMobile(); } };
  const title = convos.find((c) => c.id === convId)?.title;

  const empty = chat.length === 0;
  const reportShown = enabled.includes('internal-report');
  const realVideo = !!(video && video.video_id !== ALL_VIDEOS.video_id);
  const showPanel = panel && (realVideo || !!panelTab); // without a video the panel is only for the report
  const input = (
    <ChatInput onSend={handleSend} busy={asking} video={video} ready={ready} working={working} onAttach={openPicker} prefill={prefill} videos={videos} loadingVideo={loadingVideo} onPickVideo={pickVideo} connectors={connectors} enabledConnectors={enabled} onToggleConnector={toggleConnector} onOpenDrive={() => { setMailOpen(false); openDrive(); }} driveOn={enabled.includes('google-drive')} onOpenMail={() => { setDriveOpen(false); openMail(); }} mailOn={mailOn} onOpenReport={openReport} reportOn={reportShown} onReportCommand={runReportCommand} reportBusy={reportBusy}>
      {mailOpen && <MailPanel onClose={() => setMailOpen(false)} onDisconnected={mailDisconnected} />}
      {driveOpen && <DrivePanel onClose={() => setDriveOpen(false)} onImported={driveImported} onDisconnected={driveDisconnected} />}
    </ChatInput>
  );

  return (
    <div className={'app' + (sidebar ? '' : ' side-closed')}>
      <BackdropFX />
      <input type="file" accept="video/*,audio/*" ref={fileRef} onChange={handleFile} style={{ display: 'none' }} />
      {addOpen && <AddVideoModal onClose={() => setAddOpen(false)} onPickFile={pickFile} onYoutube={startYoutube} onCancel={cancelYoutube} yt={yt} />}
      <ConversationSidebar items={convos} activeId={convId} pendingIds={pending}
        onToggle={toggleSidebar} onNew={startNew} onOpen={openConversation} onDelete={removeConversation} onPin={pin}
        videos={videos} currentVideo={video} loadingVideo={loadingVideo} onPickVideo={pickVideo}
        onUpload={() => { openPicker(); closeOnMobile(); }} onDetails={openDetails} onClearAll={clearAll} online={online} hasVideo={!!video}
        user={user} onSignIn={() => { setAuthReason(''); setAuthOpen(true); }} onSignOut={signOut} />
      {(authOpen || mustSignIn) && !user && (
        <AuthModal blocking={mustSignIn} signupOpen={!authCfg || authCfg.signup_open} domains={authCfg && authCfg.domains} reason={authReason} onClose={() => setAuthOpen(false)} />
      )}
      {/* upload progress is shown in the top bar, next to the Upload button; the toast announces the result */}
      <Toast notice={notice} onClose={() => setNotice('')} />
      <div className="scrim for-side" onClick={() => setSidebar(false)} />

      <div className={'main' + (showPanel ? ' has-details' : '')}>
        <Header video={video} ready={ready} working={working} title={title} sidebarOpen={sidebar} onMenu={toggleSidebar}
          onUpload={openPicker} uploading={uploading} upload={upload} panelOpen={panel} onTogglePanel={() => setPanel(!panel)} />
        <div className="body">
          <div className="center">
            {video && status && !ready && <ProcessPanel video={video} status={status} onStatus={(s) => putStatus(videoKey, s)} onChooseAnother={startNew} />}
            {/* ONE stable layout for empty and filled chats: the input box keeps the same place in the tree,
                so switching chats never destroys and rebuilds it (that rebuild was the flicker) */}
            <div className={'stage' + (empty ? ' is-empty' : '')}>
              {empty ? (
                <div className="hero-head">
                  <div className="hero-logo">M</div>
                  <div>
                    <h1><BlurText text="How can I help?" /></h1>
                    <p className="sub">Ask anything about your video, or pick one of these to get going.</p>
                  </div>
                </div>
              ) : (
                <div ref={chatRef} className="chat" aria-live="polite">
                  <div className="chat-in">
                    {chat.map((m, i) => (
                      <React.Fragment key={(convId || 'new') + ':' + i}>
                        {m.at && (i === 0 || !chat[i - 1].at || dayLabel(chat[i - 1].at) !== dayLabel(m.at)) && <div className="daychip"><span>{dayLabel(m.at)}</span></div>}
                        <ChatBubble message={m} videoId={videoKey} />
                      </React.Fragment>
                    ))}
                    {asking && (live[convId] ? <Typed text={live[convId]} /> : <div className="msg bot"><span className="mav" aria-hidden="true">M</span><Thinking label={phase[convId]} /></div>)}
                  </div>
                </div>
              )}
              <div className={empty ? 'hero-input' : 'dock'}>{input}</div>
              {empty && (
                <div className="cards">
                  {SUGGESTIONS.map(({ icon: Icon, label, text }) => (
                    <button key={label} className="card" onClick={() => suggest(text)} onMouseMove={spot}>
                      <span className="ci"><Icon /></span><span className="ellipsis">{label}</span><span className="go">&#8593;</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
            <div className="fine">MCCIA Video Assistant can make mistakes. Check anything important.</div>
          </div>
          {showPanel && <><div className="scrim for-details" onClick={() => setPanel(false)} /><SidePanel video={realVideo ? video : null} status={status} onClose={() => setPanel(false)} openTab={panelTab}
            report={{ convId, chat, videoTitle: realVideo ? (video.filename || '') : '', busy: asking || reportBusy, sessionId, live: reportShown, tick: reportTick, working: reportBusy, notify: setNotice }} /></>}
        </div>
      </div>
    </div>
  );
};

export default ChatPage;


