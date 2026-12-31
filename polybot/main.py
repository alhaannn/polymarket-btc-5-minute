"""
Main entry point and CLI runner for polybot.
Supports modes: recorder, paper, backtest, live.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from polybot.config import PolybotConfig
from polybot.recorder import MarketRecorder

log = logging.getLogger("polybot")


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def run_recorder(
    config: PolybotConfig,
    started_at_ts: Optional[float] = None,
) -> None:
    recorder = MarketRecorder(config)
    loop = asyncio.get_running_loop()

    stop_event = asyncio.Event()

    def _sig_handler() -> None:
        log.info("Termination signal received. Shutting down gracefully...")
        stop_event.set()

    recorder.set_stop_callback(lambda: loop.call_soon_threadsafe(stop_event.set))

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _sig_handler)
        except (NotImplementedError, RuntimeError):
            # Windows signal handler fallback
            pass

    dash_server = None
    if config.dashboard.enabled:
        from polybot.dashboard.recorder_server import RecorderDashboardServer
        auth_mgr = None
        if config.dashboard.auth_enabled:
            from polybot.dashboard.auth import AuthManager
            auth_mgr = AuthManager(
                username=config.dashboard.auth_username,
                password_hash=config.dashboard.auth_password_hash,
                pin_hash=config.dashboard.auth_pin_hash,
                session_secret=config.dashboard.auth_session_secret,
            )
        dash_server = RecorderDashboardServer(
            recorder,
            auth_mgr=auth_mgr,
            host=config.dashboard.host,
            port=config.dashboard.port,
        )
        await dash_server.start()

    await recorder.start(started_at_ts=started_at_ts)
    log.info(
        "24/7 Market Recorder active. Saving to %s | compact=%s | max_hours=%.1f | min_free_gb=%.2f",
        config.recorder.raw_dir,
        config.recorder.compact_recording,
        config.recorder.max_duration_hours,
        config.recorder.min_free_disk_gb,
    )

    try:
        while not stop_event.is_set():
            if recorder.auto_stop_requested:
                log.info("Recorder auto-stop completed: %s", recorder.stop_reason or "limit reached")
                break
            if Path(config.risk.kill_switch_file).exists():
                log.warning("Kill switch file '%s' detected! Stopping recorder.", config.risk.kill_switch_file)
                break
            await asyncio.sleep(1.0)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        await recorder.stop()
        if dash_server is not None:
            await dash_server.stop()
        log.info("Recorder shut down complete.")

def apply_initial_loss_protection(
    *,
    config: PolybotConfig,
    risk: Any,
    initial_recovery: Any,
    dash_state: Any,
    now_ts: float,
    pnl_usd: Optional[float] = None,
    is_hydration: bool = False,
) -> None:
    """Applies timed loss cooldowns or session shutdown after INITIAL settlement or startup hydration."""
    from polybot.tz import ist_time_str

    init_cd_sec = float(getattr(config.strategy, "initial_loss_cooldown_sec", 0.0) or 0.0)
    rec_cd_sec = float(getattr(config.strategy, "recovery_loss_cooldown_sec", 0.0) or 0.0)
    stop_on_rec = bool(getattr(config.strategy, "stop_on_recovery_loss", False))

    if init_cd_sec > 0:
        loss_ts = initial_recovery.last_initial_loss_ts if is_hydration else now_ts
        should_apply = (
            initial_recovery.last_initial_loss_ts is not None
            if is_hydration
            else initial_recovery.last_initial_loss
        )
        if should_apply and loss_ts is not None:
            until_ts = loss_ts + init_cd_sec
            rem_sec = until_ts - now_ts
            if rem_sec > 0:
                if initial_recovery.recovery_active:
                    next_note = (
                        f"next: {initial_recovery.recovery_multiplier:.0f}x "
                        f"${initial_recovery.current_stake():.2f} for {initial_recovery.wins_remaining} win(s)"
                    )
                else:
                    next_note = f"next: 1x ${initial_recovery.base_stake_usd:.2f}"
                pnl_part = f" (PnL ${pnl_usd:+.2f})" if pnl_usd is not None else ""
                reason = (
                    f"Initial loss{pnl_part} — paused {init_cd_sec / 3600.0:.1f}h "
                    f"until {ist_time_str(until_ts)} IST ({next_note})"
                )
                risk.trigger_timed_cooldown(rem_sec, reason=reason, current_ts=now_ts)
                dash_state.cooldown_until_ts = risk.cooldown_until_ts
                dash_state.cooldown_reason = risk.cooldown_reason
                if not is_hydration:
                    dash_state.add_log("COOLDOWN", reason)
        return

    has_rec_failure = (
        initial_recovery.last_failure_ts is not None
        if is_hydration
        else initial_recovery.last_recovery_failed
    )
    if not has_rec_failure:
        return

    if rec_cd_sec > 0 and initial_recovery.last_failure_ts is not None:
        until_ts = (initial_recovery.last_failure_ts + rec_cd_sec) if is_hydration else (now_ts + rec_cd_sec)
        rem_sec = until_ts - now_ts
        if rem_sec > 0:
            pnl_part = f" (PnL ${pnl_usd:+.2f})" if pnl_usd is not None else ""
            reason = (
                f"4x initial recovery failed{pnl_part} — paused "
                f"{rec_cd_sec / 3600.0:.1f}h until {ist_time_str(until_ts)} IST"
            )
            risk.trigger_timed_cooldown(rem_sec, reason=reason, current_ts=now_ts)
            dash_state.cooldown_until_ts = risk.cooldown_until_ts
            dash_state.cooldown_reason = risk.cooldown_reason
            if not is_hydration:
                dash_state.add_log("COOLDOWN", reason)
    elif stop_on_rec and initial_recovery.last_failure_ts is not None:
        if (not is_hydration) or (risk._current_period_key(initial_recovery.last_failure_ts) == risk.current_day):
            pnl_part = f" (PnL ${pnl_usd:+.2f})" if pnl_usd is not None else " (1x + 4x loss)"
            risk.trigger_session_shutdown(
                f"4x initial recovery failed{pnl_part} — stopped for session",
                current_ts=now_ts,
            )
            dash_state.session_shutdown_active = risk.session_shutdown_active
            dash_state.session_shutdown_reason = risk.session_shutdown_reason
            if not is_hydration:
                dash_state.add_log("SHUTDOWN", f"Session halted: {risk.session_shutdown_reason}")


def _load_live_paused_state(state_path: Path) -> Optional[bool]:
    if not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if "paused" in data:
            return bool(data["paused"])
    except Exception:
        pass
    return None


def _save_live_paused_state(state_path: Path, paused_val: bool) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"paused": bool(paused_val), "updated_at_ts": time.time()}, indent=2), encoding="utf-8")
        tmp.replace(state_path)
    except Exception as exc:
        log.warning("Failed to persist control state to %s: %s", state_path, exc)


def _build_capital_dash_payload(
    capital_mgr: Any,
    engine: Any,
    strat: Any,
    sizing_mode: str,
    today: str,
    fallback_stake_usd: float = 1.0,
    current_ts: Optional[float] = None,
) -> Dict[str, Any]:
    open_exp = float(engine.get_open_exposure())
    if getattr(strat, "get_vol_regime", None) and sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
        er_val = strat.get_kaufman_er_120s(current_ts) if hasattr(strat, "get_kaufman_er_120s") else 1.0
        vol_ratio = strat.ewma_vol.get_vol_spike_ratio() if hasattr(strat, "ewma_vol") else 1.0
        m_prob = getattr(strat, "last_model_prob", 0.94)
        init_b = capital_mgr.get_dynamic_edge_stake_usd(
            vol_regime=strat.get_vol_regime(),
            current_ts=current_ts,
            er_120s=er_val,
            vol_ratio=vol_ratio,
            model_prob=m_prob,
        )
        rev_b = 0.0
    elif sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
        init_b = capital_mgr.get_dynamic_edge_stake_usd(current_ts=current_ts)
        rev_b = 0.0
    elif hasattr(strat, "initial_stake_usd") is False and hasattr(strat, "ewma_vol"):
        init_b = float(fallback_stake_usd)
        rev_b = 0.0
    else:
        init_b, rev_b = capital_mgr.get_trade_budgets(today)
    dash_cap = capital_mgr.state.to_dict()
    dash_cap.update({
        "sizing_mode": sizing_mode,
        "risk_overlay": getattr(capital_mgr, "risk_overlay", "none"),
        "c10_status": capital_mgr.get_c10_status(current_ts=current_ts) if hasattr(capital_mgr, "get_c10_status") else {},
        "sprint_status": capital_mgr.get_sprint_status() if hasattr(capital_mgr, "get_sprint_status") else {},
        "current_initial_budget": init_b,
        "current_reversal_budget": rev_b,
        "open_exposure": round(open_exp, 2),
        "spendable_active_funds": max(0.0, round(capital_mgr.state.active_capital - open_exp, 2)),
        "active_funds_reserved": round(open_exp, 2),
        "protected_funds": capital_mgr.state.protected_capital,
        "unsettled_funds": round(open_exp, 2),
    })
    return dash_cap


def _get_effective_risk_baseline_ts(capital_mgr: Any, risk_cfg: Any) -> Optional[float]:
    """Return latest baseline timestamp for RiskManager hydration across resets and Sprint Bullet 2 transitions."""
    base_ts = capital_mgr.ledger.get_latest_equity_reset_ts() if hasattr(capital_mgr, "ledger") else None
    if not getattr(risk_cfg, "sprint_enabled", False) or not hasattr(capital_mgr.ledger, "get_transaction_created_at"):
        return base_ts
    sid = str(getattr(risk_cfg, "sprint_id", "sprint_10_to_20") or "sprint_10_to_20")
    candidates = [t for t in [base_ts] if t is not None]
    for k in (f"sprint-bullet1-{sid}", f"sprint-bullet2-{sid}", f"sprint-complete-{sid}", f"sprint-exhausted-{sid}"):
        ts_val = capital_mgr.ledger.get_transaction_created_at(k)
        if ts_val is not None:
            candidates.append(ts_val)
    return max(candidates) if candidates else None


def _reset_risk_for_sprint_bullet(risk: Any, ledger: Any, baseline_ts: Optional[float], dash_state: Any) -> None:
    """Clear daily drawdown / consecutive loss pauses when Sprint unlocks Bullet 2 or finishes cleanly."""
    risk.daily_pnl = 0.0
    risk.daily_trades = 0
    risk.session_peak_pnl = 0.0
    risk.consecutive_losses = 0
    risk.pause_until_window_idx = 0
    risk.session_shutdown_active = False
    risk.session_shutdown_reason = ""
    risk.clear_timed_cooldown()
    recent_trades = ledger.get_recent_trades(limit=500)
    risk.hydrate_session_trades(recent_trades, min_ts=baseline_ts)
    dash_state.session_shutdown_active = risk.session_shutdown_active
    dash_state.session_shutdown_reason = risk.session_shutdown_reason
    dash_state.cooldown_until_ts = risk.cooldown_until_ts
    dash_state.cooldown_reason = risk.cooldown_reason


def _maybe_init_live_sprint(
    *,
    is_live: bool,
    capital_mgr: Any,
    dash_state: Any,
    tg_alerter: Optional[Any] = None,
    live_tg_label: str = "LIVE",
    current_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    if not is_live or not hasattr(capital_mgr, "ensure_sprint_initialized"):
        return None
    evt = capital_mgr.ensure_sprint_initialized(current_ts=current_ts)
    if not evt:
        return None
    dash_state.add_log(
        "CONTROL",
        f"Sprint Bullet 1 started: Active=${evt['active_usd']:.2f} -> ${evt['target_usd']:.2f} (Protected=${evt['protected_usd']:.2f})",
    )
    if tg_alerter and hasattr(tg_alerter, "send_live_sprint_alert"):
        tg_alerter.send_live_sprint_alert(
            event=evt["event"],
            bullet=int(evt["bullet"]),
            active_usd=float(evt["active_usd"]),
            protected_usd=float(evt["protected_usd"]),
            total_usd=float(evt["total_usd"]),
            target_usd=float(evt["target_usd"]),
            label=live_tg_label,
        )
    return evt


def _maybe_advance_live_sprint(
    *,
    is_live: bool,
    capital_mgr: Any,
    ledger: Any,
    risk: Any,
    dash_state: Any,
    net_pnl_usd: float,
    tg_alerter: Optional[Any] = None,
    live_tg_label: str = "LIVE",
    current_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    if not is_live or not hasattr(capital_mgr, "evaluate_sprint_after_settlement"):
        return None
    evt = capital_mgr.evaluate_sprint_after_settlement(net_pnl_usd=net_pnl_usd, current_ts=current_ts)
    if not evt:
        return None
    ev_name = evt["event"]
    if ev_name in ("bullet2_started", "sprint_exhausted"):
        _reset_risk_for_sprint_bullet(risk, ledger, evt.get("ts"), dash_state)
    dash_state.add_log(
        "CONTROL",
        f"Sprint {ev_name}: Active=${evt['active_usd']:.2f}, Protected=${evt['protected_usd']:.2f}, Total=${evt['total_usd']:.2f}",
    )
    if tg_alerter and hasattr(tg_alerter, "send_live_sprint_alert"):
        tg_alerter.send_live_sprint_alert(
            event=ev_name,
            bullet=int(evt["bullet"]),
            active_usd=float(evt["active_usd"]),
            protected_usd=float(evt["protected_usd"]),
            total_usd=float(evt["total_usd"]),
            target_usd=float(evt["target_usd"]),
            label=live_tg_label,
        )
    return evt


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Atomically write JSON via temporary sibling file + `os.replace` for lock-free readers."""
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp_path, path)


def _build_public_market_snapshot(dash_state: Any, now_ts: float) -> Dict[str, Any]:
    """Serialize non-secret market telemetry & oracle feeds for local `cell-viewer` processes."""
    snap = dash_state.to_dict()
    snap.pop("capital", None)
    snap.pop("multi_market", None)
    snap["prime_hours_only"] = bool(getattr(dash_state, "prime_hours_only", True))
    snap["written_at_ts"] = float(now_ts)
    return snap


def _sync_capital_mgr_with_cells(
    capital_mgr: Any,
    cell_coord: Any,
    viewer_cell_id: Optional[str],
    dash_state: Any,
    exec_mode: str = "live",
) -> Dict[str, Any]:
    """Mirror sum of all Live Cells into `capital_mgr.state` & return viewer Cell payload."""
    tot_c, act_c, prot_c = cell_coord.get_totals_cents()
    capital_mgr.state.total_equity_cents = tot_c
    capital_mgr.state.active_capital_cents = act_c
    capital_mgr.state.protected_capital_cents = prot_c
    cid = viewer_cell_id or "bot6_ratchet33"
    payload = cell_coord.get_cell_capital_payload(cid, execution_mode=exec_mode)
    cell = cell_coord.get_cell(cid)
    if cell:
        dash_state.starting_equity_usd = round(int(cell["seed_cents"]) / 100.0, 2)
    dash_state.update_capital(payload)
    return payload


def _send_live_cell_events_tg(
    tg_alerter: Optional[Any],
    cell_coord: Any,
    events: Sequence[Dict[str, Any]],
) -> None:
    """Emit Telegram alerts for per-cell Ratchet Sweeps and 1L Daily Stops."""
    if not tg_alerter or not events:
        return
    for evt in events:
        cid = str(evt.get("cell_id") or "")
        cell = cell_coord.get_cell(cid) if cell_coord else None
        label = (cell or {}).get("label") or cid
        ev = evt.get("event")
        if ev == "ratchet_sweep":
            tg_alerter.send_html(
                f"🏦 <b>{label}</b> · <i>+40% Ratchet Sweep #{int(evt.get('cycle_num', 1)) - 1}</i>\n\n"
                f"<blockquote>Total <b>${float(evt['total_usd']):.2f}</b> -> "
                f"Active <code>${float(evt['active_usd']):.2f}</code> · "
                f"Vault <code>${float(evt['protected_usd']):.2f}</code></blockquote>"
            )
        elif ev == "daily_stop":
            tg_alerter.send_html(
                f"🛑 <b>{label}</b> · <i>1L Daily Stop (00:00 IST)</i>\n\n"
                f"<blockquote>Paused until midnight IST · "
                f"Total <code>${float(evt['total_usd']):.2f}</code> · "
                f"Vault intact <code>${float(evt['protected_usd']):.2f}</code></blockquote>"
            )


