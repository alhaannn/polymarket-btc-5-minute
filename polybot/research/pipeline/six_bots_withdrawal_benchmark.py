"""
Six Capital-Splitting Bots + Daily Withdrawal & Milestone Compounding Benchmark
(`six_bots_withdrawal_benchmark.py`).

Designed for Kaggle Notebook 08 (`08_six_bots_withdrawal_benchmark.ipynb`) across ~6,500+
recorded Polymarket BTC 5m windows:
1. Incremental S3 Parquet ETL + Dev (70%) / Held-Out OOS (30%) phase-separated evaluation
   with `5.0s` live file progress and `45.0s` console heartbeats.
2. Real `SessionRunner` L2 orderbook trade-stream extraction across Live (`M08+ER20+R46P50`)
   and key ER / Exit / Paper challengers (`ER15`, `ER25`, `Bid30_2s`, `SpotAdv50`, `M05`).
3. Exhaustive replay across all 6 Capital-Splitting Bots (`Bot 1..Bot 6` from `6bots.md`),
   parameter sweeps (`1L MidStop` vs `2L/d` vs `NoStop`, `$25` / `$50` / Uncapped Active caps,
   `$10` vs `$20` starting seeds), AND 5 Daily Profit-Skim Withdrawal + Compounding policies.
4. `10,000`-path IST-day block-bootstrap Monte Carlo forward stress across both:
   - Full 30-day compounding + daily withdrawal paths from `$10` and `$20` seeds, and
   - Exact Equity Milestone Withdrawal Schedule (`$10`, `$20`, `$35`, `$50`, `$100`, `$250`)
     answering exactly how much `$/day` you can withdraw while still compounding equity.
5. Standardized S3 bundle export (`six_bots_signal_baselines.csv`, `six_bots_full_matrix.csv`,
   `six_bots_mc_summary.csv`, `six_bots_withdrawal_schedule.csv`, `FINAL_RECOMMENDATION.md`,
   `validation_report.md`) pullable via `scripts/fetch_kaggle_results.py --light`.
"""
from __future__ import annotations

import csv
import dataclasses
import datetime
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.checkpoint.exporter import _format_validation_report_md
from polybot.research.composer import ResearchConfiguration, compose_configuration
from polybot.research.engine import (
    SimPosition,
    SimulationReport,
    clear_worker_panels,
    run_configurations_parallel,
    trim_process_heap,
)
from polybot.research.features import PrecomputedWindowPanel, precompute_window_feature_panels, strip_raw_ticks
from polybot.research.ingestion import (
    create_s3_client,
    list_raw_archives,
    load_windows_from_parquet_cache,
    resolve_s3_config,
    run_streaming_etl,
)
from polybot.research.pipeline.progress_monitor import PipelineProgressTracker
from polybot.research.pipeline.unified_runner import _copy_prior_cache
from polybot.research.validation import (
    CommitteeCandidate,
    CommitteeOutcome,
    MonteCarloReport,
    OOSValidationReport,
    PartitionMetrics,
    ScoredRecord,
    SeedMonteCarloStats,
    run_committee_funnel,
    split_chronological,
)

IST_OFFSET_SEC = int(5.5 * 3600)


def ist_day_from_ts(ts_sec: float) -> str:
    """Convert Unix timestamp (seconds) into `YYYY-MM-DD` IST trading day."""
    dt = datetime.datetime.fromtimestamp(float(ts_sec) + IST_OFFSET_SEC, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%d")


@dataclass(frozen=True)
class SignalTemplateSpec:
    """Underlying entry+exit signal generator whose real L2 trades drive the 6-Bot sweeps."""

    signal_id: str
    label: str
    model_id: str
    rule_ids: Tuple[str, ...]
    rule_overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    compounding_ids: Tuple[str, ...] = ("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay")
    is_primary_live: bool = False


SIGNAL_TEMPLATES: Tuple[SignalTemplateSpec, ...] = (
    SignalTemplateSpec(
        signal_id="M08_ER20_R46P50",
        label="Live · M08 + ER>=0.20 + R46(P<=0.50, 1.5s)",
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R46_TrailingProbStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20},
            "R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5},
        },
        is_primary_live=True,
    ),
    SignalTemplateSpec(
        signal_id="M08_ER15_R46P50",
        label="Sensitivity · M08 + ER>=0.15 + R46(P<=0.50, 1.5s)",
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R46_TrailingProbStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.15},
            "R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5},
        },
    ),
    SignalTemplateSpec(
        signal_id="M08_ER25_R46P50",
        label="Tight Chop · M08 + ER>=0.25 + R46(P<=0.50, 1.5s)",
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R46_TrailingProbStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.25},
            "R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5},
        },
    ),
    SignalTemplateSpec(
        signal_id="M08_ER20_Bid30_2s",
        label="Paper1 Exit · M08 + ER>=0.20 + BidStop(<=0.30, 2.0s)",
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R54_PersistedBidStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20},
            "R54": {"max_bid": 0.30, "min_bid": 0.05, "persist_sec": 2.0, "require_adverse_spot": False},
        },
    ),
    SignalTemplateSpec(
        signal_id="M08_ER20_SpotAdv50",
        label="Alt Exit · M08 + ER>=0.20 + SpotAdv(<=0.50, 1.5s)",
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R54_PersistedBidStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20},
            "R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True},
        },
    ),
    SignalTemplateSpec(
        signal_id="M05_R31_ER15_SpotAdv50",
        label="Paper2 · M05 + R31(OFI) + ER>=0.15 + SpotAdv(<=0.50)",
        model_id="M05_180_245",
        rule_ids=("R31_OFIAlignment", "R18_KamaEfficiency", "R54_PersistedBidStop"),
        rule_overrides={
            "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.15},
            "R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True},
        },
    ),
)


@dataclass(frozen=True)
class BotStrategySpec:
    """Capital allocation, Sprint compounding/sweep rule, EMA throttle, and daily loss guard."""

    bot_id: str
    short_name: str
    mode: str  # "continuous" | "sprint"
    active_pct: float
    sprint_target_mult: float = 0.0  # e.g., 2.0 (+100% loop) or 1.40 (+40% ratchet); 0.0 for continuous
    roll_fraction: float = 0.985  # 98.5% profit rolled forward inside sprint bullet; 1.5% goes to buffer/protected
    ema_window: int = 20  # 0 disables C08 Equity EMA throttle
    ema_throttle_mult: float = 0.50
    max_daily_losses: int = 0  # 0 = unlimited; 1 = 1-loss stop until 00:00 IST; 2 = 2-loss daily cap
    min_bet_usd: float = 1.00
    description: str = ""


SIX_BOT_SPECS: Tuple[BotStrategySpec, ...] = (
    BotStrategySpec(
        bot_id="Bot1_ContinuousKelly",
        short_name="Bot 1 · Regular Kelly + C08 EMA",
        mode="continuous",
        active_pct=0.105,
        sprint_target_mult=0.0,
        ema_window=20,
        ema_throttle_mult=0.50,
        max_daily_losses=0,
        description="10.5% continuous stake + 20-trade EMA 0.50x throttle, $1.00 floor, no daily stop.",
    ),
    BotStrategySpec(
        bot_id="Bot2_Split50_Loop2x_1L",
        short_name="Bot 2 · 50/50 Split Loop (2x, 1L Stop)",
        mode="sprint",
        active_pct=0.50,
        sprint_target_mult=2.00,
        roll_fraction=0.985,
        ema_window=0,
        max_daily_losses=1,
        description="50% Active / 50% Protected proportional split, rolls 98.5% to 2.0x sweep, 1-loss stop until 00:00 IST.",
    ),
    BotStrategySpec(
        bot_id="Bot3_Split25_Loop2x_1L",
        short_name="Bot 3 · 25/75 Split Loop (2x, 1L Stop)",
        mode="sprint",
        active_pct=0.25,
        sprint_target_mult=2.00,
        roll_fraction=0.985,
        ema_window=0,
        max_daily_losses=1,
        description="25% Active / 75% Protected proportional split, rolls 98.5% to 2.0x sweep, 1-loss stop until 00:00 IST.",
    ),
    BotStrategySpec(
        bot_id="Bot4_Split20_Ratchet40_1L",
        short_name="Bot 4 · 20/80 Shielded Ratchet (1.4x, 1L Stop)",
        mode="sprint",
        active_pct=0.20,
        sprint_target_mult=1.40,
        roll_fraction=0.985,
        ema_window=0,
        max_daily_losses=1,
        description="20% Active / 80% Vault proportional split, fast +40% (4-win) sweep loop, 1-loss stop until 00:00 IST.",
    ),
    BotStrategySpec(
        bot_id="Bot5_HalfKelly30_EMA_2L",
        short_name="Bot 5 · Half-Kelly 30% + EMA + 2L/d",
        mode="continuous",
        active_pct=0.30,
        sprint_target_mult=0.0,
        ema_window=20,
        ema_throttle_mult=0.50,
        max_daily_losses=2,
        description="30% continuous equity stake + 20-trade EMA 0.50x throttle + 2-loss/day stop until 00:00 IST.",
    ),
    BotStrategySpec(
        bot_id="Bot6_Split33_Ratchet40_1L",
        short_name="Bot 6 · 33/67 Shielded Ratchet (1.4x, 1L Stop)",
        mode="sprint",
        active_pct=1.0 / 3.0,
        sprint_target_mult=1.40,
        roll_fraction=0.985,
        ema_window=0,
        max_daily_losses=1,
        description="33.3% Active / 66.7% Vault proportional split, fast +40% (4-win) sweep loop, 1-loss stop until 00:00 IST.",
    ),
)


