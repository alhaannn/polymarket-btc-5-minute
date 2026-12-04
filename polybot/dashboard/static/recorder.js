/**
 * Client polling & UI renderer for the 24/7 Data Recorder Dashboard.
 */
const recMatch = window.location.pathname.match(/^\/(recorder)/);
const REC_API_BASE = recMatch ? ('/' + recMatch[1]) : '';

async function recFetch(path, options = {}) {
  const res = await fetch(`${REC_API_BASE}${path}`, options);
  if (res.status === 401) {
    window.location.href = `${REC_API_BASE}/login`;
    return null;
  }
  return res;
}

async function checkRecAuth() {
  try {
    const res = await fetch(`${REC_API_BASE}/api/auth/me`);
    if (res.status === 401) {
      window.location.href = `${REC_API_BASE}/login`;
      return;
    }
    if (res.ok) {
      const data = await res.json();
      const logoutBtn = document.getElementById('btn-auth-logout');
      if (logoutBtn) {
        logoutBtn.style.display = data.auth_enabled ? 'inline-block' : 'none';
      }
    }
  } catch (err) {
    console.debug('Auth check error:', err);
  }
}

async function logoutRecorder() {
  try {
    await fetch(`${REC_API_BASE}/api/auth/logout`, { method: 'POST' });
  } catch (err) {
    console.debug('Logout error:', err);
  }
  window.location.href = `${REC_API_BASE}/login`;
}

