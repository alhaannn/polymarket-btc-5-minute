/**
 * Polymarket Workstation Client Logic
 * Handles real-time polling, gauge animation, tab switching, and bot controls.
 */

const m = window.location.pathname.match(/^\/(paper\d*)/);
const API_BASE = m ? ('/' + m[1]) : '';

let authConfig = { authenticated: false, auth_enabled: false, pin_required: false, username: '' };
let pendingAction = null;
let dashState = null;

async function authFetch(url, options = {}) {
  const fullUrl = url.startsWith('/') ? `${API_BASE}${url}` : url;
  const res = await fetch(fullUrl, options);
  if (res.status === 401) {
    window.location.href = `${API_BASE}/login`;
    return res;
  }
  return res;
}

async function checkAuthStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/auth/me`);
    if (res.status === 401) {
      window.location.href = `${API_BASE}/login`;
      return;
    }
    if (res.ok) {
      authConfig = await res.json();
      const logoutBtn = document.getElementById('btn-auth-logout');
      if (logoutBtn) {
        logoutBtn.style.display = authConfig.auth_enabled ? 'inline-block' : 'none';
      }
    }
  } catch (err) {
    console.debug('Auth check error:', err);
  }
}

let activePerfTab = 'lifetime';
let performanceData = null;
let lastLogTimestamp = 0;
let autoScrollEnabled = true;
let lastRenderedLogHash = '';

// Pagination state for Execution & Capital Ledger History (50 items per page)
const PAGE_SIZE = 50;
let currentArchiveTab = 'orders';
let allTrades = [];
let sessionTradesOnly = false;
let allCapitalTxs = [];
let allWithdrawals = [];
let allArchiveLogs = [];
const archivePages = {
  orders: 1,
  'capital-tx': 1,
  withdrawals: 1,
  logs: 1,
};

let currentSchedule = null;
let lastScheduleReceiptTs = 0;

document.addEventListener('DOMContentLoaded', () => {
  checkAuthStatus();
  initPolling();
  updateClockIST();
  setInterval(updateClockIST, 1000);
});

function updateClockIST() {
  const now = new Date();
  const timeStr = now.toLocaleTimeString('en-GB', { timeZone: 'Asia/Kolkata', hour12: false });
  const el = document.getElementById('clock-time');
  if (el) el.textContent = timeStr;
  tickScheduleTimer();
}

function formatISTTime(unixSec) {
  if (!unixSec) return '--';
  return new Date(unixSec * 1000).toLocaleTimeString('en-GB', {
    timeZone: 'Asia/Kolkata',
    hour12: false,
  });
}

function formatISTDateTime(unixSec) {
  if (!unixSec) return '--';
  return new Date(unixSec * 1000).toLocaleString('en-GB', {
    timeZone: 'Asia/Kolkata',
    hour12: false,
  });
}

function toggleAutoScroll() {
  autoScrollEnabled = !autoScrollEnabled;
  const btn = document.getElementById('btn-toggle-autoscroll');
  if (btn) {
    btn.textContent = autoScrollEnabled ? 'Auto-scroll: ON' : 'Auto-scroll: OFF';
    btn.classList.toggle('active', autoScrollEnabled);
  }
}

function initPolling() {
  fetchState();
  fetchCapital();
  fetchPerformance();
  fetchTrades();
  fetchCapitalTransactions();
  fetchWithdrawals();
  fetchArchiveLogs();

  // Rapid refresh cycle for smooth market timer & probability gauges (500ms)
  setInterval(fetchState, 500);
  // Metrics, capital, trades, & archive logs poll every 2.0s
  setInterval(() => {
    fetchCapital();
    fetchPerformance();
    fetchTrades();
    fetchCapitalTransactions();
    fetchWithdrawals();
    fetchArchiveLogs();
  }, 2000);
}

async function fetchArchiveLogs() {
  try {
    const res = await authFetch('/api/logs?limit=1000');
    if (!res.ok) throw new Error('Logs fetch failed');
    const logs = await res.json();
    allArchiveLogs = logs || [];
    if (currentArchiveTab === 'logs') {
      renderArchiveLogs();
    }
  } catch (err) {
    console.debug('Archive logs poll error:', err);
  }
}

async function fetchState() {
  try {
    const res = await authFetch('/api/state');
    if (!res.ok) throw new Error('State fetch failed');
    const data = await res.json();
    renderState(data);
    if (data && data.capital) {
      renderCapital(data.capital);
    }
  } catch (err) {
    console.debug('State poll error:', err);
    setFeedStatusDisconnected();
  }
}

async function fetchPerformance() {
  try {
    const res = await authFetch('/api/performance');
    if (!res.ok) throw new Error('Performance fetch failed');
    performanceData = await res.json();
    renderPerformanceTab();
  } catch (err) {
    console.debug('Perf poll error:', err);
  }
}

async function fetchTrades() {
  try {
    const res = await authFetch('/api/trades?limit=1000');
    if (!res.ok) throw new Error('Trades fetch failed');
    const trades = await res.json();
    allTrades = trades || [];
    renderTradesTable();
  } catch (err) {
    console.debug('Trades poll error:', err);
  }
}

function setFeedStatusDisconnected() {
  const pill = document.getElementById('pill-feed-status');
  const text = document.getElementById('text-feed-status');
  if (pill && text) {
    pill.className = 'status-pill feed-disconnected';
    text.textContent = 'FEED: DISCONNECTED';
  }
}

function formatDurationSec(sec) {
  const s = Math.max(0, Math.round(sec));
  const hours = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hours > 0) {
    return `${hours}h ${String(mins).padStart(2, '0')}m ${String(secs).padStart(2, '0')}s`;
  } else if (mins > 0) {
    return `${mins}m ${String(secs).padStart(2, '0')}s`;
  } else {
    return `${secs}s`;
  }
}

function renderSchedule(sched) {
  if (!sched) return;
  currentSchedule = sched;
  lastScheduleReceiptTs = Date.now();

  const isWorking = !!sched.is_working;

  // 1. Header Pill
  const schedPill = document.getElementById('pill-schedule-status');
  const schedText = document.getElementById('text-schedule-status');
  if (schedPill && schedText) {
    if (isWorking) {
      schedPill.className = 'status-pill status-working';
      schedText.textContent = `WORKING • Active ${sched.working_elapsed_formatted}`;
    } else {
      schedPill.className = 'status-pill status-resting';
      schedText.textContent = `RESTING • Starts in ${sched.time_left_to_start_formatted}`;
    }
  }

  // 2. Banner Badge
  const badgeEl = document.getElementById('badge-work-rest');
  const badgeText = document.getElementById('text-work-rest-badge');
  if (badgeEl && badgeText) {
    if (isWorking) {
      badgeEl.className = 'schedule-status-badge badge-working';
      badgeText.textContent = 'WORKING (ACTIVE)';
    } else {
      badgeEl.className = 'schedule-status-badge badge-resting';
      badgeText.textContent = sched.status || 'RESTING';
    }
  }

  // 3. Window & Reason Tags
  const windowTag = document.getElementById('tag-schedule-window');
  if (windowTag) {
    windowTag.textContent = sched.prime_hours_only ? `PRIME HOURS: ${sched.schedule_window}` : '24/7 CONTINUOUS MODE';
  }

  const reasonDesc = document.getElementById('desc-schedule-reason');
  if (reasonDesc) {
    reasonDesc.textContent = sched.reason || '';
  }

  // 4. Timer Box
  const timerLbl = document.getElementById('lbl-schedule-timer');
  const timerVal = document.getElementById('val-schedule-timer');
  const timerSub = document.getElementById('sub-schedule-timer');
  if (timerLbl && timerVal && timerSub) {
    if (isWorking) {
      timerLbl.textContent = 'ACTIVE WORK DURATION';
      timerVal.textContent = sched.working_elapsed_formatted;
      timerSub.textContent = `Closes at ${sched.session_end_str} (${sched.working_remaining_formatted} left)`;
    } else {
      timerLbl.textContent = 'TIME UNTIL WORK STARTS';
      timerVal.textContent = sched.time_left_to_start_formatted;
      timerSub.textContent = `Opens at ${sched.next_start_str || '13:30:00 IST'}`;
    }
  }

  // 5. Session PnL & Trades
  const pnlVal = document.getElementById('val-schedule-session-pnl');
  const pnlSub = document.getElementById('sub-schedule-session-trades');
  if (pnlVal && pnlSub) {
    const pnl = Number(sched.session_pnl_usd || 0);
    const sign = pnl > 0 ? '+' : '';
    pnlVal.textContent = `${sign}$${pnl.toFixed(2)}`;
    pnlVal.className = 'schedule-metric-value ' + (pnl > 0 ? 'text-green' : pnl < 0 ? 'text-red' : 'pnl-neutral');

    const trades = sched.session_trades_count || 0;
    const wins = sched.session_wins || 0;
    const losses = sched.session_losses || 0;
    if (trades === 0) {
      pnlSub.textContent = isWorking ? 'No trades yet in this active session' : '0 trades (waiting for next session)';
    } else {
      pnlSub.textContent = `${trades} trade${trades > 1 ? 's' : ''} (${wins}W / ${losses}L) since session start`;
    }
  }
}

function tickScheduleTimer() {
  if (!currentSchedule || !lastScheduleReceiptTs) return;
  const elapsedSec = (Date.now() - lastScheduleReceiptTs) / 1000.0;
  const isWorking = !!currentSchedule.is_working;

  const timerVal = document.getElementById('val-schedule-timer');
  const schedText = document.getElementById('text-schedule-status');

  if (isWorking) {
    const curElapsed = (currentSchedule.working_elapsed_sec || 0) + elapsedSec;
    const formatted = formatDurationSec(curElapsed);
    if (timerVal) timerVal.textContent = formatted;
    if (schedText) schedText.textContent = `WORKING • Active ${formatted}`;
  } else {
    const curLeft = Math.max(0, (currentSchedule.time_left_to_start_sec || 0) - elapsedSec);
    const formatted = formatDurationSec(curLeft);
    if (timerVal) timerVal.textContent = formatted;
    if (schedText) schedText.textContent = `RESTING • Starts in ${formatted}`;
  }
}

function renderState(state) {
  if (!state) return;
  dashState = state;

  // 0. Render Schedule (Working / Resting & Session PnL)
  if (state.schedule) {
    renderSchedule(state.schedule);
  }

  // 0.5 Execution Mode (Paper B0, Paper1 B9, Paper2 B11, vs Live)
  const isEdge = state.strategy_name === 'edge';
  const telem = state.edge_telemetry || null;
  const variantTag = state.strategy_variant || (state.execution_mode === 'paper2' ? 'B11' : (state.execution_mode === 'paper1' ? 'B9' : 'B0'));
  const modePill = document.getElementById('pill-paper-mode');
  const titleEl = document.querySelector('.brand-title');
  const subTitleEl = document.querySelector('.brand-subtitle');
  const sMode = state.sizing_mode || (state.capital && state.capital.sizing_mode) || 'fixed';
  const rOverlay = (state.capital && state.capital.risk_overlay) || 'none';
  const isVault10 = sMode === 'vault_10';
  const isSmooth10 = sMode === 'smooth_10';
  const isVolAdapt = sMode === 'vol_adapt';
  const isRegimeKelly = sMode === 'regime_kelly';
  const isInverseRisk = sMode === 'inverse_risk';
  const isDyn = isVault10 || isSmooth10 || isVolAdapt || isRegimeKelly || isInverseRisk;
  const isC10 = rOverlay === 'c10_daily_cap';
  const isC08 = rOverlay === 'c08_equity_ema';
  const lcStatus = (state.capital && state.capital.live_cell_status) || null;
  const nextStakeUsd = Number((state.capital && state.capital.current_initial_budget !== undefined) ? state.capital.current_initial_budget : (state.stake_usd !== undefined ? state.stake_usd : 1.0));
  const seedUsd = Number((lcStatus && lcStatus.enabled) ? lcStatus.seed_usd : (state.starting_equity_usd || (isDyn ? 10.0 : 50.0)));
  if (modePill) {
    if (lcStatus && lcStatus.enabled) {
      const isPaperShadowCell = (state.execution_mode === 'paper2') || String(lcStatus.cell_id || '').startsWith('paper');
      modePill.className = isPaperShadowCell ? 'status-pill mode-paper' : 'status-pill mode-live';
      modePill.innerHTML = `<span class="status-dot"></span> ${isPaperShadowCell ? 'PAPER CELL' : 'LIVE CELL'} • ${escapeHtml(lcStatus.label)}`;
      modePill.title = isPaperShadowCell
        ? `Isolated Paper Cell Simulation (${lcStatus.cell_id}): $${Number(lcStatus.seed_usd || 0).toFixed(2)} seed (No real orders).`
        : `Isolated Real-Money Cell (${lcStatus.cell_id}): $${Number(lcStatus.seed_usd || 0).toFixed(2)} seed.`;
      document.title = isPaperShadowCell
        ? `Polymarket 5m Paper Cell (${lcStatus.label})`
        : `Polymarket 5m Live Cell (${lcStatus.label})`;
      if (titleEl) {
        titleEl.textContent = isPaperShadowCell
          ? `Polymarket 5m Paper Cell (${lcStatus.label})`
          : `Polymarket 5m Live Cell (${lcStatus.label})`;
      }
      const fSys = document.getElementById('val-footer-system');
      const fSafe = document.getElementById('val-footer-safety');
      if (fSys) fSys.textContent = isPaperShadowCell ? 'Polymarket 5-Minute Paper Cell' : 'Polymarket 5-Minute Live Cell';
      if (fSafe) {
        fSafe.textContent = isPaperShadowCell
          ? '🧪 Paper Shadow Cell Coordinator (Simulated $20 Bot 6)'
          : (state.execution_mode === 'live'
            ? '⚡ Live Atomic CLOB Coordinator (Cell Scoped)'
            : '⚡ Live Cell Mirror (Synced to Live WAL Ledger)');
      }
      const ordersTab = document.getElementById('tab-orders');
      if (ordersTab) ordersTab.textContent = isPaperShadowCell ? 'Cell Paper Orders' : 'Cell Live Orders';
    } else if (state.execution_mode === 'live') {
      modePill.className = 'status-pill mode-live';
      const liveLbl = state.bot_label || (isEdge ? `LIVE • ${variantTag}` : 'LIVE TRADING');
      modePill.innerHTML = `<span class="status-dot"></span> ${escapeHtml(liveLbl)}`;
      modePill.title = isEdge
        ? `${variantTag}: M09 Chainlink + R7 TWAP + R46 Trailing Stop + C4 Vault 10%${isC10 ? ' + C10 DailyCap 12%' : ''} (Live).`
        : 'Live real-money trading mode on Polymarket CLOB.';
      document.title = isEdge
        ? `Polymarket 5m Live Workstation (${variantTag})`
        : document.title.replace('Paper', 'Live');
      if (titleEl) {
        titleEl.textContent = isEdge
          ? `Polymarket 5m Live Workstation (${variantTag})`
          : 'Polymarket 5-Minute Live Trading Workstation';
      }
      const fSys = document.getElementById('val-footer-system');
      const fSafe = document.getElementById('val-footer-safety');
      if (fSys) fSys.textContent = 'Polymarket 5-Minute Live System';
      if (fSafe) fSafe.textContent = '⚡ Live CLOB Trading Mode (Double-Gated)';
      const ordersTab = document.getElementById('tab-orders');
      if (ordersTab) ordersTab.textContent = 'Live Orders';
    } else if (isEdge) {
      modePill.className = 'status-pill mode-paper';
      const fallbackLbl = isVault10
        ? `PAPER • ${variantTag} (M09+R7+R46)`
        : (isSmooth10 ? 'PAPER 1 • M09+R7+R46 (C2)'
          : (isVolAdapt ? 'PAPER 2 • M09+R7+R46 (C5)'
            : (state.execution_mode === 'paper2' ? 'PAPER 2 • B11' : (state.execution_mode === 'paper1' ? 'PAPER 1 • B9' : 'PAPER • B0'))));
      const label = state.bot_label || fallbackLbl;
      modePill.innerHTML = `<span class="status-dot"></span> ${escapeHtml(label)}`;
      modePill.title = isDyn
        ? `${variantTag}: M09 Chainlink + R7 TWAP + R46 Trailing Stop + ${isVault10 ? 'C4 Vault' : (isSmooth10 ? 'C2 Smooth 10%' : 'C5 Vol-Adaptive')} (Paper).`
        : 'Path-A 60s TWAP Edge Paper Simulation (No real orders).';
      if (titleEl) {
        titleEl.textContent = `Polymarket 5m Quant Workstation (${variantTag})`;
      }
    } else if (state.execution_mode === 'paper1') {
      modePill.className = 'status-pill mode-paper';
      modePill.innerHTML = '<span class="status-dot"></span> PAPER 1 (INITIAL-ONLY)';
      modePill.title = 'Paper trading mode: Initial-Only (Maximum Safety, Zero Reversals).';
    } else {
      modePill.className = 'status-pill mode-paper';
      modePill.innerHTML = '<span class="status-dot"></span> PAPER SIMULATION';
      modePill.title = 'Paper trading mode only. No live keys or real orders.';
    }
  }
  if (isEdge && subTitleEl && lcStatus && lcStatus.enabled) {
    const capUsd = Number(lcStatus.cap_usd || (telem && telem.max_stake_cap_usd) || 25);
    const modeNote = lcStatus.mode === 'ratchet'
      ? `${Math.round(Number(lcStatus.active_pct || 0) * 100)}/${Math.round((1 - Number(lcStatus.active_pct || 0)) * 100)} Split • +40% Ratchet C#${lcStatus.cycle_num || 1} • 1L_MidStop • $${capUsd.toFixed(0)} Cap`
      : 'M08 C11+C08 ($1+ Floor)';
    const wStr = telem ? `${Math.round(telem.entry_start_sec)}–${Math.round(telem.entry_end_sec)}s` : '220–285s';
    const bStr = telem ? `${telem.price_min.toFixed(2)}–${telem.price_max.toFixed(2)}` : '0.90–0.96';
    const exitLbl = (telem && !telem.trailing_prob_stop && !telem.early_exit) ? 'Hold' : 'R46';
    const vLbl = state.strategy_variant || 'M39_R55_VR_DeepBook';
    subTitleEl.innerHTML = `${escapeHtml(lcStatus.label)} &bull; ${escapeHtml(vLbl)} &bull; ${wStr} [${bStr}] &bull; ${exitLbl} &bull; ${modeNote} ($${nextStakeUsd.toFixed(2)} Next / $${seedUsd.toFixed(2)} Seed)`;
  } else if (isEdge && subTitleEl && telem) {
    const wStr = `${Math.round(telem.entry_start_sec)}–${Math.round(telem.entry_end_sec)}s`;
    const bStr = `${telem.price_min.toFixed(2)}–${telem.price_max.toFixed(2)}`;
    const eStr = `${(telem.min_edge * 100).toFixed(1)}%`;
    const zStr = `${Number(telem.z_min).toFixed(1)}`;
    const sigSrc = telem.prefer_binance_spot
      ? 'M13 Binance-Led + R7 TWAP'
      : (telem.require_ofi_align
        ? 'M05 Chainlink + R31 OFI'
        : `${escapeHtml(variantTag.split('_')[0] || 'M09')} Chainlink`);
    const erSubStr = (telem.min_er_120s && Number(telem.min_er_120s) > 0)
      ? ` + R18 ER &ge; ${Number(telem.min_er_120s).toFixed(2)}`
      : '';
    const persistStr = Number(telem.stop_loss_bid_persist_sec || 2).toFixed(1).replace(/\.0$/, '');
    const advStr = telem.stop_loss_require_adverse_spot ? ' + SpotAdv' : '';
    const tpPersist = Number(telem.trailing_prob_persist_sec || 0);
    const tpPersistStr = tpPersist > 0 ? `, ${tpPersist.toFixed(1).replace(/\.0$/, '')}s` : '';
    const r46Label = (telem.stop_loss_bid_max && Number(telem.stop_loss_bid_max) > 0)
      ? `R46 BidStop &le; $${Number(telem.stop_loss_bid_max).toFixed(2)} (${persistStr}s${advStr})`
      : (telem.trailing_prob_max_exit_prob
        ? `R46 Trailing (max P=${Number(telem.trailing_prob_max_exit_prob).toFixed(2)}${tpPersistStr})`
        : 'R46 Trailing Stop');
    const r46Str = telem.trailing_prob_stop ? ` + ${r46Label}` : '';
    const ovStr = isC10 ? ' + C10 DailyCap 12%' : (isC08 ? ' + C08 EMA20' : '');
    if (isVault10) {
      subTitleEl.innerHTML = `${sigSrc}${erSubStr}${r46Str} (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; C4 Vault 10%${ovStr} ($${nextStakeUsd.toFixed(2)} Next Stake / $${seedUsd.toFixed(0)} Seed)`;
    } else if (isRegimeKelly) {
      subTitleEl.innerHTML = `${sigSrc}${erSubStr}${r46Str} (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; C11 Regime-Kelly${ovStr} ($${nextStakeUsd.toFixed(2)} Next Stake / $${seedUsd.toFixed(0)} Seed)`;
    } else if (isInverseRisk) {
      subTitleEl.innerHTML = `${sigSrc}${erSubStr}${r46Str} (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; C7 Inverse-Risk${ovStr} ($${nextStakeUsd.toFixed(2)} Next Stake / $${seedUsd.toFixed(0)} Seed)`;
    } else if (isSmooth10) {
      subTitleEl.innerHTML = `${sigSrc}${erSubStr}${r46Str} (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; C2 Smooth 10% Active ($${nextStakeUsd.toFixed(2)} Next Stake / $${seedUsd.toFixed(0)} Seed)`;
    } else if (isVolAdapt) {
      const vr = (telem.vol_regime || 'low').toUpperCase();
      const vPct = vr === 'LOW' ? '12%' : (vr === 'MEDIUM' ? '9%' : '5%');
      subTitleEl.innerHTML = `${sigSrc}${erSubStr}${r46Str} (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; C5 Vol-Adapt ${vr} ${vPct} ($${nextStakeUsd.toFixed(2)} Next Stake / $${seedUsd.toFixed(0)} Seed)`;
    } else {
      subTitleEl.innerHTML = `60s TWAP Edge (${escapeHtml(variantTag)}) &bull; Window ${wStr} &bull; Band ${bStr} &bull; Edge &ge; ${eStr} &bull; Z &ge; ${zStr} &bull; $${Number(state.stake_usd || 5).toFixed(0)} Flat ($${seedUsd.toFixed(0)} Seed)`;
    }
  } else if (isEdge && subTitleEl) {
    subTitleEl.innerHTML = `${escapeHtml(variantTag)} &bull; M09 Chainlink + R7 TWAP + R46 Trailing Stop + C4 Vault 10%${isC10 ? ' + C10 DailyCap 12%' : ''} &bull; $${seedUsd.toFixed(0)} Seed &bull; $${nextStakeUsd.toFixed(2)} Next Stake`;
  }

  // 1. Bot status & pill
  const botPill = document.getElementById('pill-bot-status');
  const botText = document.getElementById('text-bot-status');
  if (botPill && botText) {
    botText.textContent = state.bot_status || 'UNKNOWN';
    if (state.bot_status === 'RUNNING') {
      botPill.className = 'status-pill status-running';
    } else if (state.bot_status === 'PAUSED') {
      botPill.className = 'status-pill status-paused';
    } else {
      botPill.className = 'status-pill status-stopped';
    }
  }

  // 2. Feed status & Latency
  const feedPill = document.getElementById('pill-feed-status');
  const feedText = document.getElementById('text-feed-status');
  if (feedPill && feedText) {
    if (state.feed_status === 'CONNECTED') {
      feedPill.className = 'status-pill feed-live';
      feedText.textContent = 'FEED: LIVE';
    } else if (state.feed_status === 'STALE') {
      feedPill.className = 'status-pill feed-stale';
      feedText.textContent = `FEED: STALE (${state.staleness_sec}s)`;
    } else {
      feedPill.className = 'status-pill feed-disconnected';
      feedText.textContent = 'FEED: DISCONNECTED';
    }
  }

  const latVal = document.getElementById('val-latency');
  if (latVal) {
    latVal.textContent = `${state.latency_ms.toFixed(1)} ms`;
  }

  // 3. Market Session & Clock (supports both Edge 220-285s and Legacy/Reversal 180-210s)
  const slugEl = document.getElementById('val-market-slug');
  if (slugEl) slugEl.textContent = state.current_slug || 'Scanning for active market...';

  const elapsed = Math.min(300.0, Math.max(0.0, state.elapsed_sec));
  const phaseBadge = document.getElementById('badge-market-phase');
  const barWaiting = document.getElementById('progress-bar-waiting');
  const barSnipe = document.getElementById('progress-bar-snipe');
  const barRev = document.getElementById('progress-bar-reversal');
  const barLock = document.getElementById('progress-bar-lockout');
  const winStatus = document.getElementById('val-window-status');

  if (isEdge) {
    const eStart = (telem && telem.entry_start_sec) || 220.0;
    const eEnd = (telem && telem.entry_end_sec) || 285.0;
    const zg1 = document.getElementById('zone-guide-1');
    const zg2 = document.getElementById('zone-guide-2');
    const zg3 = document.getElementById('zone-guide-3');
    const zg4 = document.getElementById('zone-guide-4');
    if (zg1) { zg1.style.left = '0%'; zg1.style.width = `${(eStart / 300.0 * 100).toFixed(2)}%`; zg1.textContent = `OBSERVE (0–${Math.round(eStart)}s)`; }
    if (zg2) { zg2.style.left = `${(eStart / 300.0 * 100).toFixed(2)}%`; zg2.style.width = `${(Math.max(0, 240 - eStart) / 300.0 * 100).toFixed(2)}%`; zg2.textContent = `SPOT`; }
    if (zg3) { zg3.style.left = '80%'; zg3.style.width = `${((eEnd - 240.0) / 300.0 * 100).toFixed(2)}%`; zg3.textContent = `TWAP EDGE (240–${Math.round(eEnd)}s)`; }
    if (zg4) { zg4.style.left = `${(eEnd / 300.0 * 100).toFixed(2)}%`; zg4.style.width = `${((300 - eEnd) / 300.0 * 100).toFixed(2)}%`; zg4.textContent = 'LOCK'; }
    const pm1 = document.getElementById('pmarker-1');
    const pm2 = document.getElementById('pmarker-2');
    const pm3 = document.getElementById('pmarker-3');
    if (pm1) pm1.textContent = `${Math.round(eStart)}s Edge Open`;
    if (pm2) pm2.textContent = '240s TWAP Start';
    if (pm3) pm3.textContent = `${Math.round(eEnd)}s Cutoff`;

    if (phaseBadge) {
      if (elapsed < eStart) {
        phaseBadge.className = 'phase-badge phase-waiting';
        phaseBadge.textContent = `OBSERVE PHASE (0 - ${Math.round(eStart)}s) • ${(eStart - elapsed).toFixed(0)}s left`;
      } else if (elapsed < 240.0) {
        phaseBadge.className = 'phase-badge phase-snipe';
        phaseBadge.textContent = `PRE-TWAP EDGE WINDOW • ${(240.0 - elapsed).toFixed(0)}s to TWAP`;
      } else if (elapsed <= eEnd) {
        phaseBadge.className = 'phase-badge phase-reversal';
        phaseBadge.textContent = `60s TWAP EDGE ACTIVE (240 - ${Math.round(eEnd)}s) • ${(eEnd - elapsed).toFixed(0)}s left`;
      } else if (elapsed < 300.0) {
        phaseBadge.className = 'phase-badge phase-lockout';
        phaseBadge.textContent = `SETTLEMENT LOCKOUT (${Math.round(eEnd)} - 300s) • ${(300.0 - elapsed).toFixed(0)}s left`;
      } else {
        phaseBadge.className = 'phase-badge phase-closed';
        phaseBadge.textContent = 'MARKET CLOSED / SETTLING (>= 300s)';
      }
    }

    if (barWaiting) barWaiting.style.width = `${(Math.min(eStart, elapsed) / 300.0) * 100.0}%`;
    if (barSnipe) barSnipe.style.width = `${(Math.max(0.0, Math.min(240.0 - eStart, elapsed - eStart)) / 300.0) * 100.0}%`;
    if (barRev) barRev.style.width = `${(Math.max(0.0, Math.min(eEnd - 240.0, elapsed - 240.0)) / 300.0) * 100.0}%`;
    if (barLock) barLock.style.width = `${(Math.max(0.0, Math.min(300.0 - eEnd, elapsed - eEnd)) / 300.0) * 100.0}%`;

    if (winStatus) {
      if (state.initial_order_triggered) {
        winStatus.className = 'stat-value status-badge-active';
        winStatus.textContent = `FILLED (${state.initial_side || 'OPEN'})`;
      } else if (elapsed < eStart) {
        winStatus.className = 'stat-value status-badge-inactive';
        winStatus.textContent = `OBSERVING (${(eStart - elapsed).toFixed(0)}s left)`;
      } else if (elapsed <= eEnd) {
        winStatus.className = 'stat-value status-badge-active';
        winStatus.textContent = elapsed >= 240.0 ? 'TWAP EDGE SCANNING' : 'SPOT EDGE SCANNING';
      } else {
        winStatus.className = 'stat-value status-badge-inactive';
        winStatus.textContent = 'SETTLEMENT (LOCKED)';
      }
    }
  } else {
    if (phaseBadge) {
      if (elapsed < 180.0) {
        phaseBadge.className = 'phase-badge phase-waiting';
        phaseBadge.textContent = `WAITING PHASE (0 - 180s) • ${(180.0 - elapsed).toFixed(0)}s left`;
      } else if (elapsed < 210.0) {
        phaseBadge.className = 'phase-badge phase-snipe';
        phaseBadge.textContent = `INITIAL SNIPE ACTIVE (180 - 210s) • ${(210.0 - elapsed).toFixed(0)}s left`;
      } else if (elapsed < 280.0) {
        phaseBadge.className = 'phase-badge phase-reversal';
        phaseBadge.textContent = `REVERSAL WINDOW (210 - 280s) • ${(280.0 - elapsed).toFixed(0)}s left`;
      } else if (elapsed < 300.0) {
        phaseBadge.className = 'phase-badge phase-lockout';
        phaseBadge.textContent = `SETTLEMENT LOCKOUT (280 - 300s) • ${(300.0 - elapsed).toFixed(0)}s left`;
      } else {
        phaseBadge.className = 'phase-badge phase-closed';
        phaseBadge.textContent = 'MARKET CLOSED / SETTLING (>= 300s)';
      }
    }

    if (barWaiting) barWaiting.style.width = `${(Math.min(180.0, elapsed) / 300.0) * 100.0}%`;
    if (barSnipe) barSnipe.style.width = `${(Math.max(0.0, Math.min(30.0, elapsed - 180.0)) / 300.0) * 100.0}%`;
    if (barRev) barRev.style.width = `${(Math.max(0.0, Math.min(70.0, elapsed - 210.0)) / 300.0) * 100.0}%`;
    if (barLock) barLock.style.width = `${(Math.max(0.0, Math.min(20.0, elapsed - 280.0)) / 300.0) * 100.0}%`;

    if (winStatus) {
      if (elapsed < 180.0) {
        winStatus.className = 'stat-value status-badge-inactive';
        winStatus.textContent = `OBSERVING (${(180.0 - elapsed).toFixed(0)}s left)`;
      } else if (elapsed < 210.0) {
        if (state.initial_order_triggered) {
          winStatus.className = 'stat-value status-badge-active';
          winStatus.textContent = `INITIAL PLACED (${state.initial_side || 'UP/DN'})`;
        } else {
          winStatus.className = 'stat-value status-badge-active';
          winStatus.textContent = 'SNIPE OPEN (89%–91%)';
        }
      } else if (elapsed < 280.0) {
        if (state.reversal_order_triggered) {
          winStatus.className = 'stat-value status-badge-active';
          winStatus.textContent = 'REVERSAL EXECUTED';
        } else if (state.initial_order_triggered) {
          winStatus.className = 'stat-value status-badge-active';
          winStatus.textContent = 'RECOVERY MONITORING (85%–95%)';
        } else {
          winStatus.className = 'stat-value status-badge-inactive';
          winStatus.textContent = 'SNIPE EXPIRED (PASS)';
        }
      } else {
        winStatus.className = 'stat-value status-badge-inactive';
        winStatus.textContent = 'SETTLEMENT (LOCKED)';
      }
    }
  }

  const elTime = document.getElementById('val-elapsed-time');
  if (elTime) elTime.textContent = `${elapsed.toFixed(1)}s`;

  const remaining = typeof state.remaining_sec === 'number' ? state.remaining_sec : Math.max(0.0, 300.0 - elapsed);
  const remTime = document.getElementById('val-remaining-time');
  if (remTime) remTime.textContent = `${remaining.toFixed(1)}s`;

  const freshEl = document.getElementById('val-data-freshness');
  if (freshEl) {
    const staleness = typeof state.staleness_sec === 'number' ? state.staleness_sec : 0.0;
    freshEl.textContent = staleness < 1 ? '< 1s ago' : `${staleness.toFixed(1)}s ago`;
  }

  // 4. Outcome Probabilities
  const upProbEl = document.getElementById('val-up-prob');
  const upCentsEl = document.getElementById('val-up-cents');
  const upAskEl = document.getElementById('val-up-ask');
  const gaugeUp = document.getElementById('gauge-up');
  const badgeUp = document.getElementById('badge-up-status');

  if (state.up_prob !== null && state.up_prob !== undefined) {
    const upPct = (state.up_prob * 100).toFixed(1);
    if (upProbEl) upProbEl.textContent = `${upPct}%`;
    if (upCentsEl) upCentsEl.textContent = `($${state.up_prob.toFixed(3)})`;
    if (upAskEl) upAskEl.textContent = `Ask: $${state.up_prob.toFixed(3)}`;
    if (gaugeUp) gaugeUp.style.width = `${Math.min(100, Math.max(0, state.up_prob * 100))}%`;

    // Up badge
    if (badgeUp) {
      if (state.is_trading_allowed && state.up_prob >= 0.85 && state.up_prob <= 0.90) {
        badgeUp.className = 'outcome-state-badge badge-qualified-initial';
        badgeUp.textContent = 'INITIAL RANGE QUALIFIED [85% - 90%]';
      } else if (state.initial_side === 'Up' && state.up_bid !== null && state.up_bid !== undefined && state.up_bid <= 0.30) {
        badgeUp.className = 'outcome-state-badge badge-qualified-reversal';
        badgeUp.textContent = 'STOP-LOSS TRIGGER ZONE [≤ 30%]';
      } else if (state.initial_side === 'Down' && state.up_prob >= 0.85) {
        badgeUp.className = 'outcome-state-badge badge-qualified-reversal';
        badgeUp.textContent = 'OPPOSING SURGE [EARLY EXIT ZONE]';
      } else {
        badgeUp.className = 'outcome-state-badge badge-neutral';
        badgeUp.textContent = state.is_trading_allowed ? 'In Trading Window' : 'Waiting Phase';
      }
    }
  } else {
    if (upProbEl) upProbEl.textContent = '--%';
    if (upAskEl) upAskEl.textContent = 'Ask: None';
  }

  const downProbEl = document.getElementById('val-down-prob');
  const downCentsEl = document.getElementById('val-down-cents');
  const downAskEl = document.getElementById('val-down-ask');
  const gaugeDown = document.getElementById('gauge-down');
  const badgeDown = document.getElementById('badge-down-status');

  if (state.down_prob !== null && state.down_prob !== undefined) {
    const downPct = (state.down_prob * 100).toFixed(1);
    if (downProbEl) downProbEl.textContent = `${downPct}%`;
    if (downCentsEl) downCentsEl.textContent = `($${state.down_prob.toFixed(3)})`;
    if (downAskEl) downAskEl.textContent = `Ask: $${state.down_prob.toFixed(3)}`;
    if (gaugeDown) gaugeDown.style.width = `${Math.min(100, Math.max(0, state.down_prob * 100))}%`;

    // Down badge
    if (badgeDown) {
      if (state.is_trading_allowed && state.down_prob >= 0.85 && state.down_prob <= 0.90) {
        badgeDown.className = 'outcome-state-badge badge-qualified-initial';
        badgeDown.textContent = 'INITIAL RANGE QUALIFIED [85% - 90%]';
      } else if (state.initial_side === 'Down' && state.down_bid !== null && state.down_bid !== undefined && state.down_bid <= 0.30) {
        badgeDown.className = 'outcome-state-badge badge-qualified-reversal';
        badgeDown.textContent = 'STOP-LOSS TRIGGER ZONE [≤ 30%]';
      } else if (state.initial_side === 'Up' && state.down_prob >= 0.85) {
        badgeDown.className = 'outcome-state-badge badge-qualified-reversal';
        badgeDown.textContent = 'OPPOSING SURGE [EARLY EXIT ZONE]';
      } else {
        badgeDown.className = 'outcome-state-badge badge-neutral';
        badgeDown.textContent = state.is_trading_allowed ? 'In Trading Window' : 'Waiting Phase';
      }
    }
  } else {
    if (downProbEl) downProbEl.textContent = '--%';
    if (downAskEl) downAskEl.textContent = 'Ask: None';
  }

  // 5. Strategy progression + Edge Oracle / 6-Gate UI
  const oracleCard = document.getElementById('card-edge-oracle');
  const gatesPanel = document.getElementById('panel-edge-gates');
  const revStepsPanel = document.getElementById('panel-reversal-steps');
  const edgeUpBox = document.getElementById('edge-metrics-up');
  const edgeDnBox = document.getElementById('edge-metrics-down');
  const stratRuleInfo = document.getElementById('strategy-rule-info');

  if (oracleCard) oracleCard.style.display = isEdge ? '' : 'none';
  if (gatesPanel) gatesPanel.style.display = isEdge ? '' : 'none';
  if (revStepsPanel) revStepsPanel.style.display = isEdge ? 'none' : '';
  if (edgeUpBox) edgeUpBox.style.display = isEdge ? '' : 'none';
  if (edgeDnBox) edgeDnBox.style.display = isEdge ? '' : 'none';

  if (isEdge) {
    renderEdgeTelemetry(state, telem);
    if (stratRuleInfo && telem) {
      const mCode = escapeHtml((variantTag.split('_')[0] || '').toUpperCase());
      const mText = telem.prefer_binance_spot
        ? '<span class="rule-highlight">M13 BN Lead</span>'
        : `<span class="rule-highlight">${mCode && mCode.startsWith('M') ? mCode : 'M09'} Chainlink</span>`;
      const ofiText = telem.require_ofi_align ? ' | <span class="rule-highlight">R31 OFI</span>' : '';
      const erLbl = telem.r55_adaptive_er ? `R55 ER &ge; ${Number(telem.min_er_120s).toFixed(2)}` : `R18 ER &ge; ${Number(telem.min_er_120s).toFixed(2)}`;
      const erText = (telem.min_er_120s && Number(telem.min_er_120s) > 0)
        ? ` | <span class="rule-highlight">${erLbl}</span>`
        : '';
      const vrText = (telem.min_vr_q4 && Number(telem.min_vr_q4) > 0)
        ? ` | <span class="rule-highlight">R56 VR &ge; ${Number(telem.min_vr_q4).toFixed(2)}</span>`
        : '';
      const r7Text = telem.require_twap_lead ? ' | <span class="rule-highlight">R7 TWAP Lead</span>' : '';
      const persistStrRule = Number(telem.stop_loss_bid_persist_sec || 2).toFixed(1).replace(/\.0$/, '');
      const advStrRule = telem.stop_loss_require_adverse_spot ? ' + SpotAdv' : '';
      const tpPersistRule = Number(telem.trailing_prob_persist_sec || 0);
      const tpPersistStrRule = tpPersistRule > 0 ? `, ${tpPersistRule.toFixed(1).replace(/\.0$/, '')}s` : '';
      const r46Prefix = telem.r62_twap_guard ? 'R62+R46' : 'R46';
      const r46LabelRule = (telem.stop_loss_bid_max && Number(telem.stop_loss_bid_max) > 0)
        ? `R46 BidStop &le; $${Number(telem.stop_loss_bid_max).toFixed(2)} (${persistStrRule}s${advStrRule})`
        : (telem.trailing_prob_max_exit_prob
          ? `${r46Prefix} P&le;${Number(telem.trailing_prob_max_exit_prob).toFixed(2)}${tpPersistStrRule}`
          : 'R46 Trailing Stop');
      const r46Text = telem.trailing_prob_stop
        ? ` | <span class="rule-highlight">${r46LabelRule}</span>`
        : (!telem.early_exit ? ' | <span class="rule-highlight">Pure Hold</span>' : '');
      const r66Text = telem.enable_r66_deep_book
        ? ` | <span class="rule-highlight">R66 DeepBook (&ge;$${Number(telem.r66_min_top2_usd || 25).toFixed(0)} / OBI &ge;${Number(telem.r66_min_obi_top3 || 0.42).toFixed(2)})</span>`
        : '';
      const r65Text = telem.enable_r65_basis_block
        ? ` | <span class="rule-highlight">R65 Basis (&le;$${Number(telem.r65_close_lead_usd || 20).toFixed(0)})</span>`
        : '';
      stratRuleInfo.innerHTML = `${escapeHtml(variantTag)}: ${mText} <span class="rule-highlight">${telem.price_min.toFixed(2)}–${telem.price_max.toFixed(2)} (${Math.round(telem.entry_start_sec)}–${Math.round(telem.entry_end_sec)}s)</span> | Net Edge &ge; <span class="rule-highlight">${(telem.min_edge * 100).toFixed(1)}%</span> | Z &ge; <span class="rule-highlight">${Number(telem.z_min).toFixed(1)}</span>${ofiText}${erText}${vrText}${r66Text}${r65Text}${r7Text}${r46Text}`;
    }
  } else {
    const stepInit = document.getElementById('step-initial');
    const titleInit = document.getElementById('title-step-initial');
    const descInit = document.getElementById('desc-step-initial');
    const stepRev = document.getElementById('step-reversal');
    const titleRev = document.getElementById('title-step-reversal');
    const descRev = document.getElementById('desc-step-reversal');

    const curBudget = (state.capital && state.capital.current_initial_budget) || 2;
    if (titleInit) titleInit.textContent = `Initial Entry ($${curBudget}.00)`;
    if (titleRev) titleRev.textContent = 'Early Exit Stop-Loss (30%)';

    if (state.initial_order_triggered) {
      if (stepInit) stepInit.className = 'exec-step-item step-done';
      if (descInit) descInit.textContent = `Filled: ${state.initial_side} ($${curBudget}.00)`;

      const hadEarlyExit = state.logs && state.logs.some(l => l.level === 'EARLY_EXIT');
      if (hadEarlyExit) {
        if (stepRev) stepRev.className = 'exec-step-item step-done';
        if (descRev) descRev.textContent = 'Early Exit Executed (Salvaged ~30%)';
      } else {
        if (stepRev) stepRev.className = 'exec-step-item step-active';
        if (descRev) descRev.textContent = `Active: Stop-loss armed (liquidate if ${state.initial_side} ≤ 0.30)`;
      }
    } else {
      if (stepInit) {
        stepInit.className = state.is_trading_allowed ? 'exec-step-item step-active' : 'exec-step-item';
      }
      if (descInit) {
        descInit.textContent = state.is_trading_allowed ? 'Active: scanning 85%–90% (Price ≤ 0.900)' : 'Waiting: gate opens at 180s';
      }
      if (stepRev) stepRev.className = 'exec-step-item';
      if (descRev) descRev.textContent = 'Awaiting initial trade';
    }
  }

  // 6. Logs stream
  if (state.logs && state.logs.length > 0) {
    renderLogs(state.logs);
  }

  // 7. Capital state rendering
  if (state.capital) {
    renderCapital(state.capital);
  }

  // 8. Multi-Market Fleet & Grid Rendering (Paper Mode Only)
  const isLive = state.execution_mode === 'live' || state.is_live;
  const mmSections = [
    document.getElementById('card-mm-fleet-banner'),
    document.getElementById('section-mm-grid'),
    document.getElementById('card-mm-asset-ledger'),
    document.getElementById('card-mm-sweeper-ledger')
  ];
  const isMultiAsset = state.multi_market && Object.keys(state.multi_market.matrix || {}).length > 1;
  const showMultiMarket = !isLive && !!state.multi_market && isMultiAsset;
  mmSections.forEach(el => {
    if (el) el.style.display = showMultiMarket ? '' : 'none';
  });

  if (showMultiMarket) {
    renderMultiMarket(state.multi_market);
  }
}