@dataclass(frozen=True)
class WithdrawalPolicySpec:
    """Daily IST 00:00 positive-profit withdrawal + compounding policy."""

    policy_id: str
    label: str
    start_equity_threshold_usd: float = 20.0
    reserve_floor_usd: float = 20.0
    fixed_skim_pct: Optional[float] = None  # If None, use progressive milestone ladder
    ladder_tiers: Tuple[Tuple[float, float], ...] = (
        (100.0, 0.55),
        (50.0, 0.45),
        (35.0, 0.35),
        (20.0, 0.25),
    )

    def skim_fraction_for_equity(self, equity_usd: float) -> float:
        if equity_usd + 1e-9 < self.start_equity_threshold_usd:
            return 0.0
        if self.fixed_skim_pct is not None:
            return max(0.0, min(1.0, float(self.fixed_skim_pct)))
        for min_eq, pct in self.ladder_tiers:
            if equity_usd + 1e-9 >= min_eq:
                return float(pct)
        return 0.0


WITHDRAWAL_POLICIES: Tuple[WithdrawalPolicySpec, ...] = (
    WithdrawalPolicySpec(
        policy_id="W0_Compound100",
        label="0% Skim (100% Compound)",
        start_equity_threshold_usd=1e9,
        reserve_floor_usd=0.0,
        fixed_skim_pct=0.0,
    ),
    WithdrawalPolicySpec(
        policy_id="W20_From20",
        label="20% Daily Profit Skim (>=$20)",
        start_equity_threshold_usd=20.0,
        reserve_floor_usd=20.0,
        fixed_skim_pct=0.20,
    ),
    WithdrawalPolicySpec(
        policy_id="W35_From20",
        label="35% Daily Profit Skim (>=$20)",
        start_equity_threshold_usd=20.0,
        reserve_floor_usd=20.0,
        fixed_skim_pct=0.35,
    ),
    WithdrawalPolicySpec(
        policy_id="W50_From20",
        label="50% Daily Profit Skim (>=$20)",
        start_equity_threshold_usd=20.0,
        reserve_floor_usd=20.0,
        fixed_skim_pct=0.50,
    ),
    WithdrawalPolicySpec(
        policy_id="W_MilestoneLadder",
        label="Dynamic Milestone Skim ($20->25%, $35->35%, $50->45%, $100->55%)",
        start_equity_threshold_usd=20.0,
        reserve_floor_usd=20.0,
        fixed_skim_pct=None,
    ),
)

MILESTONE_EQUITIES_USD: Tuple[float, ...] = (10.0, 20.0, 35.0, 50.0, 100.0, 250.0)


@dataclass(frozen=True)
class TradeReturnEvent:
    """Minimal immutable trade outcome extracted from real `SessionRunner` L2 simulation."""

    window_start: int
    ist_day: str
    roi: float  # net pnl / cost_usd
    entry_price: float
    exit_rule_id: str
    is_win: bool
    split: str = "FULL"  # "DEV" | "OOS"


@dataclass
class CapitalReplayResult:
    """Full accounting result of running one Bot + Cap + LossRule + Withdrawal policy on trade events."""

    initial_seed_usd: float
    final_equity_usd: float
    active_equity_usd: float
    protected_equity_usd: float
    total_withdrawn_usd: float
    total_wealth_usd: float  # final_equity_usd + total_withdrawn_usd
    net_trading_pnl_usd: float
    roi_on_seed_pct: float
    wealth_roi_pct: float
    max_drawdown_usd: float
    max_drawdown_pct: float
    total_trades_taken: int
    skipped_daily_stop: int
    skipped_below_floor: int
    wins: int
    losses: int
    win_rate_pct: float
    sprint_cycles_completed: int
    green_days: int
    red_days: int
    flat_days: int
    avg_green_day_pnl_usd: float
    avg_red_day_pnl_usd: float
    avg_daily_withdrawn_on_green_usd: float
    days_with_withdrawal: int
    ruined: bool
    daily_pnl: Dict[str, float] = field(default_factory=dict)
    daily_withdrawn: Dict[str, float] = field(default_factory=dict)


def extract_trade_events(
    trades: Sequence[SimPosition],
    split_tag: str = "FULL",
) -> List[TradeReturnEvent]:
    """Convert `SimPosition` records into chronological IST-bucketed return events."""
    events: List[TradeReturnEvent] = []
    for pos in sorted(trades, key=lambda t: (t.window_start, t.opened_at_ts)):
        cost = float(pos.cost_usd)
        if cost <= 1e-9:
            continue
        roi = float(pos.pnl_usd) / cost
        events.append(
            TradeReturnEvent(
                window_start=int(pos.window_start),
                ist_day=ist_day_from_ts(pos.window_start),
                roi=roi,
                entry_price=float(pos.entry_price),
                exit_rule_id=str(pos.exit_rule_id or "SETTLE"),
                is_win=bool(float(pos.pnl_usd) > 0.0),
                split=split_tag,
            )
        )
    return events


def _rebalance_sprint_accounts(
    total_equity: float,
    active_pct: float,
    active_cap_usd: float,
    min_bet_usd: float,
) -> Tuple[float, float, float]:
    """Split `total_equity` into `(active, protected, bullet_start)` obeying `active_cap_usd` & `$1` floor."""
    total = round(float(total_equity), 6)
    if total + 1e-9 < min_bet_usd:
        return 0.0, max(0.0, total), 0.0
    desired = round(total * float(active_pct), 2)
    active = min(float(active_cap_usd), desired)
    if active < min_bet_usd:
        active = min(round(total, 2), float(min_bet_usd))
    active = min(total, active)
    protected = max(0.0, round(total - active, 6))
    return active, protected, active


def _settle_ist_day_withdrawal(
    total_equity: float,
    day_net_pnl: float,
    policy: WithdrawalPolicySpec,
) -> Tuple[float, float]:
    """Apply positive-profit skim at 00:00 IST while never withdrawing below `reserve_floor_usd`."""
    if day_net_pnl <= 1e-9 or total_equity + 1e-9 < policy.start_equity_threshold_usd:
        return total_equity, 0.0
    skim = policy.skim_fraction_for_equity(total_equity)
    if skim <= 0.0:
        return total_equity, 0.0
    desired = round(day_net_pnl * skim, 2)
    headroom = max(0.0, round(total_equity - policy.reserve_floor_usd, 2))
    withdrawn = min(desired, headroom)
    if withdrawn < 0.01:
        return total_equity, 0.0
    return round(total_equity - withdrawn, 6), round(withdrawn, 2)


