import React from 'react';
import { IoCloudUploadOutline, IoInformationCircleOutline, IoMenuOutline } from 'react-icons/io5';

// Top bar: menu (when the sidebar is hidden), current video, chat title, upload progress, upload and details.
// While a file is going up, a progress bar appears just left of the Upload button and the button says "Uploading...".
const Header = ({ video, ready, working, title, sidebarOpen, onMenu, onUpload, uploading, upload, panelOpen, onTogglePanel }) => {
  const state = !video ? '' : ready ? 'ok' : working ? 'warn' : 'warn';
  const pct = upload ? upload.pct : 0;
  return (
    <header className="topbar">
      {!sidebarOpen && (
        <button className="ico-btn" aria-label="Open sidebar" title="Open sidebar" onClick={onMenu}><IoMenuOutline /></button>
      )}
      <span className="pill vid-chip" title={video ? video.filename : 'No video selected'}>
        <span className={`dot ${state}`} />
        <span className="ellipsis">{video ? video.filename : 'No video yet'}</span>
      </span>
      <span className="title ellipsis">{title || 'New chat'}</span>
      <div className="actions">
        {upload && (
          <div className="up-inline" role="progressbar" aria-valuenow={pct} aria-valuemin="0" aria-valuemax="100"
            aria-label={'Uploading ' + upload.name} title={'Uploading ' + upload.name}>
            <span className="nm ellipsis">{upload.name.replace(/\.[^.]+$/, '')}</span>
            <span className="bar"><span style={{ width: pct + '%' }} /></span>
            <b>{pct >= 100 ? 'Finishing...' : pct + '%'}</b>
          </div>
        )}
        <button className={`pill solid${uploading ? ' busy' : ''}`} onClick={onUpload} disabled={uploading} aria-busy={uploading}
          aria-label={uploading ? 'Uploading video' : 'Upload video'} title={uploading ? 'Uploading...' : 'Upload video'}>
          {uploading ? <span className="spin dark" /> : <IoCloudUploadOutline size={18} />}
          <span className="lbl">{uploading ? 'Uploading...' : 'Upload video'}</span>
        </button>
        {video && (
          <button className={`pill${panelOpen ? ' on' : ''}`} onClick={onTogglePanel} aria-label="Video details" aria-pressed={panelOpen} title="Video details">
            <IoInformationCircleOutline size={18} /><span className="lbl">Details</span>
          </button>
        )}
      </div>
    </header>
  );
};

export default Header;