async function stopRecorder() {
  if (!confirm('Gracefully flush current data files and stop polybot-recorder? PM2 (--no-autorestart) will keep it stopped until restarted.')) {
    return;
  }
  const btn = document.getElementById('btn-rec-stop');
  if (btn) btn.disabled = true;
  try {
    const res = await recFetch('/api/recorder/stop', { method: 'POST' });
    if (res && res.ok) {
      await refreshRecorderState();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function fmtUsd(v) {
  return (v !== null && v !== undefined && !isNaN(v))
    ? '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : '--';
}

function fmtCent(v) {
  return (v !== null && v !== undefined && !isNaN(v)) ? `${(Number(v) * 100).toFixed(1)}¢` : '--';
}

function fmtNum(v) {
  return (v !== null && v !== undefined && !isNaN(v)) ? Number(v).toLocaleString('en-US') : '0';
}

function fmtKb(kb) {
  if (kb === null || kb === undefined || isNaN(kb)) return '--';
  const n = Number(kb);
  return n >= 1024 ? `${(n / 1024).toFixed(2)} MB` : `${n.toFixed(1)} KB`;
}

function setText(id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}

function renderState(d) {
  if (!d) return;

  setText('rec-clock-time', d.server_time_ist || '--:--:--');

  const statusPill = document.getElementById('rec-pill-status');
  const statusText = d.status || 'UNKNOWN';
  setText('rec-status-text', statusText);
  if (statusPill) {
    statusPill.className = 'status-pill ' + (statusText === 'RECORDING' ? 'status-running' : 'status-stopped');
  }

  setText('rec-mode-text', d.compact_recording ? `COMPACT ${d.binance_sample_ms || 100}ms` : 'RAW FULL');

  const healthy = d.feeds && d.feeds.overall_healthy;
  const feedPill = document.getElementById('rec-pill-feed');
  setText('rec-feed-text', healthy ? 'FEEDS: LIVE' : `FEEDS: ${d.feeds?.health_reason || 'DEGRADED'}`);
  if (feedPill) {
    feedPill.className = 'status-pill ' + (healthy ? 'feed-live' : 'feed-degraded');
  }

  // 7-day mission
  const sess = d.session || {};
  const pct = sess.progress_pct !== null && sess.progress_pct !== undefined ? sess.progress_pct : 0;
  setText('rec-mission-pct', sess.max_duration_hours > 0 ? `${pct.toFixed(2)}%` : 'UNLIMITED');
  const mBar = document.getElementById('rec-mission-bar');
  if (mBar) mBar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
  setText('rec-elapsed', sess.elapsed_formatted || '--');
  setText('rec-remaining', sess.remaining_formatted || '--');
  setText('rec-eta', sess.stop_eta_ist || 'No timer limit');

  // Storage & Disk safety
  const st = d.storage || {};
  const freeGb = st.disk_free_gb ?? 0;
  const floorGb = sess.min_free_disk_gb ?? 1.5;
  setText('rec-disk-free-badge', `${Number(freeGb).toFixed(2)} GB FREE (${(100 - (st.disk_used_pct || 0)).toFixed(0)}%)`);
  const dBar = document.getElementById('rec-disk-bar');
  if (dBar) {
    const usedPct = Math.min(100, Math.max(0, st.disk_used_pct || 0));
    dBar.style.width = `${usedPct}%`;
    dBar.className = 'rec-progress-fill ' + (freeGb <= floorGb * 1.5 ? 'rec-fill-amber' : 'rec-fill-green');
  }
  setText('rec-disk-used', `${st.disk_used_gb ?? '--'} / ${st.disk_total_gb ?? '--'} GB`);
  setText('rec-raw-mb', `${st.raw_dir_mb ?? 0} MB`);
  setText('rec-disk-floor', `${Number(floorGb).toFixed(2)} GB`);
  setText('rec-proj-7d', st.projected_7d_gb !== null && st.projected_7d_gb !== undefined ? `~${st.projected_7d_gb} GB` : 'Calibrating...');

  // Active Window & Market
  const win = d.window || {};
  const mkt = d.market || {};
  setText('rec-slug', win.slug || 'Initializing...');
  setText('rec-win-timer', `t+${win.elapsed_sec ?? 0}s / 300s`);
  setText('rec-win-rem', `${win.remaining_sec ?? 0}s remaining`);
  setText('rec-strike-k', fmtUsd(win.strike_K));
  setText('rec-discovered', `Market discovery: ${win.discovered ? 'OK' : 'Pending'}`);
  setText('rec-cl-price', fmtUsd(mkt.chainlink_price));
  setText('rec-cl-stale', `Staleness: ${d.feeds?.chainlink?.staleness_ms ?? '--'} ms`);
  setText('rec-bn-price', fmtUsd(mkt.binance_price));
  const basisSign = (mkt.basis_usd || 0) >= 0 ? '+' : '';
  setText('rec-basis', mkt.basis_usd !== null && mkt.basis_usd !== undefined
    ? `Basis: ${basisSign}$${mkt.basis_usd.toFixed(2)} (${basisSign}${(mkt.basis_pct || 0).toFixed(3)}%)`
    : 'Basis: --');

  setText('rec-up-book', `Bid ${fmtCent(mkt.up_bid)} / Ask ${fmtCent(mkt.up_ask)}`);
  setText('rec-dn-book', `Bid ${fmtCent(mkt.down_bid)} / Ask ${fmtCent(mkt.down_ask)}`);
  setText('rec-queue-depth', `${fmtNum(win.writer_queue_size)} / ${fmtNum(win.writer_queue_max)}`);

  // Feeds & Compaction
  const f = d.feeds || {};
  setText('rec-total-windows', `${fmtNum(st.total_windows_captured)} windows`);
  setText('rec-cl-total', `${fmtNum(f.chainlink?.ticks)} ticks`);
  setText('rec-cl-meta', `Gaps: ${f.chainlink?.gaps ?? 0} • Window ticks: ${fmtNum(win.cl_ticks)}`);
  setText('rec-cl-lat', f.chainlink?.staleness_ms !== null && f.chainlink?.staleness_ms !== undefined ? `${f.chainlink.staleness_ms} ms age` : '--');

  setText('rec-bn-total', `${fmtNum(f.binance?.raw_ticks)} raw → ${fmtNum(f.binance?.buckets_written)} bars`);
  setText('rec-bn-meta', `Coalesce ratio: ${f.binance?.compression_ratio ?? 1}x • Gaps: ${f.binance?.gaps ?? 0}`);
  setText('rec-bn-lat', f.binance?.staleness_ms !== null && f.binance?.staleness_ms !== undefined ? `${f.binance.staleness_ms} ms age` : '--');

  setText('rec-clob-total', `${fmtNum(f.clob?.kept_events)} / ${fmtNum(f.clob?.raw_events)} kept`);
  setText('rec-clob-meta', `Kept ratio: ${f.clob?.kept_pct ?? 100}% (active-token filtered)`);
  setText('rec-clob-conn', f.clob?.connected ? 'WS Connected' : 'Connecting...');

  const pendCount = (d.pending_resolutions || []).length;
  setText('rec-pending-badge', `${pendCount} pending`);
  setText('rec-arch-avg', st.avg_window_tar_kb ? `${st.avg_window_tar_kb} KB / window` : 'Awaiting 1st .tar.gz');
  setText('rec-arch-meta', `Pending resolution: ${pendCount}`);
  setText('rec-arch-counts', `${st.compressed_windows ?? 0} .tar.gz • ${st.uncompressed_windows ?? 0} open`);

  // Windows table
  const tbody = document.getElementById('rec-windows-tbody');
  const wins = st.recent_windows || [];
  if (tbody) {
    if (!wins.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">Waiting for first window...</td></tr>';
    } else {
      tbody.innerHTML = wins.map((w) => {
        const stCls = w.status === 'COMPRESSED' ? 'badge-settled'
          : (w.status === 'RECORDING' ? 'badge-live' : 'badge-pending');
        const winBadge = w.winner
          ? `<span class="badge-pill ${w.winner === 'Up' ? 'win-up' : 'win-dn'}">${w.winner}</span>`
          : '<span class="muted">--</span>';
        const fFlags = w.files || {};
        const badges = ['cl', 'bn', 'mkt', 'meta', 'res']
          .map((k) => `<span class="file-dot ${fFlags[k] ? 'ok' : 'missing'}">${k.toUpperCase()}</span>`)
          .join('');
        return `
          <tr>
            <td class="mono-val">${w.time_ist || '--'}</td>
            <td class="mono-val">${w.slug || '--'}</td>
            <td><span class="badge-pill ${stCls}">${w.status}</span></td>
            <td>${winBadge}</td>
            <td class="mono-val">${fmtKb(w.size_kb)}</td>
            <td><div class="file-dots">${badges}</div></td>
          </tr>
        `;
      }).join('');
    }
  }
}

function renderLogs(logs) {
  const box = document.getElementById('rec-logs-box');
  if (!box) return;
  if (!Array.isArray(logs) || !logs.length) {
    box.innerHTML = '<div class="empty-cell">No buffered log entries yet...</div>';
    return;
  }
  box.innerHTML = logs.map((entry) => {
    const lvl = (entry.level || 'INFO').toUpperCase();
    const cls = lvl === 'ERROR' ? 'log-err' : (lvl === 'WARNING' ? 'log-warn' : 'log-info');
    const safeMsg = String(entry.message || '').replace(/[<>&]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' }[c]));
    return `<div class="rec-log-line ${cls}"><span class="log-ts">${entry.time_ist || ''}</span> <span class="log-lvl">[${lvl}]</span> ${safeMsg}</div>`;
  }).join('');
}

async function refreshRecorderState() {
  try {
    const res = await recFetch('/api/recorder/state');
    if (res && res.ok) {
      renderState(await res.json());
    }
  } catch (err) {
    console.debug('Recorder state poll error:', err);
  }
}

async function refreshRecorderLogs() {
  try {
    const res = await recFetch('/api/recorder/logs?limit=80');
    if (res && res.ok) {
      renderLogs(await res.json());
    }
  } catch (err) {
    console.debug('Recorder logs poll error:', err);
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  await checkRecAuth();
  await Promise.all([refreshRecorderState(), refreshRecorderLogs()]);
  setInterval(refreshRecorderState, 2000);
  setInterval(refreshRecorderLogs, 4000);
});