function renderMultiMarket(mm) {
  if (!mm) return;

  // 1. Fleet Banner Metrics
  const fleetTotalEl = document.getElementById('val-fleet-total');
  if (fleetTotalEl && mm.fleet_equity_usd !== undefined) {
    fleetTotalEl.textContent = `$${mm.fleet_equity_usd.toFixed(2)}`;
  }

  const fleetSweptEl = document.getElementById('val-fleet-swept');
  const pillSwept = document.getElementById('pill-fleet-swept');
  if (fleetSweptEl && mm.total_swept_usd !== undefined) {
    fleetSweptEl.textContent = `$${mm.total_swept_usd.toFixed(2)}`;
    if (pillSwept) pillSwept.textContent = `SWEPT: $${mm.total_swept_usd.toFixed(2)} USDC`;
  }

  const fleetStatusEl = document.getElementById('val-fleet-status');
  const fleetStatusSub = document.getElementById('val-fleet-status-sub');
  const pillActive = document.getElementById('pill-fleet-active');
  if (fleetStatusEl) {
    const act = mm.active_cells_count !== undefined ? mm.active_cells_count : 6;
    const hlt = mm.halted_cells_count || 0;
    fleetStatusEl.textContent = `${act}/6 HEALTHY`;
    if (fleetStatusSub) fleetStatusSub.textContent = `Halted Cells: ${hlt} (Bulkhead Ready)`;
    if (pillActive) pillActive.textContent = `${act}/6 ACTIVE`;
  }

  const pillArbiter = document.getElementById('pill-fleet-arbiter');
  if (pillArbiter && mm.arbiter) {
    pillArbiter.textContent = `ARBITER: ${mm.arbiter.status_text || '0/1 SLOTS (STANDBY)'}`;
  }

  // Radar
  const radar = mm.next_harvest_radar;
  if (radar) {
    const rLeader = document.getElementById('val-radar-leader');
    const rDesc = document.getElementById('val-radar-desc');
    if (rLeader) {
      rLeader.textContent = `${radar.leader_asset || 'NONE'}: $${(radar.leader_equity || 0).toFixed(2)}`;
    }
    if (rDesc) {
      rDesc.textContent = `$${(radar.distance_to_milestone || 0).toFixed(2)} to $100 Sweep (Est: +$${(radar.est_sweep_amount_usd || 0).toFixed(2)})`;
    }
  }

  // 2. Render 6 Asset Cards
  const gridContainer = document.getElementById('container-mm-matrix-grid');
  if (gridContainer && mm.matrix) {
    const order = ['btc', 'eth', 'sol', 'doge', 'xrp', 'bnb'];
    const cardsHtml = order.map(assetKey => {
      const item = mm.matrix[assetKey] || {};
      const assetUpper = (item.asset || assetKey).toUpperCase();
      const strikeStr = item.strike_k ? `$${Number(item.strike_k).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 4})}` : '--';
      const spotStr = item.spot_p ? `$${Number(item.spot_p).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 4})}` : '--';
      const diffVal = item.diff || 0.0;
      const diffStr = diffVal >= 0 ? `+${diffVal.toFixed(2)}` : diffVal.toFixed(2);
      const diffColor = diffVal >= 0 ? 'var(--color-green)' : 'var(--color-red)';

      const upProb = item.up_prob !== undefined ? item.up_prob : 50.0;
      const downProb = item.down_prob !== undefined ? item.down_prob : 50.0;

      const cellCap = item.cell_equity !== undefined ? item.cell_equity : 12.0;
      const progPct = item.progress_pct !== undefined ? item.progress_pct : ((cellCap / 100) * 100).toFixed(1);
      const initStake = item.initial_budget || 1;
      const revStake = item.reversal_budget || 11;

      const status = item.cell_status || 'ACTIVE';
      let cardClass = 'mm-asset-card card-active';
      let badgeClass = 'mm-card-badge badge-active';
      let badgeText = 'ACTIVE';

      if (status === 'HALTED_DEPLETED') {
        cardClass = 'mm-asset-card card-halted';
        badgeClass = 'mm-card-badge badge-halted';
        badgeText = 'HALTED (AWAITING REVIVER)';
      } else if (status === 'TRIGGER_ZONE') {
        cardClass = 'mm-asset-card card-trigger';
        badgeClass = 'mm-card-badge badge-trigger';
        badgeText = 'TRIGGER ZONE (89-91%)';
      } else if (status === 'POSITION_ACTIVE') {
        cardClass = 'mm-asset-card card-position';
        badgeClass = 'mm-card-badge badge-position';
        badgeText = `POSITION ACTIVE ($${initStake})`;
      } else if (status === 'REVERSAL_ACTIVE') {
        cardClass = 'mm-asset-card card-position';
        badgeClass = 'mm-card-badge badge-reversal';
        badgeText = `REVERSAL HEDGE ($${revStake})`;
      } else if (status === 'TARGET_GRADUATED') {
        cardClass = 'mm-asset-card card-graduated';
        badgeClass = 'mm-card-badge badge-graduated';
        badgeText = 'GRADUATING ($100)';
      }

      return `
        <div class="${cardClass}" id="card-asset-${assetKey}">
          <div class="mm-card-header">
            <div class="mm-card-title-group">
              <span class="mm-card-symbol">${assetUpper}/USD</span>
              <span style="font-size: 11px; color: var(--text-muted); font-family: var(--font-mono);">5M</span>
            </div>
            <span class="${badgeClass}">${badgeText}</span>
          </div>

          <div class="mm-card-prices">
            <div>Strike (K): <span class="mm-price-val">${strikeStr}</span></div>
            <div>Spot (Pt): <span class="mm-price-val">${spotStr}</span> (<span style="color: ${diffColor}; font-weight: 600;">${diffStr}</span>)</div>
          </div>

          <div class="mm-prob-container">
            <div class="mm-prob-labels">
              <span style="color: var(--color-green);">UP: ${upProb.toFixed(1)}%</span>
              <span style="color: var(--color-red);">DOWN: ${downProb.toFixed(1)}%</span>
            </div>
            <div class="mm-prob-track">
              <div class="mm-prob-fill" style="width: ${Math.min(100, Math.max(0, upProb))}%;"></div>
            </div>
          </div>

          <div class="mm-card-financials">
            <div>
              <div class="mm-fin-capital">$${Number(cellCap).toFixed(2)}</div>
              <div class="mm-fin-progress">Progress: ${progPct}% to $100</div>
            </div>
            <div style="text-align: right;">
              <div class="mm-fin-stake">$${initStake} Init / $${revStake} Rev</div>
              <div style="font-size: 10px; color: var(--text-muted); font-family: var(--font-mono);">${item.wins || 0}W - ${item.losses || 0}L</div>
            </div>
          </div>
        </div>
      `;
    }).join('');

    gridContainer.innerHTML = cardsHtml;
  }

  // 3. Render Per-Asset Table
  const tbodyAsset = document.getElementById('tbody-asset-ledger');
  if (tbodyAsset && mm.matrix) {
    const order = ['btc', 'eth', 'sol', 'doge', 'xrp', 'bnb'];
    const rowsHtml = order.map(assetKey => {
      const item = mm.matrix[assetKey] || {};
      const assetUpper = (item.asset || assetKey).toUpperCase();
      const cap = Number(item.cell_equity !== undefined ? item.cell_equity : 12.0).toFixed(2);
      const initStake = item.initial_budget || 1;
      const revStake = item.reversal_budget || 11;
      const trades = item.trades || 0;
      const wins = item.wins || 0;
      const losses = item.losses || 0;
      const winRate = item.win_rate !== undefined ? `${item.win_rate.toFixed(1)}%` : '--';
      const grossP = Number(item.gross_profit || 0).toFixed(2);
      const grossL = Number(item.gross_loss || 0).toFixed(2);
      const netPnL = Number(item.net_pnl || 0).toFixed(2);
      const pnlColor = Number(netPnL) >= 0 ? 'var(--color-green)' : 'var(--color-red)';
      const prog = item.progress_pct !== undefined ? `${item.progress_pct}%` : `${((Number(cap)/100)*100).toFixed(1)}%`;
      const status = item.cell_status || 'ACTIVE';

      return `
        <tr>
          <td><strong>${assetUpper}</strong></td>
          <td style="font-family: var(--font-mono); font-weight: 600;">$${cap}</td>
          <td style="font-family: var(--font-mono);">$${initStake} / $${revStake}</td>
          <td>${trades}</td>
          <td>${wins} / ${losses}</td>
          <td style="font-weight: 600;">${winRate}</td>
          <td style="color: var(--color-green);">+$${grossP}</td>
          <td style="color: var(--color-red);">-$${grossL}</td>
          <td style="color: ${pnlColor}; font-weight: 700;">${Number(netPnL) >= 0 ? '+' : ''}$${netPnL}</td>
          <td>
            <div style="display: flex; align-items: center; gap: 6px;">
              <div style="flex: 1; height: 6px; background: var(--border-light); border-radius: 3px; overflow: hidden;">
                <div style="width: ${prog}; height: 100%; background: #10b981;"></div>
              </div>
              <span style="font-size: 11px; font-family: var(--font-mono);">${prog}</span>
            </div>
          </td>
          <td><span class="mm-card-badge ${status === 'HALTED_DEPLETED' ? 'badge-halted' : 'badge-active'}">${status}</span></td>
        </tr>
      `;
    }).join('');

    tbodyAsset.innerHTML = rowsHtml;
  }

  // 4. Render Binance Sweeper Ledger
  const tbodySweeper = document.getElementById('tbody-sweeper-ledger');
  if (tbodySweeper) {
    const harvests = mm.recent_harvests || [];
    if (harvests.length > 0) {
      tbodySweeper.innerHTML = harvests.map(h => {
        const timeStr = h.timestamp_ts ? formatISTDateTime(h.timestamp_ts) : '--';
        const revivedStr = h.halted_revived_assets && h.halted_revived_assets.length > 0 ? h.halted_revived_assets.join(', ') : 'None (0 Halted)';
        return `
          <tr>
            <td style="font-family: var(--font-mono);">${timeStr}</td>
            <td><strong>${h.winning_asset}</strong></td>
            <td><span class="status-pill mode-paper">$100.00 MILESTONE</span></td>
            <td>${revivedStr}</td>
            <td style="font-family: var(--font-mono); font-weight: 700; color: #d97706;">+$${Number(h.sweep_amount_usd).toFixed(2)} USDC</td>
            <td><span class="status-pill feed-live">CONFIRMED (POLYGON POS)</span></td>
          </tr>
        `;
      }).join('');
    }
  }
}