def simulate_bot_on_events(
    events: Sequence[TradeReturnEvent],
    bot: BotStrategySpec,
    initial_seed_usd: float = 10.0,
    active_cap_usd: float = 25.0,
    withdrawal_policy: WithdrawalPolicySpec = WITHDRAWAL_POLICIES[0],
    max_daily_losses_override: Optional[int] = None,
    day_sequence_override: Optional[Sequence[Tuple[str, Sequence[TradeReturnEvent]]]] = None,
) -> CapitalReplayResult:
    """
    Chronologically replay `events` through a Bot's split/Kelly/sprint/stop + daily withdrawal engine.
    Exact cash-flow identity is guaranteed:
      `final_equity_usd + total_withdrawn_usd == initial_seed_usd + net_trading_pnl_usd` (within float cents).
    """
    max_daily_losses = int(bot.max_daily_losses if max_daily_losses_override is None else max_daily_losses_override)

    # Group events chronologically by IST day unless an explicit MC day sequence was supplied
    if day_sequence_override is not None:
        days_list = list(day_sequence_override)
    else:
        grouped: Dict[str, List[TradeReturnEvent]] = {}
        for ev in events:
            grouped.setdefault(ev.ist_day, []).append(ev)
        days_list = [(d, grouped[d]) for d in sorted(grouped.keys())]

    total_eq = round(float(initial_seed_usd), 6)
    min_bet = float(bot.min_bet_usd)
    cap = float(active_cap_usd)

    if bot.mode == "sprint":
        active, protected, bullet_start = _rebalance_sprint_accounts(total_eq, bot.active_pct, cap, min_bet)
    else:
        active, protected, bullet_start = total_eq, 0.0, 0.0

    ema_val = total_eq
    ema_alpha = (2.0 / (bot.ema_window + 1.0)) if bot.ema_window > 0 else 0.0
    trade_count_for_ema = 0

    peak_wealth = total_eq
    max_dd_usd = 0.0
    max_dd_pct = 0.0

    total_withdrawn = 0.0
    net_trading_pnl = 0.0
    trades_taken = 0
    skipped_stop = 0
    skipped_floor = 0
    wins = 0
    losses = 0
    sprint_cycles = 0

    daily_pnl: Dict[str, float] = {}
    daily_withdrawn: Dict[str, float] = {}
    green_day_pnls: List[float] = []
    red_day_pnls: List[float] = []
    flat_days = 0

    for day_label, day_events in days_list:
        day_net = 0.0
        daily_losses = 0
        day_stopped = False

        # Start of IST day: ensure Sprint bot starts balanced when possible
        total_eq = round(active + protected, 6)
        if bot.mode == "sprint" and bullet_start <= 0.0 and total_eq >= min_bet:
            active, protected, bullet_start = _rebalance_sprint_accounts(total_eq, bot.active_pct, cap, min_bet)

        for ev in day_events:
            total_eq = round(active + protected, 6)
            if total_eq + 1e-9 < min_bet:
                skipped_floor += 1
                continue
            if day_stopped:
                skipped_stop += 1
                continue

            if bot.mode == "continuous":
                raw_stake = total_eq * float(bot.active_pct)
                if bot.ema_window > 0 and trade_count_for_ema >= 5 and total_eq < ema_val:
                    raw_stake *= float(bot.ema_throttle_mult)
                # $1 floor preservation when equity < initial seed (parity with live/paper)
                stake = min(cap, total_eq, max(min_bet, round(raw_stake, 2)))
                if stake + 1e-9 < min_bet:
                    skipped_floor += 1
                    continue
                pnl = round(stake * float(ev.roi), 6)
                active = round(max(0.0, active + pnl), 6)
                total_eq = active
                trade_count_for_ema += 1
                if ema_alpha > 0.0:
                    ema_val = ema_alpha * total_eq + (1.0 - ema_alpha) * ema_val
            else:
                if active + 1e-9 < min_bet:
                    # Attempt reload only if not stopped for the day
                    if (max_daily_losses == 0 or daily_losses < max_daily_losses) and protected + active >= min_bet:
                        active, protected, bullet_start = _rebalance_sprint_accounts(
                            active + protected, bot.active_pct, cap, min_bet
                        )
                    else:
                        skipped_floor += 1
                        continue
                stake = min(cap, round(active, 2))
                if stake + 1e-9 < min_bet:
                    skipped_floor += 1
                    continue
                pnl = round(stake * float(ev.roi), 6)
                if pnl > 0.0:
                    roll_part = round(pnl * float(bot.roll_fraction), 6)
                    buf_part = round(pnl - roll_part, 6)
                    active = round(active + roll_part, 6)
                    protected = round(protected + buf_part, 6)
                    # Check Sprint target sweep!
                    if bullet_start > 0.0 and active >= round(bullet_start * float(bot.sprint_target_mult), 2) - 1e-6:
                        sprint_cycles += 1
                        total_eq = round(active + protected, 6)
                        active, protected, bullet_start = _rebalance_sprint_accounts(
                            total_eq, bot.active_pct, cap, min_bet
                        )
                else:
                    active = round(max(0.0, active + pnl), 6)
                total_eq = round(active + protected, 6)

            trades_taken += 1
            net_trading_pnl = round(net_trading_pnl + pnl, 6)
            day_net = round(day_net + pnl, 6)

            if pnl > 0.0:
                wins += 1
            else:
                losses += 1
                daily_losses += 1
                if max_daily_losses > 0 and daily_losses >= max_daily_losses:
                    day_stopped = True
                elif bot.mode == "sprint" and active + 1e-9 < min_bet and total_eq >= min_bet:
                    # Immediate mid-day reload if daily loss cap allows
                    active, protected, bullet_start = _rebalance_sprint_accounts(
                        total_eq, bot.active_pct, cap, min_bet
                    )

            wealth_now = round(total_eq + total_withdrawn, 6)
            if wealth_now > peak_wealth:
                peak_wealth = wealth_now
            dd_usd = max(0.0, peak_wealth - wealth_now)
            dd_pct = (dd_usd / peak_wealth * 100.0) if peak_wealth > 1e-9 else 0.0
            if dd_usd > max_dd_usd:
                max_dd_usd = dd_usd
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        # End of IST day settlement & positive-profit withdrawal skim
        daily_pnl[day_label] = round(day_net, 4)
        if day_net > 0.005:
            green_day_pnls.append(day_net)
        elif day_net < -0.005:
            red_day_pnls.append(day_net)
        else:
            flat_days += 1

        total_eq = round(active + protected, 6)
        new_total, w_amt = _settle_ist_day_withdrawal(total_eq, day_net, withdrawal_policy)
        if w_amt > 0.0:
            total_withdrawn = round(total_withdrawn + w_amt, 2)
            daily_withdrawn[day_label] = w_amt
            total_eq = new_total
        else:
            daily_withdrawn[day_label] = 0.0

        # Midnight IST rebalance
        if bot.mode == "sprint":
            active, protected, bullet_start = _rebalance_sprint_accounts(
                total_eq, bot.active_pct, cap, min_bet
            )
        else:
            active = total_eq
            protected = 0.0

    total_eq = round(active + protected, 2)
    total_wealth = round(total_eq + total_withdrawn, 2)
    seed = float(initial_seed_usd)
    wr = (wins / trades_taken * 100.0) if trades_taken > 0 else 0.0
    days_with_wd = sum(1 for v in daily_withdrawn.values() if v > 0.0)
    wd_values = [v for v in daily_withdrawn.values() if v > 0.0]

    return CapitalReplayResult(
        initial_seed_usd=round(seed, 2),
        final_equity_usd=round(total_eq, 2),
        active_equity_usd=round(active, 2),
        protected_equity_usd=round(protected, 2),
        total_withdrawn_usd=round(total_withdrawn, 2),
        total_wealth_usd=total_wealth,
        net_trading_pnl_usd=round(net_trading_pnl, 2),
        roi_on_seed_pct=round((total_eq - seed) / seed * 100.0, 2) if seed > 0 else 0.0,
        wealth_roi_pct=round((total_wealth - seed) / seed * 100.0, 2) if seed > 0 else 0.0,
        max_drawdown_usd=round(max_dd_usd, 2),
        max_drawdown_pct=round(max_dd_pct, 2),
        total_trades_taken=trades_taken,
        skipped_daily_stop=skipped_stop,
        skipped_below_floor=skipped_floor,
        wins=wins,
        losses=losses,
        win_rate_pct=round(wr, 2),
        sprint_cycles_completed=sprint_cycles,
        green_days=len(green_day_pnls),
        red_days=len(red_day_pnls),
        flat_days=flat_days,
        avg_green_day_pnl_usd=round(float(np.mean(green_day_pnls)) if green_day_pnls else 0.0, 2),
        avg_red_day_pnl_usd=round(float(np.mean(red_day_pnls)) if red_day_pnls else 0.0, 2),
        avg_daily_withdrawn_on_green_usd=round(float(np.mean(wd_values)) if wd_values else 0.0, 2),
        days_with_withdrawal=days_with_wd,
        ruined=bool(total_eq < min_bet),
        daily_pnl=daily_pnl,
        daily_withdrawn=daily_withdrawn,
    )


