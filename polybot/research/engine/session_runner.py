"""
End-to-End Causal Chronological `SessionRunner`.

Connects:
  Window Streams (Parquet/NPZ/ParsedWindowStream)
  -> CausalFeaturePipeline (BLK-01..04 fixed)
  -> BasePredictor (M01-M30)
  -> MultiRuleEvaluator (R01-R50)
  -> compose_compounding_stake (C01-C10 + valid non-multiplicative overlays)
  -> SimBroker (400ms latency, L2 depth walk, 5m fees, $1 min)
  -> SessionContext (online learners, Vault ratchets, loss cooldowns, UTC day rollovers)
"""
from __future__ import annotations

import concurrent.futures
import copy
import ctypes
import dataclasses
import datetime
import gc
import math
import multiprocessing
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.model import ProbabilityModel
from polybot.research.composer import ResearchConfiguration
from polybot.research.features.extractors import extract_side_book_metrics
from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.precompute import (
    PrecomputedWindowPanel,
    _sorted_l2_pairs,
    precompute_window_feature_panels,
)
from polybot.research.features.replay_stream import _extract_l2_pairs
from polybot.research.features.session import SessionContext, SettledTradeOutcome, SettledWindowSummary
from polybot.research.ingestion.archive_reader import ParsedWindowStream, WindowManifestRecord
from polybot.research.predictors import create_predictor
from polybot.research.engine.rule_evaluator import (
    MultiRuleEvaluator,
    apply_rule_sizing_modifiers,
    evaluate_post_entry_exits,
)
from polybot.research.engine.sim_broker import SimBroker, SimOrder, SimPosition, enforce_sub_initial_base_bet


def trim_process_heap() -> None:
    """Run cyclic GC and release freed glibc heap pages back to Linux OS (`malloc_trim(0)`)."""
    gc.collect()
    try:
        libc = ctypes.CDLL("libc.so.6")
        trim_fn = getattr(libc, "malloc_trim", None)
        if trim_fn is not None:
            trim_fn(0)
    except Exception:
        pass


@dataclass
class SessionResumeState:
    """Serializable cross-split session snapshot enabling Dev -> OOS stitching without holding all panels."""

    session: SessionContext
    initial_equity_usd: float
    rejected_count: int
    daily_pnl: Dict[str, float]
    equity_curve: List[float]
    trades: List[SimPosition]


@dataclass
class SimulationReport:
    config_id: str
    model_id: str
    rule_ids: Tuple[str, ...]
    compounding_ids: Tuple[str, ...]
    initial_equity_usd: float
    final_equity_usd: float
    active_equity_usd: float
    vault_equity_usd: float
    net_pnl_usd: float
    roi_pct: float
    total_cost_usd: float
    total_fees_usd: float
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    max_drawdown_usd: float
    max_drawdown_pct: float
    fill_rejection_count: int
    green_days: int
    red_days: int
    val_pnl_usd: float = 0.0
    daily_pnl: Dict[str, float] = field(default_factory=dict)
    equity_curve: List[float] = field(default_factory=list)
    trades: List[SimPosition] = field(default_factory=list)
    resume_state: Optional[SessionResumeState] = None


def _build_books_from_row(cols: Dict[str, np.ndarray], row_idx: int) -> Tuple[Dict[str, TokenOrderBook], Dict[str, float]]:
    up_bids, up_asks = _extract_l2_pairs(cols, row_idx, "up")
    dn_bids, dn_asks = _extract_l2_pairs(cols, row_idx, "down")
    b_up = TokenOrderBook("Up")
    b_dn = TokenOrderBook("Down")
    if up_bids or up_asks:
        b_up.apply_snapshot(
            [{"price": p, "size": s} for p, s in up_bids],
            [{"price": p, "size": s} for p, s in up_asks],
        )
    if dn_bids or dn_asks:
        b_dn.apply_snapshot(
            [{"price": p, "size": s} for p, s in dn_bids],
            [{"price": p, "size": s} for p, s in dn_asks],
        )
    ltp = {
        "Up": float(cols["up_last_trade_price"][row_idx]),
        "Down": float(cols["down_last_trade_price"][row_idx]),
    }
    return {"Up": b_up, "Down": b_dn}, ltp


