import React, { useEffect, useRef, useState } from 'react';
import { IoArrowUp, IoAdd, IoExtensionPuzzleOutline } from 'react-icons/io5';

// Input card: question on top, tools underneath. Enter sends, Shift+Enter makes a new line.
// "prefill" ({ text, n }) puts text in the box (used by the suggestion cards).
const ChatInput = ({ onSend, busy, video, ready, working, onAttach, notice, prefill, videos, loadingVideo, onPickVideo, connectors, enabledConnectors, onToggleConnector, onOpenDrive, driveOn, onOpenMail, mailOn, onOpenReport, reportOn, onReportCommand, reportBusy, children }) => {
  const [input, setInput] = useState('');
  const areaRef = useRef(null);
  const wrapRef = useRef(null);
  const [menu, setMenu] = useState(false); // the video picker above the chip
  const [cmenu, setCmenu] = useState(false); // the connectors menu

  // close the picker on outside click or Escape
  useEffect(() => {
    if (!menu && !cmenu) return;
    const close = () => { setMenu(false); setCmenu(false); };
    const out = (e) => { if (wrapRef.current && !wrapRef.current.contains(e.target)) close(); };
    const esc = (e) => { if (e.key === 'Escape') close(); };
    document.addEventListener('mousedown', out); document.addEventListener('touchstart', out); document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', out); document.removeEventListener('touchstart', out); document.removeEventListener('keydown', esc); };
  }, [menu, cmenu]);

  // grow with the text (up to about 8 lines)
  useEffect(() => {
    const t = areaRef.current;
    if (!t) return undefined;
    const fit = () => { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 160) + 'px'; };
    fit();
    // also re-fit when the box changes width (window resize, chat switch), so it never stays stuck tall
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(fit) : null;
    if (ro) ro.observe(t);
    return () => { if (ro) ro.disconnect(); };
  }, [input]);

  // a new prefill (suggestion card) replaces the text: adjusted while rendering, as React recommends
  const [seen, setSeen] = useState(prefill);
  if (prefill !== seen) { setSeen(prefill); if (prefill && prefill.text) setInput(prefill.text); }
  useEffect(() => { if (prefill && areaRef.current) areaRef.current.focus(); }, [prefill]);

  // keep the cursor in the box after an answer arrives (not on touch screens: it would pop the keyboard up)
  useEffect(() => {
    if (!busy && areaRef.current && window.matchMedia('(pointer: fine)').matches) areaRef.current.focus();
  }, [busy]);

  // "/drive" (or just "/"): a small command menu, like the slash commands of other chat apps
  const typed = input.slice(1).toLowerCase();
  const cmds = /^\/[a-z]*$/i.test(input) ? ['drive', 'mail', 'report'].filter((c) => c.startsWith(typed)) : [];
  const slashOpen = cmds.length > 0;
  const runCmd = (c) => { setInput(''); setMenu(false); setCmenu(false); if (c === 'mail') { if (onOpenMail) onOpenMail(); } else if (c === 'report') { if (onOpenReport) onOpenReport(); } else if (onOpenDrive) onOpenDrive(); };
  const runDrive = () => runCmd(cmds[0]); // Enter / Tab take the first match: "/m" is mail, "/d" and "/" are drive

  // "/report make it more professional": the words after /report are a COMMAND for the Internal Report connector, not a question about the video
  const rc = input.match(/^\/\s*report\b\s*([\s\S]*)$/i);
  const reportCmd = rc ? rc[1].trim() : '';
  const submit = () => {
    const q = input.trim();
    if (rc && !busy) {
      if (reportCmd && onReportCommand) { onReportCommand(reportCmd); setInput(''); } else runCmd('report');
      return;
    }
    if (slashOpen && input.length > 1) { runDrive(); return; }
    if (!q || busy) return;
    if (onSend(q) !== false) setInput('');
    else if (!video) setMenu(true); // no video attached: show the picker instead of a dead end
  };

  const onKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (slashOpen) runDrive(); else submit(); }
    else if (e.key === 'Tab' && slashOpen) { e.preventDefault(); runDrive(); }
  };

  const hasWindow = React.Children.toArray(children).length > 0; // a /drive or /mail window is open (false/null children do not count)
  const state = !video ? '' : ready ? 'ok' : 'warn';
  const chipText = !video ? 'Choose a video' : ready ? video.filename : `${video.filename} (${working ? 'processing' : 'not processed yet'})`;

  return (
    <div className="input-wrap" ref={wrapRef}>
      {menu && !hasWindow && !slashOpen && (
        <div className="vmenu" role="listbox" aria-label="Choose a video">
          <div className="vhead">Attach a video to this chat</div>
          {videos && videos.some((v) => v.state === "ready") && (
            <button type="button" role="option" aria-selected={!!video && video.video_id === "__all__"} className={"vitem" + (video && video.video_id === "__all__" ? " on" : "")}
              onClick={() => { setMenu(false); onPickVideo("__all__"); }} title="Search every processed video at once">
              <span className="dot ok" /><span className="ellipsis" style={{ flex: 1 }}>All videos (whole library)</span><span className="vs">Ready</span>
            </button>
          )}
          {(!videos || videos.length === 0) && <div className="vempty">No videos yet. Use the + button to upload one.</div>}
          {(videos || []).map((v) => (
            <button key={v.filename} type="button" role="option" aria-selected={!!video && video.filename === v.filename} className={"vitem" + (video && video.filename === v.filename ? " on" : "")}
              onClick={() => { setMenu(false); onPickVideo(v.filename); }} title={v.filename}>
              <span className={"dot " + (v.state === "ready" ? "ok" : v.state === "failed" ? "bad" : v.state === "nospeech" ? "warn" : v.state === "processing" ? "warn" : "")} />
              <span className="ellipsis" style={{ flex: 1 }}>{v.filename.replace(/\.[^.]+$/, "")}</span>
              <span className="vs">{loadingVideo === v.filename ? "Opening..." : v.state === "processing" ? v.percent + "%" : ({ ready: "Ready", failed: "Failed", nospeech: "No speech", cancelled: "Stopped", new: "New" })[v.state] || ""}</span>
            </button>
          ))}
        </div>
      )}
      {children}
      {slashOpen && !hasWindow && (
        <div className="vmenu" role="listbox" aria-label="Commands">
          {cmds.includes('drive') && (
            <button type="button" role="option" aria-selected={cmds[0] === 'drive'} className={'vitem' + (cmds[0] === 'drive' ? ' on' : '')} onMouseDown={(e) => e.preventDefault()} onClick={() => runCmd('drive')}>
              <span className="ellipsis" style={{ flex: 1 }}><strong>/drive</strong> &nbsp;Import a video from Google Drive</span><span className="vs">{driveOn ? 'On' : 'Sign in'}</span>
            </button>
          )}
          {cmds.includes('report') && (
            <button type="button" role="option" aria-selected={cmds[0] === 'report'} className={'vitem' + (cmds[0] === 'report' ? ' on' : '')} onMouseDown={(e) => e.preventDefault()} onClick={() => runCmd('report')}>
              <span className="ellipsis" style={{ flex: 1 }}><strong>/report</strong> &nbsp;Write a management report of this chat</span><span className="vs">{reportOn ? 'Connected' : 'Open'}</span>
            </button>
          )}
          {cmds.includes('mail') && (
            <button type="button" role="option" aria-selected={cmds[0] === 'mail'} className={'vitem' + (cmds[0] === 'mail' ? ' on' : '')} onMouseDown={(e) => e.preventDefault()} onClick={() => runCmd('mail')}>
              <span className="ellipsis" style={{ flex: 1 }}><strong>/mail</strong> &nbsp;Read and send mail with Zoho Mail</span><span className="vs">{mailOn ? 'On' : 'Sign in'}</span>
            </button>
          )}
        </div>
      )}
      {cmenu && !hasWindow && !slashOpen && (
        <div className="vmenu cmenu" role="group" aria-label="Connectors">
          <div className="vhead">Connect tools to this chat</div>
          {(connectors || []).map((c) => {
            const on = (c.id === 'zoho-mail' ? !!mailOn : c.id === 'internal-report' ? !!reportOn : (enabledConnectors || []).includes(c.id)) && c.available;
            return (
              <div key={c.id} className={"citem" + (c.available ? "" : " off")}>
                <div className="ctext">
                  <div className="cname">{c.name}</div>
                  <div className="cdesc">{c.description}</div>
                  {c.note && <div className="cnote">{c.note}</div>}
                </div>
                <button type="button" role="switch" aria-checked={on} aria-label={(on ? 'Turn off ' : 'Turn on ') + c.name} disabled={!c.available}
                  className={"switch" + (on ? " on" : "")} onClick={() => { if (c.id === 'google-drive' || c.id === 'zoho-mail' || c.id === 'internal-report') setCmenu(false); if (onToggleConnector) onToggleConnector(c.id); }}><span /></button>
              </div>
            );
          })}
          {(!connectors || connectors.length === 0) && <div className="vempty">Connectors could not be loaded. Is the backend running?</div>}
        </div>
      )}
      {reportCmd && <div className="rep-hint"><span className="dot" /> Report command: press Enter and the report is changed end to end. Standing preferences are remembered.</div>}
      <form className="inbox" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <textarea ref={areaRef} value={input} onChange={(e) => { const v = e.target.value; setInput(v); if (v.startsWith('/')) { setMenu(false); setCmenu(false); } }} onFocus={() => { if (slashOpen) { setMenu(false); setCmenu(false); } }} onKeyDown={onKeyDown}
          placeholder={driveOn ? 'Ask anything about your video, or type /drive, /mail or /report...' : 'Ask anything about your video...'} aria-label="Your question" rows={1} enterKeyHint="send" />
        <div className="tools">
          <button type="button" className="ico-btn" aria-label="Upload a video" title="Upload a video" onClick={onAttach}><IoAdd /></button>
          <button type="button" className={"ico-btn conn" + ((enabledConnectors || []).length ? " on" : "")} aria-label="Connectors" title="Connectors" aria-haspopup="true" aria-expanded={cmenu}
            onClick={() => { setMenu(false); setCmenu((m) => !m); }}><IoExtensionPuzzleOutline />{(enabledConnectors || []).length > 0 && <span className="cbadge">{enabledConnectors.length}</span>}</button>
          {reportOn && <button type="button" className="rep-chip" onClick={onOpenReport} title="Internal Report is connected. Click to open your report."><span className={'dot' + (reportBusy ? ' pulse' : '')} /><span className="rt">{reportBusy ? 'Updating report...' : 'Report connected'}</span></button>}
          <button type="button" className="chip" title={video ? video.filename : 'Choose a video'} aria-haspopup="listbox" aria-expanded={menu} onClick={() => { setCmenu(false); setMenu((m) => !m); }}>
            <span className={`dot ${state}`} style={{ width: 8, height: 8 }} />
            <span className="ellipsis">{chipText}</span>
            <span aria-hidden="true" style={{ color: 'var(--muted)', fontSize: 11 }}>&#9662;</span>
          </button>
          <button type="submit" className="send" aria-label="Send" disabled={busy || !input.trim()}><IoArrowUp /></button>
        </div>
      </form>
      {notice && notice.text && <div className={`notice ${notice.err ? 'err' : 'info'}`} role="status">{notice.text}</div>}
    </div>
  );
};

export default ChatInput;