function getTagClass(level) {
  const lvl = (level || '').toUpperCase();
  if (lvl.includes('REVERSAL')) return 'tag-reversal';
  if (lvl.includes('SIGNAL')) return 'tag-signal';
  if (lvl.includes('ORDER')) return 'tag-order';
  if (lvl.includes('BUY') || lvl.includes('FILL')) return 'tag-buy';
  if (lvl.includes('SETTLED')) return 'tag-settled';
  if (lvl.includes('REJECTED')) return 'tag-rejected';
  if (lvl.includes('SHUTDOWN')) return 'tag-shutdown';
  if (lvl.includes('RESERVE') || lvl.includes('CAPITAL')) return 'tag-capital';
  if (lvl.includes('MARKET')) return 'tag-market';
  if (lvl.includes('RECON')) return 'tag-recon';
  if (lvl.includes('CONTROL')) return 'tag-control';
  if (lvl.includes('WARN')) return 'tag-warning';
  return 'tag-info';
}

function renderLogs(logs) {
  const container = document.getElementById('log-stream');
  if (!container) return;

  if (!logs || logs.length === 0) {
    container.innerHTML = '<div class="log-empty">Listening for engine trade events and telemetry...</div>';
    return;
  }

  // Display in chronological order (oldest at top, newest at bottom of scroller)
  const chronological = logs.slice().reverse();
  const currentHash = chronological.map(l => `${l.timestamp}-${l.level}-${l.message}`).join('|');
  if (currentHash === lastRenderedLogHash) {
    return; // Don't disrupt DOM or scroll position if logs unchanged
  }
  lastRenderedLogHash = currentHash;

  const entriesHtml = chronological.map(l => {
    const tagClass = getTagClass(l.level);
    const timeStr = l.timestamp ? formatISTTime(l.timestamp) : (l.time_str || '--');
    return `
      <div class="log-entry">
        <span class="log-time">${timeStr}</span>
        <span class="log-tag ${tagClass}">${escapeHtml(l.level)}</span>
        <span class="log-message">${escapeHtml(l.message)}</span>
      </div>
    `;
  }).join('');

  container.innerHTML = entriesHtml;

  if (autoScrollEnabled) {
    container.scrollTop = container.scrollHeight;
  }
}

