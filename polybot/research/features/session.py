"""
Causal Cross-Window Session State (`BLK-04` Remediation).

Maintains strictly backward-looking, chronologically ordered trading state across
5-minute windows without any future data leakage:
- Warm cross-window RollingEWMAVol & FeedHealthTracker
- Settled window history for M14 / M21 / M22 / M30 causal online updates
- Rolling session risk trackers (R05, R30, R33, R38, R39, R40, R49, R50)
- Live CompoundingState bridge for C01-C10 + Vault ratcheting
"""
from __future__ import annotations

import collections
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np

from polybot.feeds.health import FeedHealthTracker
from polybot.model import RollingEWMAVol
from polybot.research.compounding import CompoundingState


@dataclass(frozen=True)
class SettledWindowSummary:
    window_start: int
    window_end: int
    winner: str  # "Up" | "Down"
    y_up: int  # 1 if winner == "Up" else 0
    avg_spread: float
    vol_15s_total_btc: float


@dataclass(frozen=True)
class SettledTradeOutcome:
    window_start: int
    settled_ts: float
    side: str
    is_win: bool
    stake_usd: float
    entry_price: float
    fee_usd: float
    pnl_usd: float
    model_prob: float
    be_win_rate: float


@dataclass
class OnlineLearnerStates:
    # M14_PlattWF expanding parameters
    platt_a: float = 0.8727
    platt_b: float = 0.0
    platt_samples_logit: List[float] = field(default_factory=list)
    platt_samples_prob: List[float] = field(default_factory=list)
    platt_outcomes: List[int] = field(default_factory=list)

    # M21_OnlineLogistic weights (d=7: [bias, z_bn, z_twap, basis_z, ofi_norm, log_tau, vol_ratio])
    logistic_weights: np.ndarray = field(
        default_factory=lambda: np.array([0.0, 0.85, 0.35, 0.10, 0.15, 0.05, -0.05], dtype=np.float64)
    )
    logistic_updates: int = 0

    # M22_BetaBinomial empirical grid: (z_bin, tau_bin) -> [wins, total]
    beta_grid: Dict[Tuple[int, int], List[float]] = field(default_factory=dict)

    # M30_StackedMeta simplex weights over [twap_bridge, online_logistic, microprice]
    meta_weights: np.ndarray = field(default_factory=lambda: np.array([0.50, 0.30, 0.20], dtype=np.float64))
    meta_updates: int = 0

    # M52_DynamicStackHighWR simplex weights over [TrueTwapBridge, ChangepointStudentT, ConsensusMicro]
    high_wr_meta_weights: np.ndarray = field(default_factory=lambda: np.array([0.45, 0.35, 0.20], dtype=np.float64))
    high_wr_meta_updates: int = 0


