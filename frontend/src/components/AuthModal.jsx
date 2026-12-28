import React, { useEffect, useRef, useState } from 'react';
import { loginApi, signupApi } from '../services/api';
import { finishSignIn } from '../services/account';

// Sign-in window. "blocking" = the server requires an account, so it cannot be closed.
const AuthModal = ({ blocking, signupOpen, domains, reason, onClose }) => {
  const [mode, setMode] = useState('in'); // 'in' = sign in, 'up' = create account
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
  const [show, setShow] = useState(false);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const first = useRef(null);

  useEffect(() => { if (first.current) first.current.focus(); }, [mode]);
  useEffect(() => {
    if (blocking) return undefined;
    const esc = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [blocking, onClose]);

  const submit = async (e) => {
    e.preventDefault();
    if (busy) return;
    setErr(''); setBusy(true);
    try {
      const r = mode === 'up' ? await signupApi(email.trim(), password, name.trim()) : await loginApi(email.trim(), password);
      finishSignIn(r.token); // stores the token, empties the chat cache, reloads
    } catch (ex) {
      setErr(ex.message || 'Something went wrong. Please try again.');
      setBusy(false);
    }
  };

  const up = mode === 'up';
  return (
    <div className="authback" role="presentation" onMouseDown={(e) => { if (!blocking && e.target === e.currentTarget) onClose(); }}>
      <form className="authcard" role="dialog" aria-modal="true" aria-labelledby="auth-title" onSubmit={submit}>
        <div className="auth-logo" aria-hidden="true">M</div>
        <h2 id="auth-title">{up ? 'Create your account' : 'Sign in'}</h2>
        <p className="auth-sub">
          {reason === 'session_expired' ? 'Your session ended. Please sign in again.'
            : reason === 'drive' ? 'Sign in first, then you will connect your Google Drive in one step.'
            : reason === 'mail' ? 'Sign in first, then you will connect your Zoho Mail in one step.'
            : blocking ? 'Sign in to use MCCIA Video RAG.'
              : 'Your chats are saved to your account, so you can open them on any device.'}
        </p>
        {up && (
          <label>Name <span className="opt">(optional)</span>
            <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" maxLength={80} />
          </label>
        )}
        <label>E-mail
          <input ref={first} type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" required inputMode="email" />
        </label>
        <label>Password
          <span className="pwrow">
            <input type={show ? 'text' : 'password'} value={password} onChange={(e) => setPassword(e.target.value)}
              autoComplete={up ? 'new-password' : 'current-password'} required minLength={up ? 8 : undefined} maxLength={128} />
            <button type="button" className="pwshow" onClick={() => setShow((s) => !s)} aria-pressed={show}>{show ? 'Hide' : 'Show'}</button>
          </span>
        </label>
        {up && <div className="auth-hint">At least 8 characters.{domains && domains.length > 0 ? ' Only ' + domains.map((d) => '@' + d).join(', ') + ' addresses can register.' : ''}</div>}
        {err && <div className="auth-err" role="alert">{err}</div>}
        <button type="submit" className="auth-go" disabled={busy || !email || !password}>{busy ? 'Please wait...' : up ? 'Create account' : 'Sign in'}</button>
        {signupOpen ? (
          <div className="auth-switch">
            {up ? 'Already have an account?' : 'New here?'}{' '}
            <button type="button" onClick={() => { setMode(up ? 'in' : 'up'); setErr(''); }}>{up ? 'Sign in' : 'Create an account'}</button>
          </div>
        ) : <div className="auth-hint">New sign-ups are closed. Ask the administrator for an account.</div>}
        {!blocking && <button type="button" className="auth-close" onClick={onClose} aria-label="Close">&times;</button>}
      </form>
    </div>
  );
};

export default AuthModal;