class SessionRunner:
    """
    Replays a sequence of `ParsedWindowStream` objects chronologically using full
    Multi-Rule + Dual-Compounding + Causal Online Learner state.
    """

    def __init__(
        self,
        config: ResearchConfiguration,
        initial_equity_usd: float = 20.0,
        latency_ms: float = 400.0,
        max_slippage: float = 0.035,
        allow_partial_fills: bool = False,
        flat_benchmark_stake_usd: Optional[float] = None,
        parity_spot_only: bool = False,
        slim_report: bool = False,
        val_start_ws: Optional[int] = None,
        base_stake_usd: float = 1.00,
        sub_initial_base_bet: bool = False,
    ):
        self.config = config
        self.initial_equity_usd = float(initial_equity_usd)
        self.flat_benchmark_stake_usd = flat_benchmark_stake_usd
        self.parity_spot_only = bool(parity_spot_only)
        self.slim_report = bool(slim_report)
        self.val_start_ws = val_start_ws
        self.base_stake_usd = float(base_stake_usd)
        self.sub_initial_base_bet = bool(sub_initial_base_bet)
        self.broker = SimBroker(
            latency_ms=latency_ms,
            max_slippage=max_slippage,
            allow_partial_fills=allow_partial_fills,
            min_order_usd=1.00,
            use_5m_crypto_fee=True,
        )

    def _process_tick(
        self,
        i: int,
        snap: FeatureSnapshot,
        m: WindowManifestRecord,
        cols: Dict[str, np.ndarray],
        can_enter: bool,
        has_committed_trade: bool,
        exit_submitted: bool,
        session: SessionContext,
        predictor: Any,
        rule_eval: MultiRuleEvaluator,
        parity_model: Optional[ProbabilityModel],
        trades: List[SimPosition],
        panel: Optional[PrecomputedWindowPanel] = None,
        has_post_entry_exits: bool = True,
    ) -> Tuple[bool, bool]:
        ts_sec = snap.timestamp_ms / 1000.0

        # 1. Process pending orders at current tick timestamp (zero-allocation tuple ladder when ready)
        if self.broker.pending_orders and self.broker.has_ready_pending(ts_sec):
            prev_pending = list(self.broker.pending_orders)
            if panel is not None and panel.has_ladders:
                up_b, up_a, dn_b, dn_a, up_ltp_v, dn_ltp_v = panel.row_l2_ladders(i)
                res_pos = self.broker.process_pending_tuples(
                    ts_sec,
                    up_bids=up_b,
                    up_asks=up_a,
                    down_bids=dn_b,
                    down_asks=dn_a,
                    up_ltp=up_ltp_v,
                    down_ltp=dn_ltp_v,
                )
            else:
                up_b, up_a = _sorted_l2_pairs(cols, i, "up")
                dn_b, dn_a = _sorted_l2_pairs(cols, i, "down")
                res_pos = self.broker.process_pending_tuples(
                    ts_sec,
                    up_bids=up_b,
                    up_asks=up_a,
                    down_bids=dn_b,
                    down_asks=dn_a,
                    up_ltp=float(cols["up_last_trade_price"][i]),
                    down_ltp=float(cols["down_last_trade_price"][i]),
                )
            if res_pos and res_pos.status == "CLOSED_EARLY":
                trades.append(res_pos)
            elif res_pos is None and prev_pending and not self.broker.pending_orders:
                # Order timed out or rejected -> allow clean retry on future ticks
                has_committed_trade = False

        # 2. Monitor active OPEN position for early exits (M15 / R44 / R45 / R46 / R51 / R54)
        pos = self.broker.open_position
        if pos is not None and pos.status == "OPEN" and not exit_submitted:
            if not has_post_entry_exits:
                return has_committed_trade, exit_submitted
            spot_ref = snap.bn_spot if (math.isfinite(snap.bn_spot) and snap.bn_spot > 0) else snap.cl_spot
            if math.isfinite(spot_ref) and spot_ref > 0 and snap.strike_price_k > 0:
                adv_usd = (snap.strike_price_k - spot_ref) if pos.side == "Up" else (spot_ref - snap.strike_price_k)
                if adv_usd > 0.0:
                    pos.adverse_cross_ticks += 1
                    if pos.adverse_cross_start_ts is None:
                        pos.adverse_cross_start_ts = ts_sec
                else:
                    pos.adverse_cross_ticks = 0
                    pos.adverse_cross_start_ts = None
            adv_sec = (ts_sec - pos.adverse_cross_start_ts) if pos.adverse_cross_start_ts is not None else 0.0
            bid_stop_sec = 0.0
            cur_bid = snap.side_book(pos.side).get("best_bid", math.nan)
            if getattr(rule_eval, "r54_params", None) is not None:
                min_b, max_b, tau_min_b = rule_eval.r54_params
                spot_adv_ok = True
                if getattr(rule_eval, "r54_req_adv_spot", False):
                    cl_s = snap.cl_spot if (math.isfinite(snap.cl_spot) and snap.cl_spot > 0) else math.nan
                    if not math.isfinite(cl_s) or snap.strike_price_k <= 0:
                        spot_adv_ok = False
                    else:
                        cl_lead = (cl_s - snap.strike_price_k) if pos.side == "Up" else (snap.strike_price_k - cl_s)
                        spot_adv_ok = cl_lead <= 0.0
                if math.isfinite(cur_bid) and min_b <= cur_bid <= max_b and snap.tau_sec >= tau_min_b and spot_adv_ok:
                    if pos.bid_stop_start_ts is None:
                        pos.bid_stop_start_ts = ts_sec
                    bid_stop_sec = ts_sec - pos.bid_stop_start_ts
                else:
                    pos.bid_stop_start_ts = None
            cur_pred = predictor.predict_side(snap, session, pos.side)
            pos.peak_post_entry_prob = max(pos.peak_post_entry_prob, cur_pred.p_cal)
            r46_persist_sec = 0.0
            if getattr(rule_eval, "r46_params", None) is not None:
                r46_drop, r46_edge, r46_tau, r46_max_p, r46_req_sec = rule_eval.r46_params
                if r46_req_sec > 0.0:
                    r46_ok = (
                        math.isfinite(cur_bid)
                        and cur_bid > 0.0
                        and snap.tau_sec >= r46_tau
                        and (pos.peak_post_entry_prob - cur_pred.p_cal) >= r46_drop
                        and (cur_bid - cur_pred.p_cal) >= r46_edge
                        and (r46_max_p is None or cur_pred.p_cal <= r46_max_p)
                    )
                    if r46_ok:
                        if pos.r46_persist_start_ts is None:
                            pos.r46_persist_start_ts = ts_sec
                        r46_persist_sec = ts_sec - pos.r46_persist_start_ts
                    else:
                        pos.r46_persist_start_ts = None
            ex = evaluate_post_entry_exits(
                snapshot=snap,
                side=pos.side,
                entry_price=pos.entry_price,
                current_model_prob=cur_pred.p_cal,
                peak_post_entry_prob=pos.peak_post_entry_prob,
                config=self.config,
                adverse_cross_ticks=pos.adverse_cross_ticks,
                adverse_cross_sec=adv_sec,
                bid_stop_sec=bid_stop_sec,
                r46_persist_sec=r46_persist_sec,
            )
            if ex.should_exit:
                pos.exit_rule_id = ex.rule_id
                bid_p = snap.side_book(pos.side).get("best_bid", 0.01)
                self.broker.submit_order(
                    SimOrder(
                        order_id=f"{m.window_start}-exit",
                        window_start=m.window_start,
                        side=pos.side,
                        action="SELL",
                        order_type="taker",
                        price=bid_p,
                        usd_amount=pos.cost_usd,
                        shares=pos.shares,
                        created_at_ts=ts_sec,
                        latency_ms=self.broker.latency_ms,
                    )
                )
                exit_submitted = True
            return has_committed_trade, exit_submitted

        if not can_enter or has_committed_trade or self.broker.open_position is not None or self.broker.pending_orders:
            return has_committed_trade, exit_submitted

        # 3. Evaluate candidate entry sides through Predictor + TickConfirmationPipeline
        best_choice = None
        for cand_side in ("Up", "Down"):
            if parity_model is not None:
                px = snap.bn_spot if (self.config.model.prefer_binance_spot and math.isfinite(snap.bn_spot)) else snap.cl_spot
                out = parity_model.compute_probability(px, snap.strike_price_k, snap.tau_sec, max(snap.vol_30s, 1e-6), side=cand_side)
                pred = predictor._build_prediction(snap, cand_side, out.p_raw, out.p_calibrated, out.z_score)
            else:
                pred = predictor.predict_side(snap, session, cand_side)

            if not pred.passes_model_band:
                continue
            tick_dec = rule_eval.evaluate_tick(snap, pred, session)
            if not tick_dec.passed:
                continue
            if (ts_sec - self.broker.last_rejection_ts) < tick_dec.retry_cooldown_sec:
                continue
            if best_choice is None or pred.net_edge > best_choice[0].net_edge:
                best_choice = (pred, tick_dec)

        if best_choice is None:
            return has_committed_trade, exit_submitted

        pred, tick_dec = best_choice
        if self.flat_benchmark_stake_usd is not None:
            raw_stake = float(self.flat_benchmark_stake_usd)
        elif self.sub_initial_base_bet and (session.equity_usd + 1e-9) < self.initial_equity_usd:
            raw_stake = enforce_sub_initial_base_bet(
                equity_usd=session.equity_usd,
                initial_equity_usd=self.initial_equity_usd,
                candidate_stake_usd=self.base_stake_usd,
                base_stake_usd=self.base_stake_usd,
                min_order_usd=self.broker.min_order_usd,
                sub_initial_base_bet=True,
            )
        else:
            comp_state = session.to_compounding_state(
                model_prob=pred.p_cal,
                entry_price=tick_dec.limit_price,
                fee_rate=(calculate_polymarket_5m_crypto_fee(1.0, tick_dec.limit_price) / max(tick_dec.limit_price, 0.01)),
                vol_ratio=snap.vol_ratio,
                top2_ask_liquidity_usd=snap.side_book(pred.side).get("top2_ask_usd", 0.0),
                er_120s=snap.kaufman_er_120s,
            )
            cand_stake = self.config.evaluate_stake(comp_state)
            raw_stake = (
                enforce_sub_initial_base_bet(
                    equity_usd=session.equity_usd,
                    initial_equity_usd=self.initial_equity_usd,
                    candidate_stake_usd=cand_stake,
                    base_stake_usd=self.base_stake_usd,
                    min_order_usd=self.broker.min_order_usd,
                    sub_initial_base_bet=True,
                )
                if self.sub_initial_base_bet
                else cand_stake
            )

        final_stake = apply_rule_sizing_modifiers(raw_stake, snap, pred, self.config, min_order_usd=1.00)
        if self.sub_initial_base_bet:
            final_stake = enforce_sub_initial_base_bet(
                equity_usd=session.equity_usd,
                initial_equity_usd=self.initial_equity_usd,
                candidate_stake_usd=final_stake,
                base_stake_usd=self.base_stake_usd,
                min_order_usd=self.broker.min_order_usd,
                sub_initial_base_bet=True,
            )
        if final_stake < 1.00 or session.equity_usd < final_stake:
            return has_committed_trade, exit_submitted

        shares = final_stake / max(tick_dec.limit_price, 0.01)
        self.broker.submit_order(
            SimOrder(
                order_id=f"{m.window_start}-buy-{i}",
                window_start=m.window_start,
                side=pred.side,
                action="BUY",
                order_type=tick_dec.order_type,
                price=tick_dec.limit_price,
                usd_amount=final_stake,
                shares=shares,
                created_at_ts=ts_sec,
                latency_ms=self.broker.latency_ms,
                model_prob=pred.p_cal,
                expected_edge=pred.net_edge,
                z_score=pred.z_score,
                entry_er_120s=snap.kaufman_er_120s,
            )
        )
        return True, exit_submitted

    def _finalize_window(
        self,
        m: WindowManifestRecord,
        cols: Dict[str, np.ndarray],
        n_rows: int,
        avg_sp: float,
        last_vol_15s: float,
        last_snap: Optional[FeatureSnapshot],
        session: SessionContext,
        predictor: Any,
        trades: List[SimPosition],
        daily_pnl: Dict[str, float],
        equity_curve: List[float],
        panel: Optional[PrecomputedWindowPanel] = None,
    ) -> None:
        if self.broker.pending_orders:
            end_ts = float(m.window_end)
            if self.broker.has_ready_pending(end_ts):
                if panel is not None and panel.has_ladders and n_rows > 0:
                    last_i = n_rows - 1
                    up_b, up_a, dn_b, dn_a, up_ltp_v, dn_ltp_v = panel.row_l2_ladders(last_i)
                    end_res = self.broker.process_pending_tuples(
                        end_ts,
                        up_bids=up_b,
                        up_asks=up_a,
                        down_bids=dn_b,
                        down_asks=dn_a,
                        up_ltp=up_ltp_v,
                        down_ltp=dn_ltp_v,
                    )
                elif cols and n_rows > 0:
                    last_i = n_rows - 1
                    up_b, up_a = _sorted_l2_pairs(cols, last_i, "up")
                    dn_b, dn_a = _sorted_l2_pairs(cols, last_i, "down")
                    end_res = self.broker.process_pending_tuples(
                        end_ts,
                        up_bids=up_b,
                        up_asks=up_a,
                        down_bids=dn_b,
                        down_asks=dn_a,
                        up_ltp=float(cols["up_last_trade_price"][last_i]),
                        down_ltp=float(cols["down_last_trade_price"][last_i]),
                    )
                else:
                    end_res = None
                if end_res and end_res.status == "CLOSED_EARLY":
                    trades.append(end_res)
            self.broker.pending_orders.clear()

        settled = self.broker.settle_open_position(m.winner, float(m.window_end))
        if settled is not None:
            trades.append(settled)

        window_trades = [t for t in trades if t.window_start == m.window_start]
        for wt in window_trades:
            is_win = wt.pnl_usd > 0
            fee_pct = (wt.entry_fee_usd / wt.cost_usd) if wt.cost_usd > 0 else 0.0
            be_wr = wt.entry_price * (1.0 + fee_pct)
            session.record_trade_outcome(
                SettledTradeOutcome(
                    window_start=wt.window_start,
                    settled_ts=wt.settled_at_ts,
                    side=wt.side,
                    is_win=is_win,
                    stake_usd=wt.cost_usd,
                    entry_price=wt.entry_price,
                    fee_usd=wt.entry_fee_usd + wt.exit_fee_usd,
                    pnl_usd=wt.pnl_usd,
                    model_prob=wt.entry_model_prob,
                    be_win_rate=be_wr,
                )
            )
            day_str = datetime.datetime.fromtimestamp(wt.window_start, tz=datetime.timezone.utc).date().isoformat()
            daily_pnl[day_str] = daily_pnl.get(day_str, 0.0) + wt.pnl_usd
            equity_curve.append(session.equity_usd)

        session.record_window_settlement(
            SettledWindowSummary(
                window_start=m.window_start,
                window_end=m.window_end,
                winner=m.winner,
                y_up=1 if m.winner == "Up" else 0,
                avg_spread=avg_sp,
                vol_15s_total_btc=last_vol_15s,
            )
        )
        if last_snap is not None:
            predictor.on_window_settled(last_snap, m.winner, session)

    def run(
        self,
        windows: Sequence[ParsedWindowStream],
        precomputed_panels: Optional[Sequence[PrecomputedWindowPanel]] = None,
        resume_state: Optional[SessionResumeState] = None,
        capture_resume_state: bool = False,
    ) -> SimulationReport:
        if resume_state is not None:
            session = copy.deepcopy(resume_state.session)
            initial_eq = float(resume_state.initial_equity_usd)
            self.broker.rejected_count = int(resume_state.rejected_count)
            trades: List[SimPosition] = list(resume_state.trades)
            equity_curve: List[float] = list(resume_state.equity_curve)
            daily_pnl: Dict[str, float] = dict(resume_state.daily_pnl)
        else:
            session = SessionContext(initial_equity_usd=self.initial_equity_usd)
            initial_eq = self.initial_equity_usd
            trades = []
            equity_curve = [session.equity_usd]
            daily_pnl = {}

        pipeline = CausalFeaturePipeline(session=session) if precomputed_panels is None else None
        panel_by_ws = {p.manifest.window_start: p for p in precomputed_panels} if precomputed_panels is not None else {}
        needs_dynamic_depth = (
            self.config.model.model_id == "M29_NetUtilitySpread"
            or any(r.rule_id == "R41_SlippageBufferGate" for r in self.config.rules)
        )
        has_post_entry_exits = bool(
            self.config.model.early_exit
            or any(
                r.rule_id in ("R44_DynamicProbStop", "R45_ProfitLockTakeProfit", "R46_TrailingProbStop", "R51_SpotCrossHardStop", "R54_PersistedBidStop", "R62_TwapGuardedR46Exit", "R68_TwapVelocityGuardExit")
                for r in self.config.rules
            )
        )
        predictor = create_predictor(self.config.model.model_id)
        rule_eval = MultiRuleEvaluator(self.config)

        # Optional baseline Spot Brownian helper when verifying strict BacktestEngine parity
        parity_model = (
            ProbabilityModel(platt_a=self.config.model.platt_a, platt_b=self.config.model.platt_b, fat_tail_multiplier=1.15)
            if self.parity_spot_only
            else None
        )

        for pw in windows:
            m = pw.manifest
            cols = pw.columns
            panel = panel_by_ws.get(m.window_start)
            if (
                m.rows_emitted == 0
                or m.strike_price_k <= 0
                or m.winner not in ("Up", "Down")
                or (panel is None and not cols)
            ):
                continue

            if panel is not None:
                self.broker.reset_window()
                session.begin_window(m.window_start)
                can_enter, _ = rule_eval.evaluate_pre_entry(m.window_start, session)
                n_rows = len(panel.snapshots)
                has_committed_trade = False
                exit_submitted = False

                if can_enter and n_rows > 0:
                    probe_stake = self.flat_benchmark_stake_usd or max(1.00, 0.10 * session.active_equity_usd)
                    refresh_depth = needs_dynamic_depth and abs(probe_stake - panel.default_stake_for_depth_usd) > 1e-9
                    has_ladders = panel.has_ladders
                    eff_start = float(self.config.effective_entry_start_sec)
                    eff_end = float(self.config.effective_entry_end_sec)
                    for i, snap in enumerate(panel.snapshots):
                        if self.broker.open_position is None and not self.broker.pending_orders:
                            if has_committed_trade:
                                break
                            el_sec = snap.elapsed_sec
                            if el_sec < eff_start or el_sec > eff_end:
                                continue
                        if refresh_depth and self.broker.open_position is None and (not has_committed_trade or self.broker.pending_orders):
                            if has_ladders:
                                up_b, up_a, dn_b, dn_a, _, _ = panel.row_l2_ladders(i)
                            else:
                                up_b, up_a = _sorted_l2_pairs(cols, i, "up")
                                dn_b, dn_a = _sorted_l2_pairs(cols, i, "down")
                            snap = dataclasses.replace(
                                snap,
                                up_book=extract_side_book_metrics(up_b, up_a, stake_usd=probe_stake),
                                down_book=extract_side_book_metrics(dn_b, dn_a, stake_usd=probe_stake),
                            )
                        has_committed_trade, exit_submitted = self._process_tick(
                            i=i,
                            snap=snap,
                            m=m,
                            cols=cols,
                            can_enter=True,
                            has_committed_trade=has_committed_trade,
                            exit_submitted=exit_submitted,
                            session=session,
                            predictor=predictor,
                            rule_eval=rule_eval,
                            parity_model=parity_model,
                            trades=trades,
                            panel=panel,
                            has_post_entry_exits=has_post_entry_exits,
                        )
                        if (
                            not has_post_entry_exits
                            and self.broker.open_position is not None
                            and not self.broker.pending_orders
                        ):
                            break

                last_snap = panel.snapshots[-1] if panel.snapshots else None
                self._finalize_window(
                    m=m,
                    cols=cols,
                    n_rows=n_rows,
                    avg_sp=panel.avg_spread,
                    last_vol_15s=panel.last_vol_15s,
                    last_snap=last_snap,
                    session=session,
                    predictor=predictor,
                    trades=trades,
                    daily_pnl=daily_pnl,
                    equity_curve=equity_curve,
                    panel=panel,
                )
                continue

            if pipeline is None:
                pipeline = CausalFeaturePipeline(session=session)
            self.broker.reset_window()
            pipeline.on_window_start(m.window_start, m.strike_price_k, window_end=m.window_end)
            can_enter, _ = rule_eval.evaluate_pre_entry(m.window_start, session)

            n_rows = len(cols["timestamp_ms"])
            spreads: List[float] = []
            last_vol_15s = 0.0
            last_snap: Optional[FeatureSnapshot] = None
            has_committed_trade = False
            exit_submitted = False

            for i in range(n_rows):
                up_b, up_a = _sorted_l2_pairs(cols, i, "up")
                dn_b, dn_a = _sorted_l2_pairs(cols, i, "down")

                # Estimate nominal depth check stake
                probe_stake = self.flat_benchmark_stake_usd or max(1.00, 0.10 * session.active_equity_usd)
                snap = pipeline.update(
                    timestamp_ms=int(cols["timestamp_ms"][i]),
                    cl_spot=float(cols["cl_spot"][i]),
                    cl_twap_60s=float(cols["cl_twap_60s"][i]),
                    bn_spot=float(cols["bn_spot"][i]),
                    bn_qty=float(cols["bn_qty"][i]),
                    bn_buy_qty=float(cols["bn_buy_qty"][i]),
                    bn_sell_qty=float(cols["bn_sell_qty"][i]),
                    up_bids=up_b,
                    up_asks=up_a,
                    down_bids=dn_b,
                    down_asks=dn_a,
                    up_last_trade_price=float(cols["up_last_trade_price"][i]),
                    down_last_trade_price=float(cols["down_last_trade_price"][i]),
                    stake_for_depth_usd=probe_stake,
                )
                last_snap = snap
                sp = snap.up_book.get("spread", math.nan)
                if math.isfinite(sp) and sp > 0:
                    spreads.append(sp)
                if snap.bn_vol_15s > 0:
                    last_vol_15s = snap.bn_vol_15s

                has_committed_trade, exit_submitted = self._process_tick(
                    i=i,
                    snap=snap,
                    m=m,
                    cols=cols,
                    can_enter=can_enter,
                    has_committed_trade=has_committed_trade,
                    exit_submitted=exit_submitted,
                    session=session,
                    predictor=predictor,
                    rule_eval=rule_eval,
                    parity_model=parity_model,
                    trades=trades,
                    has_post_entry_exits=has_post_entry_exits,
                )

            avg_sp = float(np.mean(spreads)) if spreads else 0.0
            self._finalize_window(
                m=m,
                cols=cols,
                n_rows=n_rows,
                avg_sp=avg_sp,
                last_vol_15s=last_vol_15s,
                last_snap=last_snap,
                session=session,
                predictor=predictor,
                trades=trades,
                daily_pnl=daily_pnl,
                equity_curve=equity_curve,
            )

        # Compute drawdown & KPI metrics
        peak = initial_eq
        max_dd_usd = 0.0
        max_dd_pct = 0.0
        for eq in equity_curve:
            if eq > peak:
                peak = eq
            dd_u = peak - eq
            dd_p = (dd_u / peak * 100.0) if peak > 0 else 0.0
            max_dd_usd = max(max_dd_usd, dd_u)
            max_dd_pct = max(max_dd_pct, dd_p)

        n_trades = len(trades)
        wins = sum(1 for t in trades if t.pnl_usd > 0)
        losses = n_trades - wins
        total_cost = sum(t.cost_usd for t in trades)
        total_fees = sum(t.entry_fee_usd + t.exit_fee_usd for t in trades)
        net_pnl = sum(t.pnl_usd for t in trades)
        roi = (net_pnl / total_cost * 100.0) if total_cost > 0 else 0.0
        val_pnl = (
            sum(t.pnl_usd for t in trades if t.window_start >= self.val_start_ws)
            if self.val_start_ws is not None
            else 0.0
        )

        out_resume = (
            SessionResumeState(
                session=session,
                initial_equity_usd=initial_eq,
                rejected_count=self.broker.rejected_count,
                daily_pnl=daily_pnl,
                equity_curve=equity_curve,
                trades=trades,
            )
            if capture_resume_state
            else None
        )

        return SimulationReport(
            config_id=self.config.config_id,
            model_id=self.config.model.model_id,
            rule_ids=tuple(r.rule_id for r in self.config.rules),
            compounding_ids=tuple(c.compounding_id for c in self.config.compounding),
            initial_equity_usd=initial_eq,
            final_equity_usd=round(session.equity_usd, 4),
            active_equity_usd=round(session.active_equity_usd, 4),
            vault_equity_usd=round(session.vault_equity_usd, 4),
            net_pnl_usd=round(net_pnl, 4),
            roi_pct=round(roi, 3),
            total_cost_usd=round(total_cost, 4),
            total_fees_usd=round(total_fees, 4),
            total_trades=n_trades,
            wins=wins,
            losses=losses,
            win_rate_pct=round((wins / n_trades * 100.0) if n_trades > 0 else 0.0, 2),
            max_drawdown_usd=round(max_dd_usd, 4),
            max_drawdown_pct=round(max_dd_pct, 2),
            fill_rejection_count=self.broker.rejected_count,
            green_days=sum(1 for v in daily_pnl.values() if v > 0),
            red_days=sum(1 for v in daily_pnl.values() if v < 0),
            val_pnl_usd=round(val_pnl, 4),
            daily_pnl={} if (self.slim_report or capture_resume_state) else {k: round(v, 4) for k, v in sorted(daily_pnl.items())},
            equity_curve=[] if (self.slim_report or capture_resume_state) else [round(e, 4) for e in equity_curve],
            trades=[] if (self.slim_report or capture_resume_state) else trades,
            resume_state=out_resume,
        )