async def _maybe_run_daily_auto_withdraw(
    *,
    config: Any,
    cell_coord: Any,
    capital_mgr: Any,
    engine: Any,
    clob_client: Any,
    ledger: Any,
    open_trades_to_settle: Sequence[Any],
    dash_state: Any,
    tg_alerter: Optional[Any],
    viewer_cell_id: Optional[str],
    exec_mode: str,
    now: float,
    last_live_settlement_ts: float,
    last_withdraw_day_checked: str,
) -> Tuple[str, float]:
    """At 00:00 IST rollover (when strictly flat), run W35 withdrawal for yesterday's realized Cell profit."""
    import datetime as _dt
    from polybot.tz import ist_today_str

    wcfg = getattr(config, "withdraw", None)
    if not wcfg or not getattr(wcfg, "enabled", False) or cell_coord is None:
        return last_withdraw_day_checked, last_live_settlement_ts

    today_ist = ist_today_str(now)
    if today_ist == last_withdraw_day_checked:
        return last_withdraw_day_checked, last_live_settlement_ts

    # Safety gates: completely flat + 90s post-settlement CTF cooldown
    if (
        engine.get_open_exposure() > 0.0
        or open_trades_to_settle
        or ledger.get_open_trades()
        or cell_coord.get_open_allocations()
    ):
        return last_withdraw_day_checked, last_live_settlement_ts
    if last_live_settlement_ts > 0.0 and (now - last_live_settlement_ts) < 90.0:
        return last_withdraw_day_checked, last_live_settlement_ts

    prev_ist_day = (_dt.date.fromisoformat(today_ist) - _dt.timedelta(days=1)).isoformat()
    cell_coord.check_ist_day_rollover(now)
    plan = cell_coord.accrue_and_plan_daily_withdrawal(
        prev_ist_day,
        skim_pct=float(wcfg.skim_pct),
        floor_usd=float(wcfg.cell_floor_usd),
        min_withdraw_usd=float(wcfg.min_withdraw_usd),
        max_daily_usd=float(wcfg.max_daily_usd),
        current_ts=now,
    )
    if not plan.get("eligible"):
        if int(plan.get("total_cents") or 0) > 0:
            dash_state.add_log(
                "WITHDRAW",
                f"W35 skim accrued ${plan['total_usd']:.2f} (< ${wcfg.min_withdraw_usd:.2f} Bridge min; carried forward)",
            )
            log.info(
                "[AUTO_WITHDRAW_CARRIED] %s accrued=$%.2f (< $%.2f min)",
                prev_ist_day, float(plan["total_usd"]), float(wcfg.min_withdraw_usd),
            )
        return today_ist, last_live_settlement_ts

    dry_run = bool(wcfg.dry_run)
    wd_id = cell_coord.reserve_withdrawal_lock(
        ist_day=prev_ist_day,
        total_cents=int(plan["total_cents"]),
        cell_splits=dict(plan["cell_splits"]),
        to_chain_id=str(wcfg.to_chain_id),
        to_token_address=str(wcfg.to_token_address),
        to_address=str(wcfg.to_address),
        dry_run=dry_run,
        current_ts=now,
    )
    if wd_id is None:
        return today_ist, last_live_settlement_ts

    if exec_mode != "live":
        sim_hash = f"paper-sim-{prev_ist_day}"
        cell_coord.finalize_withdrawal(
            wd_id,
            status="CONFIRMED",
            est_output_usd=float(plan["total_usd"]),
            quote_impact_usd=0.0,
            bridge_deposit_addr="paper-sim-bridge",
            relayer_tx_id=f"sim-{wd_id}",
            relayer_tx_hash=sim_hash,
            current_ts=now,
        )
        _sync_capital_mgr_with_cells(capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode)
        dash_state.add_log(
            "WITHDRAW",
            f"[SIMULATED W35] Auto-Withdraw ${plan['total_usd']:.2f} ({prev_ist_day}) -> Bot 6 rebalanced Active=${capital_mgr.state.active_capital:.2f}, Vault=${capital_mgr.state.protected_capital:.2f}",
        )
        log.info(
            "[PAPER_AUTO_WITHDRAW_SIMULATED] %s amount=$%.2f active=$%.2f vault=$%.2f",
            prev_ist_day, float(plan["total_usd"]), capital_mgr.state.active_capital, capital_mgr.state.protected_capital,
        )
        return today_ist, now

    from polybot.execution.withdraw import (
        AutoWithdrawExecutor,
        DepositWalletRelayerClient,
        PolymarketBridgeClient,
        ensure_builder_api_creds,
    )

    relayer = None
    if not dry_run:
        if clob_client is None:
            cell_coord.finalize_withdrawal(
                wd_id, status="FAILED", error="Live CLOB client unavailable for Builder auth", current_ts=now
            )
            return today_ist, last_live_settlement_ts
        try:
            b_key, b_sec, b_pas = await asyncio.to_thread(
                ensure_builder_api_creds, clob_client, Path(".env")
            )
            relayer = DepositWalletRelayerClient(
                relayer_url=str(wcfg.relayer_url),
                chain_id=int(getattr(config.live, "chain_id", 137) or 137),
                private_key=os.getenv("POLY_PRIVATE_KEY", ""),
                builder_key=b_key,
                builder_secret=b_sec,
                builder_passphrase=b_pas,
                rpc_url=os.getenv("POLYGON_RPC_URL"),
            )
        except Exception as exc:
            cell_coord.finalize_withdrawal(
                wd_id, status="FAILED", error=f"Builder credential setup failed: {exc}", current_ts=now
            )
            log.error("[AUTO_WITHDRAW_FAILED] %s Builder auth error: %s", prev_ist_day, exc)
            if tg_alerter and hasattr(tg_alerter, "send_live_withdrawal_alert"):
                tg_alerter.send_live_withdrawal_alert(
                    ist_day=prev_ist_day,
                    status="FAILED",
                    amount_usd=float(plan["total_usd"]),
                    est_output_usd=0.0,
                    to_address=str(wcfg.to_address),
                    cell_splits=dict(plan["cell_splits"]),
                    note=f"Builder auth failed: {exc}",
                )
            return today_ist, last_live_settlement_ts

    bridge = PolymarketBridgeClient(base_url=str(wcfg.bridge_url))
    executor = AutoWithdrawExecutor(
        to_address=str(wcfg.to_address),
        funder_address=os.getenv("POLY_FUNDER_ADDRESS", "") or str(getattr(config.live, "funder_address", "")),
        to_chain_id=str(wcfg.to_chain_id),
        to_token_address=str(wcfg.to_token_address),
        min_withdraw_usd=float(wcfg.min_withdraw_usd),
        max_daily_usd=float(wcfg.max_daily_usd),
        dry_run=dry_run,
        bridge=bridge,
        relayer=relayer,
    )
    res = await asyncio.to_thread(executor.execute, float(plan["total_usd"]))
    cell_coord.finalize_withdrawal(
        wd_id,
        status=res.status,
        est_output_usd=res.est_output_usd,
        quote_impact_usd=res.quote_impact_usd,
        bridge_deposit_addr=res.bridge_deposit_addr,
        relayer_tx_id=res.relayer_tx_id,
        relayer_tx_hash=res.relayer_tx_hash,
        error=res.error,
        current_ts=now,
    )
    new_settle_ts = last_live_settlement_ts
    if res.status in ("SUBMITTED", "CONFIRMED"):
        new_settle_ts = now
        _sync_capital_mgr_with_cells(capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode)
        dash_state.add_log(
            "WITHDRAW",
            f"Auto-Withdraw BSC USDT {res.status}: ${res.amount_usd:.2f} -> ~${res.est_output_usd:.2f} USDT (tx={res.relayer_tx_hash[:12]})",
        )
        log.info(
            "[AUTO_WITHDRAW_%s] %s sent=$%.2f est_usdt=$%.2f impact=$%.4f tx=%s",
            res.status, prev_ist_day, res.amount_usd, res.est_output_usd, res.quote_impact_usd, res.relayer_tx_hash,
        )
    elif res.status == "DRY_RUN":
        dash_state.add_log(
            "WITHDRAW",
            f"Auto-Withdraw DRY_RUN: ${res.amount_usd:.2f} pUSD -> ~${res.est_output_usd:.2f} BSC USDT (impact=${res.quote_impact_usd:.3f})",
        )
        log.info(
            "[AUTO_WITHDRAW_DRY_RUN] %s would send $%.2f -> ~$%.2f USDT (impact=$%.4f)",
            prev_ist_day, res.amount_usd, res.est_output_usd, res.quote_impact_usd,
        )
    else:
        dash_state.add_log("WARNING", f"Auto-Withdraw FAILED ({prev_ist_day}): {res.error}")
        log.error("[AUTO_WITHDRAW_FAILED] %s: %s", prev_ist_day, res.error)

    if tg_alerter and hasattr(tg_alerter, "send_live_withdrawal_alert"):
        tg_alerter.send_live_withdrawal_alert(
            ist_day=prev_ist_day,
            status=res.status,
            amount_usd=res.amount_usd,
            est_output_usd=res.est_output_usd,
            to_address=str(wcfg.to_address),
            cell_splits=dict(plan["cell_splits"]),
            relayer_tx_hash=res.relayer_tx_hash,
            bridge_deposit_addr=res.bridge_deposit_addr,
            quote_impact_usd=res.quote_impact_usd,
            note=res.error,
        )
    return today_ist, new_settle_ts


def _maybe_activate_equity_anchor(
    *,
    is_live: bool,
    auto_anchor_target_usd: float,
    capital_mgr: Any,
    ledger: Any,
    risk: Any,
    dash_state: Any,
    tg_alerter: Optional[Any] = None,
    live_tg_label: str = "LIVE",
    current_ts: Optional[float] = None,
) -> Optional[float]:
    """Activate one-time non-destructive stats anchor when live equity reaches `auto_anchor_target_usd`."""
    if not is_live or float(auto_anchor_target_usd or 0.0) <= 0.0:
        return None
    if not hasattr(capital_mgr, "ensure_equity_milestone_anchor"):
        return None
    res = capital_mgr.ensure_equity_milestone_anchor(auto_anchor_target_usd, current_ts=current_ts)
    if not res:
        return None
    anchor_ts, target_usd = res
    dash_state.starting_equity_usd = target_usd
    dash_state.session_baseline_ts = anchor_ts
    recent_trades = ledger.get_recent_trades(limit=500)
    risk.hydrate_session_trades(recent_trades, min_ts=anchor_ts)
    dash_state.session_shutdown_active = risk.session_shutdown_active
    dash_state.session_shutdown_reason = risk.session_shutdown_reason
    dash_state.add_log(
        "CONTROL",
        f"Milestone ${target_usd:.2f} reached (Wallet ${capital_mgr.state.total_equity:.2f}): ROI & Performance Ledger anchored at ${target_usd:.2f}",
    )
    if tg_alerter and hasattr(tg_alerter, "send_live_anchor_alert"):
        tg_alerter.send_live_anchor_alert(
            target_usd=target_usd,
            actual_equity_usd=capital_mgr.state.total_equity,
            label=live_tg_label,
        )
    return target_usd


