import React, { useEffect, useState } from 'react';

// "Thinking" indicator shown in the chat while the answer is being made: a turning spark and a shimmering status word.
// The server answers in one go, so the words move on by time and the last one stays until the answer arrives.
const WORDS = ['Searching', 'Verifying', 'Preparing response'];
const AT_MS = [0, 3500, 8000];

const Spark = () => (
  <svg className="spark" width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
    <g stroke="currentColor" strokeWidth="2.4" strokeLinecap="round">
      <line x1="12" y1="2.5" x2="12" y2="21.5" /><line x1="2.5" y1="12" x2="21.5" y2="12" />
      <line x1="5.3" y1="5.3" x2="18.7" y2="18.7" /><line x1="18.7" y1="5.3" x2="5.3" y2="18.7" />
    </g>
  </svg>
);

const Thinking = ({ label }) => {
  const [i, setI] = useState(0);
  useEffect(() => {
    const timers = AT_MS.map((ms, k) => setTimeout(() => setI(k), ms));
    return () => timers.forEach(clearTimeout);
  }, []);
  return (
    <div className="think" role="status" aria-live="polite">
      <Spark />
      <span className="tx" key={i}>{label || WORDS[i]}</span>
      <span className="dots" aria-hidden="true"><i>.</i><i>.</i><i>.</i></span>
    </div>
  );
};

export default Thinking;