_WORKER_WINDOWS: Sequence[ParsedWindowStream] = ()
_WORKER_PANELS: Optional[Sequence[PrecomputedWindowPanel]] = None
_WORKER_RESUME_STATES: Optional[Dict[str, SessionResumeState]] = None


def clear_worker_panels() -> None:
    """Explicitly drop module-level worker globals so parent & forked pages can be released."""
    global _WORKER_WINDOWS, _WORKER_PANELS, _WORKER_RESUME_STATES
    _WORKER_WINDOWS = ()
    _WORKER_PANELS = None
    _WORKER_RESUME_STATES = None


def _init_parallel_worker(
    windows: Sequence[ParsedWindowStream],
    precomputed_panels: Optional[Sequence[PrecomputedWindowPanel]],
    resume_states: Optional[Dict[str, SessionResumeState]] = None,
) -> None:
    global _WORKER_WINDOWS, _WORKER_PANELS, _WORKER_RESUME_STATES
    _WORKER_WINDOWS = windows
    _WORKER_PANELS = precomputed_panels
    _WORKER_RESUME_STATES = resume_states


def _eval_config_worker(
    task: Tuple[ResearchConfiguration, float, float, float, bool, Optional[float], bool, bool, Optional[int], bool, float, bool],
) -> Tuple[str, SimulationReport]:
    (
        cfg,
        initial_equity_usd,
        latency_ms,
        max_slippage,
        allow_partial_fills,
        flat_benchmark_stake_usd,
        parity_spot_only,
        slim_report,
        val_start_ws,
        capture_resume_state,
        base_stake_usd,
        sub_initial_base_bet,
    ) = task
    runner = SessionRunner(
        config=cfg,
        initial_equity_usd=initial_equity_usd,
        latency_ms=latency_ms,
        max_slippage=max_slippage,
        allow_partial_fills=allow_partial_fills,
        flat_benchmark_stake_usd=flat_benchmark_stake_usd,
        parity_spot_only=parity_spot_only,
        slim_report=slim_report,
        val_start_ws=val_start_ws,
        base_stake_usd=base_stake_usd,
        sub_initial_base_bet=sub_initial_base_bet,
    )
    r_state = _WORKER_RESUME_STATES.get(cfg.config_id) if _WORKER_RESUME_STATES is not None else None
    return cfg.config_id, runner.run(
        _WORKER_WINDOWS,
        precomputed_panels=_WORKER_PANELS,
        resume_state=r_state,
        capture_resume_state=capture_resume_state,
    )


