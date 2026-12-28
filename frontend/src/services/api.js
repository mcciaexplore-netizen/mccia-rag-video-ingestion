// Every call to the Flask backend lives here (one function per endpoint).
export const API_URL = (import.meta.env?.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

const enc = encodeURIComponent;

// A random id this browser makes once; it keeps this browser's saved chats apart from other browsers' chats.
// (It is not a login: real privacy needs sign-in, which comes later.)
export const clientId = () => {
  let id = localStorage.getItem('mccia.client');
  if (!id) {
    id = crypto.randomUUID ? crypto.randomUUID() : 'c' + Date.now().toString(16) + Math.random().toString(16).slice(2);
    localStorage.setItem('mccia.client', id);
  }
  return id;
};

// The sign-in token (after login). Sent on every request; the server then knows which account is asking.
export const getToken = () => { try { return localStorage.getItem('mccia.token') || ''; } catch { return ''; } };
export const setToken = (t) => { try { if (t) localStorage.setItem('mccia.token', t); else localStorage.removeItem('mccia.token'); } catch { /* storage blocked */ } };
const authHeaders = () => ({ 'X-Client-Id': clientId(), ...(getToken() ? { Authorization: 'Bearer ' + getToken() } : {}) });
// When the server says "sign in" (never signed in, or the session ran out), tell the page so it can show the sign-in window.
const needSignIn = (res, data) => {
  if (res.status !== 401 || !data || !['login_required', 'session_expired'].includes(data.code)) return;
  if (data.code === 'session_expired') setToken('');
  window.dispatchEvent(new CustomEvent('mccia:auth-needed', { detail: data.code }));
};

async function request(path, { method = 'GET', json, form } = {}) {
  const opts = { method, headers: authHeaders() };
  if (json !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(json);
  } else if (form) {
    opts.body = form; // the browser sets the multipart header itself
  }
  let res;
  try {
    res = await fetch(API_URL + path, opts);
  } catch {
    throw new Error('Cannot reach the MCCIA server. Is the backend running on ' + API_URL + '?');
  }
  let data = null;
  try { data = await res.json(); } catch { /* no body */ }
  if (!res.ok) {
    needSignIn(res, data);
    const err = new Error((data && data.error) || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

// --- health and downloads
export const health = () => request('/api/health');
export const recentDownloads = (limit = 10) => request(`/api/downloads?limit=${limit}`);

// --- getting a video in
export const listVideos = () => request('/api/videos');
export const selectVideo = (filename) => request('/api/videos/select', { method: 'POST', json: { filename } });
// The file is sent as the raw request body, so the browser streams it from disk (works for 20 GB+ files)
// and the server writes it to disk piece by piece. onProgress(percent) is called while it uploads.
export const uploadVideo = (file, onProgress) => new Promise((resolve, reject) => {
  const xhr = new XMLHttpRequest();
  xhr.open('POST', `${API_URL}/upload?filename=${enc(file.name)}`);
  xhr.setRequestHeader('Content-Type', 'application/octet-stream');
  Object.entries(authHeaders()).forEach(([k, v]) => xhr.setRequestHeader(k, v));
  xhr.timeout = 0; // no time limit: a huge file takes a long time
  if (onProgress) xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100)); };
  xhr.onload = () => {
    let data = null;
    try { data = JSON.parse(xhr.responseText); } catch { /* no body */ }
    if (xhr.status >= 200 && xhr.status < 300) { resolve(data); return; }
    needSignIn({ status: xhr.status }, data);
    const err = new Error((data && data.error) || `Upload failed (${xhr.status})`);
    err.status = xhr.status;
    reject(err);
  };
  xhr.onerror = () => reject(new Error('Cannot reach the MCCIA server. Is the backend running on ' + API_URL + '?'));
  xhr.send(file);
});

// --- processing (job queue)
export const processVideo = (video_id, options = {}) =>
  request('/api/videos/process', { method: 'POST', json: { video_id, ...options } });
export const videoStatus = (video_id) => request(`/api/videos/${enc(video_id)}/status`);
export const listJobs = (params = {}) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== ''));
  return request('/api/jobs' + (q.toString() ? '?' + q : ''));
};
export const getJob = (job_id) => request(`/api/jobs/${enc(job_id)}`);
export const cancelJob = (job_id) => request(`/api/jobs/${enc(job_id)}/cancel`, { method: 'POST' });
export const retryJob = (job_id) => request(`/api/jobs/${enc(job_id)}/retry`, { method: 'POST' });