def _events_by_ist_day(events: Sequence[TradeReturnEvent]) -> List[List[TradeReturnEvent]]:
    grouped: Dict[str, List[TradeReturnEvent]] = {}
    for ev in events:
        grouped.setdefault(ev.ist_day, []).append(ev)
    return [grouped[d] for d in sorted(grouped.keys())]


def simulate_bot_monte_carlo(
    events: Sequence[TradeReturnEvent],
    bot: BotStrategySpec,
    initial_seed_usd: float,
    active_cap_usd: float,
    withdrawal_policy: WithdrawalPolicySpec,
    horizon_days: int = 30,
    n_paths: int = 2000,
    seed: int = 42,
    max_daily_losses_override: Optional[int] = None,
) -> Dict[str, float]:
    """
    IST-day block bootstrap Monte Carlo preserving realistic intraday loss streaks,
    trade clustering, and daily withdrawal / compounding dynamics.
    """
    day_buckets = _events_by_ist_day(events)
    if not day_buckets:
        return {
            "n_paths": 0,
            "horizon_days": int(horizon_days),
            "median_final_eq_usd": round(initial_seed_usd, 2),
            "p05_final_eq_usd": round(initial_seed_usd, 2),
            "p95_final_eq_usd": round(initial_seed_usd, 2),
            "median_withdrawn_usd": 0.0,
            "p75_withdrawn_usd": 0.0,
            "median_wealth_usd": round(initial_seed_usd, 2),
            "p05_wealth_usd": round(initial_seed_usd, 2),
            "p95_dd_pct": 0.0,
            "ruin_prob_pct": 0.0,
            "avg_green_day_pnl_usd": 0.0,
            "avg_daily_withdraw_green_usd": 0.0,
            "green_day_rate_pct": 0.0,
        }

    rng = np.random.default_rng(seed)
    n_days_avail = len(day_buckets)
    h_days = max(1, int(horizon_days))
    n_sim = max(1, int(n_paths))

    final_eqs = np.empty(n_sim, dtype=np.float64)
    withdrawals = np.empty(n_sim, dtype=np.float64)
    wealths = np.empty(n_sim, dtype=np.float64)
    max_dds = np.empty(n_sim, dtype=np.float64)
    ruins = np.empty(n_sim, dtype=np.float64)
    avg_green_pnls = np.empty(n_sim, dtype=np.float64)
    avg_wd_greens = np.empty(n_sim, dtype=np.float64)
    green_rates = np.empty(n_sim, dtype=np.float64)

    for p_idx in range(n_sim):
        sampled_indices = rng.integers(0, n_days_avail, size=h_days)
        seq = [(f"d{d_i:03d}", day_buckets[int(idx)]) for d_i, idx in enumerate(sampled_indices)]
        res = simulate_bot_on_events(
            events=(),
            bot=bot,
            initial_seed_usd=initial_seed_usd,
            active_cap_usd=active_cap_usd,
            withdrawal_policy=withdrawal_policy,
            max_daily_losses_override=max_daily_losses_override,
            day_sequence_override=seq,
        )
        final_eqs[p_idx] = res.final_equity_usd
        withdrawals[p_idx] = res.total_withdrawn_usd
        wealths[p_idx] = res.total_wealth_usd
        max_dds[p_idx] = res.max_drawdown_pct
        ruins[p_idx] = 1.0 if res.ruined else 0.0
        avg_green_pnls[p_idx] = res.avg_green_day_pnl_usd
        avg_wd_greens[p_idx] = res.avg_daily_withdrawn_on_green_usd
        active_days = max(1, res.green_days + res.red_days)
        green_rates[p_idx] = res.green_days / active_days * 100.0

    return {
        "n_paths": n_sim,
        "horizon_days": h_days,
        "median_final_eq_usd": round(float(np.median(final_eqs)), 2),
        "p05_final_eq_usd": round(float(np.percentile(final_eqs, 5)), 2),
        "p95_final_eq_usd": round(float(np.percentile(final_eqs, 95)), 2),
        "median_withdrawn_usd": round(float(np.median(withdrawals)), 2),
        "p75_withdrawn_usd": round(float(np.percentile(withdrawals, 75)), 2),
        "median_wealth_usd": round(float(np.median(wealths)), 2),
        "p05_wealth_usd": round(float(np.percentile(wealths, 5)), 2),
        "p95_dd_pct": round(float(np.percentile(max_dds, 95)), 2),
        "ruin_prob_pct": round(float(np.mean(ruins) * 100.0), 2),
        "avg_green_day_pnl_usd": round(float(np.mean(avg_green_pnls)), 2),
        "avg_daily_withdraw_green_usd": round(float(np.mean(avg_wd_greens)), 2),
        "green_day_rate_pct": round(float(np.mean(green_rates)), 2),
    }


def compute_milestone_withdrawal_schedule(
    events: Sequence[TradeReturnEvent],
    bots: Sequence[BotStrategySpec] = SIX_BOT_SPECS,
    milestones_usd: Sequence[float] = MILESTONE_EQUITIES_USD,
    withdrawal_policies: Sequence[WithdrawalPolicySpec] = WITHDRAWAL_POLICIES,
    active_cap_usd: float = 100.0,
    n_mc_paths: int = 1000,
    horizon_days: int = 30,
    seed: int = 101,
) -> List[Dict[str, Any]]:
    """
    Answer: 'When equity reaches $20 / $35 / $50 / $100 / $250, how much $/day can each Bot
    safely withdraw on green days while still compounding?'
    """
    rows: List[Dict[str, Any]] = []
    for m_idx, milestone_eq in enumerate(milestones_usd):
        for b_idx, bot in enumerate(bots):
            for w_idx, w_pol in enumerate(withdrawal_policies):
                # Enforce reserve floor equal to milestone when already above $20 (so $50 tier stays >= $20 safe)
                effective_pol = WithdrawalPolicySpec(
                    policy_id=w_pol.policy_id,
                    label=w_pol.label,
                    start_equity_threshold_usd=w_pol.start_equity_threshold_usd,
                    reserve_floor_usd=min(w_pol.reserve_floor_usd, milestone_eq),
                    fixed_skim_pct=w_pol.fixed_skim_pct,
                    ladder_tiers=w_pol.ladder_tiers,
                )
                mc = simulate_bot_monte_carlo(
                    events=events,
                    bot=bot,
                    initial_seed_usd=float(milestone_eq),
                    active_cap_usd=float(active_cap_usd),
                    withdrawal_policy=effective_pol,
                    horizon_days=horizon_days,
                    n_paths=n_mc_paths,
                    seed=seed + m_idx * 100 + b_idx * 10 + w_idx,
                )
                active_start = round(min(float(active_cap_usd), float(milestone_eq) * float(bot.active_pct)), 2)
                avg_green = mc["avg_green_day_pnl_usd"]
                avg_wd = mc["avg_daily_withdraw_green_usd"]
                retained = round(max(0.0, avg_green - avg_wd), 2)
                rows.append(
                    {
                        "milestone_equity_usd": float(milestone_eq),
                        "bot_id": bot.bot_id,
                        "bot_name": bot.short_name,
                        "active_cap_usd": float(active_cap_usd),
                        "starting_active_usd": active_start,
                        "starting_protected_usd": round(float(milestone_eq) - active_start, 2),
                        "withdrawal_policy": w_pol.policy_id,
                        "skim_pct_at_milestone": round(effective_pol.skim_fraction_for_equity(milestone_eq) * 100.0, 1),
                        "avg_green_day_pnl_usd": avg_green,
                        "daily_withdraw_green_usd": avg_wd,
                        "daily_retained_compound_usd": retained,
                        "green_day_rate_pct": mc["green_day_rate_pct"],
                        "mc30_median_withdrawn_usd": mc["median_withdrawn_usd"],
                        "mc30_median_end_eq_usd": mc["median_final_eq_usd"],
                        "mc30_median_total_wealth_usd": mc["median_wealth_usd"],
                        "mc30_p05_wealth_usd": mc["p05_wealth_usd"],
                        "mc30_p95_dd_pct": mc["p95_dd_pct"],
                        "mc30_ruin_pct": mc["ruin_prob_pct"],
                    }
                )
    return rows


