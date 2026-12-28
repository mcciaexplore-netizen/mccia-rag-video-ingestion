import React, { useEffect, useRef } from 'react';

// One shared background for the whole app (sidebar and chat sit on it): slow aurora glow + a dot grid
// that lights up around the cursor (ReactBits "DotGrid" idea). The canvas only redraws while the pointer moves.
const GAP = 26;
const REACH = 170;
const VIOLET = [139, 108, 240];
const CORAL = [240, 118, 79];

// Lower edge of the colour band = tides: two cosine waves added together, drifting at slightly different speeds,
// so some crests dip lower than others and the pattern never repeats exactly. The two sides of the screen are
// a bit shorter than the middle (envelope). Inverted cosine: y = base + depth * (1 - cos(phase)) / 2.
// viewBox is 1440 x 400 (10 units = 1vh).
const WAVE_TOP = 160, WAVE_DEPTH = 140;
const WAVE_SPEED = 0.4;            // phase speed in radians per second (one full wave passes about every 16 s)
const WAVE_INWARD = 0.34;          // how much the dips sometimes pull further in (0 = never, 0.34 = up to 34% deeper)
const WAVE_SWELL = 0;              // 0 = one clean sine wave; raise to 0.3 to mix in a second, slower wave (tide)
const waveY = (x, t) => {
  const u = x / 1440;
  const main = (1 - Math.cos(2 * Math.PI * 2 * u - WAVE_SPEED * t)) / 2;            // 2 crests across the screen
  const swell = (1 - Math.cos(2 * Math.PI * 3.3 * u + 0.7 * WAVE_SPEED * t + 1.3)) / 2; // slower, opposite drift
  const mix = (1 - WAVE_SWELL) * main + WAVE_SWELL * swell;
  const env = 0.72 + 0.28 * Math.sin(Math.PI * Math.min(1, Math.max(0, u)));        // sides slightly shorter, middle fuller
  // some dips breathe deeper (further in) and then ease back; the deeper spots travel slowly along the wave
  const inward = 1 + WAVE_INWARD * Math.sin(2 * Math.PI * 1.3 * u - 0.55 * WAVE_SPEED * t + 0.6);
  return WAVE_TOP + WAVE_DEPTH * env * mix * inward;
};
const wavePath = (t) => {
  const pts = [];
  for (let x = -120; x <= 1560; x += 12) pts.push(`${x},${waveY(x, t).toFixed(1)}`);
  return `M-120,-200 L${pts.join(' L')} L1560,-200 Z`;
};

const BackdropFX = () => {
  const ref = useRef(null);
  const waveRef = useRef(null);

  // the tide: redraw the wave edge every frame (only while the tab is visible; still if reduced motion is on)
  useEffect(() => {
    const el = waveRef.current;
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined;
    let raf = 0;
    const t0 = performance.now();
    const tick = (now) => {
      if (!document.hidden) el.setAttribute('d', wavePath((now - t0) / 1000));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  useEffect(() => {
    const cv = ref.current;
    const ctx = cv.getContext('2d');
    let w = 0, h = 0, raf = 0, mx = -9999, my = -9999, tx = -9999, ty = -9999;

    const draw = () => {
      raf = 0;
      ctx.clearRect(0, 0, w, h);
      if (tx > -5000) { mx += (tx - mx) * 0.22; my += (ty - my) * 0.22; } else { mx = -9999; my = -9999; }
      for (let y = GAP / 2; y < h; y += GAP) {
        const fade = 0.08 + 0.14 * (1 - y / h);
        for (let x = GAP / 2; x < w; x += GAP) {
          const d = Math.hypot(x - mx, y - my);
          const k = d < REACH ? (1 - d / REACH) ** 1.6 : 0;
          if (k > 0.01) {
            const t = x / w;
            const c = VIOLET.map((v, i) => Math.round(v + (CORAL[i] - v) * t));
            ctx.fillStyle = `rgba(${c[0]},${c[1]},${c[2]},${Math.min(1, fade + k * 0.85)})`;
            ctx.beginPath(); ctx.arc(x, y, 1.2 + k * 1.7, 0, 6.2832); ctx.fill();
          } else {
            ctx.fillStyle = `rgba(255,255,255,${fade})`;
            ctx.fillRect(x - 0.6, y - 0.6, 1.2, 1.2);
          }
        }
      }
      if (tx > -5000 && (Math.abs(tx - mx) > 0.6 || Math.abs(ty - my) > 0.6)) raf = requestAnimationFrame(draw);
    };
    const ask = () => { if (!raf) raf = requestAnimationFrame(draw); };
    const size = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = window.innerWidth; h = window.innerHeight;
      cv.width = w * dpr; cv.height = h * dpr; cv.style.width = w + 'px'; cv.style.height = h + 'px';
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ask();
    };
    const move = (e) => { if (tx < -5000) { mx = e.clientX; my = e.clientY; } tx = e.clientX; ty = e.clientY; ask(); };
    const leave = () => { tx = -9999; ty = -9999; ask(); };

    size();
    window.addEventListener('resize', size);
    window.addEventListener('pointermove', move, { passive: true });
    document.addEventListener('pointerleave', leave);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', size);
      window.removeEventListener('pointermove', move);
      document.removeEventListener('pointerleave', leave);
    };
  }, []);

  return (
    <div className="fx" aria-hidden="true">
      <i className="blob b1" /><i className="blob b2" /><i className="blob b3" /><i className="blob b4" />
      <svg className="fx-wave" viewBox="0 0 1440 400" preserveAspectRatio="none" focusable="false">
        <defs>
          <linearGradient id="fx-wave-grad" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0" stopColor="#8b6cf0" /><stop offset=".5" stopColor="#c1519f" /><stop offset="1" stopColor="#f0764f" />
          </linearGradient>
        </defs>
        <path ref={waveRef} d={wavePath(0)} fill="url(#fx-wave-grad)" />
      </svg>
      <canvas ref={ref} className="fx-dots" />
    </div>
  );
};

export default BackdropFX;