async def _recover_open_trades_on_startup(
    ledger: Any,
    engine: Any,
    capital_mgr: Any,
    risk: Any,
    client: Any,
    is_live: bool,
    demo: bool,
    now_ts: Optional[float] = None,
    cell_coord: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], float]:
    """Recover or settle persisted status='OPEN' trades across restarts."""
    from polybot.execution.base import Position
    from polybot.tz import ist_today_str

    now = now_ts if now_ts is not None else time.time()
    hydrated: List[Dict[str, Any]] = []
    latest_closed_ts = 0.0
    try:
        open_rows = ledger.get_open_trades()
    except Exception as exc:
        log.warning("Open trade startup recovery read failed: %s", exc)
        return hydrated, latest_closed_ts

    for r in open_rows:
        slug = str(r.get("slug") or "")
        order_id = str(r.get("order_id") or "")
        side = str(r.get("side") or "")
        sig_type = str(r.get("signal_type") or "INITIAL")
        stake_usd = float(r.get("stake_usd") or 0.0)
        shares = float(r.get("shares") or 0.0)
        avg_price = float(r.get("avg_price") or 0.0)
        fee_usd = float(r.get("fee_usd") or 0.0)
        w_start = int(r.get("window_start") or 0)
        if w_start <= 0 and "-" in slug:
            try:
                w_start = int(slug.rsplit("-", 1)[-1])
            except Exception:
                w_start = 0
        w_end = int(r.get("window_end") or (w_start + 300 if w_start > 0 else 0))
        asset = slug.split("-")[0].lower() if "-" in slug else "btc"

        if w_end > 0 and now >= w_end:
            winner = "Down" if demo else None
            if not demo and client is not None:
                try:
                    winner = await asyncio.wait_for(asyncio.to_thread(client.get_winner, slug), timeout=2.5)
                except Exception:
                    winner = None
            if winner:
                is_win = winner == side
                payout = round(shares if is_win else 0.0, 4)
                pnl = round(payout - stake_usd - fee_usd, 4)
                try:
                    ledger.settle_order(order_id, winner, payout, pnl, now)
                    risk.record_trade_settled(pnl, stake_usd, w_start // 300 if w_start else 0, current_ts=now)
                    if cell_coord is not None:
                        cell_coord.settle_order(
                            order_id=order_id,
                            slug=slug,
                            winner=winner,
                            total_payout_usd=payout,
                            total_pnl_usd=pnl,
                            total_fee_usd=fee_usd,
                            current_ts=now,
                        )
                    elif not is_live and capital_mgr is not None:
                        capital_mgr.process_settlement(
                            settlement_id=f"settle-{slug}-{order_id}",
                            net_pnl_usd=pnl,
                            fee_usd=fee_usd,
                            trading_day=ist_today_str(now),
                            signal_type=sig_type,
                        )
                    latest_closed_ts = max(latest_closed_ts, float(w_end))
                    log.info(
                        "[STARTUP_OPEN_SETTLED] %s (%s %s) winner=%s pnl=$%+.2f",
                        slug, side, sig_type, winner, pnl,
                    )
                except Exception as exc:
                    log.warning("Startup settle_order failed for %s: %s", slug, exc)
                continue

        pos = Position(
            slug=slug,
            side=side,
            shares=shares,
            avg_entry_price=avg_price,
            total_cost_usd=stake_usd,
            total_fees_usd=fee_usd,
            opened_at_ts=float(r.get("exec_ts") or w_start or now),
            signal_type=sig_type,
            order_id=order_id,
            position_id=order_id,
        )
        engine.open_positions[slug] = pos
        if hasattr(engine, "open_positions_list") and all(p.order_id != order_id for p in engine.open_positions_list):
            engine.open_positions_list.append(pos)
        hydrated.append({
            "slug": slug,
            "order_id": order_id,
            "asset": asset,
            "cost": stake_usd,
            "window_idx": w_start // 300 if w_start else 0,
            "window_end": w_end,
            "last_checked_ts": 0.0,
        })
        log.info("[STARTUP_OPEN_HYDRATED] %s (%s $%.2f) restored to pending settlements", slug, side, stake_usd)

    return hydrated, latest_closed_ts


def resolve_btc_strike_k(
    window_start: int,
    discovered_market: Optional[Dict[str, Any]],
    rtds: Optional[Any],
    health: Any,
    current_k: Optional[float],
    current_rank: int,
    now_ts: Optional[float] = None,
) -> Tuple[Optional[float], int, str]:
    """
    Resolves Polymarket's authoritative BTC 5m strike price (priceToBeat):
      Rank 3: Gamma eventMetadata.priceToBeat (if already populated)
      Rank 2: Chainlink 60s TWAP tick within <=0.5s of window_start (matches priceToBeat to ~$0.00)
      Rank 1: Chainlink 60s TWAP tick within <=5.0s of window_start
      Rank 0: Raw Chainlink spot fallback (only when no TWAP sample near window_start is available)
    Never downgrades an existing higher-rank K for the current window.
    """
    if discovered_market:
        ptb = discovered_market.get("price_to_beat")
        if ptb is not None and float(ptb) > 0:
            if 3 > current_rank or current_k is None:
                return float(ptb), 3, "gamma_ptb"

    if rtds is not None and hasattr(rtds, "get_twap_at_timestamp"):
        exact = rtds.get_twap_at_timestamp(window_start, max_skew_sec=0.5)
        if exact is not None:
            px, _ = exact
            if 2 > current_rank or current_k is None:
                return float(px), 2, "cl_twap_0s"
            return current_k, current_rank, "keep"

        near = rtds.get_twap_at_timestamp(window_start, max_skew_sec=5.0)
        if near is not None:
            px, skew = near
            if 1 > current_rank or current_k is None:
                return float(px), 1, f"cl_twap_{skew:.1f}s"
            return current_k, current_rank, "keep"

    if current_k is not None and current_k > 0:
        return current_k, current_rank, "keep"

    spot = getattr(getattr(health, "chainlink", None), "last_price", None)
    if spot is not None and float(spot) > 0:
        return float(spot), 0, "spot_fallback"

    return None, current_rank, "pending"


async def run_paper(
    config: PolybotConfig,
    demo: bool = False,
    reset: bool = False,
    paused: bool = False,
    mode: Optional[str] = None,
    db_name: Optional[str] = None,
) -> None:
    import math
    from polybot.tz import ist_today_str
    from polybot.dashboard.server import DashboardServer
    from polybot.dashboard.state import DashboardState
    from polybot.execution.base import Order
    from polybot.execution.ledger import TradeLedger
    from polybot.execution.paper import PaperExecutionEngine
    from polybot.feeds.binance import BinanceFeed
    from polybot.feeds.clob_ws import CLOBOrderBookFeed
    from polybot.feeds.health import FeedHealthTracker
    from polybot.feeds.rtds import RTDSFeed
    from polybot.gamma import PolymarketClient
    from polybot.capital import CapitalManager, DynamicTradeBudgetCalculator, CapitalReconciler
    from polybot.risk import RiskManager
    from polybot.session import MarketSessionManager
    from polybot.sizing import PositionSizer
    from polybot.strategy import EdgeStrategy, InitialRecoveryTracker, LegacyStrategy, ReversalStrategy

    sizing_mode = os.getenv("SIZING_MODE", "canonical")
    exec_mode = (mode or os.getenv("EXECUTION_MODE", "paper")).lower()
    is_live = exec_mode == "live"
    if is_live:
        config.live.is_live_requested = True

    db_name_env = os.getenv("LEDGER_DB_NAME")
    if db_name:
        ledger_db_name = db_name
    elif db_name_env:
        ledger_db_name = db_name_env
    elif exec_mode == "paper1":
        ledger_db_name = "paper1_ledger.db"
    elif exec_mode == "paper2":
        ledger_db_name = "paper2_ledger.db"
    elif is_live:
        ledger_db_name = "live_ledger.db"
    else:
        ledger_db_name = "paper_ledger.db"

    v_label = getattr(config.strategy, "strategy_variant", "") or ""
    mode_label = (
        "LIVE TRADING" if is_live
        else (f"{exec_mode.upper()} ({v_label})" if v_label
              else ("PAPER 1 (B9)" if exec_mode == "paper1"
                    else ("PAPER 2 (B11)" if exec_mode == "paper2" else "PAPER MODE")))
    )

    starting_equity_usd = float(os.getenv("STARTING_EQUITY_USD", "11.0"))
    auto_anchor_target_usd = float(getattr(getattr(config, "live", None), "auto_anchor_target_usd", 0.0) or 0.0)
    capital_mgr = CapitalManager(
        db_path=config.recorder.data_dir / ledger_db_name,
        starting_equity_usd=starting_equity_usd,
        sizing_mode=sizing_mode,
        vault_stake_pct=config.risk.vault_stake_pct,
        vault_min_stake_usd=config.risk.vault_min_stake_usd,
        vault_max_stake_usd=config.risk.vault_max_stake_usd,
        vault_milestone_step_usd=config.risk.vault_milestone_step_usd,
        vault_skim_fraction=config.risk.vault_skim_fraction,
        risk_overlay=config.risk.risk_overlay,
        c10_daily_loss_pct=config.risk.c10_daily_loss_pct,
        c10_min_daily_budget_usd=config.risk.c10_min_daily_budget_usd,
        c10_floor_small_account_usd=config.risk.c10_floor_small_account_usd,
        c08_ema_trades=config.risk.c08_ema_trades,
        c08_min_multiplier=config.risk.c08_min_multiplier,
        sprint_enabled=getattr(config.risk, "sprint_enabled", False),
        sprint_id=getattr(config.risk, "sprint_id", "sprint_10_to_20"),
        sprint_active_seed_usd=getattr(config.risk, "sprint_active_seed_usd", 10.0),
        sprint_target_active_usd=getattr(config.risk, "sprint_target_active_usd", 20.0),
        sprint_roll_fraction=getattr(config.risk, "sprint_roll_fraction", 0.985),
        sprint_max_stake_usd=getattr(config.risk, "sprint_max_stake_usd", 20.50),
        sprint_max_bullets=getattr(config.risk, "sprint_max_bullets", 2),
    )
    cell_coord = None
    viewer_cell_id = None
    snapshot_path: Optional[Path] = None
    if getattr(config.live, "live_cells_enabled", False):
        from polybot.capital.live_cells import LiveCellCoordinator, resolve_cell_specs_for_profile
        cell_profile = getattr(config.live, "live_cells_profile", "")
        cell_specs = resolve_cell_specs_for_profile(cell_profile)
        cell_coord = LiveCellCoordinator(config.recorder.data_dir / ledger_db_name, specs=cell_specs)
        viewer_cell_id = (getattr(config.live, "live_cell_viewer_id", "") or cell_specs[0].cell_id).strip()
        if is_live:
            snapshot_path = config.recorder.data_dir / "live_market_snapshot.json"
    budget_calc = DynamicTradeBudgetCalculator(
        min_order_usd=1.0,
        taker_fee_rate=config.strategy.taker_fee_rate,
        sizing_mode=sizing_mode,
    )

    ledger = TradeLedger(config.recorder.data_dir / ledger_db_name)

    dash_state = DashboardState()
    dash_state.execution_mode = exec_mode
    live_control_path = config.recorder.data_dir / f"{exec_mode}_control_state.json"
    persisted_pause = _load_live_paused_state(live_control_path) if is_live else None
    env_paused = os.getenv("PAUSED", "false").lower() in ("true", "1", "yes")
    is_paused = paused or (persisted_pause if persisted_pause is not None else env_paused)
    if is_live and persisted_pause is None:
        _save_live_paused_state(live_control_path, is_paused)
    if is_paused:
        dash_state.set_bot_status("PAUSED")
    else:
        dash_state.set_bot_status("RUNNING")
    anchor_seed_usd = (
        capital_mgr.ledger.get_latest_anchor_seed_usd()
        if (is_live and hasattr(capital_mgr.ledger, "get_latest_anchor_seed_usd"))
        else None
    )
    if anchor_seed_usd is not None and anchor_seed_usd > 0.0:
        starting_equity_usd = anchor_seed_usd
    dash_state.strategy_name = config.strategy.strategy_name
    dash_state.strategy_variant = getattr(config.strategy, "strategy_variant", "")
    dash_state.bot_label = getattr(config.strategy, "bot_label", "")
    dash_state.sizing_mode = sizing_mode
    dash_state.starting_equity_usd = starting_equity_usd
    dash_state.stake_usd = float(config.strategy.stake_usd)
    dash_state.prime_hours_only = getattr(config.strategy, "prime_hours_only", True)

    tg_alerter = None
    live_tg_label = (getattr(config.strategy, "strategy_variant", "") or "").strip() or "M09·C4+10"
    if is_live:
        from polybot.monitor import TelegramAlerter
        tg_alerter = TelegramAlerter(env_fallback_file=Path(".env.s3"))

    if reset:
        log.info("Reset requested: wiping trade log and reinitializing capital ledger at $%.2f starting equity", starting_equity_usd)
        ledger.clear_all_trades()
        capital_mgr.reset(starting_equity_usd=starting_equity_usd)
        dash_state.add_log("CONTROL", f"Reset complete: cleared historical trade log, starting equity set to ${starting_equity_usd:.2f} (PnL $0.00)")

    log.info(
        "%s ACTIVE | strategy=%s initial_stake=$%.2f reversal_stake=$%.2f latency=%dms paused=%s demo=%s",
        mode_label,
        config.strategy.strategy_name,
        config.strategy.initial_stake_usd,
        config.strategy.reversal_stake_usd,
        config.strategy.latency_ms,
        is_paused,
        demo,
    )

    if is_live:
        from polybot.execution.live import LiveExecutionEngine, create_clob_client
        clob_client = None
        try:
            clob_client = create_clob_client(config)
            log.info("Live Polymarket CLOB client initialized and authenticated")
        except Exception as e:
            log.error("Failed to initialize Live CLOB client: %s", e)
        engine = LiveExecutionEngine(config=config, clob_client=clob_client, ledger=ledger)
    else:
        clob_client = None
        engine = PaperExecutionEngine(config.strategy, ledger=ledger)
    client = PolymarketClient(config.feeds.gamma_rest_url, config.feeds.clob_rest_url)
    health = FeedHealthTracker(config.feeds.max_feed_staleness_sec, max_divergence_pct=config.feeds.max_divergence_pct)
    risk = RiskManager(config.risk)
    reset_ts = capital_mgr.ledger.get_latest_equity_reset_ts()
    risk_min_ts = _get_effective_risk_baseline_ts(capital_mgr, config.risk)
    recent_trades = ledger.get_recent_trades(limit=500)
    risk.hydrate_session_trades(recent_trades, min_ts=risk_min_ts)
    dash_state.session_baseline_ts = reset_ts
    dash_state.session_shutdown_active = risk.session_shutdown_active
    dash_state.session_shutdown_reason = risk.session_shutdown_reason

    hydrated_open_trades, last_live_settlement_ts = await _recover_open_trades_on_startup(
        ledger=ledger,
        engine=engine,
        capital_mgr=capital_mgr,
        risk=risk,
        client=client,
        is_live=is_live,
        demo=demo,
        cell_coord=cell_coord,
    )
    if is_live and hydrated_open_trades == [] and capital_mgr.is_sprint_active():
        _maybe_advance_live_sprint(
            is_live=True,
            capital_mgr=capital_mgr,
            ledger=ledger,
            risk=risk,
            dash_state=dash_state,
            net_pnl_usd=0.0,
            tg_alerter=tg_alerter,
            live_tg_label=live_tg_label,
            current_ts=time.time(),
        )
    risk.sync_open_exposure(engine.get_open_exposure())

    if is_live:
        if clob_client is not None:
            now_boot = time.time()
            settlement_settled_on_chain = (last_live_settlement_ts <= 0.0) or ((now_boot - last_live_settlement_ts) >= 90.0)
            if not hydrated_open_trades and settlement_settled_on_chain and not ledger.get_open_trades():
                live_wallet_bal = engine.get_wallet_balance(force_refresh=True)
                if cell_coord is not None:
                    cell_coord.ensure_initialized(
                        total_wallet_usd=(live_wallet_bal if live_wallet_bal > 0.0 else capital_mgr.state.total_equity),
                        default_paused=bool(getattr(config.live, "live_cell_default_paused", True)),
                        current_ts=now_boot,
                    )
                    if live_wallet_bal > 0.0:
                        cell_coord.sync_wallet_balance(live_wallet_bal, current_ts=now_boot)
                    tot_c, act_c, prot_c = cell_coord.get_totals_cents()
                    capital_mgr.state.total_equity_cents = tot_c
                    capital_mgr.state.active_capital_cents = act_c
                    capital_mgr.state.protected_capital_cents = prot_c
                    starting_equity_usd = round(tot_c / 100.0, 2)
                    log.info(
                        "[LIVE_CELLS_READY] Total=$%.2f across %d cells (viewer=%s)",
                        starting_equity_usd, len(cell_coord.get_all_cells()), viewer_cell_id,
                    )
                else:
                    capital_mgr.sync_live_wallet_balance(live_wallet_bal)
                    if dash_state.starting_equity_usd <= 0.0 and live_wallet_bal > 0.0:
                        dash_state.starting_equity_usd = live_wallet_bal
                    log.info("Live wallet balance linked to CapitalManager on startup: $%.2f", live_wallet_bal)
                    anchored_seed = _maybe_activate_equity_anchor(
                        is_live=True,
                        auto_anchor_target_usd=auto_anchor_target_usd,
                        capital_mgr=capital_mgr,
                        ledger=ledger,
                        risk=risk,
                        dash_state=dash_state,
                        tg_alerter=tg_alerter,
                        live_tg_label=live_tg_label,
                        current_ts=now_boot,
                    )
                    if anchored_seed is not None:
                        starting_equity_usd = anchored_seed
                    _maybe_init_live_sprint(
                        is_live=True,
                        capital_mgr=capital_mgr,
                        dash_state=dash_state,
                        tg_alerter=tg_alerter,
                        live_tg_label=live_tg_label,
                        current_ts=now_boot,
                    )
            else:
                if cell_coord is not None and not cell_coord.has_initialized_cells():
                    cell_coord.ensure_initialized(
                        total_wallet_usd=capital_mgr.state.total_equity,
                        default_paused=bool(getattr(config.live, "live_cell_default_paused", True)),
                        current_ts=now_boot,
                    )
                log.info(
                    "Startup live wallet sync deferred (open_trades=%d, since_settle=%.1fs) -> retaining CapitalManager Total=$%.2f",
                    len(hydrated_open_trades),
                    (now_boot - last_live_settlement_ts) if last_live_settlement_ts > 0 else 999.0,
                    capital_mgr.state.total_equity,
                )
        else:
            if cell_coord is not None and not cell_coord.has_initialized_cells():
                cell_coord.ensure_initialized(
                    total_wallet_usd=capital_mgr.state.total_equity,
                    default_paused=bool(getattr(config.live, "live_cell_default_paused", True)),
                    current_ts=time.time(),
                )
            log.warning("Live CLOB client unavailable on startup; retaining ledger balance $%.2f", capital_mgr.state.total_equity)
    initial_recovery = InitialRecoveryTracker(
        base_stake_usd=config.strategy.initial_stake_usd,
        recovery_multiplier=getattr(config.strategy, "initial_recovery_multiplier", 1.0),
        max_wins=getattr(config.strategy, "initial_recovery_max_wins", 2),
    )
    if not is_live:
        if cell_coord is not None and not cell_coord.has_initialized_cells():
            cell_coord.ensure_initialized(
                total_wallet_usd=capital_mgr.state.total_equity,
                default_paused=bool(is_paused),
                current_ts=time.time(),
            )
        initial_recovery.hydrate_trades(recent_trades, min_ts=reset_ts)
        apply_initial_loss_protection(
            config=config,
            risk=risk,
            initial_recovery=initial_recovery,
            dash_state=dash_state,
            now_ts=time.time(),
            is_hydration=True,
        )
    sizer = PositionSizer(config.risk, default_stake_usd=config.strategy.stake_usd)
    session_mgr = MarketSessionManager(
        window_duration_sec=300.0,
        waiting_period_sec=config.strategy.reversal_window_start_sec
    )

    # Check for Option B reserve activation upon bot startup/restart (Roadmap Phase 6)
    today = ist_today_str()
    activated, released_usd, _ = capital_mgr.check_and_activate_next_day_reserve(today)
    if activated:
        dash_state.add_log("RESERVE", f"Option B Reserve Release on startup: +${released_usd:.2f} active funds released for {today}")
        log.info("Option B Reserve Release on startup: +$%.2f into active capital", released_usd)

    # Initialize Capital Reconciler & run startup reconciliation (Roadmap Phase 7)
    reconciler = CapitalReconciler(capital_manager=capital_mgr, engine=engine)
    recon_report = reconciler.reconcile(trading_day=today)
    if not recon_report.is_valid:
        dash_state.add_log("RECON_ERR", f"Reconciliation discrepancy on startup: {recon_report.message}")
        log.error("Capital reconciliation discrepancy on startup: %s", recon_report.message)
    else:
        dash_state.add_log("RECON", f"Startup capital reconciliation verified: Total Equity=${capital_mgr.state.total_equity:.2f}")
        log.info("Startup capital reconciliation verified: Total Equity=$%.2f", capital_mgr.state.total_equity)

    # Populate enriched initial capital state in dashboard
    if cell_coord is not None:
        dash_cap = _sync_capital_mgr_with_cells(capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode)
        if float(dash_cap.get("current_initial_budget", 0.0) or 0.0) >= 1.0:
            dash_state.stake_usd = float(dash_cap["current_initial_budget"])
        is_paused = not cell_coord.any_cell_unpaused()
        if cell_coord.any_cell_unpaused():
            dash_state.set_bot_status("RUNNING")
        else:
            dash_state.set_bot_status("PAUSED")
    elif config.strategy.strategy_name == "edge" and sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
        init_b = capital_mgr.get_dynamic_edge_stake_usd()
        rev_b = 0.0
        dash_state.stake_usd = init_b
        dash_cap = capital_mgr.state.to_dict()
        dash_cap.update({
            "sizing_mode": sizing_mode,
            "risk_overlay": getattr(capital_mgr, "risk_overlay", "none"),
            "c10_status": capital_mgr.get_c10_status() if hasattr(capital_mgr, "get_c10_status") else {},
            "current_initial_budget": init_b,
            "current_reversal_budget": rev_b,
            "spendable_active_funds": capital_mgr.state.active_capital,
            "active_funds_reserved": 0.0,
            "protected_funds": capital_mgr.state.protected_capital,
            "unsettled_funds": 0.0,
        })
        dash_state.update_capital(dash_cap)
    else:
        if not is_live and config.strategy.strategy_name == "edge":
            init_b = float(config.strategy.stake_usd)
            rev_b = 0.0
        elif not is_live and sizing_mode == "fixed":
            init_b = initial_recovery.current_stake(available_capital_usd=capital_mgr.state.active_capital)
            rev_b = float(config.strategy.reversal_stake_usd)
        else:
            init_b, rev_b = capital_mgr.get_trade_budgets(today)
        dash_cap = capital_mgr.state.to_dict()
        dash_cap.update({
            "sizing_mode": sizing_mode,
            "risk_overlay": getattr(capital_mgr, "risk_overlay", "none"),
            "c10_status": capital_mgr.get_c10_status() if hasattr(capital_mgr, "get_c10_status") else {},
            "current_initial_budget": init_b,
            "current_reversal_budget": rev_b,
            "spendable_active_funds": capital_mgr.state.active_capital,
            "active_funds_reserved": 0.0,
            "protected_funds": capital_mgr.state.protected_capital,
            "unsettled_funds": 0.0,
        })
        dash_state.update_capital(dash_cap)

    dash_server = None
    if config.dashboard.enabled:
        auth_mgr = None
        if config.dashboard.auth_enabled:
            from polybot.dashboard.auth import AuthManager
            auth_mgr = AuthManager(
                username=config.dashboard.auth_username,
                password_hash=config.dashboard.auth_password_hash,
                pin_hash=config.dashboard.auth_pin_hash,
                session_secret=config.dashboard.auth_session_secret,
                enabled=True,
            )
        dash_server = DashboardServer(
            dash_state,
            ledger,
            capital_mgr=capital_mgr,
            reconciler=reconciler,
            auth_mgr=auth_mgr,
            host=config.dashboard.host,
            port=config.dashboard.port,
            cell_coord=cell_coord,
            viewer_cell_id=viewer_cell_id,
        )
        await dash_server.start()

    # STRICT PRODUCTION RULE: Live mode is strictly isolated to BTC!
    # Paper Mode follows MONITORED_ASSETS (defaults to BTC only to replicate live exactly)
    cfg_assets = getattr(config.strategy, "monitored_assets", None) or ["btc"]
    monitored_assets: List[str] = ["btc"] if is_live else [a.strip().lower() for a in cfg_assets if a.strip()]
    if not monitored_assets:
        monitored_assets = ["btc"]

    strategies: Dict[str, Any] = {}
    for a in monitored_assets:
        if config.strategy.strategy_name == "legacy":
            strategies[a] = LegacyStrategy(config.strategy)
        elif config.strategy.strategy_name == "reversal":
            strategies[a] = ReversalStrategy(config.strategy)
        else:
            strategies[a] = EdgeStrategy(config.strategy)
    strat = strategies["btc"]
    if is_live and isinstance(strat, EdgeStrategy) and hasattr(strat, "configure_entry_retries"):
        strat.configure_entry_retries(
            max_attempts=config.live.live_entry_max_attempts,
            retry_cooldown_sec=config.live.live_entry_retry_cooldown_sec,
        )
        log.info(
            "LIVE ENTRY RETRY CONFIG | max_attempts=%d cooldown=%.1fs pre_submit_drop=%.3f fak_slip_cap=%.2f%%",
            config.live.live_entry_max_attempts,
            config.live.live_entry_retry_cooldown_sec,
            config.live.live_pre_submit_adverse_drop,
            float(getattr(config.strategy, "max_slippage", 0.015) or 0.0) * 100.0,
        )
    elif not is_live and int(getattr(config.strategy, "entry_retry_max_attempts", 1) or 1) > 1:
        paper_max_att = int(config.strategy.entry_retry_max_attempts)
        paper_cd = float(getattr(config.strategy, "entry_retry_cooldown_sec", 2.0) or 2.0)
        for s_item in strategies.values():
            if isinstance(s_item, EdgeStrategy) and hasattr(s_item, "configure_entry_retries"):
                s_item.configure_entry_retries(
                    max_attempts=paper_max_att,
                    retry_cooldown_sec=paper_cd,
                )
        log.info(
            "PAPER LIVE-PARITY CONFIG | max_attempts=%d cooldown=%.1fs latency=%dms adverse_drop=%.3f post_latency_edge=%s",
            paper_max_att,
            paper_cd,
            int(getattr(config.strategy, "latency_ms", 400) or 0),
            float(getattr(config.strategy, "reject_adverse_price_drop", 0.0) or 0.0),
            bool(getattr(config.strategy, "enforce_post_latency_edge", True)),
        )

    from polybot.multi_market import MultiMarketOrchestrator
    from polybot.capital.cell import CellStatus, MarketCellManager
    if len(monitored_assets) == 1:
        init_cell_cents = (
            capital_mgr.state.active_capital_cents
            if capital_mgr.state.active_capital_cents > 0
            else int(round(starting_equity_usd * 100))
        )
    else:
        init_cell_cents = 1200
    multi_orch = MultiMarketOrchestrator(
        assets=monitored_assets,
        cell_manager=MarketCellManager(assets=monitored_assets, initial_cell_capital_cents=init_cell_cents),
    )
    if not is_live and len(monitored_assets) > 1:
        dash_state.update_multi_market(multi_orch.get_matrix_snapshot())
    else:
        dash_state.update_multi_market(None)

    rtds = None
    binance = None
    clob = CLOBOrderBookFeed(ws_url=config.feeds.clob_ws_url, rest_client=client)
    if is_live and hasattr(engine, "set_side_books"):
        engine.set_side_books(clob.side_books)

    if demo:
        log.info("DEMO MODE ENABLED: Simulating 5-minute market cycles and probability swings for live UI workstation testing.")
        dash_state.add_log("INFO", f"Demo simulation active across {len(monitored_assets)} markets: {', '.join(monitored_assets).upper()}")
        clob.track_multi_tokens({a: {"Up": f"demo-{a}-up", "Down": f"demo-{a}-down"} for a in monitored_assets})
    else:
        def handle_twap_tick(t: Dict[str, Any]) -> None:
            px = t.get("price")
            dash_state.chainlink_twap = px
            if px is not None and px > 0:
                health.record_twap_tick(float(px), int(t.get("timestamp_ms") or time.time() * 1000))

        rtds = RTDSFeed(
            ws_url=config.feeds.rtds_ws_url,
            ping_interval_sec=config.feeds.rtds_ping_interval_sec,
            on_tick=lambda t: health.record_tick("chainlink", t["price"], t["timestamp_ms"]),
            on_twap_tick=handle_twap_tick,
        )

        def handle_binance_multiplex_tick(t: Dict[str, Any]):
            asset = t.get("asset", "btc")
            if asset == "btc":
                health.record_tick("binance", t["price"], t["timestamp_ms"])
                qty = float(t.get("qty", 0.0) or 0.0)
                if qty > 0.0:
                    health.record_binance_flow(t["timestamp_ms"], qty, bool(t.get("is_buyer_maker", False)))
            multi_orch.on_tick(t)

        bin_symbols = [f"{a.lower()}usdt" for a in monitored_assets]
        binance = BinanceFeed(
            symbols=bin_symbols,
            on_tick=handle_binance_multiplex_tick,
        )
        await rtds.start()
        await binance.start()
        await clob.start()

    current_window_start: Optional[int] = None
    current_tokens: Optional[Dict[str, str]] = None
    discovered_markets: Dict[str, Dict[str, Any]] = {}
    discovered_tokens: Dict[str, Dict[str, str]] = {}
    btc_strike_rank: int = -1  # -1=none, 0=spot fallback, 1=near-TWAP, 2=exact t=0 TWAP, 3=official priceToBeat
    last_discovery_attempt_ts = 0.0
    open_trades_to_settle: List[Dict[str, Any]] = list(hydrated_open_trades)
    # is_paused already determined above from config/args/env
    last_rest_poll_ts = 0.0
    last_balance_poll_ts = 0.0
    last_budget_halt_ws: Optional[int] = None

    def handle_order_rejected(rej_order: Order, reason: str):
        rej_asset = rej_order.slug.split("-")[0].lower() if "-" in rej_order.slug else "btc"
        s = strategies.get(rej_asset, strat)
        unlatched = False
        cleared_pending = False
        if (
            is_live
            and isinstance(s, EdgeStrategy)
            and hasattr(engine, "is_retryable_live_entry_miss")
            and hasattr(s, "on_live_entry_retry_eligible")
            and engine.is_retryable_live_entry_miss(rej_order, reason)
        ):
            unlatched = s.on_live_entry_retry_eligible(
                reason=reason,
                current_ts=time.time(),
                cooldown_sec=config.live.live_entry_retry_cooldown_sec,
                has_open_or_partial=(rej_order.slug in engine.open_positions),
            )
            if unlatched:
                log.info(
                    "[LIVE_ENTRY_RETRY_ARMED] %s attempt=%d/%d (%s) -> cooldown=%.1fs",
                    rej_order.slug,
                    s._entry_attempts,
                    s._max_entry_attempts,
                    reason,
                    config.live.live_entry_retry_cooldown_sec,
                )
        elif (
            not is_live
            and isinstance(s, EdgeStrategy)
            and int(getattr(config.strategy, "entry_retry_max_attempts", 1) or 1) > 1
            and hasattr(engine, "is_retryable_entry_miss")
            and hasattr(s, "on_live_entry_retry_eligible")
            and engine.is_retryable_entry_miss(rej_order, reason)
        ):
            paper_cd = float(getattr(config.strategy, "entry_retry_cooldown_sec", 2.0) or 2.0)
            unlatched = s.on_live_entry_retry_eligible(
                reason=reason,
                current_ts=time.time(),
                cooldown_sec=paper_cd,
                has_open_or_partial=(rej_order.slug in engine.open_positions),
            )
            if unlatched:
                log.info(
                    "[PAPER_ENTRY_RETRY_ARMED] %s attempt=%d/%d (%s) -> cooldown=%.1fs",
                    rej_order.slug,
                    s._entry_attempts,
                    s._max_entry_attempts,
                    reason,
                    paper_cd,
                )
        elif hasattr(s, "on_order_rejected"):
            s.on_order_rejected(rej_order.signal_type, cooldown_sec=1.0, current_ts=time.time())
            unlatched = True
        elif hasattr(s, "clear_unfilled_position") and rej_order.action == "BUY":
            s.clear_unfilled_position()
            cleared_pending = True
        if not unlatched and not cleared_pending and hasattr(s, "clear_unfilled_position") and rej_order.action == "BUY":
            s.clear_unfilled_position()
            cleared_pending = True
        if not is_live:
            multi_orch.arbiter.release(rej_asset)
        if hasattr(risk, "record_trade_rejected"):
            risk.record_trade_rejected(rej_order.usd_amount)
        nonlocal open_trades_to_settle
        open_trades_to_settle = [
            it for it in open_trades_to_settle
            if it.get("order_id") != rej_order.order_id
        ]
        dash_state.add_log("REJECTED", f"{rej_order.signal_type} fill rejected: {reason}")
        state_msg = (
            "state unlatched"
            if unlatched
            else ("active_position cleared, latched for window" if cleared_pending else "strategy remains latched for window")
        )
        log.warning("[ORDER_REJECTED_CALLBACK] %s fill rejected (%s) - %s", rej_order.signal_type, reason, state_msg)

    engine.on_order_rejected = handle_order_rejected

    if is_paused:
        dash_state.add_log("CONTROL", f"{mode_label} initialized in PAUSED state (awaiting wallet funding)")
        log.info("%s initialized in PAUSED state (awaiting wallet funding)", mode_label)
    else:
        dash_state.add_log("INFO", f"Bot initialized with {config.strategy.strategy_name} strategy")

    last_snap_write_ts = 0.0
    last_withdraw_day_checked = ""
    try:
        while True:
            # Handle UI controls
            action = dash_state.pop_requested_action()
            if action == "PAUSE":
                is_paused = True
                if is_live:
                    _save_live_paused_state(live_control_path, True)
                if cell_coord is not None and viewer_cell_id:
                    cell_coord.set_cell_paused(viewer_cell_id, True, current_ts=time.time())
                dash_state.set_bot_status("PAUSED")
                dash_state.add_log("CONTROL", f"{mode_label} PAUSED via dashboard control")
                log.info("%s PAUSED via dashboard control", mode_label)
            elif action in ("RESUME", "START", "UNHALT", "RESET_SHUTDOWN"):
                is_paused = False
                if is_live:
                    _save_live_paused_state(live_control_path, False)
                if cell_coord is not None and viewer_cell_id:
                    cell_coord.set_cell_paused(viewer_cell_id, False, current_ts=time.time())
                if capital_mgr:
                    capital_mgr.reset_daily_shutdown()
                risk.clear_timed_cooldown()
                dash_state.cooldown_until_ts = None
                dash_state.cooldown_reason = ""
                dash_state.set_bot_status("RUNNING")
                dash_state.add_log("CONTROL", f"{mode_label} RESUMED & UNHALTED via dashboard control")
                log.info("%s RESUMED & UNHALTED via dashboard control", mode_label)
            elif action == "STOP":
                dash_state.set_bot_status("STOPPED")
                dash_state.add_log("CONTROL", f"{mode_label} STOPPED via dashboard control")
                log.info("%s STOPPED via dashboard control", mode_label)
                break

            if risk.is_kill_switch_active():
                dash_state.set_bot_status("STOPPED")
                log.warning("Kill switch file '%s' detected! Halting paper trading.", config.risk.kill_switch_file)
                break

            now = time.time()

            # Dynamic live wallet balance synchronization (non-blocking thread polling every 3s when flat + outside Polygon CTF lag)
            if is_live and hasattr(engine, "get_wallet_balance") and getattr(engine, "clob_client", None) is not None and (now - last_balance_poll_ts >= 3.0):
                last_balance_poll_ts = now
                open_exp = engine.get_open_exposure()
                settlement_cooldown_ok = (last_live_settlement_ts <= 0.0) or ((now - last_live_settlement_ts) >= 90.0)
                if open_exp <= 0.0 and not open_trades_to_settle and settlement_cooldown_ok and not ledger.get_open_trades():
                    try:
                        current_bal = await asyncio.wait_for(
                            asyncio.to_thread(engine.get_wallet_balance, True),
                            timeout=2.0,
                        )
                    except Exception:
                        current_bal = float(getattr(engine, "_cached_balance", 0.0) or 0.0)
                    if current_bal > 0.0 and abs(current_bal - capital_mgr.state.total_equity) >= 0.009:
                        old_tot = capital_mgr.state.total_equity
                        if cell_coord is not None:
                            changed = cell_coord.sync_wallet_balance(current_bal, current_ts=now)
                            if changed:
                                dash_cap = _sync_capital_mgr_with_cells(
                                    capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                                )
                                init_b = dash_cap["current_initial_budget"]
                                if float(init_b) >= 1.0:
                                    dash_state.stake_usd = float(init_b)
                                dash_state.add_log(
                                    "BALANCE",
                                    f"Live cell wallet sync: Total ${old_tot:.2f} -> ${current_bal:.2f}",
                                )
                                log.info("[LIVE_CELLS_BALANCE_SYNC] Total $%.2f -> $%.2f", old_tot, current_bal)
                        else:
                            capital_mgr.sync_live_wallet_balance(current_bal, auto_rebalance=True)
                            if dash_state.starting_equity_usd <= 0.0 and old_tot <= 0.0 and current_bal > 0.0:
                                dash_state.starting_equity_usd = current_bal
                            anchored_seed = _maybe_activate_equity_anchor(
                                is_live=True,
                                auto_anchor_target_usd=auto_anchor_target_usd,
                                capital_mgr=capital_mgr,
                                ledger=ledger,
                                risk=risk,
                                dash_state=dash_state,
                                tg_alerter=tg_alerter,
                                live_tg_label=live_tg_label,
                                current_ts=now,
                            )
                            if anchored_seed is not None:
                                starting_equity_usd = anchored_seed
                            _maybe_init_live_sprint(
                                is_live=True,
                                capital_mgr=capital_mgr,
                                dash_state=dash_state,
                                tg_alerter=tg_alerter,
                                live_tg_label=live_tg_label,
                                current_ts=now,
                            )
                            dash_cap = _build_capital_dash_payload(
                                capital_mgr,
                                engine,
                                strat,
                                sizing_mode,
                                ist_today_str(),
                                fallback_stake_usd=float(config.strategy.stake_usd),
                                current_ts=now,
                            )
                            init_b = dash_cap["current_initial_budget"]
                            rev_b = dash_cap["current_reversal_budget"]
                            if sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and float(init_b) >= 1.0:
                                dash_state.stake_usd = float(init_b)
                            dash_state.update_capital(dash_cap)
                            dash_state.add_log("BALANCE", f"Live wallet rebalanced: Total ${old_tot:.2f} -> ${current_bal:.2f} (Active: ${capital_mgr.state.active_capital:.2f}, Prot: ${capital_mgr.state.protected_capital:.2f}, Init: ${init_b}, Rev: ${rev_b})")
                            log.info("[LIVE_BALANCE_SYNC] Wallet rebalanced: Total $%.2f -> $%.2f (Active: $%.2f, Prot: $%.2f, Init: $%s, Rev: $%s)", old_tot, current_bal, capital_mgr.state.active_capital, capital_mgr.state.protected_capital, init_b, rev_b)

            time_state = session_mgr.sync(now)
            window_start = int(time_state.window_start_ts)
            current_window_idx = window_start // 300
            current_slug = f"btc-updown-5m-{window_start}"

            # Window rollover
            if current_window_start != window_start:
                current_window_start = window_start
                current_tokens = None
                discovered_markets.clear()
                discovered_tokens.clear()
                btc_strike_rank = -1
                for a in monitored_assets:
                    multi_orch.trackers[a].strike_k = None
                    if a == "btc":
                        cur_k, btc_strike_rank, _ = resolve_btc_strike_k(
                            window_start, None, rtds, health, None, -1, now_ts=now
                        )
                    else:
                        cur_k = multi_orch.trackers[a].spot_p
                    if cur_k and cur_k > 0:
                        multi_orch.trackers[a].strike_k = cur_k
                    strategies[a].reset_window(window_start, cur_k)

            # Market discovery (demo or live)
            if demo:
                if not discovered_tokens:
                    for a in monitored_assets:
                        discovered_tokens[a] = {"Up": f"demo-{a}-up", "Down": f"demo-{a}-down"}
                        multi_orch.trackers[a].update_market_info({
                            "slug": f"{a}-updown-5m-{window_start}",
                            "tokens": discovered_tokens[a],
                        })
                        base_k = 68500.0 if a == "btc" else (multi_orch.trackers[a].strike_k or 100.0)
                        strategies[a].reset_window(window_start, base_k)
                        dash_state.add_log("INFO", f"[{a.upper()}] Demo rollover into window {window_start}")
                    current_tokens = discovered_tokens.get("btc")
                    clob.track_multi_tokens(discovered_tokens)
                    log.info("Demo rollover window %d for assets: %s", window_start, list(discovered_tokens.keys()))
            else:
                if is_live:
                    # STRICT LIVE TRADING: Only discover BTC
                    if not current_tokens and (now - last_discovery_attempt_ts > 2.0):
                        last_discovery_attempt_ts = now
                        try:
                            m_info = await asyncio.wait_for(
                                asyncio.to_thread(client.get_market, window_start, asset="btc"),
                                timeout=2.0
                            )
                        except Exception as exc:
                            m_info = None
                            log.debug("Market discovery timed out for %s: %s", current_slug, exc)

                        if m_info and m_info.get("tokens"):
                            current_tokens = m_info["tokens"]
                            discovered_tokens["btc"] = current_tokens
                            discovered_markets["btc"] = m_info
                            clob.track_tokens(current_tokens)
                            K_val, btc_strike_rank, k_src = resolve_btc_strike_k(
                                window_start, m_info, rtds, health, strat.strike_price_K, btc_strike_rank, now_ts=now
                            )
                            strat.reset_window(window_start, K_val)
                            dash_state.add_log("INFO", f"Discovered market {current_slug} tokens (K=${K_val:.2f} [{k_src}])" if K_val else f"Discovered market {current_slug} tokens")
                            log.info("Market %d discovered: strike K=%s (%s), tokens=%s", window_start, f"${K_val:.2f}" if K_val else "pending", k_src, current_tokens)
                            try:
                                await asyncio.wait_for(asyncio.to_thread(clob.poll_rest_fallback), timeout=2.0)
                            except Exception:
                                pass
                        else:
                            dash_state.add_log("WARN", f"Market lookup pending for {current_slug} (retrying in 2s)")
                else:
                    # PAPER MODE: Multi-Market Discovery across all monitored assets
                    missing_assets = [a for a in monitored_assets if a not in discovered_markets]
                    if missing_assets and (now - last_discovery_attempt_ts > 2.0):
                        last_discovery_attempt_ts = now
                        try:
                            m_dict = await asyncio.wait_for(
                                asyncio.to_thread(client.get_multi_markets, window_start, missing_assets),
                                timeout=3.0
                            )
                        except Exception as exc:
                            m_dict = {}
                            log.debug("Multi-market discovery timeout for %s: %s", missing_assets, exc)

                        if m_dict:
                            updated_any = False
                            for a, m_info in m_dict.items():
                                if m_info and m_info.get("tokens"):
                                    discovered_markets[a] = m_info
                                    discovered_tokens[a] = m_info["tokens"]
                                    multi_orch.trackers[a].update_market_info(m_info)
                                    if a == "btc":
                                        cur_spot, btc_strike_rank, k_src = resolve_btc_strike_k(
                                            window_start,
                                            m_info,
                                            rtds,
                                            health,
                                            multi_orch.trackers[a].strike_k,
                                            btc_strike_rank,
                                            now_ts=now,
                                        )
                                        if cur_spot and cur_spot > 0:
                                            multi_orch.trackers[a].strike_k = cur_spot
                                    else:
                                        k_src = "spot"
                                        cur_spot = multi_orch.trackers[a].spot_p
                                        if cur_spot and cur_spot > 0 and multi_orch.trackers[a].strike_k is None:
                                            multi_orch.trackers[a].strike_k = cur_spot
                                    strategies[a].reset_window(window_start, multi_orch.trackers[a].strike_k)
                                    dash_state.add_log("INFO", f"[{a.upper()}] Discovered market {m_info['slug']} tokens (K=${multi_orch.trackers[a].strike_k:.2f} [{k_src}])" if multi_orch.trackers[a].strike_k else f"[{a.upper()}] Discovered market {m_info['slug']} tokens")
                                    log.info("[%s] Market %d discovered: strike K=%s (%s), tokens=%s",
                                             a.upper(), window_start,
                                             f"${multi_orch.trackers[a].strike_k:.2f}" if multi_orch.trackers[a].strike_k else "pending",
                                             k_src,
                                             m_info["tokens"])
                                    updated_any = True

                            if updated_any:
                                current_tokens = discovered_tokens.get("btc")
                                clob.track_multi_tokens(discovered_tokens)
                                try:
                                    await asyncio.wait_for(asyncio.to_thread(clob.poll_rest_fallback), timeout=2.0)
                                except Exception:
                                    pass

            # In Demo mode, simulate price & probability curves
            if demo:
                elapsed = time_state.elapsed_sec
                base_k = 68500.0
                if elapsed < 180:
                    # 0-179s: WAITING phase, balanced market ~0.50
                    up_p = 0.51 + 0.03 * math.sin(elapsed / 15.0)
                    down_p = 1.0 - up_p
                    cur_btc = base_k + 12.0 * math.sin(elapsed / 10.0)
                elif 180 <= elapsed < 215:
                    # 180-214s: TRADING phase - Up surges into 89-92% trigger zone
                    up_p = 0.905
                    down_p = 0.095
                    cur_btc = base_k + 75.0
                elif 215 <= elapsed < 275:
                    # 215-274s: Sharp reversal! Down surges into 85-90% trigger zone
                    up_p = 0.125
                    down_p = 0.875
                    cur_btc = base_k - 55.0
                else:
                    # 275-299s: Down strengthens to 95%
                    up_p = 0.050
                    down_p = 0.950
                    cur_btc = base_k - 85.0

                health.record_tick("chainlink", cur_btc, int(now * 1000))
                health.record_tick("binance", cur_btc, int(now * 1000))
                health.record_twap_tick(cur_btc, int(now * 1000))
                dash_state.chainlink_twap = cur_btc

                for a in monitored_assets:
                    tr = multi_orch.trackers[a]
                    up_p_a = tr.up_prob / 100.0
                    down_p_a = tr.down_prob / 100.0
                    u_tid = discovered_tokens.get(a, {}).get("Up", f"demo-{a}-up")
                    d_tid = discovered_tokens.get(a, {}).get("Down", f"demo-{a}-down")
                    if u_tid in clob.books:
                        clob.books[u_tid].apply_snapshot(
                            [{"price": round(up_p_a - 0.01, 3), "size": 500}],
                            [{"price": round(up_p_a, 3), "size": 500}]
                        )
                    if d_tid in clob.books:
                        clob.books[d_tid].apply_snapshot(
                            [{"price": round(down_p_a - 0.01, 3), "size": 500}],
                            [{"price": round(down_p_a, 3), "size": 500}]
                        )

                # Update 6-Market Matrix Tracker in Demo Mode
                multi_orch.trackers["btc"].strike_k = base_k
                multi_orch.trackers["btc"].update_spot_price(cur_btc)
                multi_orch.trackers["btc"].update_probabilities(up_p * 100.0, down_p * 100.0)

                # ETH (5m)
                multi_orch.trackers["eth"].strike_k = 2860.50
                eth_spot = 2860.50 + 12.0 * math.sin((elapsed + 20) / 14.0)
                eth_up = 52.0 + 38.0 * math.sin((elapsed + 15) / 22.0)
                multi_orch.trackers["eth"].update_spot_price(eth_spot)
                multi_orch.trackers["eth"].update_probabilities(max(5.0, min(95.0, eth_up)), 100.0 - max(5.0, min(95.0, eth_up)))

                # SOL (5m)
                multi_orch.trackers["sol"].strike_k = 194.80
                sol_spot = 194.80 + 2.5 * math.sin((elapsed + 50) / 16.0)
                sol_up = 48.0 + 30.0 * math.sin((elapsed + 60) / 25.0)
                multi_orch.trackers["sol"].update_spot_price(sol_spot)
                multi_orch.trackers["sol"].update_probabilities(max(5.0, min(95.0, sol_up)), 100.0 - max(5.0, min(95.0, sol_up)))

                # DOGE (5m)
                multi_orch.trackers["doge"].strike_k = 0.19820
                doge_spot = 0.19820 + 0.002 * math.sin(elapsed / 18.0)
                doge_up = 51.0 + 20.0 * math.sin(elapsed / 30.0)
                multi_orch.trackers["doge"].update_spot_price(doge_spot)
                multi_orch.trackers["doge"].update_probabilities(max(5.0, min(95.0, doge_up)), 100.0 - max(5.0, min(95.0, doge_up)))

                # XRP (5m)
                multi_orch.trackers["xrp"].strike_k = 0.58240
                xrp_spot = 0.58240 + 0.007 * math.sin((elapsed + 45) / 16.0)
                xrp_up = 49.0 + 25.0 * math.sin((elapsed + 10) / 20.0)
                multi_orch.trackers["xrp"].update_spot_price(xrp_spot)
                multi_orch.trackers["xrp"].update_probabilities(max(5.0, min(95.0, xrp_up)), 100.0 - max(5.0, min(95.0, xrp_up)))

                # BNB (5m)
                multi_orch.trackers["bnb"].strike_k = 618.40
                bnb_spot = 618.40 + 3.5 * math.sin((elapsed + 80) / 15.0)
                bnb_up = 50.0 + 15.0 * math.sin((elapsed + 35) / 28.0)
                multi_orch.trackers["bnb"].update_spot_price(bnb_spot)
                multi_orch.trackers["bnb"].update_probabilities(max(5.0, min(95.0, bnb_up)), 100.0 - max(5.0, min(95.0, bnb_up)))

            # Process pending latency fills (passing side_books mapping)
            new_fills = engine.process_pending_orders(now, clob.side_books)
            for f in new_fills:
                dash_state.add_log(
                    "BUY" if f.action == "BUY" else "SELL",
                    f"Paper fill: {f.signal_type} {f.side} {f.shares:.2f}sh @ ${f.price:.3f} (${f.cost_usd:.2f})"
                )
                if f.action == "BUY":
                    dash_cap = _build_capital_dash_payload(
                        capital_mgr,
                        engine,
                        strat,
                        sizing_mode,
                        ist_today_str(),
                        fallback_stake_usd=float(config.strategy.stake_usd),
                        current_ts=now,
                    )
                    dash_state.update_capital(dash_cap)
                elif f.action == "SELL":
                    open_trades_to_settle = [it for it in open_trades_to_settle if it.get("slug") != f.slug]
                    closed_pos = next((p for p in reversed(engine.settled_positions) if p.order_id == f.linked_order_id or p.slug == f.slug), None)
                    if closed_pos:
                        if not is_live:
                            sell_asset = f.slug.split("-")[0].lower() if "-" in f.slug else "btc"
                            multi_orch.cell_manager.get_cell(sell_asset).record_trade_result(
                                closed_pos.realized_pnl_usd,
                                is_reversal=closed_pos.signal_type.startswith("REVERSAL"),
                            )
                            multi_orch.arbiter.release(sell_asset)
                        risk.record_trade_settled(closed_pos.realized_pnl_usd, closed_pos.total_cost_usd, current_window_idx, current_ts=now)
                        if isinstance(strat, EdgeStrategy):
                            strat.record_settled_trade(
                                won=closed_pos.realized_pnl_usd > 0.0,
                                avg_entry_price=closed_pos.avg_entry_price,
                                fee_usd=closed_pos.total_fees_usd,
                                shares=closed_pos.shares,
                            )
                        settle_id = f"settle-early-{f.slug}-{closed_pos.order_id}"
                        try:
                            capital_mgr.process_settlement(
                                settlement_id=settle_id,
                                net_pnl_usd=closed_pos.realized_pnl_usd,
                                fee_usd=closed_pos.total_fees_usd,
                                trading_day=ist_today_str(),
                                signal_type=closed_pos.signal_type,
                            )
                            log.info("[EARLY_EXIT_SETTLED] %s net_pnl=$%+.2f payout=$%.2f",
                                     settle_id, closed_pos.realized_pnl_usd, closed_pos.payout_usd)
                        except Exception as e:
                            log.error("Failed to process early exit settlement for %s: %s", settle_id, e)

                        dash_cap = _build_capital_dash_payload(
                            capital_mgr,
                            engine,
                            strat,
                            sizing_mode,
                            ist_today_str(),
                            fallback_stake_usd=float(config.strategy.stake_usd),
                            current_ts=now,
                        )
                        if isinstance(strat, EdgeStrategy) and sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and float(dash_cap["current_initial_budget"]) >= 1.0:
                            dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                        dash_state.update_capital(dash_cap)
                        dash_state.add_log(
                            "SETTLED",
                            f"Early exit {f.slug}: {closed_pos.side} | PnL=${closed_pos.realized_pnl_usd:+.2f} | "
                            f"Active=${capital_mgr.state.active_capital:.2f} Vault=${capital_mgr.state.protected_capital:.2f}"
                        )

            # Update dashboard market clock & state
            dash_state.update_clock(
                slug=current_slug,
                window_start=window_start,
                window_end=int(time_state.window_end_ts),
                elapsed_sec=time_state.elapsed_sec,
                remaining_sec=time_state.remaining_sec,
                phase=time_state.phase.value,
                is_trading_allowed=time_state.is_trading_allowed,
            )

            # Extract book state using effective best ask/bid (including prediction market complement)
            if not is_live:
                for a in monitored_assets:
                    up_a = clob.get_effective_ask("Up", asset=a)
                    down_a = clob.get_effective_ask("Down", asset=a)
                    up_b_a = clob.get_effective_bid("Up", asset=a)
                    down_b_a = clob.get_effective_bid("Down", asset=a)
                    if not demo and up_a is not None and down_a is not None:
                        multi_orch.trackers[a].update_book(up_a, down_a, up_b_a, down_b_a)
                        multi_orch.trackers[a].update_probabilities(up_a * 100.0, down_a * 100.0)

            up_ask = clob.get_effective_ask("Up", asset="btc") or clob.get_effective_ask("Up")
            down_ask = clob.get_effective_ask("Down", asset="btc") or clob.get_effective_ask("Down")
            up_bid = clob.get_effective_bid("Up", asset="btc") or clob.get_effective_bid("Up")
            down_bid = clob.get_effective_bid("Down", asset="btc") or clob.get_effective_bid("Down")

            # Check if order books are empty or stale (>1.5s since last tick); if so, poll REST fallback
            if not demo and clob._subscribed_tokens:
                newest_update_ts = max(
                    (b.last_update_ts for b in clob.books.values() if b.last_update_ts > 0),
                    default=0.0
                )
                book_is_stale = (now - newest_update_ts > 1.5)
                books_missing = (up_ask is None or down_ask is None)

                if (books_missing or book_is_stale) and (now - last_rest_poll_ts > 1.5):
                    last_rest_poll_ts = now
                    try:
                        await asyncio.wait_for(asyncio.to_thread(clob.poll_rest_fallback), timeout=1.5)
                        up_ask = clob.get_effective_ask("Up", asset="btc") or clob.get_effective_ask("Up")
                        down_ask = clob.get_effective_ask("Down", asset="btc") or clob.get_effective_ask("Down")
                        up_bid = clob.get_effective_bid("Up", asset="btc") or clob.get_effective_bid("Up")
                        down_bid = clob.get_effective_bid("Down", asset="btc") or clob.get_effective_bid("Down")
                    except Exception:
                        pass

            dash_state.update_probabilities(
                up_prob=up_ask,
                down_prob=down_ask,
                up_bid=up_bid,
                down_bid=down_bid,
                latency_ms=config.strategy.latency_ms,
            )
            if not is_live and len(monitored_assets) > 1:
                dash_state.update_multi_market(multi_orch.get_matrix_snapshot())

            # Check trigger range status for UI display
            dash_state.chainlink_spot = health.chainlink.last_price
            dash_state.binance_spot = health.binance.last_price
            if isinstance(strat, ReversalStrategy):
                initial_met = (
                    (up_ask is not None and config.strategy.initial_prob_min <= up_ask <= config.strategy.initial_prob_max) or
                    (down_ask is not None and config.strategy.initial_prob_min <= down_ask <= config.strategy.initial_prob_max)
                )
                reversal_met = False
                if strat.initial_order_placed and strat.initial_side:
                    opp_prob = down_ask if strat.initial_side == "Up" else up_ask
                    if opp_prob is not None:
                        reversal_met = config.strategy.reversal_prob_min <= opp_prob <= config.strategy.reversal_prob_max

                dash_state.update_strategy_state(
                    initial_met=initial_met,
                    reversal_met=reversal_met,
                    initial_triggered=strat.initial_order_placed,
                    reversal_triggered=strat.reversal_order_placed,
                    initial_side=strat.initial_side,
                )
            elif isinstance(strat, EdgeStrategy):
                if not demo:
                    upd_k, new_rank, k_src = resolve_btc_strike_k(
                        window_start,
                        discovered_markets.get("btc"),
                        rtds,
                        health,
                        strat.strike_price_K,
                        btc_strike_rank,
                        now_ts=now,
                    )
                    if upd_k and new_rank > btc_strike_rank:
                        old_k = strat.strike_price_K
                        strat.strike_price_K = upd_k
                        multi_orch.trackers["btc"].strike_k = upd_k
                        btc_strike_rank = new_rank
                        if old_k and abs(old_k - upd_k) >= 0.01:
                            log.info("Window %d BTC strike K upgraded [%s]: $%.2f -> $%.2f", window_start, k_src, old_k, upd_k)
                        elif old_k is None:
                            log.info("Window %d BTC strike K set [%s]: $%.2f", window_start, k_src, upd_k)
                elif strat.strike_price_K is None and health.chainlink.last_price:
                    strat.strike_price_K = health.chainlink.last_price
                edge_spot = health.chainlink.last_price or multi_orch.trackers["btc"].spot_p or 0.0
                btc_books = clob.get_asset_side_books("btc") or clob.side_books
                if sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                    cur_edge_b = capital_mgr.get_dynamic_edge_stake_usd(
                        vol_regime=strat.get_vol_regime(),
                        current_ts=now,
                        er_120s=strat.get_kaufman_er_120s(now),
                        vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                        model_prob=getattr(strat, "last_model_prob", 0.94),
                    )
                    max_cap = float(config.live.micro_stake_cap_usd or 25.0) if is_live else float(capital_mgr.vault_max_stake_usd)
                    if is_live and hasattr(capital_mgr, "is_sprint_active") and capital_mgr.is_sprint_active():
                        max_cap = max(max_cap, float(getattr(capital_mgr, "sprint_max_stake_usd", 20.50)))
                    strat.set_dynamic_budgets(cur_edge_b, 0.0, max_cap_usd=max_cap)
                    if cur_edge_b >= 1.0:
                        dash_state.stake_usd = cur_edge_b
                telem = strat.snapshot_telemetry(
                    edge_spot,
                    now,
                    btc_books,
                    health=health,
                    official_twap=dash_state.chainlink_twap,
                )
                dash_state.edge_telemetry = telem
                qual_side = next((sd for sd, info in telem.get("sides", {}).items() if info.get("qualified")), None)
                dash_state.update_strategy_state(
                    initial_met=qual_side is not None,
                    reversal_met=False,
                    initial_triggered=strat.has_traded,
                    reversal_triggered=False,
                    initial_side=(strat.active_position.side if strat.active_position else qual_side),
                )

            if cell_coord is not None:
                if is_live and now - last_snap_write_ts >= 0.5 and snapshot_path is not None:
                    last_snap_write_ts = now
                    try:
                        _atomic_write_json(snapshot_path, _build_public_market_snapshot(dash_state, now))
                    except Exception:
                        pass
                last_withdraw_day_checked, last_live_settlement_ts = await _maybe_run_daily_auto_withdraw(
                    config=config,
                    cell_coord=cell_coord,
                    capital_mgr=capital_mgr,
                    engine=engine,
                    clob_client=clob_client if is_live else None,
                    ledger=ledger,
                    open_trades_to_settle=open_trades_to_settle,
                    dash_state=dash_state,
                    tg_alerter=tg_alerter,
                    viewer_cell_id=viewer_cell_id,
                    exec_mode=exec_mode,
                    now=now,
                    last_live_settlement_ts=last_live_settlement_ts,
                    last_withdraw_day_checked=last_withdraw_day_checked,
                )
                dash_state.set_bot_status("RUNNING" if cell_coord.any_cell_unpaused() else "PAUSED")
                _sync_capital_mgr_with_cells(capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode)

            # Check for trade signal if at least one live/paper cell is active (or non-cell mode is unpaused)
            effective_running = (
                cell_coord.any_cell_unpaused()
                if cell_coord is not None
                else (not is_paused)
            )
            if effective_running:
                risk._check_day_rollover(now)
                dash_state.session_shutdown_active = risk.session_shutdown_active
                dash_state.session_shutdown_reason = risk.session_shutdown_reason
                dash_state.cooldown_until_ts = risk.cooldown_until_ts
                dash_state.cooldown_reason = risk.cooldown_reason
                today = ist_today_str()
                # Check Option B Reserve Release for new trading day (Roadmap Phase 6)
                activated, released_usd, _ = capital_mgr.check_and_activate_next_day_reserve(today)
                if activated and cell_coord is None:
                    dash_state.add_log("RESERVE", f"Option B Reserve Release: +${released_usd:.2f} active funds released for {today}")
                    dash_state.update_capital(capital_mgr.state.to_dict())
                    log.info("Option B Reserve Release executed for %s: +$%.2f into active capital", today, released_usd)

                if is_live:
                    # STRICT LIVE TRADING: ONLY BTC!
                    cur_price = health.chainlink.last_price or 0.0
                    skip_live_tick = False
                    if isinstance(strat, EdgeStrategy):
                        if cell_coord is not None:
                            comb_b, _ = cell_coord.compute_combined_entry(
                                er_120s=strat.get_kaufman_er_120s(now),
                                vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                                model_prob=getattr(strat, "last_model_prob", 0.94),
                                entry_price=0.91,
                                current_ts=now,
                            )
                            if comb_b < 1.0:
                                skip_live_tick = not bool(strat.has_traded and strat.active_position)
                            else:
                                strat.set_dynamic_budgets(comb_b, 0.0, max_cap_usd=75.0)
                                viewer_next = cell_coord.get_cell_next_stake_usd(
                                    viewer_cell_id or "bot6_ratchet33",
                                    er_120s=strat.get_kaufman_er_120s(now),
                                    vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                                    model_prob=getattr(strat, "last_model_prob", 0.94),
                                    entry_price=0.91,
                                )
                                dash_state.stake_usd = viewer_next if viewer_next >= 1.0 else comb_b
                        elif sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                            live_edge_b = capital_mgr.get_dynamic_edge_stake_usd(
                                vol_regime=strat.get_vol_regime(),
                                current_ts=now,
                                er_120s=strat.get_kaufman_er_120s(now),
                                vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                                model_prob=getattr(strat, "last_model_prob", 0.94),
                            )
                            if live_edge_b < 1.0 or capital_mgr.state.active_capital < 1.0:
                                skip_live_tick = not bool(strat.has_traded and strat.active_position)
                            else:
                                live_cap = float(config.live.micro_stake_cap_usd or 25.0)
                                if hasattr(capital_mgr, "is_sprint_active") and capital_mgr.is_sprint_active():
                                    live_cap = max(live_cap, float(getattr(capital_mgr, "sprint_max_stake_usd", 20.50)))
                                strat.set_dynamic_budgets(live_edge_b, 0.0, max_cap_usd=live_cap)
                                dash_state.stake_usd = live_edge_b
                        else:
                            strat.set_dynamic_budgets(float(config.strategy.stake_usd), 0.0)
                    elif isinstance(strat, ReversalStrategy):
                        if sizing_mode == "fixed":
                            strat.set_dynamic_budgets(float(config.strategy.initial_stake_usd), float(config.strategy.reversal_stake_usd))
                        else:
                            init_b, rev_b = budget_calc.get_budgets(capital_mgr.state.active_capital)
                            open_exp = engine.get_open_exposure()
                            if strat.initial_order_placed or open_exp > 0:
                                exec_rev = budget_calc.get_executable_reversal_budget(
                                    capital_mgr.state.active_capital,
                                    open_exposure_usd=open_exp,
                                )
                                if exec_rev >= budget_calc.min_order_usd:
                                    rev_b = exec_rev
                            strat.set_dynamic_budgets(init_b, rev_b)

                    sig = None if skip_live_tick else strat.on_tick(cur_price, now, clob.side_books, health)
                    planned_cell_allocs: Dict[str, int] = {}
                    if sig and sig.action == "BUY" and isinstance(strat, EdgeStrategy):
                        if cell_coord is not None:
                            comb_b, planned_cell_allocs = cell_coord.compute_combined_entry(
                                er_120s=strat.get_kaufman_er_120s(now),
                                vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                                model_prob=sig.model_prob,
                                entry_price=sig.price,
                                current_ts=now,
                            )
                            if comb_b < 1.0 or not planned_cell_allocs:
                                sig = None
                            else:
                                sig.cost_usd = comb_b
                                sig.shares = round(comb_b / max(0.01, sig.price), 4)
                        elif sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                            if capital_mgr.get_dynamic_edge_stake_usd(
                                vol_regime=strat.get_vol_regime(),
                                current_ts=now,
                                er_120s=strat.get_kaufman_er_120s(now),
                                vol_ratio=strat.ewma_vol.get_vol_spike_ratio(),
                                model_prob=sig.model_prob,
                            ) < 1.0:
                                sig = None
                    if sig:
                        if sig.action == "SELL":
                            tok_id = current_tokens.get(sig.side) if current_tokens else None
                            order = Order(
                                order_id=f"live-{int(now * 1000)}",
                                slug=sig.slug,
                                side=sig.side,
                                action=sig.action,
                                order_type=sig.order_type,
                                price=sig.price,
                                usd_amount=sig.cost_usd,
                                shares=sig.shares,
                                created_at_ts=now,
                                latency_ms=config.strategy.latency_ms,
                                signal_type=sig.signal_type,
                                linked_order_id=sig.linked_order_id,
                                trigger_prob=sig.trigger_prob,
                                counterpart_prob=sig.counterpart_prob,
                                data_receipt_ts=sig.data_receipt_ts,
                                token_id=tok_id,
                                model_prob=sig.model_prob,
                                min_edge=float(getattr(config.strategy, "min_edge", 0.0) or 0.0),
                            )
                            submitted_sell = engine.submit_order(order)
                            if submitted_sell.status != "REJECTED":
                                dash_state.add_log(
                                    "EARLY_EXIT",
                                    f"Early exit sell placed: {submitted_sell.order_id} ({sig.side} {submitted_sell.shares:.2f} shs @ ${submitted_sell.price:.3f})"
                                )
                                open_trades_to_settle = [it for it in open_trades_to_settle if it.get("slug") != sig.slug]
                                closed_pos = next(
                                    (p for p in reversed(engine.settled_positions) if p.order_id == sig.linked_order_id or p.slug == sig.slug),
                                    None,
                                )
                                if closed_pos:
                                    risk.record_trade_settled(closed_pos.realized_pnl_usd, closed_pos.total_cost_usd, current_window_idx, current_ts=now)
                                    if isinstance(strat, EdgeStrategy):
                                        strat.record_settled_trade(
                                            won=closed_pos.realized_pnl_usd > 0.0,
                                            avg_entry_price=closed_pos.avg_entry_price,
                                            fee_usd=closed_pos.total_fees_usd,
                                            shares=closed_pos.shares,
                                        )
                                    if cell_coord is not None:
                                        cell_events = cell_coord.settle_order(
                                            order_id=closed_pos.order_id,
                                            slug=sig.slug,
                                            winner="EXIT_EARLY",
                                            total_payout_usd=float(closed_pos.payout_usd),
                                            total_pnl_usd=float(closed_pos.realized_pnl_usd),
                                            total_fee_usd=float(closed_pos.total_fees_usd),
                                            current_ts=now,
                                        )
                                        last_live_settlement_ts = now
                                        dash_cap = _sync_capital_mgr_with_cells(
                                            capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                                        )
                                        if float(dash_cap.get("current_initial_budget", 0.0) or 0.0) >= 1.0:
                                            dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                                        dash_state.add_log(
                                            "SETTLED",
                                            f"Early exit {sig.slug}: {closed_pos.side} | Total PnL=${closed_pos.realized_pnl_usd:+.2f}",
                                        )
                                        if tg_alerter:
                                            tg_alerter.send_live_r46_exit_alert(
                                                slug=sig.slug,
                                                side=closed_pos.side,
                                                exit_price=float(submitted_sell.price),
                                                shares=float(submitted_sell.shares),
                                                payout_usd=float(closed_pos.payout_usd),
                                                pnl_usd=float(closed_pos.realized_pnl_usd),
                                                seed_equity_usd=round(sum(int(c["seed_cents"]) for c in cell_coord.get_all_cells()) / 100.0, 2),
                                                total_equity_usd=capital_mgr.state.total_equity,
                                                active_usd=capital_mgr.state.active_capital,
                                                vault_usd=capital_mgr.state.protected_capital,
                                                next_sweep_usd=0.0,
                                                label="3-Cell Portfolio",
                                            )
                                            _send_live_cell_events_tg(tg_alerter, cell_coord, cell_events)
                                        continue
                                    prot_before = capital_mgr.state.protected_capital
                                    was_c10_paused = capital_mgr.get_c10_status(current_ts=now).get("daily_paused", False)
                                    settle_id = f"settle-early-{sig.slug}-{closed_pos.order_id or int(now * 1000)}"
                                    try:
                                        capital_mgr.process_settlement(
                                            settlement_id=settle_id,
                                            net_pnl_usd=closed_pos.realized_pnl_usd,
                                            fee_usd=closed_pos.total_fees_usd,
                                            trading_day=ist_today_str(),
                                            signal_type=closed_pos.signal_type,
                                        )
                                        last_live_settlement_ts = now
                                        log.info("[LIVE_EARLY_EXIT_SETTLED] %s net_pnl=$%+.2f payout=$%.2f", settle_id, closed_pos.realized_pnl_usd, closed_pos.payout_usd)
                                    except Exception as e:
                                        log.error("Failed to process live early exit settlement %s: %s", settle_id, e)
                                    _maybe_advance_live_sprint(
                                        is_live=True,
                                        capital_mgr=capital_mgr,
                                        ledger=ledger,
                                        risk=risk,
                                        dash_state=dash_state,
                                        net_pnl_usd=float(closed_pos.realized_pnl_usd),
                                        tg_alerter=tg_alerter,
                                        live_tg_label=live_tg_label,
                                        current_ts=now,
                                    )
                                    dash_cap = _build_capital_dash_payload(
                                        capital_mgr,
                                        engine,
                                        strat,
                                        sizing_mode,
                                        ist_today_str(),
                                        fallback_stake_usd=float(config.strategy.stake_usd),
                                        current_ts=now,
                                    )
                                    if sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and float(dash_cap["current_initial_budget"]) >= 1.0:
                                        dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                                    dash_state.update_capital(dash_cap)
                                    dash_state.add_log(
                                        "SETTLED",
                                        f"Early exit {sig.slug}: {closed_pos.side} | PnL=${closed_pos.realized_pnl_usd:+.2f} | "
                                        f"Active=${capital_mgr.state.active_capital:.2f} Vault=${capital_mgr.state.protected_capital:.2f}"
                                    )
                                    c10_st = dash_cap.get("c10_status") or {}
                                    if tg_alerter:
                                        tg_alerter.send_live_r46_exit_alert(
                                            slug=sig.slug,
                                            side=closed_pos.side,
                                            exit_price=float(submitted_sell.price),
                                            shares=float(submitted_sell.shares),
                                            payout_usd=float(closed_pos.payout_usd),
                                            pnl_usd=float(closed_pos.realized_pnl_usd),
                                            seed_equity_usd=starting_equity_usd,
                                            total_equity_usd=capital_mgr.state.total_equity,
                                            active_usd=capital_mgr.state.active_capital,
                                            vault_usd=capital_mgr.state.protected_capital,
                                            next_sweep_usd=capital_mgr.state.vault_next_milestone_usd,
                                            label=live_tg_label,
                                        )
                                        if capital_mgr.state.protected_capital > prot_before + 1e-9:
                                            tg_alerter.send_live_vault_sweep_alert(
                                                locked_usd=capital_mgr.state.protected_capital - prot_before,
                                                total_vault_usd=capital_mgr.state.protected_capital,
                                                active_usd=capital_mgr.state.active_capital,
                                                next_sweep_usd=capital_mgr.state.vault_next_milestone_usd,
                                                label=live_tg_label,
                                            )
                                        if c10_st.get("daily_paused") and not was_c10_paused:
                                            tg_alerter.send_live_c10_pause_alert(
                                                day_loss_usd=float(c10_st.get("day_loss_usd", 0.0)),
                                                daily_budget_usd=float(c10_st.get("daily_budget_usd", 2.05)),
                                                remaining_budget_usd=float(c10_st.get("remaining_budget_usd", 0.0)),
                                                active_usd=capital_mgr.state.active_capital,
                                                vault_usd=capital_mgr.state.protected_capital,
                                                label=live_tg_label,
                                            )
                                    anchored_seed = _maybe_activate_equity_anchor(
                                        is_live=True,
                                        auto_anchor_target_usd=auto_anchor_target_usd,
                                        capital_mgr=capital_mgr,
                                        ledger=ledger,
                                        risk=risk,
                                        dash_state=dash_state,
                                        tg_alerter=tg_alerter,
                                        live_tg_label=live_tg_label,
                                        current_ts=now,
                                    )
                                    if anchored_seed is not None:
                                        starting_equity_usd = anchored_seed
                            continue

                        stake_usd = sig.cost_usd
                        risk.sync_open_exposure(engine.get_open_exposure())

                        today = ist_today_str()
                        if cell_coord is None and capital_mgr.is_daily_shutdown_active(today):
                            if hasattr(strat, "on_order_rejected"):
                                strat.on_order_rejected(sig.signal_type, cooldown_sec=3.0, current_ts=now)
                            elif hasattr(strat, "clear_unfilled_position"):
                                strat.clear_unfilled_position()
                            log.warning("Order blocked: Daily shutdown active for %s (%s)", today, capital_mgr.state.daily_shutdown_reason)
                            dash_state.add_log("SHUTDOWN", f"Daily shutdown active: {capital_mgr.state.daily_shutdown_reason}")
                            continue

                        if cell_coord is None and capital_mgr.state.active_shortfall_cents > 0:
                            if hasattr(strat, "on_order_rejected"):
                                strat.on_order_rejected(sig.signal_type, cooldown_sec=3.0, current_ts=now)
                            elif hasattr(strat, "clear_unfilled_position"):
                                strat.clear_unfilled_position()
                            log.warning("Order blocked: Active shortfall ($%.2f) exists. Trading halted.", capital_mgr.state.active_shortfall)
                            dash_state.add_log("WARNING", f"Shortfall halt: ${capital_mgr.state.active_shortfall:.2f}")
                            continue

                        if cell_coord is not None:
                            b_val = type("_CellBudgetOk", (), {"allowed": stake_usd >= 1.0, "approved_budget_usd": stake_usd, "reason": "ok"})()
                            allowed = stake_usd >= 1.0 and bool(planned_cell_allocs)
                            reason = "" if allowed else "No unpaused live cell eligible"
                        else:
                            b_val = budget_calc.validate_order_budget(
                                signal_type=sig.signal_type,
                                active_capital_usd=capital_mgr.state.active_capital,
                                open_exposure_usd=engine.get_open_exposure(),
                                override_budget_usd=sig.cost_usd,
                                allow_adaptive_clamping=True,
                            )
                            if not b_val.allowed:
                                if hasattr(strat, "on_order_rejected"):
                                    strat.on_order_rejected(sig.signal_type, cooldown_sec=3.0, current_ts=now)
                                elif hasattr(strat, "clear_unfilled_position"):
                                    strat.clear_unfilled_position()
                                log.warning("[ORDER_BUDGET_REJECTED] %s: %s", sig.signal_type, b_val.reason)
                                dash_state.add_log("REJECTED", f"Order budget blocked ({sig.signal_type}): {b_val.reason}")
                                continue

                            if b_val.approved_budget_usd > 0 and b_val.approved_budget_usd < stake_usd:
                                scale = b_val.approved_budget_usd / stake_usd
                                stake_usd = b_val.approved_budget_usd
                                sig.shares = round(sig.shares * scale, 4)
                                sig.cost_usd = stake_usd

                            allowed, reason = risk.check_trade_allowed(
                                stake_usd, current_window_idx, active_capital_usd=capital_mgr.state.active_capital
                            )
                        if allowed:
                            tok_id = current_tokens.get(sig.side) if current_tokens else None
                            order = Order(
                                order_id=f"live-{int(now * 1000)}",
                                slug=sig.slug,
                                side=sig.side,
                                action=sig.action,
                                order_type=sig.order_type,
                                price=sig.price,
                                usd_amount=stake_usd,
                                shares=sig.shares,
                                created_at_ts=now,
                                latency_ms=config.strategy.latency_ms,
                                signal_type=sig.signal_type,
                                linked_order_id=sig.linked_order_id,
                                trigger_prob=sig.trigger_prob,
                                counterpart_prob=sig.counterpart_prob,
                                data_receipt_ts=sig.data_receipt_ts,
                                token_id=tok_id,
                                model_prob=sig.model_prob,
                                min_edge=float(getattr(config.strategy, "min_edge", 0.0) or 0.0),
                            )
                            submitted_buy = engine.submit_order(order)
                            if submitted_buy.status != "REJECTED":
                                if getattr(strat, "active_position", None) is not None and submitted_buy.shares > 0:
                                    strat.active_position.shares = float(submitted_buy.shares)
                                    strat.active_position.price = float(submitted_buy.price)
                                    strat.active_position.cost_usd = float(submitted_buy.usd_amount)
                                risk.record_trade_placed(submitted_buy.usd_amount)
                                if cell_coord is not None and planned_cell_allocs:
                                    open_pos = engine.open_positions.get(sig.slug)
                                    fee_val = float(getattr(open_pos, "total_fees_usd", 0.0) or 0.0)
                                    actual_cost = float(getattr(open_pos, "total_cost_usd", submitted_buy.usd_amount) or submitted_buy.usd_amount)
                                    actual_shares = float(getattr(open_pos, "shares", submitted_buy.shares) or submitted_buy.shares)
                                    cell_stakes = cell_coord.record_entry_placed(
                                        order_id=submitted_buy.order_id,
                                        slug=sig.slug,
                                        side=sig.side,
                                        signal_type=sig.signal_type,
                                        actual_cost_usd=actual_cost,
                                        total_shares=actual_shares,
                                        avg_price=float(submitted_buy.price),
                                        total_fee_usd=fee_val,
                                        planned_alloc_cents=planned_cell_allocs,
                                        exec_ts=now,
                                    )
                                    split_txt = " + ".join(f"{k}:${v / 100:.2f}" for k, v in cell_stakes.items())
                                    dash_state.add_log("ORDER", f"Cell split [{split_txt}] on {submitted_buy.order_id}")
                                open_trades_to_settle.append({
                                    "slug": sig.slug,
                                    "order_id": submitted_buy.order_id,
                                    "cost": submitted_buy.usd_amount,
                                    "window_idx": current_window_idx,
                                    "window_end": (current_window_idx + 1) * 300,
                                    "last_checked_ts": 0.0,
                                })
                                dash_state.add_log(
                                    "SIGNAL" if sig.signal_type == "INITIAL" else "REVERSAL",
                                    f"Signal triggered: {sig.signal_type} {sig.side} (${submitted_buy.usd_amount:.2f}) prob={sig.trigger_prob:.3f}"
                                )
                                dash_state.add_log(
                                    "ORDER",
                                    f"Order placed: {submitted_buy.order_id} ({sig.signal_type} {sig.side} ${submitted_buy.usd_amount:.2f} limit=${submitted_buy.price:.3f})"
                                )
                                if cell_coord is not None:
                                    _sync_capital_mgr_with_cells(
                                        capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                                    )
                                else:
                                    dash_state.update_capital(
                                        _build_capital_dash_payload(
                                            capital_mgr,
                                            engine,
                                            strat,
                                            sizing_mode,
                                            ist_today_str(),
                                            fallback_stake_usd=float(config.strategy.stake_usd),
                                            current_ts=now,
                                        )
                                    )
                                if tg_alerter:
                                    last_z = None
                                    if getattr(dash_state, "edge_telemetry", None):
                                        last_z = ((dash_state.edge_telemetry.get("sides") or {}).get(sig.side) or {}).get("z_score")
                                    tg_alerter.send_live_entry_alert(
                                        slug=sig.slug,
                                        side=sig.side,
                                        price=float(submitted_buy.price),
                                        shares=float(submitted_buy.shares),
                                        cost_usd=float(submitted_buy.usd_amount),
                                        p_cal=sig.model_prob,
                                        z_score=last_z,
                                        edge=getattr(sig, "expected_edge", None),
                                        active_usd=capital_mgr.state.active_capital,
                                        vault_usd=capital_mgr.state.protected_capital,
                                        next_sweep_usd=capital_mgr.state.vault_next_milestone_usd,
                                        label=live_tg_label,
                                    )
                        else:
                            if hasattr(strat, "on_order_rejected"):
                                strat.on_order_rejected(sig.signal_type, cooldown_sec=3.0, current_ts=now)
                            elif hasattr(strat, "clear_unfilled_position"):
                                strat.clear_unfilled_position()
                            log.warning("Trade rejected by Risk Manager: %s", reason)
                            dash_state.add_log("REJECTED", f"Risk check rejected ({sig.signal_type}): {reason}")
                else:
                    # PAPER TRADING: Multi-Market Parallel Execution across all 6 pairs
                    for a in monitored_assets:
                        strat_a = strategies[a]
                        cell_a = multi_orch.cell_manager.get_cell(a)
                        if not isinstance(strat_a, EdgeStrategy) and cell_a.status == CellStatus.HALTED_DEPLETED:
                            continue

                        skip_entry_only = False
                        if isinstance(strat_a, EdgeStrategy):
                            if cell_coord is not None and a == "btc":
                                init_b, _ = cell_coord.compute_combined_entry(
                                    er_120s=strat_a.get_kaufman_er_120s(now),
                                    vol_ratio=strat_a.ewma_vol.get_vol_spike_ratio(),
                                    model_prob=getattr(strat_a, "last_model_prob", 0.94),
                                    entry_price=0.91,
                                    current_ts=now,
                                )
                                if init_b < 1.0:
                                    if not (strat_a.has_traded and strat_a.active_position):
                                        continue
                                    skip_entry_only = True
                                else:
                                    dash_state.stake_usd = init_b
                            elif sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                                init_b = capital_mgr.get_dynamic_edge_stake_usd(
                                    vol_regime=strat_a.get_vol_regime(),
                                    current_ts=now,
                                    er_120s=strat_a.get_kaufman_er_120s(now),
                                    vol_ratio=strat_a.ewma_vol.get_vol_spike_ratio(),
                                    model_prob=getattr(strat_a, "last_model_prob", 0.94),
                                )
                                if init_b < 1.0 or capital_mgr.state.active_capital < 1.0:
                                    if last_budget_halt_ws != window_start:
                                        last_budget_halt_ws = window_start
                                        log.warning(
                                            "[PAPER_BUDGET_ZERO] Entries paused in window %d: stake=$%.2f active=$%.2f overlay=%s",
                                            window_start, init_b, capital_mgr.state.active_capital, capital_mgr.risk_overlay,
                                        )
                                    if not (strat_a.has_traded and strat_a.active_position):
                                        continue
                                    skip_entry_only = True
                                else:
                                    dash_state.stake_usd = init_b
                            else:
                                if capital_mgr.state.active_capital < float(config.strategy.stake_usd):
                                    if not (strat_a.has_traded and strat_a.active_position):
                                        continue
                                    skip_entry_only = True
                                init_b = float(config.strategy.stake_usd)
                            rev_b = 0.0
                        elif sizing_mode == "fixed":
                            init_b = initial_recovery.current_stake(
                                available_capital_usd=capital_mgr.state.active_capital
                            )
                            if init_b < 1.0:
                                continue
                            rev_b = float(config.strategy.reversal_stake_usd)
                        else:
                            init_b = cell_a.get_initial_budget()
                            rev_b = cell_a.get_reversal_budget()
                        if hasattr(strat_a, "set_dynamic_budgets"):
                            max_cap = float(config.live.micro_stake_cap_usd or 25.0) if (cell_coord is not None and a == "btc") else None
                            strat_a.set_dynamic_budgets(init_b, rev_b, max_cap_usd=max_cap)

                        if isinstance(strat_a, EdgeStrategy) and a == "btc":
                            spot_a = health.chainlink.last_price or multi_orch.trackers[a].spot_p or 0.0
                        else:
                            spot_a = multi_orch.trackers[a].spot_p or (health.chainlink.last_price if a == "btc" else 0.0)
                        books_a = clob.get_asset_side_books(a)
                        if not books_a and a == "btc":
                            books_a = clob.side_books

                        sig = strat_a.on_tick(spot_a, now, books_a, health)
                        if sig and sig.action == "BUY" and skip_entry_only:
                            sig = None
                        if sig:
                            tok_id = discovered_tokens.get(a, {}).get(sig.side)
                            if sig.action == "SELL":
                                # Early exit sell
                                order = Order(
                                    order_id=f"paper-{a}-{int(now * 1000)}",
                                    slug=sig.slug,
                                    side=sig.side,
                                    action=sig.action,
                                    order_type=sig.order_type,
                                    price=sig.price,
                                    usd_amount=sig.cost_usd,
                                    shares=sig.shares,
                                    created_at_ts=now,
                                    latency_ms=config.strategy.latency_ms,
                                    signal_type=sig.signal_type,
                                    linked_order_id=sig.linked_order_id,
                                    trigger_prob=sig.trigger_prob,
                                    counterpart_prob=sig.counterpart_prob,
                                    data_receipt_ts=sig.data_receipt_ts,
                                    token_id=tok_id,
                                )
                                sell_fill = engine.submit_order(order)
                                if sell_fill is not None and cell_coord is not None and a == "btc":
                                    closed_pos = next(
                                        (p for p in reversed(engine.closed_positions) if p.slug == sig.slug),
                                        None,
                                    )
                                    if closed_pos is not None:
                                        cell_coord.settle_order(
                                            order_id=closed_pos.order_id,
                                            slug=sig.slug,
                                            winner="EXIT_EARLY",
                                            total_payout_usd=float(closed_pos.payout_usd),
                                            total_pnl_usd=float(closed_pos.realized_pnl_usd),
                                            total_fee_usd=float(closed_pos.total_fees_usd),
                                            current_ts=now,
                                        )
                                        last_live_settlement_ts = now
                                        open_trades_to_settle = [it for it in open_trades_to_settle if it.get("slug") != sig.slug]
                                        _sync_capital_mgr_with_cells(
                                            capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                                        )
                                dash_state.add_log(
                                    "EARLY_EXIT",
                                    f"[{a.upper()}] Early exit sell placed: {order.order_id} ({sig.side} {sig.shares:.2f} shs @ ${sig.price:.3f})"
                                )
                                continue

                            enforce_paper_risk = (
                                (exec_mode == "paper1" and not getattr(config.risk, "disable_daily_shutdown", False))
                                or getattr(config.risk, "session_max_loss_usd", None) is not None
                                or getattr(config.risk, "session_profit_target_usd", None) is not None
                                or getattr(config.risk, "trailing_arm_usd", None) is not None
                                or float(getattr(config.strategy, "initial_loss_cooldown_sec", 0.0) or 0.0) > 0
                                or float(getattr(config.strategy, "recovery_loss_cooldown_sec", 0.0) or 0.0) > 0
                                or getattr(config.strategy, "stop_on_recovery_loss", False)
                            )
                            if enforce_paper_risk:
                                risk.sync_open_exposure(engine.get_open_exposure())
                                allowed, reason = risk.check_trade_allowed(
                                    sig.cost_usd,
                                    current_window_idx,
                                    active_capital_usd=capital_mgr.state.active_capital,
                                    current_ts=now,
                                )
                                if not allowed:
                                    if hasattr(strat_a, "on_order_rejected"):
                                        strat_a.on_order_rejected(sig.signal_type, cooldown_sec=3.0, current_ts=now)
                                    elif hasattr(strat_a, "clear_unfilled_position"):
                                        strat_a.clear_unfilled_position()
                                    dash_state.session_shutdown_active = risk.session_shutdown_active
                                    dash_state.session_shutdown_reason = risk.session_shutdown_reason
                                    dash_state.cooldown_until_ts = risk.cooldown_until_ts
                                    dash_state.cooldown_reason = risk.cooldown_reason
                                    dash_state.add_log("SHUTDOWN" if risk.session_shutdown_active else ("COOLDOWN" if risk.cooldown_until_ts else "REJECTED"), f"[{a.upper()}] Trade blocked: {reason}")
                                    continue

                            paper_cell_allocs: Dict[str, int] = {}
                            if cell_coord is not None and a == "btc" and isinstance(strat_a, EdgeStrategy):
                                comb_b, paper_cell_allocs = cell_coord.compute_combined_entry(
                                    er_120s=strat_a.get_kaufman_er_120s(now),
                                    vol_ratio=strat_a.ewma_vol.get_vol_spike_ratio(),
                                    model_prob=sig.model_prob,
                                    entry_price=sig.price,
                                    current_ts=now,
                                )
                                if comb_b < 1.0 or not paper_cell_allocs:
                                    if hasattr(strat_a, "clear_unfilled_position"):
                                        strat_a.clear_unfilled_position()
                                    continue
                                sig.cost_usd = comb_b
                                sig.shares = round(comb_b / max(0.01, sig.price), 4)

                            fleet_equity = multi_orch.cell_manager.total_fleet_equity_usd
                            if not multi_orch.arbiter.can_acquire(a, fleet_equity):
                                if hasattr(strat_a, "clear_unfilled_position"):
                                    strat_a.clear_unfilled_position()
                                dash_state.add_log(
                                    "ARBITER",
                                    f"[{a.upper()}] Concurrency slot denied for {sig.signal_type} {sig.side} (Max slots: {multi_orch.arbiter.get_max_slots(fleet_equity)})"
                                )
                                continue

                            multi_orch.arbiter.acquire(a, sig.signal_type, sig.cost_usd, fleet_equity)
                            order = Order(
                                order_id=f"paper-{a}-{int(now * 1000)}",
                                slug=sig.slug,
                                side=sig.side,
                                action=sig.action,
                                order_type=sig.order_type,
                                price=sig.price,
                                usd_amount=sig.cost_usd,
                                shares=sig.shares,
                                created_at_ts=now,
                                latency_ms=config.strategy.latency_ms,
                                signal_type=sig.signal_type,
                                linked_order_id=sig.linked_order_id,
                                trigger_prob=sig.trigger_prob,
                                counterpart_prob=sig.counterpart_prob,
                                data_receipt_ts=sig.data_receipt_ts,
                                token_id=tok_id,
                                model_prob=sig.model_prob,
                                min_edge=float(getattr(config.strategy, "min_edge", 0.0) or 0.0),
                            )
                            paper_fill = engine.submit_order(order)
                            if cell_coord is not None and paper_fill is None:
                                multi_orch.arbiter.release(a)
                                rej_reason = str(getattr(order, "reject_reason", "") or "paper fill rejected")
                                if hasattr(engine, "is_retryable_entry_miss") and engine.is_retryable_entry_miss(order, rej_reason) and hasattr(strat_a, "on_live_entry_retry_eligible"):
                                    strat_a.on_live_entry_retry_eligible(sig.signal_type, current_ts=now, reason=rej_reason)
                                elif hasattr(strat_a, "clear_unfilled_position"):
                                    strat_a.clear_unfilled_position()
                                dash_state.add_log("REJECTED", f"[{a.upper()}] Paper fill skipped: {rej_reason}")
                                continue
                            risk.record_trade_placed(sig.cost_usd, current_ts=now)
                            if cell_coord is not None and paper_cell_allocs and paper_fill is not None:
                                open_pos = engine.open_positions.get(sig.slug)
                                fee_val = float(getattr(open_pos, "total_fees_usd", paper_fill.fee_usd) or paper_fill.fee_usd)
                                actual_cost = float(getattr(open_pos, "total_cost_usd", paper_fill.cost_usd) or paper_fill.cost_usd)
                                actual_shares = float(getattr(open_pos, "shares", paper_fill.shares) or paper_fill.shares)
                                cell_coord.record_entry_placed(
                                    order_id=order.order_id,
                                    slug=sig.slug,
                                    side=sig.side,
                                    signal_type=sig.signal_type,
                                    actual_cost_usd=actual_cost,
                                    total_shares=actual_shares,
                                    avg_price=float(paper_fill.price),
                                    total_fee_usd=fee_val,
                                    planned_alloc_cents=paper_cell_allocs,
                                    exec_ts=now,
                                )
                                _sync_capital_mgr_with_cells(
                                    capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                                )
                            open_trades_to_settle.append({
                                "slug": sig.slug,
                                "order_id": order.order_id,
                                "asset": a,
                                "cost": sig.cost_usd,
                                "window_idx": current_window_idx,
                                "window_end": (current_window_idx + 1) * 300,
                                "last_checked_ts": 0.0,
                            })
                            dash_state.add_log(
                                "SIGNAL" if sig.signal_type == "INITIAL" else "REVERSAL",
                                f"[{a.upper()}] Signal triggered: {sig.signal_type} {sig.side} (${sig.cost_usd:.2f}) prob={sig.trigger_prob:.3f}"
                            )
                            dash_state.add_log(
                                "ORDER",
                                f"[{a.upper()}] Order placed: {order.order_id} ({sig.signal_type} {sig.side} ${sig.cost_usd:.2f} limit=${sig.price:.3f})"
                            )

            # Check settlements for concluded windows
            pending_slugs = {item["slug"] for item in open_trades_to_settle if now >= item.get("window_end", 0)}
            for slug in pending_slugs:
                slug_asset = slug.split("-")[0].lower() if "-" in slug else "btc"
                if demo:
                    winner = "Down"
                else:
                    last_check = next((it.get("last_checked_ts", 0.0) for it in open_trades_to_settle if it["slug"] == slug), 0.0)
                    if now - last_check < 10.0:
                        continue
                    for it in open_trades_to_settle:
                        if it["slug"] == slug:
                            it["last_checked_ts"] = now
                    try:
                        winner = await asyncio.wait_for(
                            asyncio.to_thread(client.get_winner, slug),
                            timeout=2.0
                        )
                    except Exception:
                        winner = None

                if winner:
                    settled_positions = engine.settle_window_all(slug, winner, now)
                    for settled_pos in settled_positions:
                        was_sd = risk.session_shutdown_active
                        risk.record_trade_settled(settled_pos.realized_pnl_usd, settled_pos.total_cost_usd, current_window_idx, current_ts=now)
                        if isinstance(strat, EdgeStrategy) and slug.startswith("btc-"):
                            strat.record_settled_trade(
                                won=settled_pos.realized_pnl_usd > 0.0,
                                avg_entry_price=settled_pos.avg_entry_price,
                                fee_usd=settled_pos.total_fees_usd,
                                shares=settled_pos.shares,
                            )
                        dash_state.session_shutdown_active = risk.session_shutdown_active
                        dash_state.session_shutdown_reason = risk.session_shutdown_reason
                        if risk.session_shutdown_active and not was_sd:
                            dash_state.add_log("SHUTDOWN", f"Session halted: {risk.session_shutdown_reason}")

                        if cell_coord is not None:
                            cell_events = cell_coord.settle_order(
                                order_id=settled_pos.order_id,
                                slug=slug,
                                winner=winner,
                                total_payout_usd=float(settled_pos.payout_usd),
                                total_pnl_usd=float(settled_pos.realized_pnl_usd),
                                total_fee_usd=float(settled_pos.total_fees_usd),
                                current_ts=now,
                            )
                            last_live_settlement_ts = now
                            if not is_live:
                                multi_orch.arbiter.release(slug_asset)
                            dash_cap = _sync_capital_mgr_with_cells(
                                capital_mgr, cell_coord, viewer_cell_id, dash_state, exec_mode=exec_mode
                            )
                            if float(dash_cap.get("current_initial_budget", 0.0) or 0.0) >= 1.0:
                                dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                            dash_state.add_log(
                                "SETTLED",
                                f"Settled {slug}: {settled_pos.side} winner={winner} | Total PnL=${settled_pos.realized_pnl_usd:+.2f} | Balance=${capital_mgr.state.total_equity:.2f}",
                            )
                            if is_live and tg_alerter:
                                tg_alerter.send_live_settlement_alert(
                                    slug=slug,
                                    side=settled_pos.side,
                                    winner=winner,
                                    payout_usd=float(settled_pos.payout_usd),
                                    pnl_usd=float(settled_pos.realized_pnl_usd),
                                    seed_equity_usd=round(sum(int(c["seed_cents"]) for c in cell_coord.get_all_cells()) / 100.0, 2),
                                    total_equity_usd=capital_mgr.state.total_equity,
                                    active_usd=capital_mgr.state.active_capital,
                                    vault_usd=capital_mgr.state.protected_capital,
                                    next_sweep_usd=0.0,
                                    c10_status={},
                                    label="3-Cell Portfolio",
                                )
                                _send_live_cell_events_tg(tg_alerter, cell_coord, cell_events)
                            continue

                        if is_live:
                            # Capital Ledger Settlement Hook (Roadmap Phase 4 & 5) - LIVE BTC ONLY
                            prot_before = capital_mgr.state.protected_capital
                            was_c10_paused = capital_mgr.get_c10_status(current_ts=now).get("daily_paused", False)
                            settle_id = f"settle-{slug}-{settled_pos.order_id or settled_pos.position_id or int(now * 1000)}"
                            try:
                                capital_mgr.process_settlement(
                                    settlement_id=settle_id,
                                    net_pnl_usd=settled_pos.realized_pnl_usd,
                                    fee_usd=settled_pos.total_fees_usd,
                                    trading_day=ist_today_str(),
                                    signal_type=settled_pos.signal_type,
                                )
                                last_live_settlement_ts = now
                                log.info("[SETTLEMENT_PROCESSED] settle_id=%s net_pnl=$%+.2f fee=$%.2f",
                                         settle_id, settled_pos.realized_pnl_usd, settled_pos.total_fees_usd)
                            except Exception as e:
                                log.error("Failed to process capital settlement for %s: %s", settle_id, e)

                            # If daily shutdown triggered, safely cancel pending orders
                            if capital_mgr.is_daily_shutdown_active():
                                cancelled_cnt = engine.cancel_pending_orders()
                                if cancelled_cnt > 0:
                                    log.info("Cancelled %d unfilled pending orders due to daily shutdown", cancelled_cnt)

                            _maybe_advance_live_sprint(
                                is_live=True,
                                capital_mgr=capital_mgr,
                                ledger=ledger,
                                risk=risk,
                                dash_state=dash_state,
                                net_pnl_usd=float(settled_pos.realized_pnl_usd),
                                tg_alerter=tg_alerter,
                                live_tg_label=live_tg_label,
                                current_ts=now,
                            )
                            dash_cap = _build_capital_dash_payload(
                                capital_mgr,
                                engine,
                                strat,
                                sizing_mode,
                                ist_today_str(),
                                fallback_stake_usd=float(config.strategy.stake_usd),
                                current_ts=now,
                            )
                            if sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and float(dash_cap["current_initial_budget"]) >= 1.0:
                                dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                            dash_state.update_capital(dash_cap)
                            dash_state.add_log(
                                "SETTLED",
                                f"Settled {slug}: position={settled_pos.side} ({settled_pos.signal_type}) winner={winner} | "
                                f"PnL=${settled_pos.realized_pnl_usd:+.2f} | Active=${capital_mgr.state.active_capital:.2f} "
                                f"Prot=${capital_mgr.state.protected_capital:.2f} Total=${capital_mgr.state.total_equity:.2f}"
                            )
                            c10_st = dash_cap.get("c10_status") or {}
                            if tg_alerter:
                                tg_alerter.send_live_settlement_alert(
                                    slug=slug,
                                    side=settled_pos.side,
                                    winner=winner,
                                    payout_usd=float(settled_pos.payout_usd),
                                    pnl_usd=float(settled_pos.realized_pnl_usd),
                                    seed_equity_usd=starting_equity_usd,
                                    total_equity_usd=capital_mgr.state.total_equity,
                                    active_usd=capital_mgr.state.active_capital,
                                    vault_usd=capital_mgr.state.protected_capital,
                                    next_sweep_usd=capital_mgr.state.vault_next_milestone_usd,
                                    c10_status=c10_st,
                                    label=live_tg_label,
                                )
                                if capital_mgr.state.protected_capital > prot_before + 1e-9:
                                    tg_alerter.send_live_vault_sweep_alert(
                                        locked_usd=capital_mgr.state.protected_capital - prot_before,
                                        total_vault_usd=capital_mgr.state.protected_capital,
                                        active_usd=capital_mgr.state.active_capital,
                                        next_sweep_usd=capital_mgr.state.vault_next_milestone_usd,
                                        label=live_tg_label,
                                    )
                                if c10_st.get("daily_paused") and not was_c10_paused:
                                    tg_alerter.send_live_c10_pause_alert(
                                        day_loss_usd=float(c10_st.get("day_loss_usd", 0.0)),
                                        daily_budget_usd=float(c10_st.get("daily_budget_usd", 2.05)),
                                        remaining_budget_usd=float(c10_st.get("remaining_budget_usd", 0.0)),
                                        active_usd=capital_mgr.state.active_capital,
                                        vault_usd=capital_mgr.state.protected_capital,
                                        label=live_tg_label,
                                    )
                            anchored_seed = _maybe_activate_equity_anchor(
                                is_live=True,
                                auto_anchor_target_usd=auto_anchor_target_usd,
                                capital_mgr=capital_mgr,
                                ledger=ledger,
                                risk=risk,
                                dash_state=dash_state,
                                tg_alerter=tg_alerter,
                                live_tg_label=live_tg_label,
                                current_ts=now,
                            )
                            if anchored_seed is not None:
                                starting_equity_usd = anchored_seed
                        else:
                            # PAPER MODE: Route to compartmentalized MarketCell and check $100 harvest
                            cell = multi_orch.cell_manager.get_cell(slug_asset)
                            is_rev = settled_pos.signal_type.startswith("REVERSAL")
                            cell.record_trade_result(settled_pos.realized_pnl_usd, is_reversal=is_rev)

                            harvest = multi_orch.cell_manager.check_and_trigger_harvest(slug_asset)
                            if harvest:
                                dash_state.add_log(
                                    "HARVEST",
                                    f"[{slug_asset.upper()}] $100 TARGET GRADUATED! Self-seeded ${harvest.self_seed_usd:.2f}, Revived {len(harvest.halted_revived_assets)} cells (${harvest.revival_funds_usd:.2f}), Swept ${harvest.sweep_amount_usd:.2f} to Binance Cold Storage!"
                                )

                            multi_orch.arbiter.release(slug_asset)

                            settle_id = f"settle-{slug}-{settled_pos.order_id or settled_pos.position_id or int(now * 1000)}"
                            try:
                                capital_mgr.process_settlement(
                                    settlement_id=settle_id,
                                    net_pnl_usd=settled_pos.realized_pnl_usd,
                                    fee_usd=settled_pos.total_fees_usd,
                                    trading_day=ist_today_str(),
                                    signal_type=settled_pos.signal_type,
                                )
                            except Exception:
                                pass

                            initial_recovery.record_trade_settled(
                                settled_pos.realized_pnl_usd,
                                signal_type=settled_pos.signal_type,
                                trade_ts=settled_pos.settled_at_ts or now,
                            )
                            apply_initial_loss_protection(
                                config=config,
                                risk=risk,
                                initial_recovery=initial_recovery,
                                dash_state=dash_state,
                                now_ts=now,
                                pnl_usd=settled_pos.realized_pnl_usd,
                                is_hydration=False,
                            )

                            dash_cap = _build_capital_dash_payload(
                                capital_mgr,
                                engine,
                                strat,
                                sizing_mode,
                                ist_today_str(),
                                fallback_stake_usd=float(config.strategy.stake_usd),
                                current_ts=now,
                            )
                            if isinstance(strat, EdgeStrategy) and sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and float(dash_cap["current_initial_budget"]) >= 1.0:
                                dash_state.stake_usd = float(dash_cap["current_initial_budget"])
                            dash_state.update_capital(dash_cap)

                            dash_state.add_log(
                                "SETTLED",
                                f"[{slug_asset.upper()}] Settled {slug}: position={settled_pos.side} ({settled_pos.signal_type}) winner={winner} | "
                                f"PnL=${settled_pos.realized_pnl_usd:+.2f} | Cell Equity=${cell.capital_usd:.2f} | Fleet Total=${multi_orch.cell_manager.total_fleet_equity_usd:.2f}"
                            )

                        log.info(
                            "PAPER POSITION SETTLED %s %s (%s) | PnL=$%+.2f | Total PnL=$%+.2f | Capital: Active=$%.2f Prot=$%.2f Total=$%.2f",
                            slug,
                            settled_pos.side,
                            settled_pos.signal_type,
                            settled_pos.realized_pnl_usd,
                            engine.get_total_realized_pnl(),
                            capital_mgr.state.active_capital,
                            capital_mgr.state.protected_capital,
                            capital_mgr.state.total_equity,
                        )
                    open_trades_to_settle = [it for it in open_trades_to_settle if it["slug"] != slug]
                    risk.sync_open_exposure(engine.get_open_exposure())

            await asyncio.sleep(0.5)

    except (asyncio.CancelledError, KeyboardInterrupt):
        log.info("Stopping paper trading...")
    finally:
        dash_state.set_bot_status("STOPPED")
        if dash_server:
            await dash_server.stop()
        if not demo:
            if rtds:
                await rtds.stop()
            if binance:
                await binance.stop()
            if clob:
                await clob.stop()
        log.info("Paper engine stopped. Total realized PnL: $%+.2f", engine.get_total_realized_pnl())


async def run_dashboard(config: PolybotConfig) -> None:
    from polybot.dashboard.server import DashboardServer
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger
    from polybot.capital import CapitalManager, CapitalReconciler

    ledger = TradeLedger(config.recorder.data_dir / "paper_ledger.db")
    capital_mgr = CapitalManager(
        db_path=config.recorder.data_dir / "paper_ledger.db",
        starting_equity_usd=11.0,
        sizing_mode=os.getenv("SIZING_MODE", "canonical"),
    )
    reconciler = CapitalReconciler(capital_manager=capital_mgr)
    state = DashboardState()
    state.set_bot_status("STANDALONE_VIEW")
    state.update_capital(capital_mgr.state.to_dict())
    auth_mgr = None
    if config.dashboard.auth_enabled:
        from polybot.dashboard.auth import AuthManager
        auth_mgr = AuthManager(
            username=config.dashboard.auth_username,
            password_hash=config.dashboard.auth_password_hash,
            pin_hash=config.dashboard.auth_pin_hash,
            session_secret=config.dashboard.auth_session_secret,
            enabled=True,
        )
    server = DashboardServer(
        state,
        ledger,
        capital_mgr=capital_mgr,
        reconciler=reconciler,
        auth_mgr=auth_mgr,
        host=config.dashboard.host,
        port=config.dashboard.port
    )
    await server.start()
    log.info("Dashboard active at http://%s:%d. Press Ctrl+C to exit.", config.dashboard.host, config.dashboard.port)
    try:
        while True:
            await asyncio.sleep(1.0)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        await server.stop()


async def run_cell_viewer(
    config: PolybotConfig,
    cell_id: str,
    db_path: Path,
    mode: str = "paper",
) -> None:
    """Run read/control dashboard server backed by shared WAL SQLite + live snapshot JSON."""
    from polybot.capital import CapitalManager, CapitalReconciler, LiveCellCoordinator
    from polybot.dashboard.server import DashboardServer
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger

    ledger = TradeLedger(db_path)
    cell_coord = LiveCellCoordinator(db_path, read_only_viewer=True)
    capital_mgr = CapitalManager(
        db_path=db_path,
        starting_equity_usd=10.0,
        sizing_mode="regime_kelly",
    )
    reconciler = CapitalReconciler(capital_manager=capital_mgr)
    state = DashboardState()
    state.execution_mode = mode
    state.strategy_name = config.strategy.strategy_name or "edge"
    state.strategy_variant = config.strategy.strategy_variant or cell_id
    state.bot_label = config.strategy.bot_label or cell_id
    cell = cell_coord.get_cell(cell_id)
    state.set_bot_status("PAUSED" if (not cell or bool(cell["paused"])) else "RUNNING")
    state.starting_equity_usd = round(int(cell["seed_cents"]) / 100.0, 2) if cell else 10.0
    state.update_capital(cell_coord.get_cell_capital_payload(cell_id, execution_mode=mode))
    snapshot_path = config.recorder.data_dir / "live_market_snapshot.json"

    auth_mgr = None
    if config.dashboard.auth_enabled:
        from polybot.dashboard.auth import AuthManager
        auth_mgr = AuthManager(
            username=config.dashboard.auth_username,
            password_hash=config.dashboard.auth_password_hash,
            pin_hash=config.dashboard.auth_pin_hash,
            session_secret=config.dashboard.auth_session_secret,
            enabled=True,
        )
    server = DashboardServer(
        state,
        ledger,
        capital_mgr=capital_mgr,
        reconciler=reconciler,
        auth_mgr=auth_mgr,
        host=config.dashboard.host,
        port=config.dashboard.port,
        cell_coord=cell_coord,
        viewer_cell_id=cell_id,
        snapshot_path=snapshot_path,
    )
    await server.start()
    log.info(
        "Cell viewer active for cell=%s (%s) at http://%s:%d (db=%s)",
        cell_id, mode, config.dashboard.host, config.dashboard.port, db_path,
    )
    try:
        while True:
            cur_cell = cell_coord.get_cell(cell_id)
            if cur_cell:
                state.set_bot_status("PAUSED" if bool(cur_cell["paused"]) else "RUNNING")
                state.starting_equity_usd = round(int(cur_cell["seed_cents"]) / 100.0, 2)
                state.update_capital(cell_coord.get_cell_capital_payload(cell_id, execution_mode=mode))
            await asyncio.sleep(1.0)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        await server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Polymarket BTC 5m Trading & Recording System")
    subparsers = parser.add_subparsers(dest="command", required=True, help="Command mode to run")

    # Recorder command
    rec_parser = subparsers.add_parser("recorder", help="Run 24/7 market data recorder")
    rec_parser.add_argument("--data-dir", type=str, default=None, help="Directory to store raw tick data")
    rec_parser.add_argument("--max-hours", type=float, default=None, help="Auto-stop cleanly after N hours (e.g. 168 for 7 days)")
    rec_parser.add_argument("--min-free-gb", type=float, default=None, help="Safety stop if free disk falls below N GB (default 1.5)")
    rec_parser.add_argument("--started-at-ts", type=float, default=None, help="Preserve original Unix start timestamp across restarts")
    rec_parser.add_argument("--port", type=int, default=8084, help="Local recorder dashboard port (default 8084)")
    rec_parser.add_argument("--host", type=str, default=None, help="Recorder dashboard host (e.g. 127.0.0.1)")
    rec_parser.add_argument("--no-dashboard", action="store_true", help="Run headless without recorder dashboard server")
    rec_parser.add_argument("--no-compact", action="store_true", help="Disable compact CLOB/Binance tick filtering")
    rec_parser.add_argument("--verbose", action="store_true", help="Enable verbose debug logging")

    # Paper trading command
    paper_parser = subparsers.add_parser("paper", help="Run paper trading bot")
    paper_parser.add_argument("--strategy", choices=["reversal", "legacy", "edge"], default="reversal", help="Strategy to run")
    paper_parser.add_argument("--stake", type=float, default=None, help="Stake in USD (for edge/legacy)")
    paper_parser.add_argument("--port", type=int, default=8080, help="Local dashboard port")
    paper_parser.add_argument("--host", type=str, default=None, help="Dashboard host (e.g. 0.0.0.0 for VPS access)")
    paper_parser.add_argument("--no-dashboard", action="store_true", help="Run headless without dashboard server")
    paper_parser.add_argument("--demo", action="store_true", help="Simulate 5m market price & probability swings to test UI and strategy")
    paper_parser.add_argument("--reset", action="store_true", help="Reset all trades and capital state to starting balance")
    paper_parser.add_argument("--paused", action="store_true", help="Start bot in paused state awaiting manual resume")
    paper_parser.add_argument("--mode", type=str, default=None, help="Execution mode override (paper, paper1, paper2, or live)")
    paper_parser.add_argument("--db-name", type=str, default=None, help="Custom ledger database filename (e.g. paper1_ledger.db)")
    paper_parser.add_argument("--env-file", type=str, default=None, help="Path to custom .env file (e.g. .env.paper1)")

    # Dashboard standalone command
    dash_parser = subparsers.add_parser("dashboard", help="Run local web dashboard standalone")
    dash_parser.add_argument("--port", type=int, default=8080, help="Local dashboard port")
    dash_parser.add_argument("--host", type=str, default="127.0.0.1", help="Local dashboard host")

    # Live-Cell viewer command (shares WAL SQLite + live market telemetry snapshot)
    viewer_parser = subparsers.add_parser("cell-viewer", help="Run dashboard viewer for a Live Cell")
    viewer_parser.add_argument("--cell-id", required=True, help="Live Cell ID (e.g. bot4_ratchet20 or baseline_m08)")
    viewer_parser.add_argument("--db-path", type=str, default="data/live_ledger.db", help="Path to live WAL SQLite DB")
    viewer_parser.add_argument("--port", type=int, default=8081, help="Local dashboard port")
    viewer_parser.add_argument("--host", type=str, default=None, help="Dashboard host")
    viewer_parser.add_argument("--mode", type=str, default="paper", help="Route execution mode tag (paper or paper1)")
    viewer_parser.add_argument("--env-file", type=str, default=None, help="Path to custom .env file for auth/config")

    # Backtest command
    bt_parser = subparsers.add_parser("backtest", help="Run historical backtester")
    bt_parser.add_argument("--data", type=str, default="data/raw", help="Path to raw window data or polyticker data")
    bt_parser.add_argument("--strategy", choices=["reversal", "legacy", "edge"], default="reversal", help="Strategy to evaluate")

    # Live trading command (strictly gated)
    live_parser = subparsers.add_parser("live", help="Run live trading (gated)")
    live_parser.add_argument("--live", action="store_true", help="Explicit confirmation flag for live trading")

    args = parser.parse_args()

    setup_logging(verbose=getattr(args, "verbose", False))
    config = PolybotConfig.load(env_file=getattr(args, "env_file", None))

    if args.command == "recorder":
        if args.data_dir:
            raw_path = Path(args.data_dir)
            config.recorder.raw_dir = raw_path
            if raw_path.name == "raw":
                config.recorder.data_dir = raw_path.parent
            config.recorder.manifest_file = config.recorder.raw_dir / "manifest.json"
        if getattr(args, "max_hours", None) is not None:
            config.recorder.max_duration_hours = float(args.max_hours)
        if getattr(args, "min_free_gb", None) is not None:
            config.recorder.min_free_disk_gb = float(args.min_free_gb)
        if getattr(args, "no_compact", False):
            config.recorder.compact_recording = False
        config.dashboard.port = int(getattr(args, "port", 8084) or 8084)
        if getattr(args, "host", None):
            config.dashboard.host = args.host
        if getattr(args, "no_dashboard", False):
            config.dashboard.enabled = False
        try:
            asyncio.run(run_recorder(config, started_at_ts=getattr(args, "started_at_ts", None)))
        except KeyboardInterrupt:
            log.info("Stopped by user.")
    elif args.command == "paper":
        config.strategy.strategy_name = args.strategy
        if args.stake is not None:
            config.strategy.stake_usd = args.stake
        if args.port:
            config.dashboard.port = args.port
        if getattr(args, "host", None):
            config.dashboard.host = args.host
        if args.no_dashboard:
            config.dashboard.enabled = False
        try:
            asyncio.run(
                run_paper(
                    config,
                    demo=getattr(args, "demo", False),
                    reset=getattr(args, "reset", False),
                    paused=getattr(args, "paused", False),
                    mode=getattr(args, "mode", None),
                    db_name=getattr(args, "db_name", None),
                )
            )
        except KeyboardInterrupt:
            log.info("Stopped by user.")
    elif args.command == "dashboard":
        if args.port:
            config.dashboard.port = args.port
        if args.host:
            config.dashboard.host = args.host
        try:
            asyncio.run(run_dashboard(config))
        except KeyboardInterrupt:
            log.info("Stopped by user.")
    elif args.command == "cell-viewer":
        if args.port:
            config.dashboard.port = args.port
        if args.host:
            config.dashboard.host = args.host
        try:
            asyncio.run(
                run_cell_viewer(
                    config,
                    cell_id=str(args.cell_id),
                    db_path=Path(args.db_path),
                    mode=str(args.mode),
                )
            )
        except KeyboardInterrupt:
            log.info("Cell viewer stopped by user.")
    elif args.command == "live":
        # Rule 1 verification
        config.live.is_live_requested = args.live
        if not config.live.is_live_authorized():
            log.error(
                "CRITICAL: Live mode denied! Both --live CLI flag AND env var "
                "LIVE_CONFIRM=YES_I_UNDERSTAND are required. Exiting."
            )
            sys.exit(1)
        log.info("Live mode authorized. (Live engine module will execute in Phase 5)")
    elif args.command == "backtest":
        from polybot.backtest.engine import BacktestEngine
        from polybot.backtest.loader import WindowDataLoader
        from polybot.backtest.report import BacktestReporter
        from polybot.strategy import EdgeStrategy, LegacyStrategy, ReversalStrategy

        loader = WindowDataLoader(args.data)
        window_paths = loader.discover_windows()
        if not window_paths:
            log.warning("No window data found in %s. Run 'python main.py recorder' first.", args.data)
            return

        log.info("Loading %d window archives from %s...", len(window_paths), args.data)
        windows = [loader.load_window(p) for p in window_paths]
        valid_windows = [w for w in windows if w and w.winner]

        config.strategy.strategy_name = args.strategy
        if args.strategy == "legacy":
            strat = LegacyStrategy(config.strategy)
        elif args.strategy == "reversal":
            strat = ReversalStrategy(config.strategy)
        else:
            strat = EdgeStrategy(config.strategy)

        engine = BacktestEngine(config)
        trades = engine.run(valid_windows, strategy=strat)
        print(BacktestReporter.generate_full_report(trades, strategy_name=args.strategy))


if __name__ == "__main__":
    main()