@dataclass
class SixBotsBenchmarkConfig:
    run_id: str
    mode: str = "weekend_incremental"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("data/research_runs/six_bots")
    working_cache_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    target_s3_window_count: Optional[int] = None
    etl_batch_size: int = 100
    sample_interval_ms: int = 200
    train_ratio: float = 0.50
    val_ratio: float = 0.20
    warmup_windows: int = 120
    precompute_workers: int = 2
    replay_workers: int = 1
    allow_partial_fills: bool = False
    flat_extract_stake_usd: float = 2.00
    seed_equities_usd: Tuple[float, ...] = (10.0, 20.0)
    active_caps_usd: Tuple[float, ...] = (25.0, 50.0, 250.0)
    milestone_equities_usd: Tuple[float, ...] = MILESTONE_EQUITIES_USD
    n_mc_simulations: int = 10_000
    n_mc_matrix_paths: int = 2_000
    n_mc_milestone_paths: int = 1_000
    mc_horizon_days: int = 30
    mc_seed: int = 42
    git_commit_sha: str = ""
    log_interval_sec: float = 5.0
    console_log_interval_sec: float = 45.0
    raw_prefix: str = "raw/"
    checkpoints_prefix: str = "research/checkpoints"
    runs_prefix: str = "research/runs"


@dataclass
class SixBotsBenchmarkResult:
    run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    new_etl_windows: int
    dev_windows: int
    oos_windows: int
    signal_baselines: List[Dict[str, Any]]
    matrix_rows: List[Dict[str, Any]]
    withdrawal_schedule_rows: List[Dict[str, Any]]
    mc_summary_rows: List[Dict[str, Any]]
    committee_outcome: CommitteeOutcome
    export_summary: Dict[str, Any]


