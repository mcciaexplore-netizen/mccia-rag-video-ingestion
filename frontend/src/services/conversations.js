// Saved conversations (the sidebar history). Everything is kept in this browser (localStorage), so a conversation
// comes back exactly as it was: every question, every answer, its sources, and the video it was about.
// The server keeps the chat memory (session_id) so follow-up questions continue where they stopped.
const KEY = 'mccia.convos.v1';
const ACTIVE = 'mccia.active';

const read = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch { return []; } };

const write = (list) => {
  let items = list;
  for (let i = 0; i < 20; i++) {
    try { localStorage.setItem(KEY, JSON.stringify(items)); return; } catch {
      // storage full: drop the sources of the oldest conversation that still has them, then try again
      const idx = [...items].reverse().findIndex((c) => c.messages.some((m) => m.sources));
      if (idx < 0) return;
      const at = items.length - 1 - idx;
      items = items.map((c, j) => (j === at ? { ...c, messages: c.messages.map(({ sources, ...m }) => m) } : c));
    }
  }
};

export const listConversations = () => read().sort((a, b) => b.updated - a.updated);
export const getConversation = (id) => read().find((c) => c.id === id) || null;

export const newId = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));

export const makeTitle = (question) => {
  const t = question.replace(/\s+/g, ' ').trim();
  return t.length > 60 ? t.slice(0, 57) + '...' : t;
};

// Save (create or update) one conversation. "updated" only moves when a message was added, so just opening an old chat keeps its place in the list.
export const saveConversation = ({ id, video, sessionId, messages, title }) => {
  const list = read();
  const old = list.find((c) => c.id === id);
  const now = Date.now();
  const conv = {
    id, video, sessionId, messages,
    title: old ? old.title : title,
    pinned: old ? !!old.pinned : false,
    created: old ? old.created : now,
    updated: old && old.messages.length === messages.length ? old.updated : now,
  };
  write(old ? list.map((c) => (c.id === id ? conv : c)) : [conv, ...list]);
};

export const deleteConversation = (id) => write(read().filter((c) => c.id !== id));
export const renameConversation = (id, title) => write(read().map((c) => (c.id === id ? { ...c, title } : c)));

export const getActive = () => localStorage.getItem(ACTIVE);
export const setActive = (id) => (id ? localStorage.setItem(ACTIVE, id) : localStorage.removeItem(ACTIVE));

export const togglePin = (id) => write(read().map((c) => (c.id === id ? { ...c, pinned: !c.pinned } : c)));

// Used by the server sync (sync.js): store a conversation exactly as the server has it, and drop one that is gone from the server.
export const putConversation = (conv) => {
  const list = read();
  write(list.some((c) => c.id === conv.id) ? list.map((c) => (c.id === conv.id ? conv : c)) : [conv, ...list]);
};
export const removeLocal = (id) => write(read().filter((c) => c.id !== id));