class SessionContext:
    """
    Chronological cross-window state carrying warm feeds, rolling metrics, and online models.
    Never peeks beyond current window timestamp or into unresolved future windows.
    """

    def __init__(
        self,
        initial_equity_usd: float = 20.0,
        ewma_vol: Optional[RollingEWMAVol] = None,
        health: Optional[FeedHealthTracker] = None,
    ):
        self.initial_equity_usd = float(initial_equity_usd)
        self.equity_usd = float(initial_equity_usd)
        self.peak_equity_usd = float(initial_equity_usd)
        self.active_equity_usd = float(initial_equity_usd)
        self.vault_equity_usd = 0.0
        self.vault_high_water_usd = float(initial_equity_usd)
        self.ema_equity_usd = float(initial_equity_usd)
        self.net_profit_usd = 0.0

        self.current_utc_day: Optional[int] = None
        self.day_start_equity_usd = float(initial_equity_usd)
        self.day_realized_pnl_usd = 0.0
        self.day_loss_usd = 0.0

        self.ewma_vol = ewma_vol or RollingEWMAVol(short_span=30, long_span=180)
        self.health = health or FeedHealthTracker(max_staleness_sec=5.0, max_divergence_pct=2.0)

        self.last_window_start: Optional[int] = None
        self.consec_losses: int = 0
        self.cooldown_windows_remaining: int = 0
        self.recent_trade_timestamps: Deque[float] = collections.deque(maxlen=64)
        self.settled_trades: Deque[SettledTradeOutcome] = collections.deque(maxlen=250)
        self.settled_windows: Deque[SettledWindowSummary] = collections.deque(maxlen=500)
        self.rolling_15s_vol_samples: Deque[float] = collections.deque(maxlen=200)
        self.rolling_window_spreads: Deque[float] = collections.deque(maxlen=20)
        self.learners = OnlineLearnerStates()

    def begin_window(self, window_start: int) -> None:
        """Advance chronological window boundary cleanly and handle UTC day rollovers."""
        if self.last_window_start is not None and window_start < self.last_window_start:
            raise ValueError(
                f"Non-chronological window order detected: {window_start} < {self.last_window_start}"
            )
        utc_day = int(window_start // 86400)
        if self.current_utc_day is None or utc_day != self.current_utc_day:
            self.current_utc_day = utc_day
            self.day_start_equity_usd = self.equity_usd
            self.day_realized_pnl_usd = 0.0
            self.day_loss_usd = 0.0

        if self.cooldown_windows_remaining > 0 and self.last_window_start != window_start:
            self.cooldown_windows_remaining -= 1
        self.last_window_start = window_start

    def record_window_settlement(self, summary: SettledWindowSummary) -> None:
        """Update cross-window baselines strictly after a window settles."""
        self.settled_windows.append(summary)
        if summary.avg_spread > 0 and np.isfinite(summary.avg_spread):
            self.rolling_window_spreads.append(float(summary.avg_spread))
        if summary.vol_15s_total_btc > 0:
            self.rolling_15s_vol_samples.append(float(summary.vol_15s_total_btc))

    def record_trade_outcome(
        self,
        outcome: SettledTradeOutcome,
        vault_milestone_usd: float = 5.0,
        vault_sweep_ratio: float = 0.50,
    ) -> None:
        """Apply settled trade PnL to equity, Vault ratchet, EMA_20, and risk counters."""
        self.settled_trades.append(outcome)
        self.recent_trade_timestamps.append(outcome.settled_ts)

        pnl = float(outcome.pnl_usd)
        self.equity_usd = max(0.0, self.equity_usd + pnl)
        self.net_profit_usd = self.equity_usd - self.initial_equity_usd
        self.peak_equity_usd = max(self.peak_equity_usd, self.equity_usd)
        self.active_equity_usd = max(0.0, self.active_equity_usd + pnl)

        # C04 Vault milestone profit ratchet (locks half of each +$5 above prior high-water)
        if vault_milestone_usd > 0 and self.active_equity_usd - self.vault_high_water_usd >= vault_milestone_usd:
            excess = self.active_equity_usd - self.vault_high_water_usd
            sweeps = int(excess // vault_milestone_usd)
            sweep_amt = sweeps * vault_milestone_usd * vault_sweep_ratio
            self.active_equity_usd = max(0.0, self.active_equity_usd - sweep_amt)
            self.vault_equity_usd += sweep_amt
            self.vault_high_water_usd = self.active_equity_usd

        # 20-trade EMA equity curve (alpha = 2 / (20 + 1))
        alpha_ema = 2.0 / 21.0
        self.ema_equity_usd = alpha_ema * self.equity_usd + (1.0 - alpha_ema) * self.ema_equity_usd

        self.day_realized_pnl_usd += pnl
        self.day_loss_usd = max(0.0, -self.day_realized_pnl_usd)

        if outcome.is_win:
            self.consec_losses = 0
        else:
            self.consec_losses += 1
            if self.consec_losses >= 2:
                self.cooldown_windows_remaining = max(self.cooldown_windows_remaining, 2)

    def rolling_median_15s_volume(self, default_btc: float = 1.0) -> float:
        if not self.rolling_15s_vol_samples:
            return default_btc
        return float(np.median(np.fromiter(self.rolling_15s_vol_samples, dtype=np.float64)))

    def rolling_median_spread(self, last_n: int = 3, default_spread: float = 0.01) -> float:
        if not self.rolling_window_spreads:
            return default_spread
        vals = list(self.rolling_window_spreads)[-last_n:]
        return float(np.median(vals))

    def trailing_brier_20(self, default_brier: float = 0.08) -> float:
        if not self.settled_trades:
            return default_brier
        recent = list(self.settled_trades)[-20:]
        return float(np.mean([(t.model_prob - (1.0 if t.is_win else 0.0)) ** 2 for t in recent]))

    def trailing_wr_and_be_20(self) -> Tuple[float, float, int]:
        if not self.settled_trades:
            return 1.0, 0.90, 0
        recent = list(self.settled_trades)[-20:]
        wr = float(np.mean([1.0 if t.is_win else 0.0 for t in recent]))
        be = float(np.mean([t.be_win_rate for t in recent]))
        return wr, be, len(recent)

    def trailing_profit_factor(self, lookback: int = 25) -> Tuple[float, int]:
        recent = list(self.settled_trades)[-lookback:]
        if not recent:
            return 99.0, 0
        gp = sum(t.pnl_usd for t in recent if t.pnl_usd > 0)
        gl = abs(sum(t.pnl_usd for t in recent if t.pnl_usd < 0))
        pf = (gp / gl) if gl > 1e-9 else 99.0
        return pf, len(recent)

    def to_compounding_state(
        self,
        model_prob: float = 0.90,
        entry_price: float = 0.90,
        fee_rate: float = 0.005,
        vol_ratio: float = 1.0,
        top2_ask_liquidity_usd: float = 100.0,
        er_120s: float = 0.50,
    ) -> CompoundingState:
        return CompoundingState(
            equity_usd=self.equity_usd,
            peak_equity_usd=self.peak_equity_usd,
            active_equity_usd=self.active_equity_usd,
            vault_equity_usd=self.vault_equity_usd,
            ema_equity_usd=self.ema_equity_usd,
            net_profit_usd=self.net_profit_usd,
            day_loss_usd=self.day_loss_usd,
            model_prob=model_prob,
            entry_price=entry_price,
            fee_rate=fee_rate,
            vol_ratio=vol_ratio,
            top2_ask_liquidity_usd=top2_ask_liquidity_usd,
            er_120s=er_120s,
        )