def run_configurations_parallel(
    configs: Sequence[ResearchConfiguration],
    windows: Sequence[ParsedWindowStream],
    precomputed_panels: Optional[Sequence[PrecomputedWindowPanel]] = None,
    max_workers: Optional[int] = None,
    initial_equity_usd: float = 20.0,
    latency_ms: float = 400.0,
    max_slippage: float = 0.035,
    allow_partial_fills: bool = False,
    flat_benchmark_stake_usd: Optional[float] = None,
    parity_spot_only: bool = False,
    slim_reports: bool = False,
    val_start_ws: Optional[int] = None,
    capture_resume_states: bool = False,
    resume_states: Optional[Dict[str, SessionResumeState]] = None,
    base_stake_usd: float = 1.00,
    sub_initial_base_bet: bool = False,
    progress_callback: Optional[Callable[[str, SimulationReport], None]] = None,
) -> Dict[str, SimulationReport]:
    """
    Evaluate independent `ResearchConfiguration` candidates concurrently across CPU
    cores via `ProcessPoolExecutor` while sharing immutable `precomputed_panels`.
    """
    if not configs:
        return {}

    panels = precomputed_panels if precomputed_panels is not None else precompute_window_feature_panels(windows)
    workers = max(1, int(max_workers)) if max_workers is not None else max(1, os.cpu_count() or 1)
    workers = min(workers, len(configs))

    results: Dict[str, SimulationReport] = {}
    if workers <= 1:
        for cfg in configs:
            runner = SessionRunner(
                config=cfg,
                initial_equity_usd=initial_equity_usd,
                latency_ms=latency_ms,
                max_slippage=max_slippage,
                allow_partial_fills=allow_partial_fills,
                flat_benchmark_stake_usd=flat_benchmark_stake_usd,
                parity_spot_only=parity_spot_only,
                slim_report=slim_reports,
                val_start_ws=val_start_ws,
                base_stake_usd=base_stake_usd,
                sub_initial_base_bet=sub_initial_base_bet,
            )
            r_state = resume_states.get(cfg.config_id) if resume_states is not None else None
            rep = runner.run(
                windows,
                precomputed_panels=panels,
                resume_state=r_state,
                capture_resume_state=capture_resume_states,
            )
            results[cfg.config_id] = rep
            if progress_callback is not None:
                progress_callback(cfg.config_id, rep)
        return results

    global _WORKER_WINDOWS, _WORKER_PANELS, _WORKER_RESUME_STATES
    tasks = [
        (
            cfg,
            initial_equity_usd,
            latency_ms,
            max_slippage,
            allow_partial_fills,
            flat_benchmark_stake_usd,
            parity_spot_only,
            slim_reports,
            val_start_ws,
            capture_resume_states,
            base_stake_usd,
            sub_initial_base_bet,
        )
        for cfg in configs
    ]

    if "fork" in multiprocessing.get_all_start_methods():
        mp_ctx = multiprocessing.get_context("fork")
        _WORKER_WINDOWS = windows
        _WORKER_PANELS = panels
        _WORKER_RESUME_STATES = resume_states
        gc.collect()
        if hasattr(gc, "freeze"):
            gc.freeze()
        try:
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=workers,
                mp_context=mp_ctx,
            ) as pool:
                futs = [pool.submit(_eval_config_worker, t) for t in tasks]
                for fut in concurrent.futures.as_completed(futs):
                    cfg_id, report = fut.result()
                    results[cfg_id] = report
                    if progress_callback is not None:
                        progress_callback(cfg_id, report)
        finally:
            if hasattr(gc, "unfreeze"):
                gc.unfreeze()
            clear_worker_panels()
        return results

    panel_ladders = {p.manifest.window_start for p in panels if p.has_ladders}
    spawn_windows: Sequence[ParsedWindowStream] = (
        tuple(ParsedWindowStream(manifest=pw.manifest, columns={}) for pw in windows)
        if panels and all(
            (pw.manifest.window_start in panel_ladders)
            for pw in windows
            if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
        )
        else windows
    )
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init_parallel_worker,
        initargs=(spawn_windows, panels, resume_states),
    ) as pool:
        futs = [pool.submit(_eval_config_worker, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futs):
            cfg_id, report = fut.result()
            results[cfg_id] = report
            if progress_callback is not None:
                progress_callback(cfg_id, report)

    return results