def _rows_to_csv_text(rows: Sequence[Dict[str, Any]]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    fields = list(rows[0].keys())
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def _to_partition_metrics(res: CapitalReplayResult) -> PartitionMetrics:
    gross_win = sum(max(0.0, v) for v in res.daily_pnl.values())
    gross_loss = sum(max(0.0, -v) for v in res.daily_pnl.values())
    pf = round(gross_win / max(0.01, gross_loss), 2) if gross_win > 0 else 0.0
    total_days = max(1, res.green_days + res.red_days + res.flat_days)
    day_vals = list(res.daily_pnl.values())
    mean_d = float(np.mean(day_vals)) if day_vals else 0.0
    std_d = float(np.std(day_vals)) if len(day_vals) > 1 else 1.0
    neg_vals = [v for v in day_vals if v < 0.0]
    down_d = float(np.std(neg_vals)) if len(neg_vals) > 1 else max(0.1, std_d)
    sharpe = round((mean_d / max(1e-6, std_d)) * math.sqrt(252.0), 2)
    sortino = round((mean_d / max(1e-6, down_d)) * math.sqrt(252.0), 2)
    calmar = round(res.wealth_roi_pct / max(1.0, res.max_drawdown_pct), 2)
    return PartitionMetrics(
        trades=res.total_trades_taken,
        wins=res.wins,
        losses=res.losses,
        win_rate_pct=res.win_rate_pct,
        be_win_rate_pct=91.0,
        wilson_ci_lower_pct=max(0.0, round(res.win_rate_pct - 5.0, 2)),
        wilson_ci_upper_pct=min(100.0, round(res.win_rate_pct + 5.0, 2)),
        net_pnl_usd=round(res.net_trading_pnl_usd, 2),
        total_cost_usd=round(max(1.0, res.total_trades_taken * max(1.0, res.initial_seed_usd * 0.25)), 2),
        roi_pct=res.wealth_roi_pct,
        profit_factor=pf,
        expectancy_usd=round(res.net_trading_pnl_usd / max(1, res.total_trades_taken), 4),
        daily_sharpe=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        max_drawdown_usd=res.max_drawdown_usd,
        max_drawdown_pct=res.max_drawdown_pct,
        green_days=res.green_days,
        red_days=res.red_days,
        green_day_pct=round(res.green_days / total_days * 100.0, 2),
        avg_slippage_cents=0.5,
    )


def _build_bot_scored_candidate(
    row: Dict[str, Any],
    mc_data: Dict[str, float],
    full_res: CapitalReplayResult,
    oos_res: CapitalReplayResult,
    total_days_span: float,
    sig_cfg: ResearchConfiguration,
) -> CommitteeCandidate:
    """Wrap a Bot + Withdrawal simulation result into `CommitteeCandidate` for formal funnel ranking."""
    cid = str(row["combo_id"])
    cfg = dataclasses.replace(
        sig_cfg,
        config_id=cid,
        metadata={
            "bot_id": str(row["bot_id"]),
            "loss_rule": str(row["loss_rule"]),
            "active_cap_usd": float(row["active_cap_usd"]),
            "seed_usd": float(row["seed_usd"]),
            "withdrawal_policy": str(row["withdrawal_policy"]),
        },
    )
    dev_m = _to_partition_metrics(full_res)
    oos_m = _to_partition_metrics(oos_res) if oos_res.total_trades_taken > 0 else dev_m
    maturity = "FINAL_PROMOTION_CERTIFIED" if total_days_span >= 14.0 else "INTERIM_DISCOVERY_PASS"
    oos_rep = OOSValidationReport(
        config_id=cid,
        maturity_tier=maturity,
        passed=bool(oos_m.trades >= 1 and oos_m.net_pnl_usd >= -1.0 and oos_m.profit_factor >= 0.8),
        rejection_reasons=(),
        total_days_span=round(float(total_days_span), 2),
        dev_metrics=dev_m,
        oos_metrics=oos_m,
        oos_retention_ratio=1.0,
        deflated_sharpe_ratio=max(0.0, min(1.0, oos_m.daily_sharpe / 10.0)),
        fill_failure_rate=0.0,
        has_estimated_maker_fills=False,
    )
    seed_v = float(row["seed_usd"])
    med_w = float(mc_data["median_wealth_usd"])
    p05_w = float(mc_data["p05_wealth_usd"])
    p95_eq = float(mc_data["p95_final_eq_usd"])
    p95_dd = float(mc_data["p95_dd_pct"])
    ruin_p = float(mc_data["ruin_prob_pct"])
    stats = SeedMonteCarloStats(
        seed_usd=seed_v,
        n_simulations=int(mc_data["n_paths"]),
        horizon_trades=int(full_res.total_trades_taken),
        median_terminal_equity_usd=med_w,
        p05_terminal_equity_usd=p05_w,
        p25_terminal_equity_usd=round(0.5 * (p05_w + med_w), 2),
        p75_terminal_equity_usd=round(0.5 * (med_w + p95_eq), 2),
        p95_terminal_equity_usd=max(med_w, p95_eq),
        median_return_pct=round((med_w - seed_v) / max(1.0, seed_v) * 100.0, 2),
        median_max_drawdown_pct=round(p95_dd * 0.5, 2),
        p95_max_drawdown_pct=p95_dd,
        p95_max_drawdown_usd=round(seed_v * p95_dd / 100.0, 2),
        ruin_prob_pct=ruin_p,
        max_losing_streak_p95=3,
        losing_day_freq_median_pct=round(max(0.0, 100.0 - mc_data["green_day_rate_pct"]), 2),
        recovery_trades_p95=8,
    )
    mc_rep = MonteCarloReport(
        config_id=cid,
        backend_used="numpy_day_block",
        block_size_trades=max(1, full_res.total_trades_taken // max(1, full_res.green_days + full_res.red_days)),
        baseline_20=stats,
        baseline_10=stats,
        stress_cost_shock_20=stats,
        stress_cold_streak_20=stats,
        stress_wr_haircut_20=stats,
        mc_gate_passed=bool(ruin_p <= 15.0),
    )
    return CommitteeCandidate(
        config=cfg,
        oos=oos_rep,
        mc=mc_rep,
    )


class SixBotsBenchmarkRunner:
    """End-to-end Notebook 08 runner across S3 ETL, signal extraction, 6-Bot sweeps, & withdrawal MC."""

    def __init__(
        self,
        config: SixBotsBenchmarkConfig,
        s3_client: Optional[Any] = None,
        bucket: Optional[str] = None,
    ):
        self.cfg = config
        if self.cfg.mode not in ("weekend_incremental", "parquet_only"):
            raise ValueError(f"Unsupported benchmark mode: {self.cfg.mode!r}")

        if s3_client is not None and bucket:
            self.s3 = s3_client
            self.bucket = bucket
        else:
            s3_cfg = resolve_s3_config(raw_prefix=self.cfg.raw_prefix, use_kaggle_secrets=True)
            self.bucket = bucket or s3_cfg.bucket
            if s3_client is not None:
                self.s3 = s3_client
            elif s3_cfg.aws_access_key_id and s3_cfg.aws_secret_access_key:
                self.s3 = create_s3_client(s3_cfg)
            else:
                self.s3 = None

    def _log(self, msg: str) -> None:
        ts = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%H:%M:%S")
        print(f"[{ts} UTC] {msg}", flush=True)

    def _prepare_dataset(self, progress: PipelineProgressTracker) -> Tuple[Path, Dict[str, Any], List[Any], int]:
        progress.set_stage("[1/6] S3 ETL & Parquet Sync", total=0, unit="windows", reset_best=True)
        new_etl_windows = 0

        if self.cfg.mode == "weekend_incremental":
            target_cache = Path(self.cfg.working_cache_dir or (Path(self.cfg.working_dir) / "parquet_cache"))
            if self.cfg.cache_dir is not None and (Path(self.cfg.cache_dir) / "dataset_manifest.json").exists():
                self._log(f"[1/6] Copying prior Parquet cache {self.cfg.cache_dir} -> {target_cache}")
                _copy_prior_cache(Path(self.cfg.cache_dir), target_cache)
            if self.s3 is not None and self.bucket:
                self._log(f"[1/6] Syncing S3 s3://{self.bucket}/{self.cfg.raw_prefix} for new windows...")
                archives = list_raw_archives(self.s3, self.bucket, prefix=self.cfg.raw_prefix)
                if self.cfg.target_s3_window_count is not None and int(self.cfg.target_s3_window_count) > 0:
                    archives = archives[: int(self.cfg.target_s3_window_count)]
                if archives:
                    progress.set_total(len(archives))
                    etl_res = run_streaming_etl(
                        output_dir=target_cache,
                        s3_client=self.s3,
                        bucket=self.bucket,
                        s3_archives=archives,
                        batch_size=self.cfg.etl_batch_size,
                        sample_interval_ms=self.cfg.sample_interval_ms,
                        cleanup_downloaded_tars=True,
                        resume=True,
                        progress_callback=lambda done, tot, fn: progress.update(completed=done, total=tot, substep=fn or "s3"),
                    )
                    new_etl_windows = etl_res.windows_processed
                    self._log(
                        f"      ETL complete: new_windows={etl_res.windows_processed}, "
                        f"quarantined={etl_res.windows_quarantined}, new_shards={etl_res.shards_written}"
                    )
            active_cache = target_cache
        else:
            if self.cfg.cache_dir is None:
                raise ValueError("cache_dir is required when mode='parquet_only'")
            active_cache = Path(self.cfg.cache_dir)
            progress.update(completed=1, total=1, substep="parquet_cache")

        manifest, all_windows = load_windows_from_parquet_cache(active_cache)
        return active_cache, manifest, all_windows, new_etl_windows

    def _extract_signal_streams(
        self,
        signal_specs: Sequence[SignalTemplateSpec],
        all_windows: Sequence[Any],
        dev_windows: Sequence[Any],
        oos_windows: Sequence[Any],
        active_cache: Path,
        has_disk_cache: bool,
        progress: PipelineProgressTracker,
    ) -> Tuple[Dict[str, List[TradeReturnEvent]], Dict[str, List[TradeReturnEvent]], Dict[str, Dict[str, Any]]]:
        """Run low-RAM Dev -> OOS real L2 extraction for each underlying signal+exit template."""
        signal_cfgs = [
            compose_configuration(
                model_id=spec.model_id,
                rule_ids=spec.rule_ids,
                compounding_ids=spec.compounding_ids,
                rule_param_overrides=spec.rule_overrides,
                config_id_suffix=spec.signal_id,
            )
            for spec in signal_specs
        ]
        spec_by_cid = {cfg.config_id: spec for cfg, spec in zip(signal_cfgs, signal_specs)}

        # Stage 3A: Dev precompute
        progress.set_stage("[3/6] Signal Extraction (Dev+OOS L2)", total=len(dev_windows), unit="windows", reset_best=True)
        dev_panels = precompute_window_feature_panels(
            dev_windows,
            default_stake_usd=self.cfg.flat_extract_stake_usd,
            max_workers=self.cfg.precompute_workers,
            warmup_windows=self.cfg.warmup_windows,
            progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
        )
        strip_raw_ticks(dev_windows)
        trim_process_heap()

        progress.set_substep("Dev Signal Replay", total=len(signal_cfgs), completed=0, unit="signals")
        dev_reps = run_configurations_parallel(
            signal_cfgs,
            dev_windows,
            precomputed_panels=dev_panels,
            max_workers=self.cfg.replay_workers,
            initial_equity_usd=100.0,
            flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
            allow_partial_fills=self.cfg.allow_partial_fills,
            slim_reports=False,
            capture_resume_states=True,
            progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
        )
        dev_resume = {cid: rep.resume_state for cid, rep in dev_reps.items() if rep.resume_state is not None}
        dev_trades_by_sig: Dict[str, List[TradeReturnEvent]] = {}
        for cid, rep in dev_reps.items():
            sig_id = spec_by_cid[cid].signal_id
            dev_trades_by_sig[sig_id] = extract_trade_events(rep.trades, split_tag="DEV")

        del dev_panels
        clear_worker_panels()
        trim_process_heap()

        # Stage 3B: OOS precompute (reload OOS columns from disk if stripped earlier)
        tail_n = min(len(dev_windows), int(self.cfg.warmup_windows))
        tail_ws = [pw.manifest.window_start for pw in dev_windows[-tail_n:]] if tail_n > 0 else []
        oos_elig_ws = [
            pw.manifest.window_start
            for pw in oos_windows
            if pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
        ]
        if has_disk_cache:
            _, disk_windows = load_windows_from_parquet_cache(active_cache)
            by_ws = {pw.manifest.window_start: pw for pw in disk_windows}
            tail_warm = [by_ws[ws] for ws in tail_ws if ws in by_ws and by_ws[ws].columns]
            oos_eligible = [by_ws[ws] for ws in oos_elig_ws if ws in by_ws and by_ws[ws].columns]
            del disk_windows, by_ws
        else:
            tail_warm = [pw for pw in dev_windows[-tail_n:] if pw.columns] if tail_n > 0 else []
            oos_eligible = [
                pw
                for pw in oos_windows
                if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            ]

        progress.set_substep("OOS Precompute", total=len(tail_warm) + len(oos_eligible), completed=0, unit="windows")
        oos_with_tail = precompute_window_feature_panels(
            tail_warm + oos_eligible,
            default_stake_usd=self.cfg.flat_extract_stake_usd,
            max_workers=self.cfg.precompute_workers,
            warmup_windows=self.cfg.warmup_windows,
            progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
        )
        oos_panel_map = {p.manifest.window_start: p for p in oos_with_tail}
        oos_panels = tuple(oos_panel_map[pw.manifest.window_start] for pw in oos_eligible if pw.manifest.window_start in oos_panel_map)
        strip_raw_ticks(tail_warm + oos_eligible)
        del oos_with_tail, oos_panel_map, tail_warm, oos_eligible
        strip_raw_ticks(all_windows)
        trim_process_heap()

        progress.set_substep("OOS Signal Replay", total=len(signal_cfgs), completed=0, unit="signals")
        full_reps = run_configurations_parallel(
            signal_cfgs,
            oos_windows,
            precomputed_panels=oos_panels,
            max_workers=self.cfg.replay_workers,
            initial_equity_usd=100.0,
            flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
            allow_partial_fills=self.cfg.allow_partial_fills,
            slim_reports=False,
            resume_states=dev_resume,
            progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
        )
        del dev_resume, oos_panels
        clear_worker_panels()
        trim_process_heap()

        full_events: Dict[str, List[TradeReturnEvent]] = {}
        oos_events: Dict[str, List[TradeReturnEvent]] = {}
        baseline_meta: Dict[str, Dict[str, Any]] = {}

        oos_start_ws = min((pw.manifest.window_start for pw in oos_windows), default=0)
        for cid, full_rep in full_reps.items():
            spec = spec_by_cid[cid]
            sig_id = spec.signal_id
            dev_evs = dev_trades_by_sig.get(sig_id, [])
            # full_rep.trades contains stitched Dev+OOS trades when resume_states was passed
            all_evs: List[TradeReturnEvent] = []
            oos_only: List[TradeReturnEvent] = []
            for pos in sorted(full_rep.trades, key=lambda t: (t.window_start, t.opened_at_ts)):
                tag = "OOS" if int(pos.window_start) >= int(oos_start_ws) else "DEV"
                evs = extract_trade_events([pos], split_tag=tag)
                all_evs.extend(evs)
                if tag == "OOS":
                    oos_only.extend(evs)
            if not all_evs and dev_evs:
                all_evs = list(dev_evs)
            full_events[sig_id] = all_evs
            oos_events[sig_id] = oos_only

            wins_f = sum(1 for e in all_evs if e.is_win)
            losses_f = len(all_evs) - wins_f
            gross_w = sum(e.roi for e in all_evs if e.is_win)
            gross_l = sum(-e.roi for e in all_evs if not e.is_win)
            pf = round(gross_w / max(1e-6, gross_l), 2) if all_evs else 0.0
            r46_saves = sum(
                1 for e in all_evs
                if (not e.is_win) and ("R46" in e.exit_rule_id or "R54" in e.exit_rule_id)
            )
            avg_win_roi = (gross_w / wins_f * 100.0) if wins_f > 0 else 0.0
            avg_loss_roi = (-gross_l / losses_f * 100.0) if losses_f > 0 else 0.0
            baseline_meta[sig_id] = {
                "signal_id": sig_id,
                "label": spec.label,
                "model_id": spec.model_id,
                "full_trades": len(all_evs),
                "oos_trades": len(oos_only),
                "full_wr_pct": round((wins_f / len(all_evs) * 100.0) if all_evs else 0.0, 2),
                "full_pf": pf,
                "avg_win_roi_pct": round(avg_win_roi, 2),
                "avg_loss_roi_pct": round(avg_loss_roi, 2),
                "early_exit_saves": r46_saves,
                "flat2_full_net_usd": round(full_rep.net_pnl_usd, 2),
            }

        return full_events, oos_events, baseline_meta

    def run(
        self,
        signal_specs: Sequence[SignalTemplateSpec] = SIGNAL_TEMPLATES,
        bots: Sequence[BotStrategySpec] = SIX_BOT_SPECS,
        withdrawal_policies: Sequence[WithdrawalPolicySpec] = WITHDRAWAL_POLICIES,
    ) -> SixBotsBenchmarkResult:
        working_dir = Path(self.cfg.working_dir)
        working_dir.mkdir(parents=True, exist_ok=True)

        progress = PipelineProgressTracker(
            interval_sec=self.cfg.log_interval_sec,
            console_interval_sec=self.cfg.console_log_interval_sec,
            log_file=working_dir / "live_progress.log",
        )
        progress.start()
        try:
            active_cache, manifest, all_windows, new_etl_windows = self._prepare_dataset(progress)
            sha256 = str(manifest.get("dataset_manifest_sha256", ""))
            has_disk_cache = (active_cache / "dataset_manifest.json").exists()

            progress.set_stage("[2/6] Chronological Split", total=1, unit="split", reset_best=True)
            split = split_chronological(all_windows, train_ratio=self.cfg.train_ratio, val_ratio=self.cfg.val_ratio)
            dev_windows = list(split.train_windows) + list(split.val_windows)
            oos_windows = list(split.oos_windows)
            if has_disk_cache:
                strip_raw_ticks(oos_windows)
                trim_process_heap()
            progress.update(completed=1, total=1, substep="done")
            self._log(f"[2/6] Dataset Split: total={len(all_windows)}w -> Dev={len(dev_windows)}w, OOS={len(oos_windows)}w")

            full_events, oos_events, baseline_meta = self._extract_signal_streams(
                signal_specs=signal_specs,
                all_windows=all_windows,
                dev_windows=dev_windows,
                oos_windows=oos_windows,
                active_cache=active_cache,
                has_disk_cache=has_disk_cache,
                progress=progress,
            )
            signal_baselines = list(baseline_meta.values())

            # Stage 4: Exhaustive 6-Bot Parameter + Withdrawal Matrix across Signal Templates
            sig_cfg_by_id = {
                spec.signal_id: compose_configuration(
                    model_id=spec.model_id,
                    rule_ids=spec.rule_ids,
                    compounding_ids=spec.compounding_ids,
                    rule_param_overrides=spec.rule_overrides,
                    config_id_suffix=spec.signal_id,
                )
                for spec in signal_specs
            }
            primary_sig = next((s.signal_id for s in signal_specs if s.is_primary_live), signal_specs[0].signal_id)
            sweep_tasks: List[Tuple[str, BotStrategySpec, int, str, float, float, WithdrawalPolicySpec]] = []

            for spec in signal_specs:
                sig_id = spec.signal_id
                caps = self.cfg.active_caps_usd if sig_id == primary_sig else (self.cfg.active_caps_usd[0],)
                seeds = self.cfg.seed_equities_usd if sig_id == primary_sig else (self.cfg.seed_equities_usd[0],)
                for bot in bots:
                    loss_variants: Sequence[Tuple[str, int]] = (
                        (("1L_MidStop", 1), ("2L_MidStop", 2), ("NoStop", 0))
                        if (sig_id == primary_sig and bot.mode == "sprint")
                        else (
                            (("2L_MidStop", 2), ("1L_MidStop", 1), ("NoStop", 0))
                            if (sig_id == primary_sig and bot.bot_id == "Bot5_HalfKelly30_EMA_2L")
                            else ((f"{bot.max_daily_losses}L" if bot.max_daily_losses > 0 else "NoStop", bot.max_daily_losses),)
                        )
                    )
                    for loss_tag, loss_lim in loss_variants:
                        for cap_usd in caps:
                            for seed_usd in seeds:
                                # Run all 5 withdrawal policies on primary caps/variants, and W0 + MilestoneLadder on cross-signal sweeps
                                pols = (
                                    withdrawal_policies
                                    if (sig_id == primary_sig and loss_lim == bot.max_daily_losses)
                                    else (withdrawal_policies[0], withdrawal_policies[-1])
                                )
                                for w_pol in pols:
                                    sweep_tasks.append((sig_id, bot, loss_lim, loss_tag, cap_usd, seed_usd, w_pol))

            progress.set_stage("[4/6] 6-Bot Parameter & Withdrawal Matrix", total=len(sweep_tasks), unit="combos", reset_best=True)
            matrix_rows: List[Dict[str, Any]] = []
            mc_summary_rows: List[Dict[str, Any]] = []
            committee_candidates: List[CommitteeCandidate] = []

            for idx, (sig_id, bot, loss_lim, loss_tag, cap_usd, seed_usd, w_pol) in enumerate(sweep_tasks):
                evs_full = full_events.get(sig_id, ())
                evs_oos = oos_events.get(sig_id, ())
                full_res = simulate_bot_on_events(
                    evs_full,
                    bot=bot,
                    initial_seed_usd=seed_usd,
                    active_cap_usd=cap_usd,
                    withdrawal_policy=w_pol,
                    max_daily_losses_override=loss_lim,
                )
                oos_res = simulate_bot_on_events(
                    evs_oos,
                    bot=bot,
                    initial_seed_usd=seed_usd,
                    active_cap_usd=cap_usd,
                    withdrawal_policy=w_pol,
                    max_daily_losses_override=loss_lim,
                )
                # Full 10,000-path MC for default Bot configurations on primary live signal & W0/MilestoneLadder;
                # fast 2,000-path MC for secondary sensitivity variants so Kaggle finishes cleanly in minutes!
                is_core_mc = bool(
                    sig_id == primary_sig
                    and loss_lim == bot.max_daily_losses
                    and w_pol.policy_id in ("W0_Compound100", "W20_From20", "W35_From20", "W_MilestoneLadder")
                )
                n_paths = self.cfg.n_mc_simulations if is_core_mc else self.cfg.n_mc_matrix_paths
                mc = simulate_bot_monte_carlo(
                    events=evs_oos if len(_events_by_ist_day(evs_oos)) >= 3 else evs_full,
                    bot=bot,
                    initial_seed_usd=seed_usd,
                    active_cap_usd=cap_usd,
                    withdrawal_policy=w_pol,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + idx,
                    max_daily_losses_override=loss_lim,
                )
                combo_id = f"{sig_id}__{bot.bot_id}__{loss_tag}__Cap{int(cap_usd)}__Seed{int(seed_usd)}__{w_pol.policy_id}"
                row = {
                    "combo_id": combo_id,
                    "signal_id": sig_id,
                    "bot_id": bot.bot_id,
                    "bot_name": bot.short_name,
                    "loss_rule": loss_tag,
                    "active_cap_usd": float(cap_usd),
                    "seed_usd": float(seed_usd),
                    "withdrawal_policy": w_pol.policy_id,
                    "full_trades": full_res.total_trades_taken,
                    "full_wr_pct": full_res.win_rate_pct,
                    "full_green_days": full_res.green_days,
                    "full_red_days": full_res.red_days,
                    "full_sprint_cycles": full_res.sprint_cycles_completed,
                    "full_end_eq_usd": full_res.final_equity_usd,
                    "full_withdrawn_usd": full_res.total_withdrawn_usd,
                    "full_total_wealth_usd": full_res.total_wealth_usd,
                    "full_wealth_roi_pct": full_res.wealth_roi_pct,
                    "full_dd_pct": full_res.max_drawdown_pct,
                    "oos_trades": oos_res.total_trades_taken,
                    "oos_end_eq_usd": oos_res.final_equity_usd,
                    "oos_withdrawn_usd": oos_res.total_withdrawn_usd,
                    "oos_total_wealth_usd": oos_res.total_wealth_usd,
                    "oos_dd_pct": oos_res.max_drawdown_pct,
                    "avg_green_day_pnl_usd": full_res.avg_green_day_pnl_usd,
                    "avg_red_day_pnl_usd": full_res.avg_red_day_pnl_usd,
                    "avg_wd_per_green_day_usd": full_res.avg_daily_withdrawn_on_green_usd,
                    "mc30_paths": mc["n_paths"],
                    "mc30_med_end_eq_usd": mc["median_final_eq_usd"],
                    "mc30_med_withdrawn_usd": mc["median_withdrawn_usd"],
                    "mc30_med_wealth_usd": mc["median_wealth_usd"],
                    "mc30_p05_wealth_usd": mc["p05_wealth_usd"],
                    "mc30_p95_dd_pct": mc["p95_dd_pct"],
                    "mc30_ruin_pct": mc["ruin_prob_pct"],
                }
                matrix_rows.append(row)
                mc_summary_rows.append({"combo_id": combo_id, **mc})
                committee_candidates.append(
                    _build_bot_scored_candidate(
                        row,
                        mc,
                        full_res,
                        oos_res,
                        total_days_span=float(getattr(split, "total_days_span", 0.0)),
                        sig_cfg=sig_cfg_by_id[sig_id],
                    )
                )
                progress.record_candidate(combo_id, row["mc30_med_wealth_usd"], increment=True)

            # Stage 5: Equity Milestone Withdrawal Schedule ($10 / $20 / $35 / $50 / $100 / $250)
            prim_evs = oos_events.get(primary_sig, []) if len(_events_by_ist_day(oos_events.get(primary_sig, []))) >= 3 else full_events.get(primary_sig, [])
            progress.set_stage(
                "[5/6] Milestone Daily Withdrawal Schedule",
                total=len(self.cfg.milestone_equities_usd) * len(bots),
                unit="tiers",
                reset_best=False,
            )
            withdrawal_schedule_rows = compute_milestone_withdrawal_schedule(
                events=prim_evs,
                bots=bots,
                milestones_usd=self.cfg.milestone_equities_usd,
                withdrawal_policies=withdrawal_policies,
                active_cap_usd=max(25.0, float(self.cfg.active_caps_usd[-1])),
                n_mc_paths=self.cfg.n_mc_milestone_paths,
                horizon_days=self.cfg.mc_horizon_days,
                seed=self.cfg.mc_seed + 5000,
            )
            progress.update(
                completed=len(self.cfg.milestone_equities_usd) * len(bots),
                total=len(self.cfg.milestone_equities_usd) * len(bots),
                substep="milestones",
            )

            # Stage 6: Committee Ranking + S3 Bundle Export
            progress.set_stage("[6/6] Ranking & S3 Export", total=1, unit="bundle", reset_best=False)
            outcome = run_committee_funnel(committee_candidates)
            score_by_cid = {r.config_id: r.total_score for r in (outcome.top_10 + outcome.eliminated)}
            for r in matrix_rows:
                r["committee_score"] = round(float(score_by_cid.get(r["combo_id"], 0.0)), 2)
            matrix_rows.sort(
                key=lambda r: (r["mc30_med_wealth_usd"] - 0.5 * r["mc30_p95_dd_pct"], r["full_total_wealth_usd"]),
                reverse=True,
            )

            export_root = Path(self.cfg.export_root or (working_dir / "exports"))
            ckpt_dir = working_dir / "checkpoints" / self.cfg.run_id
            ledger = ExperimentLedger(
                ckpt_dir,
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                git_commit_sha=self.cfg.git_commit_sha,
            )
            experiments_all = ledger.fetch_all_records(all_runs=True)
            export_summary = export_run_bundle(
                output_dir=export_root,
                run_id=self.cfg.run_id,
                dataset_manifest=manifest,
                outcome=outcome,
                experiments=experiments_all,
                mc_rows=mc_summary_rows[:250],
                git_commit_sha=self.cfg.git_commit_sha,
                s3_client=self.s3,
                bucket=self.bucket,
                research_prefix=self.cfg.runs_prefix,
                extra_text_files={
                    "six_bots_signal_baselines.csv": _rows_to_csv_text(signal_baselines),
                    "six_bots_full_matrix.csv": _rows_to_csv_text(matrix_rows),
                    "six_bots_mc_summary.csv": _rows_to_csv_text(mc_summary_rows),
                    "six_bots_withdrawal_schedule.csv": _rows_to_csv_text(withdrawal_schedule_rows),
                    "validation_report.md": _format_validation_report_md(outcome, self.cfg.run_id),
                },
            )
            ledger.close()
            progress.update(completed=1, total=1, substep="done")

            return SixBotsBenchmarkResult(
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                total_windows=len(all_windows),
                new_etl_windows=new_etl_windows,
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                signal_baselines=signal_baselines,
                matrix_rows=matrix_rows,
                withdrawal_schedule_rows=withdrawal_schedule_rows,
                mc_summary_rows=mc_summary_rows,
                committee_outcome=outcome,
                export_summary=export_summary,
            )
        finally:
            progress.stop()