function renderPerformanceTab() {
  if (!performanceData) return;
  const metrics = performanceData[activePerfTab] || performanceData['lifetime'];
  if (!metrics) return;

  // Net PnL
  const pnlEl = document.getElementById('val-net-pnl');
  const pnlStatus = document.getElementById('val-pnl-status');
  if (pnlEl) {
    const pnl = metrics.net_pnl_usd;
    pnlEl.textContent = `${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}`;
    if (pnl > 0) {
      pnlEl.className = 'metric-large pnl-positive';
      if (pnlStatus) pnlStatus.textContent = 'NET PROFIT (REALIZED)';
    } else if (pnl < 0) {
      pnlEl.className = 'metric-large pnl-negative';
      if (pnlStatus) pnlStatus.textContent = 'NET LOSS (REALIZED)';
    } else {
      pnlEl.className = 'metric-large pnl-neutral';
      if (pnlStatus) pnlStatus.textContent = metrics.settled_trades > 0 ? 'BREAK EVEN' : 'NO REALIZED TRADES';
    }
  }

  // Win rate
  const wrEl = document.getElementById('val-win-rate');
  const winCountEl = document.getElementById('val-win-count');
  if (wrEl) wrEl.textContent = `${metrics.win_rate_pct.toFixed(1)}%`;
  if (winCountEl) winCountEl.textContent = `${metrics.wins} Wins / ${metrics.losses} Losses`;

  // Gross profit / loss
  const gpEl = document.getElementById('val-gross-profit');
  if (gpEl) gpEl.textContent = `+$${metrics.gross_profit_usd.toFixed(2)}`;
  const glEl = document.getElementById('val-gross-loss');
  if (glEl) glEl.textContent = `-$${metrics.gross_loss_usd.toFixed(2)}`;

  // Total orders & model summary
  const ordersEl = document.getElementById('val-total-orders');
  const splitEl = document.getElementById('val-order-split');
  if (ordersEl) ordersEl.textContent = metrics.total_trades;
  const isEdge = dashState && dashState.strategy_name === 'edge';
  const sMode = (dashState && (dashState.sizing_mode || (dashState.capital && dashState.capital.sizing_mode))) || 'fixed';
  const isDyn = ['vault_10', 'smooth_10', 'vol_adapt', 'regime_kelly', 'inverse_risk'].includes(sMode);
  const curInitStake = (dashState && dashState.capital && dashState.capital.current_initial_budget !== undefined)
    ? dashState.capital.current_initial_budget
    : ((dashState && dashState.stake_usd !== undefined) ? dashState.stake_usd : (isDyn ? 1.0 : 5.0));
  if (splitEl) {
    if (isEdge) {
      const wagered = Number(metrics.total_staked_usd || 0).toFixed(2);
      const roi = Number(metrics.roi_pct || 0);
      const modeTag = sMode === 'vault_10' ? 'C4 (10%)' : (sMode === 'smooth_10' ? 'C2 (10%)' : (sMode === 'vol_adapt' ? 'C5 (Vol)' : (sMode === 'regime_kelly' ? 'C11 (Kelly)' : (sMode === 'inverse_risk' ? 'C7 (InvRisk)' : 'Flat'))));
      const stakeLabel = isDyn ? `$${Number(curInitStake).toFixed(2)} ${modeTag}` : `$${Number(curInitStake).toFixed(0)} Flat`;
      splitEl.textContent = `${stakeLabel} • Wagered $${wagered} (${roi >= 0 ? '+' : ''}${roi.toFixed(2)}% ROI)`;
    } else {
      splitEl.textContent = `${metrics.initial_trades} Initial ($${curInitStake}) • Pure Early Exit`;
    }
  }

  // Model & markets
  const revCountEl = document.getElementById('val-reversals-count');
  const revLabelEl = document.getElementById('label-reversals-count');
  const mktCountEl = document.getElementById('val-markets-count');
  if (isEdge) {
    const variant = (dashState && dashState.strategy_variant) || 'EDGE';
    const fees = Number(metrics.fees_paid_usd || 0).toFixed(3);
    if (revLabelEl) revLabelEl.textContent = 'Exact 5m Fees & Scope';
    if (revCountEl) revCountEl.textContent = `${variant} • $${fees} Fees`;
    if (mktCountEl) mktCountEl.textContent = `${performanceData.markets_observed} Session Markets (${performanceData.all_time_trades_count || metrics.total_trades} All-Time Rows)`;
    const sessRoiEl = document.getElementById('val-edge-session-roi');
    const feesPaidEl = document.getElementById('val-edge-fees-paid');
    if (activePerfTab === 'lifetime') {
      const roi = Number(metrics.roi_pct || 0);
      if (sessRoiEl) sessRoiEl.textContent = `${roi >= 0 ? '+' : ''}${roi.toFixed(2)}% ($${Number(metrics.total_staked_usd || 0).toFixed(2)} wagered)`;
      if (feesPaidEl) feesPaidEl.textContent = `$${fees}`;
    }
  } else {
    if (revLabelEl) revLabelEl.textContent = 'Protected Trade Model';
    if (revCountEl) revCountEl.textContent = 'Pure Early Exit';
    if (mktCountEl) mktCountEl.textContent = `${performanceData.markets_observed} Markets Observed (Stop-Loss ≤ 30%)`;
  }
}

function switchPerfTab(tabName) {
  activePerfTab = tabName;
  document.querySelectorAll('.time-tabs .tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.getAttribute('data-tab') === tabName);
  });
  renderPerformanceTab();
}

function toggleSessionTradesFilter() {
  sessionTradesOnly = !sessionTradesOnly;
  const btn = document.getElementById('btn-toggle-session-trades');
  const seedBase = Number((dashState && dashState.starting_equity_usd) || 50.0);
  if (btn) {
    btn.textContent = sessionTradesOnly ? `History: Session ($${seedBase.toFixed(0)})` : 'History: All';
    btn.classList.toggle('active', sessionTradesOnly);
  }
  archivePages.orders = 1;
  renderTradesTable();
}

function renderTradesTable(trades) {
  if (trades !== undefined) {
    allTrades = trades || [];
  }
  const tbody = document.getElementById('tbody-trades');
  if (!tbody) return;

  const baselineTs = (dashState && dashState.session_baseline_ts) || (performanceData && performanceData.session_baseline_ts) || null;
  const displayTrades = (sessionTradesOnly && baselineTs)
    ? allTrades.filter(t => (t.exec_ts || 0) >= baselineTs)
    : allTrades;

  const total = displayTrades.length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (archivePages.orders > totalPages) archivePages.orders = totalPages;
  if (archivePages.orders < 1) archivePages.orders = 1;

  const page = archivePages.orders;
  const start = (page - 1) * PAGE_SIZE;
  const pageItems = displayTrades.slice(start, start + PAGE_SIZE);

  if (total === 0) {
    const isLive = document.getElementById('pill-paper-mode')?.classList.contains('mode-live');
    tbody.innerHTML = `
      <tr class="table-row-empty">
        <td colspan="13">${isLive ? 'No live trades recorded yet in this session.' : 'No paper trades recorded yet in this view.'}</td>
      </tr>
    `;
  } else {
    tbody.innerHTML = pageItems.map(t => {
      const isPreReset = Boolean(baselineTs && t.exec_ts && t.exec_ts < baselineTs);
      let pnlClass = 'pnl-neutral';
      let pnlText = '--';

      if (t.status === 'SETTLED' && t.pnl_usd !== null) {
        pnlClass = t.pnl_usd >= 0 ? 'text-green' : 'text-red';
        pnlText = `${t.pnl_usd >= 0 ? '+' : ''}$${t.pnl_usd.toFixed(2)}`;
      }

      let typeBadge = '';
      if (t.winner === 'EXIT_EARLY' || t.signal_type === 'EARLY_EXIT') {
        typeBadge = `<span class="badge-tag-early-exit">EARLY EXIT 30%</span>`;
      } else if (t.signal_type === 'REVERSAL') {
        typeBadge = `<span class="badge-tag-reversal">REVERSAL</span>`;
      } else if (dashState && dashState.strategy_name === 'edge' && !isPreReset) {
        const numStake = Number(t.stake_usd || 5);
        const stakeVal = Number.isInteger(numStake) ? numStake.toFixed(0) : numStake.toFixed(2);
        const isDynMode = ['vault_10', 'smooth_10', 'vol_adapt', 'regime_kelly', 'inverse_risk'].includes(dashState.sizing_mode || '');
        const vLabel = dashState.strategy_variant ? String(dashState.strategy_variant).split('_')[0] : (isDynMode ? 'EDGE' : 'EDGE');
        typeBadge = `<span class="badge-tag-edge">${vLabel} $${stakeVal}</span>`;
      } else {
        const stakeVal = t.stake_usd ? Math.round(t.stake_usd) : 2;
        typeBadge = `<span class="badge-tag-initial">INITIAL $${stakeVal}</span>`;
      }
      if (isPreReset) {
        typeBadge += `<span class="badge-tag-prereset" title="Executed prior to $50 session reset">PRE-RESET</span>`;
      }

      const sideBadge = t.side === 'Up'
        ? `<span class="outcome-pill pill-up">UP</span>`
        : `<span class="outcome-pill pill-down">DOWN</span>`;

      const timeStr = formatISTTime(t.exec_ts);
      const latStr = t.latency_ms ? `${t.latency_ms.toFixed(1)}ms` : '< 1ms';

      return `
        <tr>
          <td><code>${t.order_id}</code></td>
          <td><code>${t.slug}</code></td>
          <td>${typeBadge}</td>
          <td>${sideBadge}</td>
          <td>$${t.stake_usd.toFixed(2)}</td>
          <td>${t.shares.toFixed(2)}</td>
          <td>$${t.avg_price.toFixed(3)}</td>
          <td>${t.trigger_prob ? (t.trigger_prob * 100).toFixed(1) + '%' : '--'}</td>
          <td>${latStr}</td>
          <td>${timeStr}</td>
          <td><strong>${t.status}</strong></td>
          <td>${t.winner || '--'}</td>
          <td class="${pnlClass}"><strong>${pnlText}</strong></td>
        </tr>
      `;
    }).join('');
  }

  if (currentArchiveTab === 'orders') {
    updatePaginationControls(total, page, totalPages, 'orders');
  }
}

function sendControl(action) {
  if (authConfig && authConfig.pin_required) {
    openPinModal(action);
  } else {
    executeControl(action);
  }
}

async function executeControl(action, pin = '') {
  try {
    const payload = { action };
    if (pin) payload.pin = pin;
    const res = await authFetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const result = await res.json();
    if (!res.ok) {
      throw new Error(result.message || 'Action failed');
    }
    console.log('Control response:', result);
    fetchState();
    return true;
  } catch (err) {
    if (!pin) {
      alert('Failed to send control command: ' + err.message);
    }
    throw err;
  }
}

function openPinModal(action) {
  pendingAction = action;
  const overlay = document.getElementById('pin-modal-overlay');
  const prompt = document.getElementById('pin-modal-prompt');
  const input = document.getElementById('action-pin-input');
  const errBox = document.getElementById('pin-modal-error');
  if (errBox) {
    errBox.textContent = '';
    errBox.classList.add('hidden');
  }
  if (input) {
    input.value = '';
  }
  if (prompt) {
    prompt.innerHTML = `You are requesting to change bot state to <strong>${action.toUpperCase()}</strong>. Enter your 4-digit Security PIN to confirm:`;
  }
  if (overlay) {
    overlay.classList.remove('hidden');
    setTimeout(() => {
      if (input) input.focus();
    }, 100);
  }
}

function closePinModal() {
  pendingAction = null;
  const overlay = document.getElementById('pin-modal-overlay');
  if (overlay) overlay.classList.add('hidden');
}

function handlePinKey(event) {
  if (event.key === 'Enter') {
    submitPinAction();
  } else if (event.key === 'Escape') {
    closePinModal();
  }
}

