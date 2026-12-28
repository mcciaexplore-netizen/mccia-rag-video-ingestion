// Keeps this browser's chat cache (conversations.js, instant to read) in step with the chats stored on the server.
//
//  * The first time, chats that only lived in this browser are copied up to the server (once; the server skips ids it has).
//  * After that the server is the truth: chats added, changed or deleted elsewhere (another tab, another device) show up here.
//  * A chat that is waiting for an answer is never touched, because the answer is still on its way.
import { listConversationsApi, getConversationApi, importConversationsApi } from './api';
import { listConversations, putConversation, removeLocal } from './conversations';

const FLAG = 'mccia.synced.v1';
let first = null;

// Runs once per page load. Resolves when the browser's old chats are safely on the server (or the server could not be reached).
export const whenSynced = () => {
  if (!first) {
    first = (async () => {
      if (localStorage.getItem(FLAG)) return true;
      try {
        const local = listConversations();
        if (local.length) await importConversationsApi(local);
        localStorage.setItem(FLAG, '1');
        return true;
      } catch { return false; } // server offline: the browser copy stays, and we try again on the next load
    })();
  }
  return first;
};

// Returns true when something in the local cache changed.
export async function syncFromServer(pendingIds = {}) {
  if (!(await whenSynced())) return false;
  const { conversations: remote } = await listConversationsApi();
  const local = listConversations();
  const byId = new Map(local.map((c) => [c.id, c]));
  let changed = false;
  for (const r of remote) {
    if (pendingIds[r.id]) continue;
    const l = byId.get(r.id);
    if (!l || l.updated !== r.updated || l.messages.length !== r.count || !!l.pinned !== r.pinned || l.title !== r.title) {
      const full = await getConversationApi(r.id);
      putConversation({ id: full.id, video: full.video, sessionId: full.sessionId, messages: full.messages, title: full.title,
        pinned: full.pinned, created: full.created, updated: full.updated });
      changed = true;
    }
  }
  const remoteIds = new Set(remote.map((r) => r.id));
  for (const l of local) {
    // gone from the server (deleted elsewhere); the 20 s grace keeps a chat that is just being created
    if (!remoteIds.has(l.id) && !pendingIds[l.id] && Date.now() - l.updated > 20000) { removeLocal(l.id); changed = true; }
  }
  return changed;
}
