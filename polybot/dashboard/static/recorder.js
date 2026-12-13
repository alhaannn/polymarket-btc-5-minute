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
  if (!confirm('Gracefully flush current data files and request polybot-recorder to stop?')) {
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

async function refreshS3Live() {
  const btn = document.getElementById('btn-s3-refresh');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Refreshing...';
  }
  try {
    const res = await recFetch('/api/recorder/s3/refresh', { method: 'POST' });
    if (res && res.ok) {
      await refreshRecorderState();
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '↻ Refresh S3';
    }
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

  // S3 backup header pill + ledger card
  const s3 = d.s3_backup || {};
  const s3Status = s3.overall_status || 'NOT_RUN';
  const s3Pill = document.getElementById('rec-pill-s3');
  const daysTotal = s3.days_recorded ?? 0;
  const daysOk = s3.days_complete ?? 0;
  const daysFail = s3.days_failed ?? 0;
  if (s3Status === 'VERIFIED') {
    setText('rec-s3-text', `S3: VERIFIED (${daysTotal}d)`);
    if (s3Pill) s3Pill.className = 'status-pill status-running';
  } else if (s3Status === 'FAILED' || s3Status === 'CORRUPT' || s3Status === 'READ_ERROR') {
    setText('rec-s3-text', `S3: ${s3Status}`);
    if (s3Pill) s3Pill.className = 'status-pill status-stopped';
  } else {
    setText('rec-s3-text', 'S3: NOT RUN');
    if (s3Pill) s3Pill.className = 'status-pill status-paused';
  }
  setText('rec-s3-bucket', `s3://${s3.bucket || 'alphora-polymarket-btc-archive'}`);
  setText('rec-s3-integrity-chip', s3Status === 'VERIFIED' ? 'MD5+SIZE VERIFIED' : s3Status);
  setText('rec-s3-days', `${daysTotal} ${daysTotal === 1 ? 'Day' : 'Days'}`);
  setText('rec-s3-days-sub', `${daysOk} complete • ${daysFail} failed`);
  setText('rec-s3-verified', fmtNum(s3.verified_total_count ?? 0));
  setText('rec-s3-new', `+${fmtNum(s3.uploaded_new_count ?? 0)} new last run`);
  const failErr = (s3.failed_count ?? 0) + (s3.corrupt_count ?? 0);
  setText('rec-s3-errors', `${s3.failed_count ?? 0} / ${s3.corrupt_count ?? 0}`);
  const errEl = document.getElementById('rec-s3-errors');
  if (errEl) errEl.style.color = failErr > 0 ? 'var(--color-red)' : 'var(--color-green)';
  setText('rec-s3-dbs', `DBs: ${s3.db_ok_count ?? 0}/${s3.db_total_count ?? 0} ok`);
  const totalGb = Number(s3.s3_total_gb ?? 0);
  const rawGb = Number(s3.s3_raw_gb ?? s3.s3_total_gb ?? 0);
  const dbsMb = Number(s3.s3_dbs_mb ?? 0);
  const resMb = Number(s3.s3_research_mb ?? 0);
  const objCount = s3.s3_total_objects ?? s3.verified_total_count ?? 0;
  const liveTag = s3.live_s3_source === 's3_live' ? 'LIVE' : 'LEDGER';
  setText('rec-s3-size', `${totalGb.toFixed(2)} GB`);
  setText(
    'rec-s3-region',
    `Raw ${rawGb.toFixed(2)}G • DB ${dbsMb.toFixed(1)}M • Res ${resMb.toFixed(1)}M (${fmtNum(objCount)} objs · ${liveTag})`,
  );

  const bill = s3.s3_bill_estimate || {};
  const currBill = Number(bill.current_monthly_usd ?? 0);
  const projBill = Number(bill.projected_30d_monthly_usd ?? currBill);
  const storageUsd = Number(bill.storage_usd ?? 0);
  const reqUsd = Number(bill.requests_usd ?? 0);
  setText('rec-s3-bill', `$${currBill.toFixed(2)}/mo`);
  setText(
    'rec-s3-bill-sub',
    `Sto $${storageUsd.toFixed(2)} + Req $${reqUsd.toFixed(2)} • 30d proj $${projBill.toFixed(2)}/mo`,
  );

  setText('rec-s3-lastrun', s3.last_run_ist || '--');
  setText('rec-s3-prune', s3.prune_enabled ? `Prune: AUTO >${Math.round(s3.prune_hours || 48)}h` : 'Prune: HELD (Keep Local)');

  const s3Tbody = document.getElementById('rec-s3-days-tbody');
  const s3Days = (s3.days_history || []).slice().reverse();
  if (s3Tbody) {
    if (!s3Days.length) {
      s3Tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">Waiting for first S3 sync...</td></tr>';
    } else {
      s3Tbody.innerHTML = s3Days.map((row) => {
        const dst = row.day_status || 'PENDING';
        const dCls = dst === 'COMPLETE' ? 'badge-settled'
          : (dst === 'FAILED' ? 'badge-failed' : (dst === 'IN_PROGRESS' ? 'badge-live' : 'badge-pending'));
        const fTot = (row.failed_count ?? 0) + (row.corrupt_count ?? 0);
        const fStyle = fTot > 0 ? ' style="color: var(--color-red); font-weight: 700;"' : '';
        const dbBadge = row.db_backed_up
          ? '<span class="badge-pill badge-settled">OK</span>'
          : '<span class="badge-pill badge-pending">--</span>';
        return `
          <tr>
            <td class="mono-val">Day ${row.day_number ?? '--'}</td>
            <td class="mono-val">${row.ist_date || '--'}</td>
            <td class="mono-val">${fmtNum(row.local_windows ?? 0)}</td>
            <td class="mono-val">${fmtNum(row.s3_verified_windows ?? 0)}</td>
            <td class="mono-val"${fStyle}>${row.failed_count ?? 0} / ${row.corrupt_count ?? 0}</td>
            <td>${dbBadge}</td>
            <td class="mono-val">${Number(row.size_mb ?? 0).toFixed(1)} MB</td>
            <td><span class="badge-pill ${dCls}">${dst}</span></td>
          </tr>
        `;
      }).join('');
    }
  }

  // Capture mission / continuous 24/7 mode
  const sess = d.session || {};
  const isContinuous = !(sess.max_duration_hours > 0);
  const pct = isContinuous
    ? 100
    : (sess.progress_pct !== null && sess.progress_pct !== undefined ? sess.progress_pct : 0);
  setText('rec-mission-label', isContinuous ? '24/7 Continuous Capture' : 'Timed Capture Mission');
  setText('rec-mission-pct', isContinuous ? 'CONTINUOUS' : `${pct.toFixed(2)}%`);
  const mBar = document.getElementById('rec-mission-bar');
  if (mBar) {
    mBar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    mBar.className = 'rec-progress-fill ' + (isContinuous ? 'rec-fill-green' : 'rec-fill-blue');
  }
  setText('rec-elapsed', sess.elapsed_formatted || '--');
  setText('rec-remaining', isContinuous ? 'Unlimited (24/7)' : (sess.remaining_formatted || '--'));
  setText('rec-eta', isContinuous ? 'Auto-Prune >48h after S3 verify' : (sess.stop_eta_ist || '--'));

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