async function submitPinAction() {
  const input = document.getElementById('action-pin-input');
  const errBox = document.getElementById('pin-modal-error');
  const btn = document.getElementById('btn-confirm-action-pin');
  const pin = input ? input.value.trim() : '';

  if (!pin) {
    if (errBox) {
      errBox.textContent = 'Please enter your Security PIN';
      errBox.classList.remove('hidden');
    }
    return;
  }

  if (btn) btn.disabled = true;
  try {
    await executeControl(pendingAction, pin);
    closePinModal();
  } catch (err) {
    if (errBox) {
      errBox.textContent = err.message || 'Invalid Security PIN';
      errBox.classList.remove('hidden');
    }
    if (input) {
      input.value = '';
      input.focus();
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function logoutUser() {
  try {
    await fetch(`${API_BASE}/api/auth/logout`, { method: 'POST' });
  } catch (e) {
    console.debug('Logout error:', e);
  }
  window.location.href = `${API_BASE}/login`;
}

function clearLocalLogs() {
  const container = document.getElementById('log-stream');
  if (container) {
    container.innerHTML = '<div class="log-empty">Log cleared locally.</div>';
  }
}

function exportTradesCSV() {
  window.open(`${API_BASE}/api/trades/csv`, '_blank');
}

function renderEdgeTelemetry(state, telem) {
  const variantTag = state.strategy_variant || (state.execution_mode === 'paper2' ? 'B11' : (state.execution_mode === 'paper1' ? 'B9' : 'B0'));
  const varPill = document.getElementById('pill-edge-variant');
  if (varPill) {
    varPill.textContent = `${variantTag} • 60s TWAP EDGE`;
  }
  const srcPill = document.getElementById('pill-edge-signal-src');
  if (srcPill && telem) {
    const parts = [];
    if (String(variantTag).startsWith('M39')) {
      parts.push('M39 CHAINLINK');
    } else if (String(variantTag).startsWith('M38')) {
      parts.push('M38 CHAINLINK');
    } else if (telem.prefer_binance_spot) {
      parts.push('M13 BN LEAD');
    } else if (String(variantTag).startsWith('M05') || telem.require_ofi_align) {
      parts.push('M05 CHAINLINK');
    } else if (String(variantTag).startsWith('M10')) {
      parts.push('M10 CHAINLINK');
    } else if (String(variantTag).startsWith('M08') || (Number(telem.price_min) <= 0.875 && Number(telem.price_max) >= 0.945)) {
      parts.push('M08 CHAINLINK');
    } else {
      parts.push('M09 CHAINLINK');
    }
    if (telem.require_ofi_align) parts.push('R31 OFI');
    if (telem.enable_r48_conf_tier) parts.push('R48 TIER');
    if (telem.enable_r50_wr_throttle) parts.push('R50 WR');
    if (telem.min_er_120s && Number(telem.min_er_120s) > 0) parts.push(`${telem.r55_adaptive_er ? 'R55' : 'R18'} ER>=${Number(telem.min_er_120s).toFixed(2)}`);
    if (telem.min_vr_q4 && Number(telem.min_vr_q4) > 0) parts.push(`R56 VR>=${Number(telem.min_vr_q4).toFixed(2)}`);
    if (telem.require_twap_lead) parts.push('R7 TWAP');
    if (telem.max_vwap_z) parts.push('R22 VWAP');
    if (telem.trailing_prob_stop) {
      const persistStrPill = Number(telem.stop_loss_bid_persist_sec || 2).toFixed(1).replace(/\.0$/, '');
      const advStrPill = telem.stop_loss_require_adverse_spot ? ' SpotAdv' : '';
      const tpP = Number(telem.trailing_prob_persist_sec || 0);
      const tpPStr = tpP > 0 ? ` ${tpP.toFixed(1).replace(/\.0$/, '')}s` : '';
      const exitPrefix = telem.r62_twap_guard ? 'R62+R46' : 'R46';
      parts.push((telem.stop_loss_bid_max && Number(telem.stop_loss_bid_max) > 0)
        ? `R46 BID<=$${Number(telem.stop_loss_bid_max).toFixed(2)} (${persistStrPill}s${advStrPill})`
        : (telem.trailing_prob_max_exit_prob
          ? `${exitPrefix} P<=${Number(telem.trailing_prob_max_exit_prob).toFixed(2)}${tpPStr}`
          : 'R46 TRAIL'));
    }
    srcPill.style.display = '';
    srcPill.textContent = parts.join(' + ');
  }
  const feePill = document.getElementById('pill-edge-fee-mode');
  if (feePill && telem) {
    const feeCoeff = (telem.crypto_fee_coeff !== undefined && telem.crypto_fee_coeff !== null)
      ? Number(telem.crypto_fee_coeff).toFixed(2)
      : '0.05';
    feePill.textContent = telem.use_5m_crypto_fee ? `EXACT 5M FEE (${feeCoeff}·p·(1-p))` : 'TAKER FEE 0.1%';
  }

  const fmtUsd = v => (v !== null && v !== undefined) ? `$${Number(v).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2})}` : '$--';
  const strikeEl = document.getElementById('val-edge-strike');
  const clEl = document.getElementById('val-edge-cl-spot');
  const leadEl = document.getElementById('sub-edge-lead');
  const twapEl = document.getElementById('val-edge-cl-twap');
  const lockedEl = document.getElementById('sub-edge-locked-twap');
  const pctEl = document.getElementById('val-edge-twap-pct');
  const fillEl = document.getElementById('fill-edge-twap-pct');
  const bnEl = document.getElementById('val-edge-bn-spot');
  const basisEl = document.getElementById('sub-edge-basis');
  const volEl = document.getElementById('val-edge-vol');
  const volSubEl = document.getElementById('sub-edge-vol-regime');

  const clSpot = (telem && telem.chainlink_spot) || state.chainlink_spot;
  const clTwap = (telem && telem.chainlink_twap) || state.chainlink_twap;
  const bnSpot = (telem && telem.binance_spot) || state.binance_spot;

  if (strikeEl) strikeEl.textContent = fmtUsd(telem && telem.strike_k);
  if (clEl) clEl.textContent = fmtUsd(clSpot);
  if (leadEl) {
    if (telem && telem.lead_usd !== null && telem.lead_usd !== undefined) {
      const l = Number(telem.lead_usd);
      leadEl.textContent = `Lead: ${l >= 0 ? '+' : ''}$${l.toFixed(2)}`;
      leadEl.style.color = l >= 0 ? 'var(--color-green)' : 'var(--color-red)';
    } else {
      leadEl.textContent = 'Lead: --';
      leadEl.style.color = '';
    }
  }
  if (twapEl) twapEl.textContent = fmtUsd(clTwap);
  if (lockedEl) {
    if (telem && telem.locked_twap) {
      lockedEl.textContent = `Window Mean: ${fmtUsd(telem.locked_twap)}`;
      lockedEl.style.color = '';
    } else if (telem && telem.official_twap_lead_usd !== null && telem.official_twap_lead_usd !== undefined) {
      const twl = Number(telem.official_twap_lead_usd);
      lockedEl.textContent = `TWAP vs K: ${twl >= 0 ? '+' : ''}$${twl.toFixed(2)}`;
      lockedEl.style.color = twl >= 0 ? 'var(--color-green)' : 'var(--color-red)';
    } else {
      lockedEl.textContent = 'Window Mean: [240–300s]';
      lockedEl.style.color = '';
    }
  }
  const lockPct = (telem && typeof telem.twap_locked_pct === 'number') ? telem.twap_locked_pct : 0;
  if (pctEl) pctEl.textContent = `${lockPct.toFixed(1)}%`;
  if (fillEl) fillEl.style.width = `${Math.min(100, Math.max(0, lockPct))}%`;
  if (bnEl) bnEl.textContent = fmtUsd(bnSpot);
  if (basisEl) {
    if (telem && telem.bn_cl_basis_usd !== null && telem.bn_cl_basis_usd !== undefined) {
      const b = Number(telem.bn_cl_basis_usd);
      const divStr = telem.divergence_pct !== null && telem.divergence_pct !== undefined ? ` (${telem.divergence_pct.toFixed(2)}%)` : '';
      basisEl.textContent = `Basis: ${b >= 0 ? '+' : ''}$${b.toFixed(2)}${divStr}`;
      basisEl.style.color = telem.is_divergent ? 'var(--color-red)' : '';
    } else {
      basisEl.textContent = 'Basis: --';
    }
  }
  if (volEl) volEl.textContent = (telem && telem.vol_per_sec) ? `${(telem.vol_per_sec * 100).toFixed(4)}%/s` : '--';
  if (volSubEl && telem) volSubEl.textContent = `Spike: ${Number(telem.vol_spike_ratio || 1).toFixed(2)}x (${telem.vol_regime || 'low'})`;

  if (telem && telem.sides) {
    [['Up', 'up', 'badge-up-status'], ['Down', 'down', 'badge-down-status']].forEach(([capSide, key, badgeId]) => {
      const sd = telem.sides[capSide] || {};
      const pcalEl = document.getElementById(`val-${key}-pcal`);
      const feeEl = document.getElementById(`val-${key}-fee`);
      const edgeEl = document.getElementById(`val-${key}-edge`);
      const zEl = document.getElementById(`val-${key}-z`);
      const sprEl = document.getElementById(`val-${key}-spread`);
      const badgeEl = document.getElementById(badgeId);

      if (pcalEl) pcalEl.textContent = sd.p_cal !== null && sd.p_cal !== undefined ? `${(sd.p_cal * 100).toFixed(1)}%` : '--%';
      if (feeEl) feeEl.textContent = sd.fee_per_share ? `${(sd.fee_per_share * 100).toFixed(2)}¢` : '0.00¢';
      if (edgeEl) {
        if (sd.net_edge !== null && sd.net_edge !== undefined) {
          const pct = sd.net_edge * 100;
          edgeEl.textContent = `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`;
          edgeEl.style.color = sd.net_edge >= (sd.required_edge || 0) ? 'var(--color-green)' : (sd.net_edge >= 0 ? 'var(--color-amber)' : 'var(--color-red)');
        } else {
          edgeEl.textContent = '--%';
          edgeEl.style.color = '';
        }
      }
      if (zEl) zEl.textContent = Number(sd.z_score || 0).toFixed(2);
      if (sprEl) sprEl.textContent = sd.spread !== null && sd.spread !== undefined ? `$${sd.spread.toFixed(3)}` : '--';
      if (badgeEl) {
        if (sd.qualified) {
          badgeEl.className = 'outcome-state-badge badge-qualified-initial';
          badgeEl.textContent = `QUALIFIED • Edge ${(sd.net_edge * 100).toFixed(2)}%`;
        } else {
          badgeEl.className = 'outcome-state-badge badge-neutral';
          badgeEl.textContent = sd.blocker || 'Waiting';
        }
      }
    });

    const up = telem.sides.Up || {};
    const dn = telem.sides.Down || {};
    const leadSide = Math.abs(up.z_score || 0) >= Math.abs(dn.z_score || 0) ? up : dn;
    const setGate = (id, pass, label) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.className = `gate-chip ${pass ? 'gate-pass' : 'gate-block'}`;
      const spans = el.querySelectorAll('span');
      if (spans.length > 1 && label) spans[1].textContent = label;
    };
    setGate('gate-window', Boolean(telem.in_window), `1. Window (${Math.round(telem.entry_start_sec)}–${Math.round(telem.entry_end_sec)}s)`);
    setGate('gate-feed', Boolean(telem.feed_healthy && !telem.is_divergent), telem.feed_healthy ? '2. Feeds OK' : `2. ${telem.feed_reason}`);
    const zOk = (up.z_score >= telem.z_min) || (dn.z_score >= telem.z_min);
    setGate('gate-zscore', zOk, `3. Z ${(Math.max(up.z_score || 0, dn.z_score || 0)).toFixed(2)} / ${Number(telem.z_min).toFixed(1)}`);
    const volOk = (telem.vol_spike_ratio || 1.0) <= 2.5;
    setGate('gate-vol', volOk, `4. Vol ${(telem.vol_spike_ratio || 1.0).toFixed(2)}x`);
    const bandOk = (up.best_ask >= telem.price_min && up.best_ask <= telem.price_max) || (dn.best_ask >= telem.price_min && dn.best_ask <= telem.price_max);
    const bandSuffix = telem.edge_predictor_mode === 'm49_dual_band' ? ' (Dual)' : '';
    setGate('gate-band', bandOk, `5. Band ${telem.price_min.toFixed(2)}–${telem.price_max.toFixed(2)}${bandSuffix}`);
    const edgeOk = Boolean(up.qualified || dn.qualified);
    const bestEdge = Math.max(up.net_edge ?? -1, dn.net_edge ?? -1);
    setGate('gate-edge', edgeOk, bestEdge > -0.5 ? `6. Edge ${(bestEdge * 100).toFixed(2)}% / ${(telem.min_edge * 100).toFixed(1)}%` : '6. Edge + Drop Guard');

    const gatesPanel = document.getElementById('panel-edge-gates');
    const twapGateEl = document.getElementById('gate-twap-lead');
    const vrGateEl = document.getElementById('gate-vr-q4');
    const deepBookEl = document.getElementById('gate-deep-book');
    const basisDivEl = document.getElementById('gate-basis-div');
    if (twapGateEl && gatesPanel) {
      const hasGate7 = Boolean(telem.require_twap_lead || (telem.min_er_120s && Number(telem.min_er_120s) > 0));
      const hasGate8 = Boolean(vrGateEl && telem.min_vr_q4 && Number(telem.min_vr_q4) > 0);
      const hasR66 = Boolean(deepBookEl && telem.enable_r66_deep_book);
      const hasR65 = Boolean(basisDivEl && telem.enable_r65_basis_block);
      const extraCount = (hasGate7 ? 1 : 0) + (hasGate8 ? 1 : 0) + (hasR66 ? 1 : 0) + (hasR65 ? 1 : 0);
      const totalCols = Math.min(9, 6 + extraCount);
      gatesPanel.classList.remove('gates-7', 'gates-8', 'gates-9');
      if (totalCols >= 7) gatesPanel.classList.add(`gates-${totalCols}`);

      if (telem.require_twap_lead) {
        twapGateEl.style.display = '';
        const twLeadUp = up.twap_lead_usd;
        const twLeadDn = dn.twap_lead_usd;
        const leadValid = (twLeadUp !== null && twLeadUp !== undefined);
        const bestTwLead = leadValid ? Math.max(twLeadUp, twLeadDn ?? -999999) : null;
        const twPass = Boolean(leadValid && bestTwLead > 0);
        setGate('gate-twap-lead', twPass, leadValid ? `7. R7 TWAP ${bestTwLead >= 0 ? '+' : ''}$${bestTwLead.toFixed(2)}` : '7. R7 TWAP Wait');
      } else if (telem.min_er_120s && Number(telem.min_er_120s) > 0) {
        twapGateEl.style.display = '';
        const erVal = Number(telem.er_120s ?? 1.0);
        const erReq = Number(telem.min_er_120s);
        const erPrefix = telem.r55_adaptive_er ? 'R55 ER' : 'ER';
        setGate('gate-twap-lead', Boolean(telem.er_ok !== false), `7. ${erPrefix} ${erVal.toFixed(2)} / ${erReq.toFixed(2)}`);
      } else {
        twapGateEl.style.display = 'none';
      }

      if (vrGateEl) {
        if (hasGate8) {
          vrGateEl.style.display = '';
          const vrVal = Number(telem.vr_q4 ?? 1.0);
          const vrReq = Number(telem.min_vr_q4);
          setGate('gate-vr-q4', Boolean(telem.vr_ok !== false), `8. VR ${vrVal.toFixed(2)} / ${vrReq.toFixed(2)}`);
        } else {
          vrGateEl.style.display = 'none';
        }
      }

      if (deepBookEl) {
        if (hasR66) {
          deepBookEl.style.display = '';
          const top2 = Number(telem.r66_top2_ask_usd || 0);
          const obi = Number(telem.r66_obi_top3 ?? 0.5);
          setGate('gate-deep-book', Boolean(telem.r66_ok), `9. Book $${top2.toFixed(0)} | OBI ${obi.toFixed(2)}`);
        } else {
          deepBookEl.style.display = 'none';
        }
      }

      if (basisDivEl) {
        if (hasR65) {
          basisDivEl.style.display = '';
          setGate('gate-basis-div', Boolean(telem.r65_ok !== false), telem.r65_ok !== false ? '9. R65 Basis OK' : '9. R65 Basis Block');
        } else {
          basisDivEl.style.display = 'none';
        }
      }
    }
  }
}

function escapeHtml(str) {
  if (!str) return '';
  return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

async function fetchCapital() {
  try {
    const res = await authFetch('/api/capital');
    if (!res.ok) throw new Error('Capital fetch failed');
    const data = await res.json();
    renderCapital(data);
  } catch (err) {
    console.debug('Capital poll error:', err);
  }
}

function renderCapital(cap) {
  if (!cap) return;

  const isLive = (cap.execution_mode === 'live') || (typeof dashState !== 'undefined' && dashState && dashState.execution_mode === 'live');

  const totEq = Number(cap.total_equity !== undefined ? cap.total_equity : (cap.total_equity_cents ? cap.total_equity_cents / 100.0 : 0)) || 0;
  const actCap = Number(cap.active_capital !== undefined ? cap.active_capital : (cap.active_capital_cents ? cap.active_capital_cents / 100.0 : totEq)) || 0;
  const protCap = Number(cap.protected_capital !== undefined ? cap.protected_capital : 0) || 0;

  const totalEl = document.getElementById('val-cap-total');
  if (totalEl) totalEl.textContent = `$${totEq.toFixed(2)}`;

  const isEdge = typeof dashState !== 'undefined' && dashState && dashState.strategy_name === 'edge';
  const sMode = cap.sizing_mode || (typeof dashState !== 'undefined' && dashState && dashState.sizing_mode) || 'fixed';
  const isVault10 = sMode === 'vault_10';
  const isSmooth10 = sMode === 'smooth_10';
  const isVolAdapt = sMode === 'vol_adapt';
  const isRegimeKelly = sMode === 'regime_kelly';
  const isInverseRisk = sMode === 'inverse_risk';
  const lc = cap.live_cell_status || null;
  const hasLiveCell = Boolean(lc && lc.enabled);
  const isDynComp = isVault10 || isSmooth10 || isVolAdapt || isRegimeKelly || isInverseRisk || hasLiveCell;
  const seedBase = Number(hasLiveCell ? lc.seed_usd : ((dashState && dashState.starting_equity_usd) || (isDynComp ? 10.0 : (isEdge ? 50.0 : 11.0))));
  const totalSubEl = document.getElementById('val-cap-total-sub');
  if (totalSubEl) {
    if (hasLiveCell) {
      const diff = totEq - seedBase;
      const wdUsd = Number(lc.withdrawn_usd || 0);
      const stTxt = lc.paused ? 'PAUSED' : (lc.stopped_today ? '1L STOP (00:00 IST)' : 'ACTIVE');
      const wdStr = wdUsd > 0 ? ` • Out $${wdUsd.toFixed(2)} BSC` : (lc.withdraw_enabled ? ' • W35 BSC Auto' : '');
      totalSubEl.textContent = `${lc.label} ($${seedBase.toFixed(2)} Seed • Net ${diff >= 0 ? '+' : ''}$${diff.toFixed(2)}${wdStr} • ${stTxt})`;
    } else if (isLive && totEq < 1.0) {
      totalSubEl.textContent = 'Live Wallet (Awaiting Deposit, Min $1.00)';
    } else if (isLive && !isDynComp) {
      totalSubEl.textContent = 'Live Polymarket Collateral';
    } else if (isDynComp) {
      const diff = totEq - seedBase;
      const modeLbl = isVault10 ? 'C4 Vault' : (isRegimeKelly ? 'C11 Regime-Kelly' : (isInverseRisk ? 'C7 Inverse-Risk' : (isSmooth10 ? 'C2 Smooth 10%' : 'C5 Vol-Adapt')));
      totalSubEl.textContent = `${modeLbl} ($${seedBase.toFixed(2)} Start • Net ${diff >= 0 ? '+' : ''}$${diff.toFixed(2)})`;
    } else if (isEdge) {
      const diff = totEq - seedBase;
      totalSubEl.textContent = `Session Base: $${seedBase.toFixed(2)} (${diff >= 0 ? '+' : ''}$${diff.toFixed(2)})`;
    } else {
      totalSubEl.textContent = `Canonical Base: $11.00 (Current: $${totEq.toFixed(2)})`;
    }
  }

  const activeEl = document.getElementById('val-cap-active');
  const activeSubEl = document.getElementById('val-cap-active-sub');
  if (activeEl) {
    const spendable = cap.spendable_active_funds !== undefined ? Number(cap.spendable_active_funds) : actCap;
    activeEl.textContent = `$${spendable.toFixed(2)}`;
    if (activeSubEl) {
      const reserved = cap.active_funds_reserved !== undefined ? Number(cap.active_funds_reserved) : (Number(cap.open_exposure) || 0);
      if (hasLiveCell) {
        if (lc.paused) {
          activeSubEl.textContent = `PAUSED • Active Pool $${actCap.toFixed(2)}`;
        } else if (lc.stopped_today) {
          activeSubEl.textContent = `1L MIDNIGHT STOP • Resets 00:00 IST`;
        } else {
          const pctStr = lc.mode === 'ratchet' ? `${Math.round(Number(lc.active_pct || 0) * 100)}% Active` : 'C11+C08 Active';
          activeSubEl.textContent = `Next Stake $${Number(lc.next_stake_usd || 0).toFixed(2)} (${pctStr} • Open $${reserved.toFixed(2)})`;
        }
      } else if (isLive) {
        activeSubEl.textContent = `Reserved: $${reserved.toFixed(2)} | Live Available: $${spendable.toFixed(2)}`;
      } else {
        activeSubEl.textContent = `Reserved: $${reserved.toFixed(2)} | Total Active: $${actCap.toFixed(2)}`;
      }
    }
  }

  const sp = cap.sprint_status || {};
  const isSprintEnabled = Boolean(sp.enabled);
  const isSprintActive = Boolean(sp.active);
  const isSprintCompleted = Boolean(sp.completed);
  const isSprintExhausted = Boolean(sp.exhausted);
  const sprintBullet = Number(sp.bullet || 0);
  const sprintMaxBullets = Number(sp.max_bullets || 2);
  const sprintSeed = Number(sp.active_seed_usd || 10.0);
  const sprintTarget = Number(sp.target_active_usd || 20.0);
  const sprintRollPct = (Number(sp.roll_fraction || 0.985) * 100).toFixed(1);

  const protEl = document.getElementById('val-cap-protected');
  const protSubEl = document.getElementById('val-cap-protected-sub');
  const protLblEl = document.getElementById('lbl-cap-protected');
  if (protEl) {
    protEl.textContent = `$${protCap.toFixed(2)}`;
    if (protLblEl) {
      protLblEl.textContent = hasLiveCell
        ? (lc.mode === 'ratchet'
          ? `Protected Profit Vault (${Math.round((1 - Number(lc.active_pct || 0)) * 100)}%)`
          : 'Protected Vault (C11+C08)')
        : (isSprintActive
          ? (sprintBullet === 1 ? 'Protected Reserve (Bullet 2)' : 'Protected Remnant')
          : (isVault10 ? 'Protected Profit Vault (C4)' : (isDynComp ? 'Protected Vault (Disabled)' : 'Protected Reserve Capital')));
    }
    if (protSubEl) {
      if (hasLiveCell) {
        protSubEl.textContent = (lc.mode === 'ratchet')
          ? 'Shielded from active losses • Rebalances at +40% sweep or 00:00 IST'
          : '100% Active Kelly ($1.00 min • $25.00 cap)';
      } else if (isSprintActive) {
        protSubEl.textContent = (sprintBullet === 1)
          ? 'Shielded from Bullet 1 losses (unlocks if Bullet 1 loses)'
          : `Saved outside Bullet 2 (${sprintMaxBullets}/${sprintMaxBullets} active)`;
      } else if (isVault10) {
        protSubEl.textContent = '8.75% swept at each +$5 milestone (immune to losses)';
      } else if (isRegimeKelly) {
        protSubEl.textContent = 'C11 Regime-Kelly: 100% active ($1 floor < $10)';
      } else if (isInverseRisk) {
        protSubEl.textContent = 'C7 Inverse-Risk: 100% active ($1 floor < $10)';
      } else if (isSmooth10) {
        protSubEl.textContent = 'C2 Smooth 10%: 100% stays in Active pool';
      } else if (isVolAdapt) {
        protSubEl.textContent = 'C5 Vol-Adapt: 100% stays in Active pool';
      } else if (isEdge) {
        protSubEl.textContent = 'Flat-stake forward validation (no vault lock)';
      } else {
        protSubEl.textContent = cap.milestone_44_activated ? 'Active 50/50 reserve compounding' : 'Accumulates after $44 milestone';
      }
    }
  }

  const edgeCapPanel = document.getElementById('panel-edge-capital');
  const wdPanel = document.getElementById('panel-live-withdraw');
  const msPanel = document.getElementById('panel-milestone-progression');
  const vaultStrip = document.getElementById('strip-vault-progress');
  const sprintStrip = document.getElementById('strip-sprint-progress');
  if (edgeCapPanel) edgeCapPanel.style.display = isEdge ? '' : 'none';
  if (wdPanel) {
    wdPanel.style.display = (isEdge && hasLiveCell) ? '' : 'none';
    if (isEdge && hasLiveCell) {
      const wdPolEl = document.getElementById('val-wd-policy');
      const wdTodayEl = document.getElementById('val-wd-today-est');
      const wdQueueEl = document.getElementById('val-wd-queue');
      const wdSentEl = document.getElementById('val-wd-sent');
      const skimPctNum = Math.round(Number(lc.skim_pct || 0.35) * 100);
      const floorNum = Number(lc.withdraw_floor_usd || 10.0);
      const minWd = Number(lc.min_withdraw_usd || 2.0);
      const todayPnl = Number(lc.today_realized_pnl_usd || 0.0);
      const todayEst = Number(lc.today_est_skim_usd || 0.0);
      const pendThis = Number(lc.pending_withdraw_usd || 0.0);
      const fleetQ = Number(lc.fleet_pending_plus_est_usd || 0.0);
      const cellOut = Number(lc.withdrawn_usd || 0.0);
      const fleetOut = Number(lc.fleet_withdrawn_usd || 0.0);
      const wdCnt = Number(lc.withdrawals_count || 0);
      const isPaperSimCell = Boolean(lc.withdraw_sim_paper) || String(lc.cell_id || '').startsWith('paper');
      const destM = isPaperSimCell ? 'PAPER LEDGER' : (lc.withdraw_dest_masked || 'BSC');
      const autoSt = isPaperSimCell ? 'PAPER-SIM' : (lc.withdraw_auto_live ? 'LIVE AUTO' : 'DRY-RUN');

      if (wdPolEl) {
        wdPolEl.textContent = lc.withdraw_enabled
          ? `${autoSt} • W${skimPctNum} (>$${floorNum.toFixed(0)}) → ${destM}`
          : '100% Compounding (Exempt from Skim)';
      }
      if (wdTodayEl) {
        if (!lc.withdraw_enabled) {
          wdTodayEl.textContent = `Today ${todayPnl >= 0 ? '+' : ''}$${todayPnl.toFixed(2)} (Stays Compounding)`;
        } else {
          wdTodayEl.textContent = `Today ${todayPnl >= 0 ? '+' : ''}$${todayPnl.toFixed(2)} → Est. $${todayEst.toFixed(2)} (Pend $${pendThis.toFixed(2)})`;
        }
      }
      if (wdQueueEl) {
        const readyTag = fleetQ >= minWd ? 'READY @ 00:00 IST' : 'Carries Over';
        wdQueueEl.textContent = `Fleet $${fleetQ.toFixed(2)} / $${minWd.toFixed(2)} (${readyTag})`;
        wdQueueEl.style.color = fleetQ >= minWd ? 'var(--color-green)' : '';
      }
      if (wdSentEl) {
        wdSentEl.textContent = lc.withdraw_enabled
          ? `$${cellOut.toFixed(2)} Cell • $${fleetOut.toFixed(2)} Fleet (${wdCnt} Tx)`
          : `$${fleetOut.toFixed(2)} Fleet Sent (${wdCnt} Tx)`;
      }
    }
  }
  if (msPanel) msPanel.style.display = isEdge ? 'none' : '';
  if (vaultStrip) vaultStrip.style.display = (isEdge && isVault10) ? '' : 'none';
  if (sprintStrip) {
    const showCellRatchet = Boolean(isEdge && hasLiveCell && lc.mode === 'ratchet');
    sprintStrip.style.display = (showCellRatchet || (isEdge && isSprintEnabled && (sprintBullet > 0 || isSprintCompleted || isSprintExhausted))) ? '' : 'none';
    if (showCellRatchet) {
      const cycStart = Number(lc.cycle_start_active_usd || actCap);
      const cycTarget = Number(lc.cycle_target_active_usd || (cycStart * 1.4));
      const cycRange = Math.max(0.10, cycTarget - cycStart);
      const cycPct = Math.min(100.0, Math.max(0.0, ((actCap - cycStart) / cycRange) * 100.0));
      const cycLeft = Math.max(0.0, cycTarget - actCap);
      const activePctInt = Math.round(Number(lc.active_pct || 0) * 100);
      const vaultPctInt = Math.max(0, 100 - activePctInt);
      sprintStrip.className = 'sprint-strip ' + (
        lc.stopped_today ? 'sprint-strip--exhausted'
          : (lc.paused ? 'sprint-strip--bullet2' : 'sprint-strip--active')
      );
      const spBadgeTxt = document.getElementById('txt-sprint-badge');
      const spTitleEl = document.getElementById('val-sprint-title');
      const spPctEl = document.getElementById('val-sprint-pct');
      const spMetaEl = document.getElementById('val-sprint-meta');
      const spFillEl = document.getElementById('fill-sprint-progress');
      const chipB1 = document.getElementById('chip-sprint-b1');
      const chipB2 = document.getElementById('chip-sprint-b2');
      const spNote = document.getElementById('txt-sprint-revert-note');

      if (spBadgeTxt) {
        spBadgeTxt.textContent = `CELL CYCLE #${lc.cycle_num || 1} • ${lc.paused ? 'PAUSED' : (lc.stopped_today ? '1L STOP (00:00 IST)' : 'LIVE ACTIVE')}`;
      }
      if (spTitleEl) {
        spTitleEl.textContent = `${lc.label} • +40% RATCHET SWEEP ($${cycStart.toFixed(2)} → $${cycTarget.toFixed(2)})`;
      }
      if (spPctEl) spPctEl.textContent = `${cycPct.toFixed(1)}%`;
      if (spMetaEl) {
        spMetaEl.textContent = `Active $${actCap.toFixed(2)} / $${cycTarget.toFixed(2)} ($${cycLeft.toFixed(2)} left) • Vault $${protCap.toFixed(2)}`;
      }
      if (spFillEl) spFillEl.style.width = `${cycPct.toFixed(1)}%`;
      document.querySelectorAll('#container-sprint-checkpoints .sprint-cp').forEach((node) => {
        const thresh = Number(node.getAttribute('data-step') || 0);
        const stepVal = cycStart + (cycRange * (thresh / 100.0));
        const lbl = node.querySelector('.sprint-cp-lbl');
        if (lbl) {
          lbl.textContent = thresh >= 100 ? `$${stepVal.toFixed(2)} Sweep` : `$${stepVal.toFixed(2)}`;
        }
        if (cycPct + 0.05 >= thresh) node.classList.add('is-reached');
        else node.classList.remove('is-reached');
      });
      if (chipB1) {
        chipB1.className = lc.stopped_today ? 'sprint-bullet-chip sprint-chip-spent' : 'sprint-bullet-chip sprint-chip-active';
        chipB1.textContent = `Active Pool (${activePctInt}%): $${actCap.toFixed(2)} (Next $${Number(lc.next_stake_usd || 0).toFixed(2)})`;
      }
      if (chipB2) {
        chipB2.className = 'sprint-bullet-chip sprint-chip-locked';
        chipB2.textContent = `Protected Vault (${vaultPctInt}%): $${protCap.toFixed(2)} Shielded`;
      }
      if (spNote) {
        const pendW = Number(lc.pending_withdraw_usd || 0);
        const wNote = lc.withdraw_enabled ? ` • W35 Pend $${pendW.toFixed(2)}` : '';
        spNote.textContent = lc.stopped_today
          ? `1L_MidStop active — resumes automatically at 00:00 IST${wNote}`
          : `1L_MidStop Armed (${lc.daily_losses || 0}/${lc.max_daily_losses || 1}) • Roll ${(Number(lc.roll_fraction || 0.985) * 100).toFixed(1)}%${wNote}`;
      }
    } else if (sprintStrip.style.display !== 'none') {
      sprintStrip.className = 'sprint-strip ' + (
        isSprintCompleted ? 'sprint-strip--completed'
          : (isSprintExhausted ? 'sprint-strip--exhausted'
            : (sprintBullet >= 2 ? 'sprint-strip--bullet2' : 'sprint-strip--active'))
      );
      const spRange = Math.max(1.0, sprintTarget - sprintSeed);
      const rawPct = isSprintCompleted ? 100.0 : (((actCap - sprintSeed) / spRange) * 100.0);
      const spPct = Math.min(100.0, Math.max(0.0, rawPct));
      const spLeft = isSprintCompleted ? 0.0 : Math.max(0.0, sprintTarget - actCap);

      const spBadgeTxt = document.getElementById('txt-sprint-badge');
      const spTitleEl = document.getElementById('val-sprint-title');
      const spPctEl = document.getElementById('val-sprint-pct');
      const spMetaEl = document.getElementById('val-sprint-meta');
      const spFillEl = document.getElementById('fill-sprint-progress');
      const chipB1 = document.getElementById('chip-sprint-b1');
      const chipB2 = document.getElementById('chip-sprint-b2');
      const spNote = document.getElementById('txt-sprint-revert-note');

      if (spBadgeTxt) {
        spBadgeTxt.textContent = isSprintCompleted
          ? `SPRINT COMPLETE • TARGET HIT`
          : (isSprintExhausted
            ? `SPRINT STOPPED • ${sprintMaxBullets}/${sprintMaxBullets} BULLETS USED`
            : `SPRINT BULLET ${sprintBullet} / ${sprintMaxBullets} • ${sprintBullet >= 2 ? 'RECOVERY' : 'ACTIVE'}`);
      }
      if (spTitleEl) {
        spTitleEl.textContent = isSprintCompleted
          ? `TARGET $${sprintTarget.toFixed(2)} REACHED • MERGED POOLS & REVERTED TO C11+C08`
          : (isSprintExhausted
            ? `BOTH BULLETS ENDED • RELEASED REMAINDER & REVERTED TO C11+C08`
            : `${sprintRollPct}% ROLL COMPOUNDING ($${sprintSeed.toFixed(0)} → $${sprintTarget.toFixed(0)}) • AUTO-REVERTS TO C11+C08`);
      }
      if (spPctEl) spPctEl.textContent = `${spPct.toFixed(1)}%`;
      if (spMetaEl) {
        spMetaEl.textContent = isSprintCompleted
          ? `Total Equity $${totEq.toFixed(2)} • Back to safe C11+C08`
          : `Active $${actCap.toFixed(2)} / $${sprintTarget.toFixed(2)} ($${spLeft.toFixed(2)} left) • Reserve $${protCap.toFixed(2)}`;
      }
      if (spFillEl) spFillEl.style.width = `${spPct.toFixed(1)}%`;

      document.querySelectorAll('#container-sprint-checkpoints .sprint-cp').forEach((node) => {
        const thresh = Number(node.getAttribute('data-step') || 0);
        if (spPct + 0.05 >= thresh) node.classList.add('is-reached');
        else node.classList.remove('is-reached');
      });

      const curStakeShown = Number(cap.current_initial_budget || 0);
      if (chipB1 && chipB2) {
        if (isSprintCompleted) {
          chipB1.className = 'sprint-bullet-chip sprint-chip-done';
          chipB1.textContent = (sprintBullet <= 1) ? `Bullet 1: Won Target ($${totEq.toFixed(2)})` : 'Bullet 1: Lost';
          chipB2.className = 'sprint-bullet-chip sprint-chip-done';
          chipB2.textContent = (sprintBullet >= 2) ? `Bullet 2: Recovered Target ($${totEq.toFixed(2)})` : 'Bullet 2: Preserved & Merged';
        } else if (isSprintExhausted) {
          chipB1.className = 'sprint-bullet-chip sprint-chip-spent';
          chipB1.textContent = 'Bullet 1: Ended on Loss';
          chipB2.className = 'sprint-bullet-chip sprint-chip-spent';
          chipB2.textContent = `Bullet 2: Ended (Active $${actCap.toFixed(2)})`;
        } else if (sprintBullet >= 2) {
          chipB1.className = 'sprint-bullet-chip sprint-chip-spent';
          chipB1.textContent = 'Bullet 1: Ended on Loss';
          chipB2.className = 'sprint-bullet-chip sprint-chip-active';
          chipB2.textContent = `Bullet 2 Recovery: $${actCap.toFixed(2)} Active (Next $${curStakeShown.toFixed(2)})`;
        } else {
          chipB1.className = 'sprint-bullet-chip sprint-chip-active';
          chipB1.textContent = `Bullet 1: $${actCap.toFixed(2)} Active (Next $${curStakeShown.toFixed(2)})`;
          chipB2.className = 'sprint-bullet-chip sprint-chip-locked';
          chipB2.textContent = `Bullet 2 Reserve: $${protCap.toFixed(2)} Protected`;
        }
      }
      if (spNote) {
        spNote.textContent = isSprintCompleted
          ? 'Sprint auto-disabled; running normal C11+C08'
          : (isSprintExhausted
            ? 'Hard-stopped after 2 bullets; reverted to C11+C08'
            : (sprintBullet >= 2 ? 'Hard-stops after Bullet 2 & reverts to C11+C08' : `Target >= $${sprintTarget.toFixed(2)} merges pools & reverts to C11+C08`));
      }
    }
  }
  const curVolReg = (typeof dashState !== 'undefined' && dashState && dashState.edge_telemetry && dashState.edge_telemetry.vol_regime) || 'low';
  const volAdaptPct = curVolReg === 'low' ? '12%' : (curVolReg === 'medium' ? '9%' : '5%');
  if (isEdge) {
    const rawStake = cap.current_initial_budget !== undefined
      ? cap.current_initial_budget
      : ((dashState && dashState.stake_usd !== undefined) ? dashState.stake_usd : (isDynComp ? 1.0 : 5.0));
    const stakeVal = Number(rawStake);
    const seedStakeEl = document.getElementById('val-edge-seed-stake');
    if (seedStakeEl) {
      if (hasLiveCell) {
        seedStakeEl.textContent = lc.stopped_today
          ? `$${seedBase.toFixed(2)} Cell • $0.00 (1L Midnight Stop)`
          : (lc.paused
            ? `$${seedBase.toFixed(2)} Cell • PAUSED (Next $${Number(lc.next_stake_usd || 0).toFixed(2)})`
            : `$${seedBase.toFixed(2)} Cell • $${Number(lc.next_stake_usd || 0).toFixed(2)} Next Stake`);
      } else if (isSprintActive) {
        seedStakeEl.textContent = `Sprint B${sprintBullet}/${sprintMaxBullets} • $${stakeVal.toFixed(2)} Roll (${sprintRollPct}% Active)`;
      } else if (isVault10 || isSmooth10 || isRegimeKelly || isInverseRisk) {
        const c10St = cap.c10_status || {};
        const modeTxt = isVault10 ? '10% Active' : (isRegimeKelly ? 'C11 Kelly' : (isInverseRisk ? 'C7 InvRisk' : '10% Smooth'));
        const stakeDesc = (isLive && actCap < 1.0)
          ? '$0.00 (Awaiting Deposit, Min $1.00)'
          : ((stakeVal <= 0 && c10St.daily_paused) ? '$0.00 (C10 Cap Paused)' : `$${stakeVal.toFixed(2)} Stake (${modeTxt})`);
        seedStakeEl.textContent = (isLive && totEq < 1.0)
          ? `Live Wallet $${totEq.toFixed(2)} • ${stakeDesc}`
          : `$${seedBase.toFixed(2)} Seed • ${stakeDesc}`;
      } else if (isVolAdapt) {
        seedStakeEl.textContent = `$${seedBase.toFixed(2)} Seed • $${stakeVal.toFixed(2)} (${curVolReg.toUpperCase()} ${volAdaptPct})`;
      } else {
        const pct = seedBase > 0 ? ((stakeVal / seedBase) * 100).toFixed(0) : '10';
        seedStakeEl.textContent = `$${seedBase.toFixed(2)} Seed • $${stakeVal.toFixed(2)} Flat (${pct}%)`;
      }
    }
    const oosLbl = document.getElementById('lbl-edge-oos-target');
    const oosEl = document.getElementById('val-edge-oos-target');
    const vTag = (dashState && dashState.strategy_variant) || (dashState && dashState.execution_mode === 'paper2' ? 'B11' : (dashState && dashState.execution_mode === 'paper1' ? 'B9' : 'B0'));
    const rOv = cap.risk_overlay || 'none';
    if (oosEl) {
      if (hasLiveCell) {
        if (lc.cell_id === 'paper2_bot6_20') {
          if (oosLbl) oosLbl.textContent = 'M39+R55+VR • NB09 AUDIT';
          oosEl.textContent = '98.33% OOS WR | 4.61 PF | $185.24 MC (0.02% Ruin)';
        } else if (lc.cell_id === 'bot6_ratchet33') {
          if (oosLbl) oosLbl.textContent = 'BOT 6 • 22.6D AUDIT';
          oosEl.textContent = '$121.37 Full (6,501w) | 18G:6R | 95.96% WR';
        } else if (lc.cell_id === 'bot4_ratchet20') {
          if (oosLbl) oosLbl.textContent = 'BOT 4 • 22.6D AUDIT';
          oosEl.textContent = '$98.76 Full (6,501w) | 16G:8R | 95.96% WR';
        } else {
          if (oosLbl) oosLbl.textContent = 'INITIAL M08 • 22.6D AUDIT';
          oosEl.textContent = 'M08 ER>=0.20 + R46 P<=0.50 | C11+C08 ($1+ Floor)';
        }
      } else if (vTag.includes('M08')) {
        if (oosLbl) oosLbl.textContent = `${vTag} 17D AUDIT`;
        oosEl.textContent = vTag.includes('Bid30')
          ? '95.8% WR | 2.42 OOS PF | $48.46 MC'
          : (vTag.includes('ER20')
            ? '96.8% WR | 2.80 PF | 14G:2R'
            : '16G:1R (94.1%) | 2.15 OOS PF | $75.68 MC');
      } else if (vTag.includes('M05')) {
        if (oosLbl) oosLbl.textContent = vTag.includes('ER15') ? `${vTag} 17D AUDIT` : `${vTag} 17D MAX-PROFIT`;
        oosEl.textContent = vTag.includes('SpotAdv50')
          ? '93.2% OOS WR | $78.40 MC | 0% Ruin'
          : '$80.30 Eq (16.6d) | 15G:3R | $143.90 MC';
      } else if (vTag.includes('M10_R5x')) {
        if (oosLbl) oosLbl.textContent = `${vTag} #1 CERTIFIED`;
        oosEl.textContent = '86.6% OOS WR | 2.14 PF | $47.81 (16.6d)';
      } else if (vTag.includes('M10')) {
        if (oosLbl) oosLbl.textContent = `${vTag} #2 CERTIFIED`;
        oosEl.textContent = '83.3% OOS WR | 2.07 PF | $39.04 MC';
      } else if (isVault10) {
        if (oosLbl) oosLbl.textContent = rOv === 'c10_daily_cap' ? 'M09_R7_R46_C4_C10 BENCHMARK' : (rOv === 'c08_equity_ema' ? 'M09_R7_R46_C4_C08 BENCHMARK' : 'M09_R7_R46_C4 BENCHMARK');
        oosEl.textContent = '86.2% OOS WR | 2.04 PF | 0/7 Red';
      } else if (isSmooth10) {
        if (oosLbl) oosLbl.textContent = 'M09_R7_R46_C2 BENCHMARK';
        oosEl.textContent = '+358% 7D | 95.7% WR | 0/7 Red';
      } else if (isVolAdapt) {
        if (oosLbl) oosLbl.textContent = 'M09_R7_R46_C5 BENCHMARK';
        oosEl.textContent = '+443% 7D | 95.7% WR | 0/7 Red';
      } else {
        if (oosLbl) oosLbl.textContent = 'DAY-3 OOS BENCHMARK';
        if (vTag === 'B11') oosEl.textContent = 'B11 Day-3 OOS: 92.7% WR | +2.44% ROI';
        else if (vTag === 'B9') oosEl.textContent = 'B9 Day-3 OOS: 92.9% WR | +2.25% ROI';
        else oosEl.textContent = 'B0 Day-3 OOS: 93.0% WR | +1.80% ROI';
      }
    }
    const msPillEdge = document.getElementById('pill-cap-ms44');
    if (msPillEdge) {
      if (hasLiveCell) {
        msPillEdge.className = lc.stopped_today
          ? 'status-pill status-stopped'
          : (lc.paused ? 'status-pill status-paused' : 'status-pill status-running sprint-pill-active');
        msPillEdge.textContent = lc.stopped_today
          ? '1L STOP: 00:00 IST'
          : (lc.paused
            ? `CELL PAUSED ($${Number(lc.next_stake_usd || 0).toFixed(2)})`
            : (lc.mode === 'ratchet' ? `RATCHET C#${lc.cycle_num || 1}: $${stakeVal.toFixed(2)}` : `C11+C08: $${stakeVal.toFixed(2)}`));
      } else {
        msPillEdge.className = isSprintActive
          ? 'status-pill status-running sprint-pill-active'
          : ((stakeVal <= 0 && cap.c10_status && cap.c10_status.daily_paused) ? 'status-pill status-stopped' : 'status-pill status-running');
        msPillEdge.textContent = isSprintActive
          ? `SPRINT B${sprintBullet} ROLL: $${stakeVal.toFixed(2)}`
          : (isVault10
            ? (rOv === 'c10_daily_cap' ? `C4+C10 STAKE: $${stakeVal.toFixed(2)}` : `C4 VAULT 10%: $${stakeVal.toFixed(2)}`)
            : (isRegimeKelly ? `C11 KELLY: $${stakeVal.toFixed(2)}`
              : (isInverseRisk ? `C7 INV-RISK: $${stakeVal.toFixed(2)}`
                : (isSmooth10 ? `C2 SMOOTH 10%: $${stakeVal.toFixed(2)}`
                  : (isVolAdapt ? `C5 VOL-ADAPT ${volAdaptPct}: $${stakeVal.toFixed(2)}` : `FLAT STAKE: $${stakeVal.toFixed(2)}`)))));
      }
    }
    if (isVault10) {
      const nextMs = Number(cap.vault_next_milestone_usd || (seedBase + 5.0));
      const baseMs = Math.max(seedBase - 0.01, nextMs - 5.0);
      const stepRange = Math.max(1.0, nextMs - baseMs);
      const progPct = Math.min(100, Math.max(0, ((actCap - baseMs) / stepRange) * 100));
      const away = Math.max(0, nextMs - actCap);
      const vFill = document.getElementById('fill-vault-progress');
      const vMeta = document.getElementById('val-vault-strip-meta');
      if (vFill) vFill.style.width = `${progPct.toFixed(1)}%`;
      if (vMeta) {
        vMeta.textContent = `Active $${actCap.toFixed(2)} / Next Sweep $${nextMs.toFixed(2)} ($${away.toFixed(2)} away) • Vault $${protCap.toFixed(2)}`;
      }
    }
  }

  const optBLblEl = document.getElementById('lbl-cap-option-b');
  const optBEl = document.getElementById('val-cap-option-b');
  const optBSubEl = document.getElementById('val-cap-option-b-sub');
  if (optBEl) {
    if (hasLiveCell) {
      if (optBLblEl) optBLblEl.textContent = lc.max_daily_losses > 0 ? '1L Midnight Guard' : 'Live Cell Mode';
      optBEl.textContent = lc.max_daily_losses > 0
        ? (lc.stopped_today ? 'HALTED (00:00 IST)' : `ARMED (${lc.daily_losses || 0}/${lc.max_daily_losses})`)
        : 'C11 + C08';
      optBEl.className = lc.stopped_today ? 'metric-large pnl-negative' : 'metric-large text-green';
      if (optBSubEl) {
        optBSubEl.textContent = lc.max_daily_losses > 0
          ? `Resets 00:00 IST • Roll ${(Number(lc.roll_fraction || 0.985) * 100).toFixed(1)}%`
          : 'Continuous Kelly • $1.00 min • $25 cap';
      }
    } else if (isSprintActive) {
      if (optBLblEl) optBLblEl.textContent = `Sprint Bullet ${sprintBullet}/${sprintMaxBullets}`;
      optBEl.textContent = `${sprintRollPct}% ROLL`;
      optBEl.className = sprintBullet >= 2 ? 'metric-large text-gold' : 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = `Target $${sprintTarget.toFixed(2)} • Reverts to C11+C08`;
    } else if (isVault10) {
      const nextMs = Number(cap.vault_next_milestone_usd || (seedBase + 5.0));
      const away = Math.max(0, nextMs - actCap);
      if (optBLblEl) optBLblEl.textContent = 'Next Vault Sweep';
      optBEl.textContent = `$${nextMs.toFixed(2)}`;
      optBEl.className = 'metric-large text-gold';
      if (optBSubEl) optBSubEl.textContent = `$${away.toFixed(2)} active away (8.75% profit lock)`;
    } else if (isRegimeKelly) {
      if (optBLblEl) optBLblEl.textContent = 'C11 Compounding Mode';
      optBEl.textContent = (cap.risk_overlay === 'c10_daily_cap') ? 'KELLY + C10' : ((cap.risk_overlay === 'c08_equity_ema') ? 'KELLY + C08' : 'REGIME KELLY');
      optBEl.className = 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = '$1.00 min • $25.00 cap • Unvaulted';
    } else if (isInverseRisk) {
      if (optBLblEl) optBLblEl.textContent = 'C7 Compounding Mode';
      optBEl.textContent = (cap.risk_overlay === 'c10_daily_cap') ? 'INV-RISK + C10' : 'INVERSE RISK';
      optBEl.className = 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = '$1.00 min • $25.00 cap • Unvaulted';
    } else if (isSmooth10) {
      if (optBLblEl) optBLblEl.textContent = 'C2 Compounding Mode';
      optBEl.textContent = '10% ACTIVE';
      optBEl.className = 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = '$1.00 min • $25.00 cap • Unvaulted';
    } else if (isVolAdapt) {
      if (optBLblEl) optBLblEl.textContent = 'Vol-Adaptive Tier';
      optBEl.textContent = `${curVolReg.toUpperCase()} (${volAdaptPct})`;
      optBEl.className = 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = 'Low 12% • Med 9% • High 5% ($25 cap)';
    } else if (cap.next_day_activation_eligible) {
      if (optBLblEl) optBLblEl.textContent = 'Option B Reserve Status';
      optBEl.textContent = 'ELIGIBLE';
      optBEl.className = 'metric-large text-green';
      if (optBSubEl) optBSubEl.textContent = '50% protected release queued for tomorrow';
    } else if (cap.last_activation_trading_day) {
      if (optBLblEl) optBLblEl.textContent = 'Option B Reserve Status';
      optBEl.textContent = 'RELEASED';
      optBEl.className = 'metric-large';
      if (optBSubEl) optBSubEl.textContent = `Last activated for day: ${cap.last_activation_trading_day}`;
    } else {
      if (optBLblEl) optBLblEl.textContent = 'Option B Reserve Status';
      optBEl.textContent = 'INACTIVE';
      optBEl.className = 'metric-large';
      if (optBSubEl) optBSubEl.textContent = 'Triggers after qualifying shutdown';
    }
  }

  // --- Dynamic Milestone & Tier Progression Engine ---
  const ms44 = Boolean(cap.milestone_44_activated);

  // Determine current tier (Option B Tiered Compounding: $2 / $3 / $4 / $5 / $8)
  let currentTierText = 'TIER 1 ($2 STAKE)';
  if (totEq >= 50.0) {
    currentTierText = 'TIER 5 ($8 STAKE)';
  } else if (totEq >= 35.0) {
    currentTierText = 'TIER 4 ($5 STAKE)';
  } else if (totEq >= 25.0) {
    currentTierText = 'TIER 3 ($4 STAKE)';
  } else if (totEq >= 15.0) {
    currentTierText = 'TIER 2 ($3 STAKE)';
  }

  // Determine milestone progression & targets
  let targetTotal = 15.0;
  let targetActive = 15.0;
  let prevTotal = 11.0;
  let nextMilestoneTitle = 'Next Milestone: Tier 2 ($15.00 Total)';
  let nextRewardText = 'Unlocks: <strong>$3 Initial Stakes</strong> (Tier 2, +50% Payout)';
  let activeMarkerId = 'marker-44';
  let pillText = 'TIER 1: $2 STAKE';
  let pillClass = 'status-pill mode-paper';

  if (!ms44 && totEq < 15.0) {
    targetTotal = 15.0;
    targetActive = 15.0;
    prevTotal = 11.0;
    nextMilestoneTitle = 'Next Milestone: Tier 2 ($15.00 Total)';
    nextRewardText = 'Unlocks: <strong>$3 Initial Stakes</strong> (Tier 2, +50% Payout)';
    activeMarkerId = 'marker-44';
    pillText = 'TIER 1: $2 STAKE';
    pillClass = 'status-pill mode-paper';
  } else if (totEq < 25.0) {
    targetTotal = 25.0;
    targetActive = 25.0;
    prevTotal = 15.0;
    nextMilestoneTitle = 'Next Milestone: Tier 3 ($25.00 Total)';
    nextRewardText = 'Unlocks: <strong>$4 Initial Stakes</strong> (Tier 3, +100% Payout)';
    activeMarkerId = 'marker-66';
    pillText = 'TIER 2: $3 STAKE';
    pillClass = 'status-pill status-running';
  } else if (totEq < 35.0) {
    targetTotal = 35.0;
    targetActive = 35.0;
    prevTotal = 25.0;
    nextMilestoneTitle = 'Next Milestone: Tier 4 ($35.00 Total)';
    nextRewardText = 'Unlocks: <strong>$5 Initial Stakes</strong> (Tier 4)';
    activeMarkerId = 'marker-88';
    pillText = 'TIER 3: $4 STAKE';
    pillClass = 'status-pill status-running';
  } else if (totEq < 50.0) {
    targetTotal = 50.0;
    targetActive = 50.0;
    prevTotal = 35.0;
    nextMilestoneTitle = 'Next Milestone: Tier 5 ($50.00 Total)';
    nextRewardText = 'Unlocks: <strong>$8 Initial Stakes</strong> (+300% Payout)';
    activeMarkerId = 'marker-100';
    pillText = 'TIER 4: $5 STAKE';
    pillClass = 'status-pill status-running';
  } else if (totEq < 100.0) {
    targetTotal = 100.0;
    targetActive = 50.0;
    prevTotal = 50.0;
    nextMilestoneTitle = 'Next Milestone: Century Club ($100.00 Total)';
    nextRewardText = 'Unlocks: <strong>10x Capital Return</strong> & Elite Tier';
    activeMarkerId = 'marker-100';
    pillText = 'TIER 5: $8 STAKE';
    pillClass = 'status-pill status-running';
  } else {
    targetTotal = Math.ceil(totEq / 50.0) * 50.0;
    targetActive = targetTotal / 2.0;
    prevTotal = targetTotal - 50.0;
    nextMilestoneTitle = `Next Milestone: Elite Tier ($${targetTotal.toFixed(0)} Total)`;
    nextRewardText = 'Unlocks: Extended Scale & Perpetual Compounding';
    activeMarkerId = 'marker-100';
    pillText = 'CENTURY CLUB: $100+ REACHED';
    pillClass = 'status-pill status-running';
  }

  // Calculate dynamic progress %
  const totalRange = Math.max(1, targetTotal - prevTotal);
  const currentProgress = Math.max(0, totEq - prevTotal);
  let progressPct = (currentProgress / totalRange) * 100;
  progressPct = Math.min(100, Math.max(0, progressPct));

  const remainingActive = Math.max(0, targetActive - actCap);

  // Update UI elements (Reversal Tier mode only)
  const msPill = document.getElementById('pill-cap-ms44');
  if (msPill && !isEdge) {
    msPill.className = pillClass;
    msPill.textContent = pillText;
  }

  const tierBadge = document.getElementById('badge-current-tier');
  if (tierBadge) tierBadge.textContent = currentTierText;

  const msTitle = document.getElementById('title-next-milestone');
  if (msTitle) msTitle.textContent = nextMilestoneTitle;

  const pctEl = document.getElementById('val-milestone-pct');
  if (pctEl) pctEl.textContent = `${progressPct.toFixed(1)}%`;

  const remainingEl = document.getElementById('val-milestone-remaining');
  if (remainingEl) {
    remainingEl.textContent = remainingActive > 0
      ? `($${remainingActive.toFixed(2)} active to unlock)`
      : `(Active target met: $${actCap.toFixed(2)})`;
  }

  const fillEl = document.getElementById('fill-milestone-progression');
  if (fillEl) fillEl.style.width = `${progressPct.toFixed(1)}%`;

  const statActive = document.getElementById('stat-active-target');
  if (statActive) {
    statActive.innerHTML = `Active Capital: <strong>$${actCap.toFixed(2)}</strong> / $${targetActive.toFixed(2)} Target`;
  }

  const statProtected = document.getElementById('stat-protected-harvest');
  if (statProtected) {
    statProtected.innerHTML = `Protected Vault: <strong>$${protCap.toFixed(2)}</strong> / $50.00 Weekly Cash Target`;
  }

  const statReward = document.getElementById('stat-next-reward');
  if (statReward) {
    statReward.innerHTML = `${nextRewardText}`;
  }

  // Update checkpoint markers on track
  const markers = [
    { id: 'marker-11', threshold: 11.0 },
    { id: 'marker-44', threshold: 44.0 },
    { id: 'marker-66', threshold: 66.0 },
    { id: 'marker-88', threshold: 88.0 },
    { id: 'marker-100', threshold: 100.0 }
  ];
  markers.forEach(m => {
    const el = document.getElementById(m.id);
    if (!el) return;
    if (totEq >= m.threshold || (m.threshold === 44.0 && ms44)) {
      el.className = 'marker marker-passed';
    } else if (m.id === activeMarkerId) {
      el.className = 'marker marker-active';
    } else {
      el.className = 'marker';
    }
  });


  const reconPill = document.getElementById('pill-cap-recon');
  if (reconPill) {
    if (cap.reconciliation_blocked || cap.reconciliation_status === 'MISMATCH') {
      reconPill.className = 'status-pill status-stopped';
      reconPill.textContent = 'RECONCILIATION: MISMATCH';
    } else {
      reconPill.className = 'status-pill status-running';
      reconPill.textContent = 'RECONCILIATION: OK';
    }
  }

  const budgetsEl = document.getElementById('val-cap-budgets');
  if (budgetsEl) {
    if (isVault10) {
      const rawB = cap.current_initial_budget !== undefined ? cap.current_initial_budget : ((dashState && dashState.stake_usd !== undefined) ? dashState.stake_usd : 1.0);
      const st = Number(rawB);
      const c10Tag = (cap.risk_overlay === 'c10_daily_cap') ? ' • C10 DailyCap 12%' : ' • C4 Vault';
      budgetsEl.textContent = `$${st.toFixed(2)} Dynamic • $1 Min • $25 Cap${c10Tag}`;
    } else if (isRegimeKelly) {
      const rawB = cap.current_initial_budget !== undefined ? cap.current_initial_budget : ((dashState && dashState.stake_usd !== undefined) ? dashState.stake_usd : 1.0);
      const st = Number(rawB);
      const ovTag = (cap.risk_overlay === 'c10_daily_cap') ? ' • C10 DailyCap 12%' : ((cap.risk_overlay === 'c08_equity_ema') ? ' • C08 Equity EMA' : '');
      budgetsEl.textContent = `$${st.toFixed(2)} Dynamic (C11 Kelly • $1 Min • $25 Cap${ovTag})`;
    } else if (isInverseRisk) {
      const rawB = cap.current_initial_budget !== undefined ? cap.current_initial_budget : ((dashState && dashState.stake_usd !== undefined) ? dashState.stake_usd : 1.0);
      const st = Number(rawB);
      const ovTag = (cap.risk_overlay === 'c10_daily_cap') ? ' • C10 DailyCap 12%' : ((cap.risk_overlay === 'c08_equity_ema') ? ' • C08 Equity EMA' : '');
      budgetsEl.textContent = `$${st.toFixed(2)} Dynamic (C7 InvRisk • $1 Min • $25 Cap${ovTag})`;
    } else if (isSmooth10) {
      const st = Number(cap.current_initial_budget !== undefined ? cap.current_initial_budget : 1.0);
      budgetsEl.textContent = `$${st.toFixed(2)} Dynamic (C2 10% Active • $1 Min • $25 Cap • Unvaulted)`;
    } else if (isVolAdapt) {
      const st = Number(cap.current_initial_budget !== undefined ? cap.current_initial_budget : 1.2);
      budgetsEl.textContent = `$${st.toFixed(2)} Dynamic (C5 ${curVolReg.toUpperCase()} ${volAdaptPct} • $1 Min • $25 Cap)`;
    } else if (isEdge) {
      const st = Number((dashState && dashState.stake_usd) || cap.current_initial_budget || 5.0);
      budgetsEl.textContent = `$${st.toFixed(2)} Flat (60s TWAP Edge • No Martingale)`;
    } else {
      budgetsEl.textContent = `$${cap.current_initial_budget || 2} Initial (Pure Early Exit: No Reversals)`;
    }
  }

  const shutdownEl = document.getElementById('val-cap-shutdown-status');
  if (shutdownEl) {
    const c10 = cap.c10_status || {};
    if (cap.daily_shutdown_status) {
      const nowSec = Date.now() / 1000;
      if (cap.shutdown_until_ts && cap.shutdown_until_ts > nowSec) {
        const remainingSec = Math.max(0, cap.shutdown_until_ts - nowSec);
        const hours = Math.floor(remainingSec / 3600);
        const mins = Math.floor((remainingSec % 3600) / 60);
        shutdownEl.textContent = `SHUTDOWN ACTIVE (Halting 12h • Resumes in ${hours}h ${mins}m)`;
      } else {
        shutdownEl.textContent = `SHUTDOWN ACTIVE (${cap.daily_shutdown_reason || 'Daily loss limit'})`;
      }
      shutdownEl.style.color = 'var(--color-red)';
    } else if (c10.active) {
      const pctStr = Math.round(Number(c10.daily_loss_pct || 0.12) * 100);
      const bgt = Number(c10.daily_budget_usd || 2.05).toFixed(2);
      const loss = Number(c10.day_loss_usd || 0.0).toFixed(2);
      const rem = Number(c10.remaining_budget_usd || 2.05).toFixed(2);
      if (c10.daily_paused) {
        shutdownEl.textContent = `C10 PAUSED (Loss $${loss} / $${bgt} cap • $${rem} left • Resets 00:00 UTC)`;
        shutdownEl.style.color = 'var(--color-red)';
      } else {
        shutdownEl.textContent = `CLEAR (C10 ${pctStr}% Cap: $${loss}/$${bgt} used • $${rem} left)`;
        shutdownEl.style.color = 'var(--color-green)';
      }
    } else {
      shutdownEl.textContent = `CLEAR (Dynamic Stop: 30% / min $6 • 3-Loss Pause)`;
      shutdownEl.style.color = 'var(--text-primary)';
    }
  }

  const shortfallEl = document.getElementById('val-cap-shortfall');
  if (shortfallEl) {
    const sf = cap.active_shortfall || 0;
    if (sf > 0) {
      shortfallEl.textContent = `$${sf.toFixed(2)} (DEFICIT)`;
      shortfallEl.style.color = 'var(--color-red)';
    } else {
      shortfallEl.textContent = '$0.00 (Healthy)';
      shortfallEl.style.color = 'var(--color-green)';
    }
  }

  const lastAuditEl = document.getElementById('val-cap-last-audit');
  if (lastAuditEl && cap.last_reconciliation_ts > 0) {
    lastAuditEl.textContent = formatISTTime(cap.last_reconciliation_ts);
  }
}

async function fetchCapitalTransactions() {
  try {
    const res = await authFetch('/api/capital/transactions?limit=1000');
    if (!res.ok) throw new Error('Capital transactions fetch failed');
    const txs = await res.json();
    allCapitalTxs = txs || [];
    renderCapitalTransactions();
  } catch (err) {
    console.debug('Capital tx poll error:', err);
  }
}

function renderCapitalTransactions(txs) {
  if (txs !== undefined) {
    allCapitalTxs = txs || [];
  }
  const tbody = document.getElementById('tbody-capital-transactions');
  if (!tbody) return;

  const total = allCapitalTxs.length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (archivePages['capital-tx'] > totalPages) archivePages['capital-tx'] = totalPages;
  if (archivePages['capital-tx'] < 1) archivePages['capital-tx'] = 1;

  const page = archivePages['capital-tx'];
  const start = (page - 1) * PAGE_SIZE;
  const pageItems = allCapitalTxs.slice(start, start + PAGE_SIZE);

  if (total === 0) {
    tbody.innerHTML = `
      <tr class="table-row-empty">
        <td colspan="9">No capital transactions recorded yet in ledger.</td>
      </tr>
    `;
  } else {
    tbody.innerHTML = pageItems.map(t => {
      const amtUsd = (t.amount_cents / 100.0).toFixed(2);
      const actBefore = (t.active_before_cents / 100.0).toFixed(2);
      const actAfter = (t.active_after_cents / 100.0).toFixed(2);
      const protBefore = (t.protected_before_cents / 100.0).toFixed(2);
      const protAfter = (t.protected_after_cents / 100.0).toFixed(2);
      const totAfter = (t.total_after_cents / 100.0).toFixed(2);

      let tagClass = 'badge-tag-initial';
      if (t.event_type.includes('VAULT')) tagClass = 'status-pill status-cold';
      else if (t.event_type.includes('MILESTONE')) tagClass = 'status-pill status-running';
      else if (t.event_type.includes('RESERVE')) tagClass = 'status-pill mode-paper';
      else if (t.event_type.includes('LOSS')) tagClass = 'status-pill status-stopped';
      else if (t.event_type.includes('PROFIT')) tagClass = 'status-pill status-running';

      const timeStr = formatISTTime(t.created_at_ts);

      return `
        <tr>
          <td><code>${t.tx_id}</code></td>
          <td><span class="${tagClass}">${t.event_type}</span></td>
          <td><strong>$${amtUsd}</strong></td>
          <td>$${actBefore} &rarr; <strong>$${actAfter}</strong></td>
          <td>$${protBefore} &rarr; <strong>$${protAfter}</strong></td>
          <td><strong>$${totAfter}</strong></td>
          <td><code>${t.trading_day || '--'}</code></td>
          <td>${timeStr}</td>
          <td>${escapeHtml(t.reason)}</td>
        </tr>
      `;
    }).join('');
  }

  if (currentArchiveTab === 'capital-tx') {
    updatePaginationControls(total, page, totalPages, 'transactions');
  }
}

async function fetchWithdrawals() {
  try {
    const res = await authFetch('/api/capital/withdrawals?limit=100');
    if (!res.ok) return;
    const rows = await res.json();
    allWithdrawals = rows || [];
    if (currentArchiveTab === 'withdrawals') {
      renderWithdrawals();
    }
  } catch (err) {
    console.debug('Withdrawals poll error:', err);
  }
}

function renderWithdrawals(rows) {
  if (rows !== undefined) {
    allWithdrawals = rows || [];
  }
  const tbody = document.getElementById('tbody-withdrawals');
  if (!tbody) return;

  const total = allWithdrawals.length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (archivePages.withdrawals > totalPages) archivePages.withdrawals = totalPages;
  if (archivePages.withdrawals < 1) archivePages.withdrawals = 1;

  const page = archivePages.withdrawals;
  const start = (page - 1) * PAGE_SIZE;
  const pageItems = allWithdrawals.slice(start, start + PAGE_SIZE);

  if (total === 0) {
    tbody.innerHTML = `
      <tr class="table-row-empty">
        <td colspan="9">No BSC USDT auto-withdrawals triggered yet (accrues at 00:00 IST, Bridge min $2.00).</td>
      </tr>
    `;
  } else {
    tbody.innerHTML = pageItems.map(w => {
      const amt = (Number(w.total_cents || 0) / 100.0).toFixed(2);
      const est = Number(w.est_output_usd || 0).toFixed(2);
      const imp = Number(w.quote_impact_usd || 0).toFixed(3);
      let splitsTxt = '--';
      try {
        const sp = JSON.parse(w.cell_splits_json || '{}');
        splitsTxt = Object.entries(sp).map(([k, v]) => `${k === 'bot6_ratchet33' ? 'Bot6' : (k === 'bot4_ratchet20' ? 'Bot4' : k)} $${(Number(v) / 100).toFixed(2)}`).join(' + ') || '--';
      } catch (e) {}
      const dest = String(w.to_address || '');
      const destM = dest.length > 14 ? `${dest.slice(0, 6)}...${dest.slice(-4)}` : (dest || '--');
      const txH = String(w.relayer_tx_hash || w.relayer_tx_id || '--');
      const txShort = txH.length > 16 ? `${txH.slice(0, 12)}...` : txH;
      const st = String(w.status || '?');
      const stClass = (st === 'CONFIRMED' || st === 'SUBMITTED') ? 'status-pill status-running' : (st === 'DRY_RUN' ? 'status-pill mode-paper' : 'status-pill status-stopped');
      return `
        <tr>
          <td><code>${escapeHtml(w.ist_day || '--')}</code></td>
          <td><span class="${stClass}">${escapeHtml(st)}</span></td>
          <td><strong>$${amt}</strong></td>
          <td>~$${est}</td>
          <td>$${imp}</td>
          <td>${escapeHtml(splitsTxt)}</td>
          <td><code>${escapeHtml(destM)}</code></td>
          <td><code>${escapeHtml(txShort)}</code></td>
          <td>${formatISTTime(w.created_at_ts)}</td>
        </tr>
      `;
    }).join('');
  }

  if (currentArchiveTab === 'withdrawals') {
    updatePaginationControls(total, page, totalPages, 'withdrawals');
  }
}

function renderArchiveLogs(logs) {
  if (logs !== undefined) {
    allArchiveLogs = logs || [];
  }
  const container = document.getElementById('archive-log-stream');
  if (!container) return;

  const total = allArchiveLogs.length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (archivePages.logs > totalPages) archivePages.logs = totalPages;
  if (archivePages.logs < 1) archivePages.logs = 1;

  const page = archivePages.logs;
  const start = (page - 1) * PAGE_SIZE;
  const pageItems = allArchiveLogs.slice(start, start + PAGE_SIZE);

  if (total === 0) {
    container.innerHTML = '<div class="log-empty">No execution logs recorded yet.</div>';
  } else {
    container.innerHTML = pageItems.map(l => {
      const tagClass = getTagClass(l.level);
      const timeStr = l.timestamp ? formatISTTime(l.timestamp) : (l.time_str || '--');
      return `
        <div class="log-entry">
          <span class="log-time">${timeStr}</span>
          <span class="log-tag ${tagClass}">${escapeHtml(l.level)}</span>
          <span class="log-message">${escapeHtml(l.message)}</span>
        </div>
      `;
    }).join('');
  }

  if (currentArchiveTab === 'logs') {
    updatePaginationControls(total, page, totalPages, 'logs');
  }
}

function updatePaginationControls(total, page, totalPages, label) {
  const infoEl = document.getElementById('pagination-info');
  const indEl = document.getElementById('page-indicator');
  const btnFirst = document.getElementById('btn-page-first');
  const btnPrev = document.getElementById('btn-page-prev');
  const btnNext = document.getElementById('btn-page-next');
  const btnLast = document.getElementById('btn-page-last');

  const start = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const end = Math.min(page * PAGE_SIZE, total);

  if (infoEl) {
    infoEl.textContent = `Showing ${start}–${end} of ${total} ${label}`;
  }
  if (indEl) {
    indEl.textContent = `Page ${page} of ${totalPages}`;
  }

  if (btnFirst) btnFirst.disabled = (page <= 1);
  if (btnPrev) btnPrev.disabled = (page <= 1);
  if (btnNext) btnNext.disabled = (page >= totalPages || total === 0);
  if (btnLast) btnLast.disabled = (page >= totalPages || total === 0);
}

function goToPage(action) {
  const tab = currentArchiveTab;
  let totalItems = 0;
  if (tab === 'orders') totalItems = allTrades.length;
  else if (tab === 'capital-tx') totalItems = allCapitalTxs.length;
  else if (tab === 'withdrawals') totalItems = allWithdrawals.length;
  else if (tab === 'logs') totalItems = allArchiveLogs.length;

  const totalPages = Math.max(1, Math.ceil(totalItems / PAGE_SIZE));
  let curr = archivePages[tab] || 1;

  if (action === 'first') {
    curr = 1;
  } else if (action === 'prev') {
    curr = Math.max(1, curr - 1);
  } else if (action === 'next') {
    curr = Math.min(totalPages, curr + 1);
  } else if (action === 'last') {
    curr = totalPages;
  }

  archivePages[tab] = curr;
  if (tab === 'orders') renderTradesTable();
  else if (tab === 'capital-tx') renderCapitalTransactions();
  else if (tab === 'withdrawals') renderWithdrawals();
  else if (tab === 'logs') renderArchiveLogs();
}

function switchArchiveTab(tabName) {
  currentArchiveTab = tabName;
  const ordersTab = document.getElementById('tab-orders');
  const capTxTab = document.getElementById('tab-capital-tx');
  const wdTab = document.getElementById('tab-withdrawals');
  const logsTab = document.getElementById('tab-archive-logs');
  const ordersView = document.getElementById('view-orders-table');
  const capView = document.getElementById('view-capital-table');
  const wdView = document.getElementById('view-withdrawals-table');
  const logsView = document.getElementById('view-archive-logs');

  if (ordersTab) ordersTab.classList.toggle('active', tabName === 'orders');
  if (capTxTab) capTxTab.classList.toggle('active', tabName === 'capital-tx');
  if (wdTab) wdTab.classList.toggle('active', tabName === 'withdrawals');
  if (logsTab) logsTab.classList.toggle('active', tabName === 'logs');

  if (ordersView) ordersView.style.display = (tabName === 'orders' ? 'block' : 'none');
  if (capView) capView.style.display = (tabName === 'capital-tx' ? 'block' : 'none');
  if (wdView) wdView.style.display = (tabName === 'withdrawals' ? 'block' : 'none');
  if (logsView) logsView.style.display = (tabName === 'logs' ? 'block' : 'none');

  if (tabName === 'orders') {
    renderTradesTable();
  } else if (tabName === 'capital-tx') {
    if (allCapitalTxs.length === 0) fetchCapitalTransactions();
    else renderCapitalTransactions();
  } else if (tabName === 'withdrawals') {
    if (allWithdrawals.length === 0) fetchWithdrawals();
    else renderWithdrawals();
  } else if (tabName === 'logs') {
    if (allArchiveLogs.length === 0) fetchArchiveLogs();
    else renderArchiveLogs();
  }
}

async function triggerReconcile() {
  try {
    const res = await authFetch('/api/capital/reconcile', { method: 'POST' });
    const result = await res.json();
    console.log('Reconciliation result:', result);
    fetchCapital();
    fetchCapitalTransactions();
  } catch (err) {
    alert('Failed to trigger reconciliation: ' + err.message);
  }
}
