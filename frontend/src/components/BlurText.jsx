import React from 'react';

// Words arrive one after another out of a blur (ReactBits "BlurText" idea). Plays each time it is mounted.
const BlurText = ({ text, step = 90 }) => {
  const words = String(text).split(' ');
  return (
    <span className="blurtext" aria-label={text}>
      {words.map((w, i) => (
        <span key={i} aria-hidden="true" className="bt-w" style={{ animationDelay: i * step + 'ms' }}>{w}{i < words.length - 1 ? '\u00a0' : ''}</span>
      ))}
    </span>
  );
};

export default BlurText;