// --- reading a processed video
export const getTranscript = (video_id, { view = 'chunks', speakers = false, from_sec, to_sec } = {}) => {
  const q = new URLSearchParams({ view });
  if (speakers) q.set('speakers', 'true');
  if (from_sec != null) q.set('from_sec', from_sec);
  if (to_sec != null) q.set('to_sec', to_sec);
  return request(`/api/videos/${enc(video_id)}/transcript?${q}`);
};
export const getSummary = (video_id) => request(`/api/videos/${enc(video_id)}/summary`);
export const getSpeakers = (video_id) => request(`/api/videos/${enc(video_id)}/speakers`);
export const setSpeakerNames = (video_id, names) =>
  request(`/api/videos/${enc(video_id)}/speakers`, { method: 'PUT', json: names });

// --- asking
export const askQuestion = (video_id, question, session_id, top_k, conversation_id, { agent, report } = {}) =>
  request('/ask', { method: 'POST', json: { video_id, question, ...(session_id ? { session_id } : {}), ...(top_k ? { top_k } : {}), ...(conversation_id ? { conversation_id } : {}), ...(agent ? { agent: true } : {}), ...(report ? { report: true } : {}) } });
// The tools the chat can be connected to (Video tools, Google Drive...). Each has available:true/false and a note.
export const listConnectors = () => request('/api/connectors');
// Same question, but the answer arrives word by word. onToken(text) is called with each new piece, onStatus(text) with
// progress notes; the promise gives the same object askQuestion gives (or throws like it).
export async function askQuestionStream(video_id, question, session_id, top_k, conversation_id, { onToken, onStatus, report } = {}) {
  const body = { video_id, question, ...(session_id ? { session_id } : {}), ...(top_k ? { top_k } : {}), ...(conversation_id ? { conversation_id } : {}), ...(report ? { report: true } : {}) };
  let res;
  try {
    res = await fetch(API_URL + '/ask/stream', { method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch {
    throw new Error('Cannot reach the MCCIA server. Is the backend running on ' + API_URL + '?');
  }
  if (!res.ok || !(res.headers.get('content-type') || '').includes('text/event-stream')) {
    let data = null;
    try { data = await res.json(); } catch { /* no body */ }
    if (res.ok && data && data.answer !== undefined) return data; // the "no speech there" reply is plain JSON
    needSignIn(res, data);
    const err = new Error((data && data.error) || `Request failed (${res.status})`);
    err.status = res.status; err.data = data;
    throw err;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '', done = null;
  const handle = (block) => {
    const ev = /^event: (.*)$/m.exec(block), dt = /^data: (.*)$/m.exec(block);
    if (!ev || !dt) return;
    let d; try { d = JSON.parse(dt[1]); } catch { return; }
    if (ev[1] === 'token' && onToken) onToken(d.text);
    else if (ev[1] === 'status' && onStatus) onStatus(d.text);
    else if (ev[1] === 'done') done = d;
    else if (ev[1] === 'error') { const err = new Error(d.error || 'Something went wrong while answering.'); err.status = d.status; throw err; }
  };
  for (;;) {
    const { value, done: end } = await reader.read();
    if (value) buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) { handle(buf.slice(0, i)); buf = buf.slice(i + 2); }
    if (end) break;
  }
  if (buf.trim()) handle(buf);
  if (!done) throw new Error('The answer was cut off. Please ask again.');
  return done;
}
export const getSession = (session_id) => request(`/api/sessions/${enc(session_id)}`);
export const clearSession = (session_id) => request(`/api/sessions/${enc(session_id)}`, { method: 'DELETE' });

// --- saved chats (the server keeps them, so they survive refreshes, other devices and restarts)
export const listConversationsApi = () => request('/api/conversations');
export const getConversationApi = (id) => request(`/api/conversations/${enc(id)}`);
export const patchConversationApi = (id, body) => request(`/api/conversations/${enc(id)}`, { method: 'PATCH', json: body });
export const deleteConversationApi = (id) => request(`/api/conversations/${enc(id)}`, { method: 'DELETE' });
export const deleteAllConversationsApi = () => request('/api/conversations', { method: 'DELETE' });
export const importConversationsApi = (conversations) => request('/api/conversations/import', { method: 'POST', json: { conversations } });

// --- accounts
export const authConfig = () => request('/api/auth/config');
export const signupApi = (email, password, name) => request('/api/auth/signup', { method: 'POST', json: { email, password, name } });
export const loginApi = (email, password) => request('/api/auth/login', { method: 'POST', json: { email, password } });
export const logoutApi = () => request('/api/auth/logout', { method: 'POST' });
export const meApi = () => request('/api/auth/me');

// ---- Google Drive connector (needs a signed-in account; a 401 opens the sign-in window by itself) ----
export const driveStatus = () => request('/api/drive/status');
export const driveConnect = () => request('/api/drive/connect', { method: 'POST' });
export const driveDisconnect = () => request('/api/drive/disconnect', { method: 'POST' });
export const driveFiles = (q = '', page = '') => request(`/api/drive/files?q=${enc(q)}${page ? '&page=' + enc(page) : ''}`);
export const driveImport = (file_id) => request('/api/drive/import', { method: 'POST', json: { file_id } });
export const driveImportState = (id) => request(`/api/drive/import/${enc(id)}`);
export const driveImportCancel = (id) => request(`/api/drive/import/${enc(id)}`, { method: 'DELETE' });
// Allowed places ("roots"): the Drive folders the user lets the app use. Nothing outside them can be listed or imported.
export const driveRoots = () => request('/api/drive/roots');
export const driveRootAdd = (folder_id) => request('/api/drive/roots', { method: 'POST', json: { folder_id } });
export const driveRootRemove = (folder_id) => request(`/api/drive/roots/${enc(folder_id)}`, { method: 'DELETE' });
export const driveFolders = (parent = 'root') => request(`/api/drive/folders?parent=${enc(parent)}`);
// What the browser needs to open Google's own file window (Google Picker).
export const drivePicker = () => request('/api/drive/picker');
// The mini-drive: everything it needs to open in ONE call, and one folder at a time (no parent = the allowed places themselves).
export const driveOverview = () => request('/api/drive/overview');
export const driveBrowse = (parent = '', page = '') => request(`/api/drive/browse?parent=${enc(parent)}${page ? '&page=' + enc(page) : ''}`);

// ---- Zoho Mail connector (needs a signed-in account). Sending is always two steps: mailDraft (review) then mailSend (confirm). ----
export const mailOverview = () => request('/api/mail/overview');
export const mailConnect = () => request('/api/mail/connect', { method: 'POST' });
export const mailDisconnect = () => request('/api/mail/disconnect', { method: 'POST' });
export const mailFolders = () => request('/api/mail/folders');
export const mailMessages = (folder = '', q = '', start = 1) => request(`/api/mail/messages?folder=${enc(folder)}&q=${enc(q)}&start=${start}`);
export const mailMessage = (folder, id) => request(`/api/mail/message?folder=${enc(folder)}&id=${enc(id)}`);
export const mailDraft = (m) => request('/api/mail/draft', { method: 'POST', json: m });
export const mailSend = (m, confirm_token) => request('/api/mail/send', { method: 'POST', json: { ...m, confirm_token } });

// ---------- Internal Report (a management report of the chat, as a Word file) ----------
export const reportDraft = (conversation_id) => request('/api/report/draft?conversation_id=' + encodeURIComponent(conversation_id));
export const reportCompose = (conversation_id, messages, video_title, force = false, session_id) =>
  request('/api/report/compose', { method: 'POST', json: { conversation_id, messages, video_title, force, ...(session_id ? { session_id } : {}) } });
// the connector's command channel: the user's words ("/report make it more professional") are applied to the chat's report
export const reportCommand = (conversation_id, instruction, session_id, messages, video_title) =>
  request('/api/report/command', { method: 'POST', json: { conversation_id, instruction, messages, video_title, ...(session_id ? { session_id } : {}) } });
// the file needs the sign-in header, so it is fetched and then saved from memory
export async function reportDownload(conversation_id) {
  let res;
  try { res = await fetch(API_URL + '/api/report/file?conversation_id=' + encodeURIComponent(conversation_id), { headers: authHeaders() }); }
  catch { throw new Error('Cannot reach the MCCIA server.'); }
  if (!res.ok) { let d = null; try { d = await res.json(); } catch { /* */ } throw new Error((d && d.error) || 'Download failed (' + res.status + ')'); }
  const blob = await res.blob();
  const name = ((res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/) || [])[1] || 'report.docx';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}

// ---------- Import from a YouTube link (downloaded on the server, then processed like an upload) ----------
export const youtubeImport = (url) => request('/api/youtube/import', { method: 'POST', json: { url } });
export const youtubeState = (id) => request('/api/youtube/import/' + encodeURIComponent(id));
export const youtubeCancel = (id) => request('/api/youtube/import/' + encodeURIComponent(id), { method: 'DELETE' });
