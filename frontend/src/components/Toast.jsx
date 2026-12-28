import React, { useEffect, useRef } from 'react';
import { IoClose, IoCheckmarkCircle, IoAlertCircle } from 'react-icons/io5';

// Small message that drops down from the top of the screen (the nav area). It disappears by itself; a green tick marks a success (e.g. upload done).
const Toast = ({ notice, onClose }) => {
  const close = useRef(onClose);  // the parent makes a new onClose on every render: keep the latest without restarting the timer
  close.current = onClose;
  useEffect(() => {
    if (!notice.text) return;
    const t = setTimeout(() => close.current(), notice.err ? 7000 : notice.ok ? 6000 : 4500);
    return () => clearTimeout(t);
  }, [notice]);
  if (!notice.text) return null;
  return (
    <div className={`toast ${notice.err ? 'err' : ''} ${notice.ok ? 'ok' : ''}`} role={notice.err ? 'alert' : 'status'} aria-live={notice.err ? 'assertive' : 'polite'}>
      {notice.ok && <IoCheckmarkCircle size={22} className="toast-tick" />}
      {notice.err && <IoAlertCircle size={22} className="toast-bad" />}
      <div style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{notice.text}</div>
      <button className="ico-btn" aria-label="Dismiss" onClick={onClose} style={{ width: 28, height: 28 }}><IoClose /></button>
    </div>
  );
};

export default Toast;


