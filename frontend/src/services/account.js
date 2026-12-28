// Signing in and out. The browser keeps a cache of chats (conversations.js); it must never show one account's chats to another,
// so the cache is emptied whenever the account changes, and the page reloads to start clean under the new identity.
import { setToken, logoutApi } from './api';

const wipeCache = () => {
  try {
    localStorage.removeItem('mccia.convos.v1');
    localStorage.setItem('mccia.synced.v1', '1'); // nothing left to copy up; the server is the truth
  } catch { /* storage blocked */ }
};

export const finishSignIn = (token) => { setToken(token); wipeCache(); window.location.reload(); };

export const signOut = async () => {
  try { await logoutApi(); } catch { /* already expired or offline: the local sign-out below still happens */ }
  setToken(''); wipeCache(); window.location.reload();
};
