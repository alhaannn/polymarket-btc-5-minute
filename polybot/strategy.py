"""
Trading strategy engines for polybot.
Supports both LegacyStrategy (reproducing original bot.py) and
EdgeStrategy (continuous probabilistic evaluation, filters, dynamic edge schedule, and early exit).
"""
from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

from polybot.config import StrategyConfig
from polybot.execution.fees import POLYMARKET_5M_CRYPTO_FEE_COEFF, calculate_polymarket_5m_crypto_fee
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.filters import FilterEngine, FilterResult
from polybot.model import ModelOutput, ProbabilityModel, RollingEWMAVol

log = logging.getLogger("polybot.strategy")


@dataclass
class TradeSignal:
    slug: str
    side: str  # "Up" or "Down"
    action: str  # "BUY" or "SELL"
    order_type: str  # "taker" or "maker"
    price: float
    shares: float
    cost_usd: float
    fee_usd: float
    elapsed_sec: float
    model_prob: float
    expected_edge: float
    timestamp_sec: float
    signal_type: str = "INITIAL"  # "INITIAL" or "REVERSAL"
    linked_order_id: Optional[str] = None
    trigger_prob: float = 0.0
    counterpart_prob: float = 0.0
    data_receipt_ts: float = 0.0
    z_score: float = 0.0


class InitialRecoveryTracker:
    """
    Tracks 1x -> Mx capped recovery sizing across sequential Initial trades:
    - Normal state: stake = base_stake_usd (1x).
    - After a settled 1x loss: activates Mx (e.g. 4x) for up to max_wins wins.
    - If a recovery win settles: decrements wins remaining; resets to 1x at 0.
    - If a recovery (Mx) trade loses: aborts recovery immediately back to 1x.
    """

    def __init__(
        self,
        base_stake_usd: float,
        recovery_multiplier: float = 1.0,
        max_wins: int = 2,
    ):
        self.base_stake_usd = max(0.0, float(base_stake_usd))
        self.recovery_multiplier = max(1.0, float(recovery_multiplier))
        self.max_wins = max(1, int(max_wins))
        self.recovery_active: bool = False
        self.wins_remaining: int = 0
        self.last_recovery_failed: bool = False
        self.last_failure_ts: Optional[float] = None
        self.last_initial_loss: bool = False
        self.last_initial_loss_ts: Optional[float] = None

    @property
    def enabled(self) -> bool:
        return self.recovery_multiplier > 1.0 + 1e-6

    def current_stake(self, available_capital_usd: Optional[float] = None) -> float:
        """Returns active stake (1x or Mx), clamped to available capital when positive."""
        desired = self.base_stake_usd * (self.recovery_multiplier if (self.enabled and self.recovery_active) else 1.0)
        desired = round(desired, 2)
        if available_capital_usd is not None:
            if available_capital_usd <= 0:
                return 0.0
            if desired > available_capital_usd:
                return round(available_capital_usd, 2)
        return desired

    def record_trade_settled(
        self,
        pnl_usd: float,
        signal_type: str = "INITIAL",
        trade_ts: Optional[float] = None,
    ) -> bool:
        """Updates 1x / Mx state machine upon INITIAL settlement. Returns True if an Mx recovery trade lost."""
        self.last_recovery_failed = False
        self.last_initial_loss = False
        if signal_type != "INITIAL":
            return False

        if pnl_usd < 0:
            self.last_initial_loss = True
            self.last_initial_loss_ts = trade_ts if trade_ts is not None else time.time()
        elif pnl_usd > 0:
            self.last_initial_loss_ts = None

        if not self.enabled:
            return False

        if not self.recovery_active:
            if pnl_usd < 0:
                self.recovery_active = True
                self.wins_remaining = self.max_wins
                log.info(
                    "[RECOVERY_ARMED] Initial loss ($%+.2f) -> next %d win(s) at %.1fx ($%.2f)",
                    pnl_usd, self.wins_remaining, self.recovery_multiplier,
                    round(self.base_stake_usd * self.recovery_multiplier, 2),
                )
        else:
            if pnl_usd < 0:
                self.recovery_active = False
                self.wins_remaining = 0
                self.last_recovery_failed = True
                self.last_failure_ts = trade_ts if trade_ts is not None else time.time()
                log.warning(
                    "[RECOVERY_ABORTED] Recovery loss ($%+.2f) -> resetting stake to 1x ($%.2f)",
                    pnl_usd, self.base_stake_usd,
                )
                return True
            elif pnl_usd > 0:
                self.wins_remaining = max(0, self.wins_remaining - 1)
                if self.wins_remaining == 0:
                    self.recovery_active = False
                    log.info(
                        "[RECOVERY_COMPLETE] %d-win recovery complete ($%+.2f) -> resetting stake to 1x ($%.2f)",
                        self.max_wins, pnl_usd, self.base_stake_usd,
                    )
                else:
                    log.info(
                        "[RECOVERY_PROGRESS] Recovery win ($%+.2f) -> %d win(s) remaining at %.1fx ($%.2f)",
                        pnl_usd, self.wins_remaining, self.recovery_multiplier,
                        round(self.base_stake_usd * self.recovery_multiplier, 2),
                    )
        return False

    def hydrate_trades(self, trades: List[Dict[str, Any]], min_ts: Optional[float] = None) -> None:
        """Reconstructs recovery state chronologically from post-reset settled INITIAL trades."""
        self.recovery_active = False
        self.wins_remaining = 0
        self.last_recovery_failed = False
        self.last_failure_ts = None
        self.last_initial_loss = False
        self.last_initial_loss_ts = None
        if not self.enabled or not trades:
            return
        eligible = []
        for t in trades:
            if t.get("status") != "SETTLED" or t.get("pnl_usd") is None:
                continue
            if t.get("signal_type", "INITIAL") != "INITIAL":
                continue
            ts = t.get("exec_ts") or t.get("settled_at_ts")
            if min_ts is not None and (ts is None or float(ts) < float(min_ts)):
                continue
            eligible.append(t)
        eligible.sort(key=lambda x: (x.get("exec_ts") or 0.0, x.get("settled_at_ts") or 0.0))
        for t in eligible:
            t_ts = float(t.get("settled_at_ts") or t.get("exec_ts") or 0.0)
            self.record_trade_settled(float(t["pnl_usd"]), signal_type="INITIAL", trade_ts=t_ts)


class BaseStrategy(ABC):
    """Abstract base class for trading strategies."""

    def __init__(self, config: StrategyConfig):
        self.config = config

    @abstractmethod
    def reset_window(self, window_start: int, strike_price_K: Optional[float]) -> None:
        pass

    @abstractmethod
    def on_tick(
        self,
        current_price: float,
        timestamp_sec: float,
        books: Dict[str, TokenOrderBook],
        health: Optional[FeedHealthTracker] = None,
    ) -> Optional[TradeSignal]:
        pass


class LegacyStrategy(BaseStrategy):
    """
    Legacy 0.93 - 0.96 late-entry strategy from original bot.py.
    Used for A/B backtesting against EdgeStrategy.
    """

    def __init__(self, config: Optional[StrategyConfig] = None):
        super().__init__(config or StrategyConfig())
        self.window_start: int = 0
        self.strike_price_K: Optional[float] = None
        self.has_traded: bool = False

    def reset_window(self, window_start: int, strike_price_K: Optional[float]) -> None:
        self.window_start = window_start
        self.strike_price_K = strike_price_K
        self.has_traded = False

    def on_tick(
        self,
        current_price: float,
        timestamp_sec: float,
        books: Dict[str, TokenOrderBook],
        health: Optional[FeedHealthTracker] = None,
    ) -> Optional[TradeSignal]:
        if self.has_traded:
            return None

        elapsed = timestamp_sec - self.window_start
        # Wait until entry window opens
        if not (self.config.entry_start_sec <= elapsed <= self.config.entry_end_sec):
            return None

        for side in ("Up", "Down"):
            book = books.get(side)
            if not book:
                continue

            best_ask = book.best_ask()
            if best_ask is None:
                continue

            # Check legacy band: [0.93, 0.96]
            if not (self.config.legacy_price_min <= best_ask <= self.config.legacy_price_max):
                continue

            fill = book.simulate_buy(self.config.stake_usd)
            if fill is None:
                continue

            avg_price, shares, spent = fill
            if avg_price > self.config.legacy_price_max:
                continue

            fee = spent * self.config.taker_fee_rate
            self.has_traded = True
            log.info(
                "LEGACY BUY %s @ %.3f x %.2f shares ($%.2f) at elapsed=%.1fs",
                side, avg_price, shares, spent, elapsed
            )
            return TradeSignal(
                slug=f"btc-updown-5m-{self.window_start}",
                side=side,
                action="BUY",
                order_type="taker",
                price=avg_price,
                shares=shares,
                cost_usd=spent,
                fee_usd=fee,
                elapsed_sec=elapsed,
                model_prob=best_ask,
                expected_edge=0.0,
                timestamp_sec=timestamp_sec,
            )

        return None


class EdgeStrategy(BaseStrategy):
    """
    Probabilistic Edge Strategy.
    Continuously evaluates Brownian / 60s-TWAP probability, EWMA volatility, pre-trade filters,
    and expected edge: P_calibrated - FillPrice - Fee >= MIN_EDGE.
    """

    def __init__(self, config: Optional[StrategyConfig] = None):
        super().__init__(config or StrategyConfig())
        self.model = ProbabilityModel(
            platt_a=float(getattr(self.config, "platt_a", 1.0) or 1.0),
            platt_b=float(getattr(self.config, "platt_b", 0.0) or 0.0),
        )
        self.ewma_vol = RollingEWMAVol(short_span=30, long_span=180)
        self.filter_engine = FilterEngine(self.config)

        self.window_start: int = 0
        self.strike_price_K: Optional[float] = None
        self.has_traded: bool = False
        self.active_position: Optional[TradeSignal] = None
        self._peak_post_entry_prob: float = 0.0
        self._bid_stop_since_ts: Optional[float] = None
        self._trailing_prob_since_ts: Optional[float] = None
        self._twap_sum: float = 0.0
        self._twap_count: int = 0
        self._twap_last_ts: float = 0.0
        self._cl_bn_basis: float = 0.0
        self._last_cl_price: Optional[float] = None
        self._dynamic_stake_usd: Optional[float] = None
        self._dynamic_stake_cap_usd: Optional[float] = None
        self.last_model_prob: float = 0.94
        self._r50_outcomes: Deque[Tuple[bool, float]] = deque(maxlen=20)
        self._last_telemetry: Dict[str, Any] = {}
        self._sec_spot_bars: List[Tuple[int, float]] = []
        self._spot_180s: List[Tuple[float, float]] = []
        self._entry_attempts: int = 0
        self._entry_retry_until_ts: float = 0.0
        self._max_entry_attempts: int = 1
        self._default_retry_cooldown_sec: float = 2.0
        # Causal 2-state Kalman [latent_cl, basis] & CUSUM changepoint variance state (M38/M49)
        self._kf_x0: float = 0.0
        self._kf_x1: float = 0.0
        self._kf_init: bool = False
        self._kf_p00: float = 25.0
        self._kf_p01: float = 0.0
        self._kf_p10: float = 0.0
        self._kf_p11: float = 25.0
        self._kf_last_ts: Optional[float] = None
        self._cp_cusum_stat: float = 0.0
        self._cp_fast_var: float = 1e-8
        self._cp_fast_mode_rem: float = 0.0
        self._cp_last_ts: Optional[float] = None
        self._cp_last_price: Optional[float] = None

    def set_dynamic_budgets(
        self,
        initial_budget_usd: float,
        _reversal_budget_usd: float = 0.0,
        max_cap_usd: Optional[float] = None,
    ) -> None:
        """Sets per-tick dynamic stake budget while keeping config safe."""
        self._dynamic_stake_usd = float(initial_budget_usd) if initial_budget_usd and initial_budget_usd > 0 else None
        self._dynamic_stake_cap_usd = float(max_cap_usd) if max_cap_usd and max_cap_usd > 0 else None

    def record_settled_trade(
        self,
        won: bool,
        avg_entry_price: float,
        fee_usd: float = 0.0,
        shares: float = 0.0,
    ) -> None:
        """Record settled trade outcome & break-even win rate for R50_RollingWinRateThrottle."""
        px = max(0.01, min(0.99, float(avg_entry_price or 0.90)))
        fee_per_share = (float(fee_usd) / float(shares)) if shares and shares > 0 else 0.0
        be_wr = max(0.50, min(0.99, px + fee_per_share))
        self._r50_outcomes.append((bool(won), be_wr))

    def _effective_z_min(self) -> float:
        """R50_RollingWinRateThrottle: elevate Z threshold smoothly if trailing 20-trade WR lags break-even."""
        base_z = float(self.config.z_min)
        if not bool(getattr(self.config, "enable_r50_wr_throttle", False)) or len(self._r50_outcomes) < 5:
            return base_z
        n = len(self._r50_outcomes)
        wr = sum(1 for w, _ in self._r50_outcomes if w) / n
        be = sum(b for _, b in self._r50_outcomes) / n
        deficit = max(0.0, (be - 0.02) - wr)
        bump = min(0.40, 2.0 * deficit)
        return base_z + bump

    def _active_stake_usd(self) -> float:
        if self._dynamic_stake_usd is not None and self._dynamic_stake_usd > 0:
            return self._dynamic_stake_usd
        return float(self.config.stake_usd)

    def get_vol_regime(self) -> str:
        """Returns current short EWMA volatility regime ('low', 'medium', 'high')."""
        vol_per_sec = self.ewma_vol.get_short_vol_per_sec()
        return "low" if vol_per_sec < 0.0001 else ("medium" if vol_per_sec < 0.0003 else "high")

    def get_kaufman_er_120s(self, ts_sec: Optional[float] = None) -> float:
        """Causal 120s Kaufman Efficiency Ratio over 1s sampled spot bars."""
        if not self._sec_spot_bars:
            return 1.0
        cur_sec = int(ts_sec) if ts_sec is not None else self._sec_spot_bars[-1][0]
        bars = [p for sec, p in self._sec_spot_bars if sec >= cur_sec - 120]
        if len(bars) < 5:
            return 1.0
        net = abs(bars[-1] - bars[0])
        path = sum(abs(bars[i] - bars[i - 1]) for i in range(1, len(bars)))
        return (net / path) if path > 1e-9 else 1.0

    def get_variance_ratio_q4(self, ts_sec: Optional[float] = None) -> float:
        """Causal 15s Lo-MacKinlay variance ratio q=4 over 120s 1s spot bars (R56)."""
        if not self._sec_spot_bars:
            return 1.0
        cur_sec = int(ts_sec) if ts_sec is not None else self._sec_spot_bars[-1][0]
        bars = [p for sec, p in self._sec_spot_bars if sec >= cur_sec - 120]
        if len(bars) < 20:
            return 1.0
        r1 = [math.log(max(bars[i], 1e-9) / max(bars[i - 1], 1e-9)) for i in range(1, len(bars))]
        r4 = [math.log(max(bars[i], 1e-9) / max(bars[i - 4], 1e-9)) for i in range(4, len(bars))]
        m1 = sum(r1) / len(r1)
        v1 = sum((x - m1) ** 2 for x in r1) / len(r1)
        if v1 <= 1e-16:
            return 1.0
        m4 = sum(r4) / len(r4)
        v4 = sum((x - m4) ** 2 for x in r4) / len(r4)
        return v4 / (4.0 * v1)

    def _partial_twap_state(self, elapsed: float, locked_twap: Optional[float]) -> Tuple[float, Optional[float]]:
        """Return `(twap_locked_alpha, twap_partial_mean)` matching backtest PartialTwapTracker."""
        twap_w = max(1.0, float(getattr(self.config, "twap_window_sec", 60.0) or 60.0))
        lock_start = 300.0 - twap_w
        if elapsed < lock_start:
            return 0.0, None
        alpha = max(0.0, min(1.0, (elapsed - lock_start) / twap_w))
        return alpha, locked_twap

    def _record_spot_history(self, spot: float, ts_sec: float) -> None:
        if spot <= 0:
            return
        sec_i = int(ts_sec)
        if not self._sec_spot_bars or self._sec_spot_bars[-1][0] != sec_i:
            self._sec_spot_bars.append((sec_i, float(spot)))
        else:
            self._sec_spot_bars[-1] = (sec_i, float(spot))
        bar_cutoff = sec_i - 150
        while self._sec_spot_bars and self._sec_spot_bars[0][0] < bar_cutoff:
            self._sec_spot_bars.pop(0)

        self._spot_180s.append((float(ts_sec), float(spot)))
        cutoff_180 = float(ts_sec) - 180.0
        while self._spot_180s and self._spot_180s[0][0] < cutoff_180:
            self._spot_180s.pop(0)

    def _spot_180s_zscore(self, spot: float) -> Optional[float]:
        if len(self._spot_180s) < 10:
            return None
        vals = [p for _, p in self._spot_180s]
        mean = sum(vals) / len(vals)
        var = sum((p - mean) ** 2 for p in vals) / len(vals)
        std = var ** 0.5
        if std <= 1e-6:
            return None
        return abs(float(spot) - mean) / std

    def _price_ago(self, ts_sec: float, lookback_sec: float) -> Optional[float]:
        if not self._spot_180s:
            return None
        target = ts_sec - lookback_sec
        candidate = None
        for t, p in self._spot_180s:
            if t <= target:
                candidate = p
            else:
                break
        return candidate if candidate is not None else self._spot_180s[0][1]

    def _vel_15s(self, spot: float, ts_sec: float) -> float:
        p15 = self._price_ago(ts_sec, 15.0)
        if p15 is None or p15 <= 0 or spot <= 0:
            return 0.0
        return (float(spot) - float(p15)) / 15.0

    def _kf_update_obs(self, y: float, h0: float, h1: float, r: float) -> None:
        innov = y - (h0 * self._kf_x0 + h1 * self._kf_x1)
        ph0 = self._kf_p00 * h0 + self._kf_p01 * h1
        ph1 = self._kf_p10 * h0 + self._kf_p11 * h1
        s = (h0 * ph0 + h1 * ph1) + r
        if s <= 1e-12:
            return
        k0 = ph0 / s
        k1 = ph1 / s
        self._kf_x0 += k0 * innov
        self._kf_x1 += k1 * innov
        m00 = 1.0 - k0 * h0
        m01 = -k0 * h1
        m10 = -k1 * h0
        m11 = 1.0 - k1 * h1
        p00, p01, p10, p11 = self._kf_p00, self._kf_p01, self._kf_p10, self._kf_p11
        self._kf_p00 = m00 * p00 + m01 * p10
        self._kf_p01 = m00 * p01 + m01 * p11
        self._kf_p10 = m10 * p00 + m11 * p10
        self._kf_p11 = m10 * p01 + m11 * p11

    def _update_kalman_and_changepoint(
        self,
        spot: float,
        ts_sec: float,
        vol_30s: float,
        health: Optional[FeedHealthTracker],
    ) -> None:
        cl_p = (health.chainlink.last_price if health and health.chainlink.last_price else spot)
        bn_p = (health.binance.last_price if health and health.binance.last_price else None)
        if not self._kf_init:
            init_cl = cl_p if (cl_p and cl_p > 0) else (bn_p or 0.0)
            init_b = (bn_p - init_cl) if (bn_p and init_cl and bn_p > 0) else 0.0
            if init_cl > 0:
                self._kf_x0 = float(init_cl)
                self._kf_x1 = float(init_b)
                self._kf_init = True
                self._kf_last_ts = float(ts_sec)
        elif self._kf_last_ts is None or ts_sec > self._kf_last_ts:
            if self._kf_last_ts is not None:
                dt = max(0.01, min(60.0, float(ts_sec) - self._kf_last_ts))
                self._kf_p00 += 1.0 * dt
                self._kf_p11 += 0.05 * dt
            self._kf_last_ts = float(ts_sec)
            if cl_p is not None and cl_p > 0 and math.isfinite(cl_p):
                self._kf_update_obs(float(cl_p), 1.0, 0.0, 2.5)
            if bn_p is not None and bn_p > 0 and math.isfinite(bn_p):
                self._kf_update_obs(float(bn_p), 1.0, 1.0, 0.4)

        cp_price = cl_p if (cl_p and cl_p > 0 and math.isfinite(cl_p)) else spot
        if cp_price > 0 and math.isfinite(cp_price):
            if self._cp_last_ts is not None and self._cp_last_price is not None and ts_sec > self._cp_last_ts:
                dt_cp = float(ts_sec) - self._cp_last_ts
                self._cp_fast_mode_rem = max(0.0, self._cp_fast_mode_rem - dt_cp)
                lr = math.log(cp_price / self._cp_last_price)
                rate_sq = (lr * lr) / dt_cp
                ref_var = max(vol_30s ** 2, 1e-11)
                self._cp_cusum_stat = max(0.0, self._cp_cusum_stat + (rate_sq / ref_var) - 2.5)
                alpha_fast = 1.0 - math.exp(-dt_cp / 8.0)
                self._cp_fast_var = alpha_fast * rate_sq + (1.0 - alpha_fast) * self._cp_fast_var
                if self._cp_cusum_stat > 12.0:
                    self._cp_fast_mode_rem = 45.0
                    self._cp_cusum_stat = 0.0
                    self._cp_fast_var = max(self._cp_fast_var, rate_sq)
            if self._cp_last_ts is None or ts_sec > self._cp_last_ts:
                self._cp_last_ts = float(ts_sec)
                self._cp_last_price = float(cp_price)

    def _get_changepoint_vol(self, fallback_vol_per_sec: float) -> float:
        if self._cp_fast_mode_rem > 0.0 and self._cp_fast_var > 0.0:
            return math.sqrt(self._cp_fast_var)
        return fallback_vol_per_sec

    def _evaluate_predictor_side(
        self,
        spot: float,
        time_left: float,
        vol_per_sec: float,
        side: str,
        locked_twap: Optional[float],
    ) -> Tuple[ModelOutput, float]:
        """Compute ModelOutput honoring `edge_predictor_mode` (`brownian` | `m38_strict_consensus` | `m49_dual_band`)."""
        mode = str(getattr(self.config, "edge_predictor_mode", "brownian") or "brownian").strip().lower()
        if mode == "m38_strict_consensus":
            kf_spot = self._kf_x0 if self._kf_x0 > 0 else spot
            vol_eff = max(vol_per_sec, 1e-6)
            out_cl = self._compute_side_model(spot, time_left, vol_eff, side, locked_twap)
            out_kf = self._compute_side_model(kf_spot, time_left, vol_eff, side, locked_twap)
            p_raw = min(out_cl.p_raw, out_kf.p_raw)
            p_cal = min(out_cl.p_calibrated, out_kf.p_calibrated)
            z_cons = min(out_cl.z_score, out_kf.z_score)
            lead_cons = min(out_cl.lead_usd, out_kf.lead_usd)
            return (
                ModelOutput(
                    lead_usd=lead_cons,
                    time_left_sec=time_left,
                    vol_per_sec=vol_eff,
                    z_score=z_cons,
                    p_raw=p_raw,
                    p_calibrated=p_cal,
                ),
                vol_eff,
            )
        if mode == "m49_dual_band":
            kf_spot = self._kf_x0 if self._kf_x0 > 0 else spot
            vol_cp = self._get_changepoint_vol(vol_per_sec)
            vol_eff = max(vol_per_sec, 0.85 * vol_cp, 1e-6)
            out_cl = self._compute_side_model(spot, time_left, vol_eff, side, locked_twap)
            out_kf = self._compute_side_model(kf_spot, time_left, vol_eff, side, locked_twap)
            p_raw = min(out_cl.p_raw, out_kf.p_raw)
            p_cal = min(out_cl.p_calibrated, out_kf.p_calibrated)
            z_cons = min(out_cl.z_score, out_kf.z_score)
            lead_cons = min(out_cl.lead_usd, out_kf.lead_usd)
            return (
                ModelOutput(
                    lead_usd=lead_cons,
                    time_left_sec=time_left,
                    vol_per_sec=vol_eff,
                    z_score=z_cons,
                    p_raw=p_raw,
                    p_calibrated=p_cal,
                ),
                vol_eff,
            )
        return self._compute_side_model(spot, time_left, vol_per_sec, side, locked_twap), vol_per_sec

    def _m49_dual_band_reason(
        self,
        side: str,
        ask_price: Optional[float],
        z_score: float,
        elapsed: float,
        time_left: float,
        twap_alpha: float,
        locked_twap: Optional[float],
        er_120s: float,
        vr_q4: float,
        vel_15s: float,
        vol_eff: float,
    ) -> Optional[str]:
        """Exact `M49_DualBandAlphaKelly` gate check; returns None if allowed or reason string."""
        mode = str(getattr(self.config, "edge_predictor_mode", "brownian") or "brownian").strip().lower()
        if mode != "m49_dual_band":
            return None
        if ask_price is None or ask_price <= 0:
            return "No ask liquidity"
        early_min = float(getattr(self.config, "m49_early_price_min", 0.90) or 0.90)
        early_z = float(getattr(self.config, "m49_early_z_min", 1.55) or 1.55)
        if ask_price >= early_min and z_score >= early_z:
            return None
        unlock_el = float(getattr(self.config, "m49_unlock_elapsed", 255.0) or 255.0)
        unlock_alpha = float(getattr(self.config, "m49_unlock_alpha", 0.25) or 0.25)
        unlock_twap_z = float(getattr(self.config, "m49_unlock_twap_z", 0.70) or 0.70)
        sign = 1.0 if side == "Up" else -1.0
        twap_z = 0.0
        if locked_twap is not None and locked_twap > 0 and self.strike_price_K and self.strike_price_K > 0:
            d = math.log(locked_twap / self.strike_price_K) * sign
            denom = max(max(vol_eff, 1e-6) * math.sqrt(max(time_left, 1e-6)), 1e-9)
            twap_z = d / denom
        er_ok = math.isfinite(er_120s) and er_120s >= 0.20
        vr_ok = math.isfinite(vr_q4) and vr_q4 >= 1.00
        vel_ok = math.isfinite(vel_15s) and (vel_15s * sign) >= 0.0
        if (
            elapsed >= unlock_el
            and twap_alpha >= unlock_alpha
            and twap_z >= unlock_twap_z
            and er_ok
            and vr_ok
            and vel_ok
        ):
            return None
        return (
            f"M49 DualBand locked (ask={ask_price:.3f}<{early_min:.2f} or z={z_score:.2f}<{early_z:.2f}; "
            f"t={elapsed:.0f}s/{unlock_el:.0f}s twapZ={twap_z:.2f}/{unlock_twap_z:.2f})"
        )

    @staticmethod
    def _official_twap(health: Optional[FeedHealthTracker]) -> Optional[float]:
        if health is None or not hasattr(health, "chainlink_twap"):
            return None
        px = getattr(health.chainlink_twap, "last_price", None)
        return float(px) if px is not None and px > 0 else None

    def get_telemetry(self) -> Dict[str, Any]:
        """Returns latest real-time EdgeStrategy diagnostic snapshot for dashboard UI."""
        return dict(self._last_telemetry)

    def reset_window(self, window_start: int, strike_price_K: Optional[float]) -> None:
        self.window_start = window_start
        self.strike_price_K = strike_price_K
        self.has_traded = False
        self.active_position = None
        self._peak_post_entry_prob = 0.0
        self._bid_stop_since_ts = None
        self._trailing_prob_since_ts = None
        self.filter_engine = FilterEngine(self.config)
        self._twap_sum = 0.0
        self._twap_count = 0
        self._twap_last_ts = 0.0
        self._last_cl_price = None
        self._last_telemetry = {}
        self._entry_attempts = 0
        self._entry_retry_until_ts = 0.0

    def configure_entry_retries(self, max_attempts: int = 1, retry_cooldown_sec: float = 2.0) -> None:
        """Enable bounded transient BUY retry loop (used strictly in live mode)."""
        self._max_entry_attempts = max(1, int(max_attempts))
        self._default_retry_cooldown_sec = max(0.0, float(retry_cooldown_sec))

    def clear_unfilled_position(self) -> None:
        """Clears unfilled active_position when BUY is rejected/blocked while staying latched."""
        self.active_position = None
        self._peak_post_entry_prob = 0.0
        self._bid_stop_since_ts = None
        self._trailing_prob_since_ts = None

    def on_live_entry_retry_eligible(
        self,
        reason: str = "",
        current_ts: Optional[float] = None,
        cooldown_sec: Optional[float] = None,
        has_open_or_partial: bool = False,
    ) -> bool:
        """Unlatch transient live BUY miss with cooldown if attempts remain and no position/fill exists."""
        if has_open_or_partial or self._entry_attempts >= self._max_entry_attempts:
            return False
        ts_now = time.time() if current_ts is None else float(current_ts)
        cd = self._default_retry_cooldown_sec if cooldown_sec is None else max(0.0, float(cooldown_sec))
        self.has_traded = False
        self.active_position = None
        self._peak_post_entry_prob = 0.0
        self._bid_stop_since_ts = None
        self._trailing_prob_since_ts = None
        self._entry_retry_until_ts = ts_now + cd
        return True

    def _effective_spot_and_twap(
        self,
        current_price: float,
        timestamp_sec: float,
        health: Optional[FeedHealthTracker],
    ) -> Tuple[float, Optional[float]]:
        """Resolves evaluation spot price (optionally Binance-led) and locked [240..300] TWAP mean."""
        if health and health.chainlink.last_price and health.binance.last_price:
            cl_p = health.chainlink.last_price
            bn_p = health.binance.last_price
            cl_ts_ms = health.chainlink.last_tick_ts_ms or 0
            bn_ts_ms = health.binance.last_tick_ts_ms or 0
            if self._last_cl_price != cl_p and abs(cl_ts_ms - bn_ts_ms) <= 3000:
                self._last_cl_price = cl_p
                sample_basis = cl_p - bn_p
                self._cl_bn_basis = sample_basis if self._cl_bn_basis == 0.0 else (0.75 * self._cl_bn_basis + 0.25 * sample_basis)

        spot = current_price
        if getattr(self.config, "prefer_binance_spot", False) and health and health.binance.last_price:
            bn_ts = (health.binance.last_tick_ts_ms or 0)
            cl_ts = (health.chainlink.last_tick_ts_ms or 0)
            if bn_ts >= cl_ts:
                spot = health.binance.last_price + self._cl_bn_basis

        twap_w = float(getattr(self.config, "twap_window_sec", 60.0) or 60.0)
        elapsed = timestamp_sec - self.window_start
        locked_twap = None
        if getattr(self.config, "use_twap_model", False) and elapsed >= (300.0 - twap_w):
            twap_sample = (health.chainlink.last_price if health and health.chainlink.last_price else spot)
            if twap_sample > 0 and (timestamp_sec - self._twap_last_ts) >= 0.5:
                self._twap_sum += twap_sample
                self._twap_count += 1
                self._twap_last_ts = timestamp_sec
            if self._twap_count > 0:
                locked_twap = self._twap_sum / self._twap_count
        return spot, locked_twap

    def _compute_side_model(
        self,
        spot: float,
        time_left: float,
        vol_per_sec: float,
        side: str,
        locked_twap: Optional[float],
    ) -> ModelOutput:
        if getattr(self.config, "use_twap_model", False):
            return self.model.compute_twap_probability(
                current_price=spot,
                strike_price_K=self.strike_price_K or 0.0,
                time_left_sec=time_left,
                vol_per_sec=vol_per_sec,
                side=side,
                twap_window_sec=float(getattr(self.config, "twap_window_sec", 60.0) or 60.0),
                locked_twap_price=locked_twap,
            )
        return self.model.compute_probability(
            current_price=spot,
            strike_price_K=self.strike_price_K or 0.0,
            time_left_sec=time_left,
            vol_per_sec=vol_per_sec,
            side=side,
        )

    def get_dynamic_min_edge(self, time_left_sec: float) -> float:
        """
        Optional dynamic edge schedule:
        As time runs out and uncertainty drops, edge requirement can adjust smoothly.
        """
        base_edge = self.config.min_edge
        # Default: constant min_edge
        return base_edge

    def snapshot_telemetry(
        self,
        current_price: float,
        timestamp_sec: float,
        books: Dict[str, TokenOrderBook],
        health: Optional[FeedHealthTracker] = None,
        official_twap: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Builds a non-mutating real-time telemetry snapshot for dashboard display."""
        elapsed = max(0.0, timestamp_sec - self.window_start) if self.window_start > 0 else 0.0
        time_left = max(0.0, 300.0 - elapsed)
        cl_spot = health.chainlink.last_price if health else None
        bn_spot = health.binance.last_price if health else None
        effective_spot = current_price
        if getattr(self.config, "prefer_binance_spot", False) and bn_spot:
            bn_ts = (health.binance.last_tick_ts_ms or 0) if health else 0
            cl_ts = (health.chainlink.last_tick_ts_ms or 0) if health else 0
            if bn_ts >= cl_ts and self._cl_bn_basis != 0.0:
                effective_spot = bn_spot + self._cl_bn_basis

        twap_w = float(getattr(self.config, "twap_window_sec", 60.0) or 60.0)
        locked_twap = (self._twap_sum / self._twap_count) if (getattr(self.config, "use_twap_model", False) and elapsed >= (300.0 - twap_w) and self._twap_count > 0) else None
        eff_official_twap = official_twap if (official_twap and official_twap > 0) else self._official_twap(health)
        active_stake = self._active_stake_usd()
        vol_per_sec = self.ewma_vol.get_short_vol_per_sec()
        vol_spike_ratio = self.ewma_vol.get_vol_spike_ratio()
        vol_regime = "low" if vol_per_sec < 0.0001 else ("medium" if vol_per_sec < 0.0003 else "high")
        required_edge = self.get_dynamic_min_edge(time_left)
        eff_z_min = self._effective_z_min()
        in_window = self.config.entry_start_sec <= elapsed <= self.config.entry_end_sec
        feed_err = self.filter_engine.check_feed_health(health, current_ts=timestamp_sec)
        vol_err = self.filter_engine.check_vol_spike(vol_spike_ratio)
        er_120s = self.get_kaufman_er_120s(timestamp_sec)
        vr_q4 = self.get_variance_ratio_q4(timestamp_sec)
        twap_alpha, _ = self._partial_twap_state(elapsed, locked_twap)
        vr_err = self.filter_engine.check_vr_q4(vr_q4)
        vel_15s = self._vel_15s(effective_spot or 0.0, timestamp_sec)
        r66_any_ok = False
        r65_any_ok = True
        r66_best_top2 = 0.0
        r66_best_obi = 0.5

        sides_data: Dict[str, Dict[str, Any]] = {}
        for side in ("Up", "Down"):
            book = books.get(side)
            best_ask = book.best_ask() if book else None
            best_bid = book.best_bid() if book else None
            spread = book.spread() if book else None
            bm = book.get_r66_metrics() if book else {"top2_ask_usd": 0.0, "obi_top3": 0.5}
            r66_best_top2 = max(r66_best_top2, float(bm.get("top2_ask_usd", 0.0) or 0.0))
            if best_ask is not None:
                r66_best_obi = max(r66_best_obi, float(bm.get("obi_top3", 0.5) or 0.5)) if r66_any_ok else float(bm.get("obi_top3", 0.5) or 0.5)

            m_out, eff_model_vol = (
                self._evaluate_predictor_side(effective_spot or 0.0, time_left, vol_per_sec, side, locked_twap)
                if (self.strike_price_K and effective_spot and effective_spot > 0)
                else (None, vol_per_sec)
            )
            entry_price = best_ask
            fee_per_share = 0.0
            net_edge = None
            blocker = None

            if not self.strike_price_K or not effective_spot or effective_spot <= 0:
                blocker = "Awaiting Chainlink K / Spot"
            elif self.has_traded:
                blocker = f"Position entered ({self.active_position.side if self.active_position else 'OPEN'})"
            elif not in_window:
                blocker = f"Window opens at {int(self.config.entry_start_sec)}s" if elapsed < self.config.entry_start_sec else f"Window closed ({int(self.config.entry_end_sec)}s)"
            elif feed_err:
                blocker = feed_err

            if entry_price is not None and entry_price > 0 and m_out is not None:
                if self.config.order_style == "taker" and getattr(self.config, "use_5m_crypto_fee", False):
                    est_shares = active_stake / entry_price
                    fee_per_share = calculate_polymarket_5m_crypto_fee(est_shares, entry_price) / est_shares
                else:
                    rate = self.config.maker_fee_rate if self.config.order_style == "maker" else self.config.taker_fee_rate
                    fee_per_share = entry_price * rate
                net_edge = m_out.p_calibrated - entry_price - fee_per_share

            twap_err = self.filter_engine.check_twap_lead(side, eff_official_twap, self.strike_price_K)
            ofi_err = self.filter_engine.check_ofi_alignment(side, health, current_ts=timestamp_sec)
            er_err = self.filter_engine.check_er_120s(
                er_120s,
                side=side,
                elapsed_sec=elapsed,
                twap_locked_alpha=twap_alpha,
                twap_partial_mean=locked_twap,
                strike_k=self.strike_price_K,
            )
            r66_err = self.filter_engine.check_deep_book(book)
            r65_err = self.filter_engine.check_basis_divergence(side, cl_spot, bn_spot, self.strike_price_K)
            if r66_err is None:
                r66_any_ok = True
            if r65_err is not None and m_out is not None and m_out.lead_usd >= 0:
                r65_any_ok = False
            m49_err = (
                self._m49_dual_band_reason(
                    side=side,
                    ask_price=best_ask,
                    z_score=m_out.z_score,
                    elapsed=elapsed,
                    time_left=time_left,
                    twap_alpha=twap_alpha,
                    locked_twap=locked_twap,
                    er_120s=er_120s,
                    vr_q4=vr_q4,
                    vel_15s=vel_15s,
                    vol_eff=eff_model_vol,
                )
                if m_out is not None
                else None
            )
            twap_lead_side = (
                ((1.0 if side == "Up" else -1.0) * (eff_official_twap - self.strike_price_K))
                if (eff_official_twap and self.strike_price_K) else None
            )

            if blocker is None and m_out is not None:
                lead_err = self.filter_engine.check_lead_size(m_out.z_score, m_output_lead := m_out.lead_usd, z_min_override=eff_z_min)
                drift_err = self.filter_engine.check_adverse_drift(side, window_sec=30.0)
                if lead_err:
                    blocker = lead_err
                elif twap_err:
                    blocker = twap_err
                elif ofi_err:
                    blocker = ofi_err
                elif er_err:
                    blocker = er_err
                elif vr_err:
                    blocker = vr_err
                elif r65_err:
                    blocker = r65_err
                elif r66_err:
                    blocker = r66_err
                elif vol_err:
                    blocker = vol_err
                elif drift_err:
                    blocker = drift_err
                elif entry_price is None:
                    blocker = "No ask liquidity"
                elif spread is None or spread > self.config.spread_max:
                    blocker = f"Spread {(spread or 0):.3f} > {self.config.spread_max:.3f}"
                elif m49_err:
                    blocker = m49_err
                elif not (self.config.price_min <= entry_price <= self.config.price_max):
                    blocker = f"Ask {entry_price:.3f} outside [{self.config.price_min:.2f}, {self.config.price_max:.2f}]"
                elif net_edge is None or net_edge < required_edge:
                    blocker = f"Edge {((net_edge or 0) * 100):+.2f}% < {(required_edge * 100):.2f}%"
                if m_output_lead >= 0:
                    self.last_model_prob = max(0.50, min(0.99, float(m_out.p_calibrated)))

            sides_data[side] = {
                "p_raw": round(m_out.p_raw, 4) if m_out else None,
                "p_cal": round(m_out.p_calibrated, 4) if m_out else None,
                "z_score": round(m_out.z_score, 2) if m_out else 0.0,
                "lead_usd": round(m_out.lead_usd, 2) if m_out else 0.0,
                "twap_lead_usd": round(twap_lead_side, 2) if twap_lead_side is not None else None,
                "best_ask": round(best_ask, 4) if best_ask is not None else None,
                "best_bid": round(best_bid, 4) if best_bid is not None else None,
                "spread": round(spread, 4) if spread is not None else None,
                "fee_per_share": round(fee_per_share, 5),
                "net_edge": round(net_edge, 4) if net_edge is not None else None,
                "required_edge": round(required_edge, 4),
                "qualified": blocker is None,
                "blocker": blocker or "QUALIFIED",
            }

        lead_up = ((cl_spot or effective_spot or 0.0) - self.strike_price_K) if (self.strike_price_K and (cl_spot or effective_spot)) else None
        twap_locked_pct = min(100.0, max(0.0, ((elapsed - (300.0 - twap_w)) / twap_w) * 100.0)) if twap_w > 0 and elapsed >= (300.0 - twap_w) else 0.0
        div_ratio, is_div = health.get_divergence() if health else (None, False)
        bn_cl_basis = (bn_spot - cl_spot) if (bn_spot and cl_spot) else (-self._cl_bn_basis if self._cl_bn_basis else None)
        official_twap_lead_up = (eff_official_twap - self.strike_price_K) if (eff_official_twap and self.strike_price_K) else None
        twap_lead_ok = bool(
            (not bool(getattr(self.config, "require_twap_lead", False)))
            or (official_twap_lead_up is not None and abs(official_twap_lead_up) > 0)
        )

        self._last_telemetry = {
            "variant": getattr(self.config, "strategy_variant", "") or "EDGE",
            "bot_label": getattr(self.config, "bot_label", "") or "",
            "entry_start_sec": self.config.entry_start_sec,
            "entry_end_sec": self.config.entry_end_sec,
            "price_min": self.config.price_min,
            "price_max": self.config.price_max,
            "min_edge": required_edge,
            "z_min": round(eff_z_min, 3),
            "stake_usd": active_stake,
            "require_ofi_align": bool(getattr(self.config, "require_ofi_align", False)),
            "enable_r48_conf_tier": bool(getattr(self.config, "enable_r48_conf_tier", False)),
            "enable_r50_wr_throttle": bool(getattr(self.config, "enable_r50_wr_throttle", False)),
            "use_twap_model": bool(getattr(self.config, "use_twap_model", False)),
            "prefer_binance_spot": bool(getattr(self.config, "prefer_binance_spot", False)),
            "require_twap_lead": bool(getattr(self.config, "require_twap_lead", False)),
            "use_5m_crypto_fee": bool(getattr(self.config, "use_5m_crypto_fee", False)),
            "crypto_fee_coeff": POLYMARKET_5M_CRYPTO_FEE_COEFF,
            "max_vwap_z": getattr(self.config, "max_vwap_z", None),
            "min_er_120s": float(getattr(self.config, "min_er_120s", 0.0) or 0.0),
            "r55_adaptive_er": bool(getattr(self.config, "r55_adaptive_er", False)),
            "er_120s": round(float(er_120s), 3),
            "er_ok": any(s.get("qualified") for s in sides_data.values()) or float(er_120s) >= float(getattr(self.config, "min_er_120s", 0.0) or 0.0),
            "min_vr_q4": float(getattr(self.config, "min_vr_q4", 0.0) or 0.0),
            "vr_q4": round(float(vr_q4), 3),
            "vr_ok": vr_err is None,
            "enable_r66_deep_book": bool(getattr(self.config, "enable_r66_deep_book", False)),
            "r66_min_top2_usd": float(getattr(self.config, "r66_min_top2_usd", 25.0) or 25.0),
            "r66_min_obi_top3": float(getattr(self.config, "r66_min_obi_top3", 0.42) or 0.42),
            "r66_max_spread": float(getattr(self.config, "r66_max_spread", 0.02) or 0.02),
            "r66_top2_ask_usd": round(r66_best_top2, 2),
            "r66_obi_top3": round(r66_best_obi, 3),
            "r66_ok": r66_any_ok,
            "enable_r65_basis_block": bool(getattr(self.config, "enable_r65_basis_block", False)),
            "r65_close_lead_usd": float(getattr(self.config, "r65_close_lead_usd", 20.0) or 20.0),
            "r65_ok": r65_any_ok,
            "edge_predictor_mode": str(getattr(self.config, "edge_predictor_mode", "brownian") or "brownian"),
            "max_stake_cap_usd": self._dynamic_stake_cap_usd,
            "r62_twap_guard": bool(getattr(self.config, "r62_twap_guard", False)),
            "reject_adverse_price_drop": float(getattr(self.config, "reject_adverse_price_drop", 0.0) or 0.0),
            "trailing_prob_stop": bool(getattr(self.config, "trailing_prob_stop", False)),
            "trailing_prob_max_exit_prob": getattr(self.config, "trailing_prob_max_exit_prob", None),
            "trailing_prob_persist_sec": float(getattr(self.config, "trailing_prob_persist_sec", 0.0) or 0.0),
            "stop_loss_bid_max": getattr(self.config, "stop_loss_bid_max", None),
            "stop_loss_bid_persist_sec": float(getattr(self.config, "stop_loss_bid_persist_sec", 2.0) or 0.0),
            "stop_loss_require_adverse_spot": bool(getattr(self.config, "stop_loss_require_adverse_spot", False)),
            "platt_a": self.model.platt_a,
            "platt_b": self.model.platt_b,
            "strike_k": round(self.strike_price_K, 2) if self.strike_price_K else None,
            "chainlink_spot": round(cl_spot, 2) if cl_spot else None,
            "chainlink_twap": round(eff_official_twap, 2) if eff_official_twap else None,
            "official_twap_lead_usd": round(official_twap_lead_up, 2) if official_twap_lead_up is not None else None,
            "twap_lead_ok": twap_lead_ok,
            "locked_twap": round(locked_twap, 2) if locked_twap else None,
            "twap_locked_pct": round(twap_locked_pct, 1),
            "binance_spot": round(bn_spot, 2) if bn_spot else None,
            "bn_cl_basis_usd": round(bn_cl_basis, 2) if bn_cl_basis is not None else None,
            "divergence_pct": round(div_ratio * 100.0, 3) if div_ratio is not None else None,
            "is_divergent": bool(is_div),
            "lead_usd": round(lead_up, 2) if lead_up is not None else None,
            "vol_per_sec": round(vol_per_sec, 6),
            "vol_spike_ratio": round(vol_spike_ratio, 2),
            "vol_regime": vol_regime,
            "in_window": in_window,
            "has_traded": self.has_traded,
            "active_side": self.active_position.side if self.active_position else None,
            "feed_healthy": feed_err is None,
            "feed_reason": feed_err or "OK",
            "sides": sides_data,
        }
        return self._last_telemetry

    def on_tick(
        self,
        current_price: float,
        timestamp_sec: float,
        books: Dict[str, TokenOrderBook],
        health: Optional[FeedHealthTracker] = None,
    ) -> Optional[TradeSignal]:
        if self.strike_price_K is None or current_price <= 0:
            return None

        spot, locked_twap = self._effective_spot_and_twap(current_price, timestamp_sec, health)

        # Update rolling volatility, Kalman/Changepoint quant state, and causal 120s/180s spot buffers
        self.ewma_vol.update(spot, timestamp_sec)
        self._update_kalman_and_changepoint(spot, timestamp_sec, self.ewma_vol.get_short_vol_per_sec(), health)
        self._record_spot_history(spot, timestamp_sec)
        spot_vwap_z = self._spot_180s_zscore(spot)
        vel_15s = self._vel_15s(spot, timestamp_sec)

        elapsed = timestamp_sec - self.window_start
        time_left = max(0.0, 300.0 - elapsed)

        # 1. Check for Early Exit / R46 Trailing Prob Stop if currently holding an open trade
        if self.has_traded and self.active_position and (self.config.early_exit or getattr(self.config, "trailing_prob_stop", False)):
            exit_sig = self._check_early_exit(spot, time_left, books, timestamp_sec, locked_twap=locked_twap)
            if exit_sig:
                return exit_sig

        # If already traded in this window, don't enter again
        if self.has_traded:
            return None

        # 2. Check Entry Window [ENTRY_START, ENTRY_END] (e.g. 120s - 285s) and retry cooldown
        if timestamp_sec < self._entry_retry_until_ts:
            return None
        if not (self.config.entry_start_sec <= elapsed <= self.config.entry_end_sec):
            return None

        vol_per_sec = self.ewma_vol.get_short_vol_per_sec()
        vol_spike_ratio = self.ewma_vol.get_vol_spike_ratio()
        required_edge = self.get_dynamic_min_edge(time_left)
        eff_z_min = self._effective_z_min()
        active_stake = self._active_stake_usd()
        official_twap = self._official_twap(health)
        er_120s = self.get_kaufman_er_120s(timestamp_sec)
        vr_q4 = self.get_variance_ratio_q4(timestamp_sec)
        twap_alpha, _ = self._partial_twap_state(elapsed, locked_twap)

        for side in ("Up", "Down"):
            opp_side = "Down" if side == "Up" else "Up"
            book = books.get(side)
            if not book:
                continue

            # Compute calibrated probability (supports Brownian / M38 strict consensus / M49 dual-band)
            m_output, eff_model_vol = self._evaluate_predictor_side(spot, time_left, vol_per_sec, side, locked_twap)

            # Record per-side lead for adverse drift tracking
            self.filter_engine.record_lead(timestamp_sec, m_output.lead_usd, side=side)

            # Evaluate pre-trade filter suite with simulated replay clock
            filter_res, fill = self.filter_engine.evaluate_entry(
                side=side,
                z_score=m_output.z_score,
                lead_usd=m_output.lead_usd,
                vol_spike_ratio=vol_spike_ratio,
                book=book,
                stake_usd=active_stake,
                health=health,
                current_ts=timestamp_sec,
                official_twap=official_twap,
                strike_k=self.strike_price_K,
                spot_vwap_z=spot_vwap_z,
                z_min_override=eff_z_min,
                er_120s=er_120s,
                vr_q4=vr_q4,
                elapsed_sec=elapsed,
                twap_locked_alpha=twap_alpha,
                twap_partial_mean=locked_twap,
            )

            if not filter_res.passed or fill is None:
                continue

            avg_price, shares, spent = fill
            best_ask = book.best_ask() or avg_price
            best_bid = book.best_bid()

            # Check M49 Dual-Band regime unlock gate before order construction
            if self._m49_dual_band_reason(
                side=side,
                ask_price=best_ask,
                z_score=m_output.z_score,
                elapsed=elapsed,
                time_left=time_left,
                twap_alpha=twap_alpha,
                locked_twap=locked_twap,
                er_120s=er_120s,
                vr_q4=vr_q4,
                vel_15s=vel_15s,
                vol_eff=eff_model_vol,
            ) is not None:
                continue

            if self.config.order_style == "maker":
                if best_bid is None:
                    continue
                entry_price = min(round(best_ask - 0.01, 2), round(best_bid + 0.01, 2)) if (best_ask - best_bid) >= 0.02 else best_bid
                if entry_price <= 0:
                    continue
                shares = spent / entry_price
                fee_rate = self.config.maker_fee_rate
            else:
                entry_price = avg_price
                fee_rate = self.config.taker_fee_rate

            # Check price band: PRICE_MIN <= entry_price <= PRICE_MAX
            if not (self.config.price_min <= entry_price <= self.config.price_max):
                continue

            # Calculate fees & expected edge
            if self.config.order_style == "taker" and getattr(self.config, "use_5m_crypto_fee", False):
                total_fee = calculate_polymarket_5m_crypto_fee(shares, entry_price)
                fee_per_share = (total_fee / shares) if shares > 0 else 0.0
            else:
                fee_per_share = entry_price * fee_rate
                total_fee = spent * fee_rate
            edge = m_output.p_calibrated - entry_price - fee_per_share

            # Primary gate: edge >= MIN_EDGE
            if edge < required_edge:
                continue

            # R48_ConfidenceTierMultiplier: post-compounding bounded [0.75x, 1.25x] edge/z tilt
            if bool(getattr(self.config, "enable_r48_conf_tier", False)) and self.config.order_style != "maker":
                mult = 0.75 if edge < 0.030 else (1.25 if (edge >= 0.055 and m_output.z_score >= 1.6) else 1.00)
                cap_limit = float(getattr(self.config, "r48_max_stake_usd", 25.0) or 25.0)
                if self._dynamic_stake_cap_usd is not None:
                    cap_limit = min(cap_limit, self._dynamic_stake_cap_usd)
                eff_stake = round(max(1.0, min(cap_limit, active_stake * mult)), 2)
                if abs(eff_stake - active_stake) >= 0.01:
                    fill_r48 = book.simulate_buy(eff_stake)
                    if fill_r48 is None:
                        continue
                    avg_p2, sh2, sp2 = fill_r48
                    slip2 = ((avg_p2 - best_ask) / best_ask) if best_ask > 0 else 0.0
                    if slip2 > self.config.max_slippage or not (self.config.price_min <= avg_p2 <= self.config.price_max):
                        continue
                    entry_price, shares, spent = avg_p2, sh2, sp2
                    if getattr(self.config, "use_5m_crypto_fee", False):
                        total_fee = calculate_polymarket_5m_crypto_fee(shares, entry_price)
                        fee_per_share = (total_fee / shares) if shares > 0 else 0.0
                    else:
                        fee_per_share = entry_price * fee_rate
                        total_fee = spent * fee_rate
                    edge = m_output.p_calibrated - entry_price - fee_per_share
                    if edge < required_edge:
                        continue

            self.last_model_prob = max(0.50, min(0.99, float(m_output.p_calibrated)))

            opp_book = books.get(opp_side)
            cp_prob = (opp_book.best_ask() or 0.0) if opp_book else 0.0
            sig = TradeSignal(
                slug=f"btc-updown-5m-{self.window_start}",
                side=side,
                action="BUY",
                order_type=self.config.order_style,
                price=entry_price,
                shares=shares,
                cost_usd=spent,
                fee_usd=total_fee,
                elapsed_sec=elapsed,
                model_prob=m_output.p_calibrated,
                expected_edge=edge,
                timestamp_sec=timestamp_sec,
                trigger_prob=best_ask,
                counterpart_prob=cp_prob,
                z_score=m_output.z_score,
            )

            self.has_traded = True
            self._entry_attempts += 1
            self.active_position = sig
            self._peak_post_entry_prob = float(m_output.p_calibrated)
            self._bid_stop_since_ts = None
            log.info(
                "EDGE %s BUY %s @ %.3f x %.2f shares ($%.2f) | P_cal=%.3f Edge=%.3f z=%.2f (t+%.1fs)",
                self.config.order_style.upper(), side, entry_price, shares, spent, m_output.p_calibrated, edge, m_output.z_score, elapsed
            )
            return sig

        return None

    def _check_early_exit(
        self,
        current_price: float,
        time_left_sec: float,
        books: Dict[str, TokenOrderBook],
        timestamp_sec: float,
        locked_twap: Optional[float] = None,
    ) -> Optional[TradeSignal]:
        """Section 3.6: Sell position to bids if model probability drops below EXIT_P."""
        pos = self.active_position
        if not pos or pos.shares <= 0 or self.strike_price_K is None:
            return None

        vol_per_sec = self.ewma_vol.get_short_vol_per_sec()
        m_output = self._compute_side_model(current_price, time_left_sec, vol_per_sec, pos.side, locked_twap)
        self._peak_post_entry_prob = max(self._peak_post_entry_prob, float(m_output.p_calibrated))

        book = books.get(pos.side)
        best_bid = book.best_bid() if book else None

        exit_reason = ""
        if self.config.early_exit and (m_output.p_calibrated < self.config.exit_p or m_output.lead_usd < 0):
            exit_reason = f"P={m_output.p_calibrated:.3f} < {self.config.exit_p:.2f}"
        elif getattr(self.config, "trailing_prob_stop", False):
            tau_min = float(getattr(self.config, "trailing_prob_min_rem_sec", 20.0))
            bid_stop_max = getattr(self.config, "stop_loss_bid_max", None)
            if bid_stop_max is not None and float(bid_stop_max) > 0.0:
                bid_stop_min = float(getattr(self.config, "stop_loss_bid_min", 0.05) or 0.0)
                persist_sec = max(0.0, float(getattr(self.config, "stop_loss_bid_persist_sec", 2.0) or 0.0))
                req_adv_spot = bool(getattr(self.config, "stop_loss_require_adverse_spot", False))
                spot_lead_usd = (
                    (current_price - self.strike_price_K)
                    if pos.side == "Up"
                    else (self.strike_price_K - current_price)
                )
                spot_adverse_ok = (not req_adv_spot) or (spot_lead_usd <= 0.0)
                if (
                    best_bid is not None
                    and bid_stop_min <= best_bid <= float(bid_stop_max)
                    and time_left_sec >= tau_min
                    and spot_adverse_ok
                ):
                    if self._bid_stop_since_ts is None:
                        self._bid_stop_since_ts = float(timestamp_sec)
                    held_sec = float(timestamp_sec) - self._bid_stop_since_ts
                    if held_sec >= persist_sec:
                        adv_tag = f", spot_lead={spot_lead_usd:+.2f}" if req_adv_spot else ""
                        exit_reason = (
                            f"R46 persisted bid stop bid={best_bid:.3f} <= {float(bid_stop_max):.2f} "
                            f"for {held_sec:.1f}s (P={m_output.p_calibrated:.3f}, tau={time_left_sec:.1f}s{adv_tag})"
                        )
                else:
                    self._bid_stop_since_ts = None
            elif best_bid is not None and best_bid > 0:
                drop = float(getattr(self.config, "trailing_prob_drop", 0.28))
                min_edge_exit = float(getattr(self.config, "trailing_prob_min_exit_edge", 0.05))
                max_exit_p = getattr(self.config, "trailing_prob_max_exit_prob", None)
                tp_persist_sec = max(0.0, float(getattr(self.config, "trailing_prob_persist_sec", 0.0) or 0.0))
                if (
                    time_left_sec >= tau_min
                    and (self._peak_post_entry_prob - m_output.p_calibrated) >= drop
                    and (best_bid - m_output.p_calibrated) >= min_edge_exit
                    and (max_exit_p is None or float(max_exit_p) <= 0.0 or m_output.p_calibrated <= float(max_exit_p))
                ):
                    r62_suppressed = False
                    if bool(getattr(self.config, "r62_twap_guard", False)) and self.strike_price_K and self.strike_price_K > 0.0:
                        elapsed_now = max(0.0, float(timestamp_sec) - float(self.window_start)) if self.window_start > 0 else 0.0
                        twap_alpha, twap_partial = self._partial_twap_state(elapsed_now, locked_twap)
                        g_alpha = float(getattr(self.config, "r62_guard_min_alpha", 0.20) or 0.20)
                        g_z = float(getattr(self.config, "r62_guard_twap_z", 0.40) or 0.40)
                        if (
                            twap_alpha >= g_alpha
                            and twap_partial is not None
                            and math.isfinite(float(twap_partial))
                            and float(twap_partial) > 0.0
                        ):
                            sign = 1.0 if pos.side == "Up" else -1.0
                            twap_z = (sign * math.log(float(twap_partial) / float(self.strike_price_K))) / max(
                                max(vol_per_sec, 1e-6) * math.sqrt(max(time_left_sec, 1e-6)),
                                1e-9,
                            )
                            if twap_z >= g_z:
                                r62_suppressed = True
                    if r62_suppressed:
                        self._trailing_prob_since_ts = None
                    else:
                        if self._trailing_prob_since_ts is None:
                            self._trailing_prob_since_ts = float(timestamp_sec)
                        held_sec = float(timestamp_sec) - self._trailing_prob_since_ts
                        if held_sec >= tp_persist_sec:
                            p_tag = f" for {held_sec:.1f}s" if tp_persist_sec > 0 else ""
                            exit_reason = (
                                f"R46 trailing stop P={m_output.p_calibrated:.3f} dropped from peak "
                                f"{self._peak_post_entry_prob:.3f} (bid={best_bid:.3f}{p_tag})"
                            )
                else:
                    self._trailing_prob_since_ts = None

        if exit_reason:
            if not book:
                return None

            sell_fill = book.simulate_sell(pos.shares)
            if sell_fill is None:
                return None

            avg_exit_price, shares_sold, usd_received = sell_fill
            if self.config.order_style == "taker" and getattr(self.config, "use_5m_crypto_fee", False):
                fee = calculate_polymarket_5m_crypto_fee(shares_sold, avg_exit_price)
            else:
                fee = usd_received * self.config.taker_fee_rate
            log.info(
                "EARLY EXIT %s: selling %.2f shares @ %.3f (rec=$%.2f, fee=$%.3f) | %s",
                pos.side, shares_sold, avg_exit_price, usd_received, fee, exit_reason,
            )
            # Clear position
            self.active_position = None
            self._bid_stop_since_ts = None
            return TradeSignal(
                slug=pos.slug,
                side=pos.side,
                action="SELL",
                order_type="taker",
                price=avg_exit_price,
                shares=shares_sold,
                cost_usd=usd_received,
                fee_usd=fee,
                elapsed_sec=300.0 - time_left_sec,
                model_prob=m_output.p_calibrated,
                expected_edge=0.0,
                timestamp_sec=timestamp_sec,
                signal_type="EARLY_EXIT",
            )

        return None


class ReversalStrategy(BaseStrategy):
    """
    Polymarket 5-Minute UP/DOWN Strategy (NEW_STRATEGY.md):
    - 0-179 seconds: Waiting phase, observe only, NO trades.
    - 180-299 seconds: Trading phase.
        - Initial entry: When either UP or DOWN outcome probability is 89% to 92% inclusive,
          trigger a $1 paper order for that outcome.
        - Reversal entry: After initial order, continuously monitor opposite outcome.
          When opposite outcome probability is 85% to 90% inclusive,
          trigger a reversal paper order for 10x initial amount ($10).
    - >= 300 seconds: Closed phase, no new entries.
    """

    def __init__(self, config: Optional[StrategyConfig] = None):
        super().__init__(config or StrategyConfig())
        self.window_start: int = 0
        self.strike_price_K: Optional[float] = None
        self.initial_order_placed: bool = False
        self.initial_side: Optional[str] = None
        self.initial_order_id: Optional[str] = None
        self.initial_order_ts: float = 0.0
        self.initial_shares: float = 0.0
        self.initial_cost_usd: float = 0.0
        self.early_exit_placed: bool = False
        self.early_exit_loss: float = 0.0
        self.early_exit_received: float = 0.0
        self.reversal_order_placed: bool = False
        self.reversal_stage: int = 0
        self.shares_held: Dict[str, float] = {"Up": 0.0, "Down": 0.0}
        self.cost_spent: Dict[str, float] = {"Up": 0.0, "Down": 0.0}
        self.total_spent_usd: float = 0.0
        self.current_side: Optional[str] = None
        self.spot_lead_start_ts: Dict[str, float] = {"Up": 0.0, "Down": 0.0}
        self.last_signal_spent: float = 0.0
        self.last_signal_shares: float = 0.0
        self.last_signal_side: Optional[str] = None
        self.dynamic_initial_usd: Optional[float] = None
        self.dynamic_reversal_usd: Optional[float] = None
        self.rejection_cooldown_until: Dict[str, float] = {}
        self.last_tick_ts: float = 0.0

    def set_dynamic_budgets(self, initial_usd: Optional[float], reversal_usd: Optional[float]) -> None:
        """Sets capital-derived dynamic order budgets for the strategy."""
        self.dynamic_initial_usd = initial_usd
        self.dynamic_reversal_usd = reversal_usd

    @property
    def has_traded(self) -> bool:
        """Marks window complete once initial entry placed (and reversals done if enabled)."""
        if not self.initial_order_placed:
            return False
        if getattr(self.config, "enable_reversals", True) and self.reversal_stage < getattr(self.config, "max_reversal_stages", 2):
            return False
        return True

    def reset_window(self, window_start: int, strike_price_K: Optional[float] = None) -> None:
        self.window_start = window_start
        self.strike_price_K = strike_price_K
        self.initial_order_placed = False
        self.initial_side = None
        self.initial_order_id = None
        self.initial_order_ts = 0.0
        self.initial_shares = 0.0
        self.initial_cost_usd = 0.0
        self.early_exit_placed = False
        self.early_exit_loss = 0.0
        self.early_exit_received = 0.0
        self.reversal_order_placed = False
        self.reversal_stage = 0
        self.shares_held = {"Up": 0.0, "Down": 0.0}
        self.cost_spent = {"Up": 0.0, "Down": 0.0}
        self.total_spent_usd = 0.0
        self.current_side = None
        self.spot_lead_start_ts = {"Up": 0.0, "Down": 0.0}
        self.last_signal_spent = 0.0
        self.last_signal_shares = 0.0
        self.last_signal_side = None
        self.rejection_cooldown_until = {}
        self.last_tick_ts = 0.0

    def on_order_rejected(
        self,
        signal_type: str,
        cooldown_sec: float = 0.0,
        current_ts: Optional[float] = None,
    ) -> None:
        """
        Called when an order signal is rejected (e.g. by RiskManager or Budget Sizing).
        Applies a brief cooldown when requested to prevent tight millisecond log spam loops.
        """
        now_ts = current_ts if current_ts is not None else self.last_tick_ts
        if cooldown_sec > 0 and now_ts > 0:
            self.rejection_cooldown_until[signal_type] = now_ts + cooldown_sec
        else:
            self.rejection_cooldown_until.pop(signal_type, None)

        if signal_type == "INITIAL":
            self.initial_order_placed = False
            self.initial_side = None
            self.initial_order_id = None
            self.initial_shares = 0.0
            self.initial_cost_usd = 0.0
            self.shares_held = {"Up": 0.0, "Down": 0.0}
            self.cost_spent = {"Up": 0.0, "Down": 0.0}
            self.total_spent_usd = 0.0
            self.current_side = None
            self.reversal_stage = 0
            self.last_signal_spent = 0.0
            self.last_signal_shares = 0.0
            self.last_signal_side = None
        elif signal_type in ("REVERSAL", "REVERSAL_1"):
            self.reversal_order_placed = False
            if self.reversal_stage == 1:
                self.reversal_stage = 0
                if self.last_signal_side:
                    self.shares_held[self.last_signal_side] = max(0.0, self.shares_held.get(self.last_signal_side, 0.0) - self.last_signal_shares)
                    self.cost_spent[self.last_signal_side] = max(0.0, self.cost_spent.get(self.last_signal_side, 0.0) - self.last_signal_spent)
                    self.total_spent_usd = max(0.0, self.total_spent_usd - self.last_signal_spent)
                    self.last_signal_spent = 0.0
                    self.last_signal_shares = 0.0
                    self.last_signal_side = None
        elif signal_type == "REVERSAL_2":
            if self.reversal_stage == 2:
                self.reversal_stage = 1
                if self.last_signal_side:
                    self.shares_held[self.last_signal_side] = max(0.0, self.shares_held.get(self.last_signal_side, 0.0) - self.last_signal_shares)
                    self.cost_spent[self.last_signal_side] = max(0.0, self.cost_spent.get(self.last_signal_side, 0.0) - self.last_signal_spent)
                    self.total_spent_usd = max(0.0, self.total_spent_usd - self.last_signal_spent)
                    self.last_signal_spent = 0.0
                    self.last_signal_shares = 0.0
                    self.last_signal_side = None
        elif signal_type == "EARLY_EXIT":
            self.early_exit_placed = False
            self.early_exit_loss = 0.0
            self.early_exit_received = 0.0

    def check_spot_lead_confirmed(
        self,
        side: str,
        current_spot: float,
        timestamp_sec: float,
    ) -> bool:
        """
        Validates whether Binance spot price leads the strike price in the direction of 'side'
        by at least reversal_spot_lead_usd, held continuously for reversal_persistence_sec.
        If strike_price_K is None or 0, returns True (e.g. tests without strike).
        """
        if self.strike_price_K is None or self.strike_price_K <= 0:
            return True

        min_lead = getattr(self.config, "reversal_spot_lead_usd", 15.0)
        persistence = getattr(self.config, "reversal_persistence_sec", 1.5)

        lead = (current_spot - self.strike_price_K) if side == "Up" else (self.strike_price_K - current_spot)
        if lead >= min_lead:
            first_ts = self.spot_lead_start_ts.get(side, 0.0)
            if first_ts <= 0.0:
                self.spot_lead_start_ts[side] = timestamp_sec
                return persistence <= 0.0
            return (timestamp_sec - first_ts) >= persistence
        else:
            self.spot_lead_start_ts[side] = 0.0
            return False

    def calculate_exact_recovery_stake(
        self,
        target_side: str,
        entry_price: float,
    ) -> float:
        """
        Calculates exact base stake to achieve net $0.00 recovery across window,
        crediting any shares already held on target_side.
        Formula:
          deficit = max(0, total_spent_usd - shares_held[target_side] * 1.0)
          base_stake = deficit / ( (1 / (entry_price * (1 + coeff*(1 - entry_price)))) - 1 )
        """
        held_shares = self.shares_held.get(target_side, 0.0)
        expected_payout_held = held_shares * 1.0
        deficit = max(0.0, self.total_spent_usd - expected_payout_held)
        if deficit <= 0.01:
            return 1.0

        fee_rate = POLYMARKET_5M_CRYPTO_FEE_COEFF * (1.0 - entry_price)
        effective_cost_per_share = entry_price * (1.0 + fee_rate)
        if effective_cost_per_share >= 1.0:
            return 1.0
        denom = (1.0 / effective_cost_per_share) - 1.0
        if denom <= 0.02:
            return 1.0

        base_stake = deficit / denom
        return max(1.0, round(base_stake, 2))

    def on_tick(
        self,
        current_price: float,
        timestamp_sec: float,
        books: Dict[str, TokenOrderBook],
        health: Optional[FeedHealthTracker] = None,
        data_receipt_ts: Optional[float] = None,
    ) -> Optional[TradeSignal]:
        self.last_tick_ts = timestamp_sec
        elapsed = timestamp_sec - self.window_start
        receipt_ts = data_receipt_ts or timestamp_sec

        # 0. Prime Hours enforcement (Option B: 13:30 to 01:00 IST)
        # Apply only to real-world timestamps (> 1_000_000_000, post-2001)
        if getattr(self.config, "prime_hours_only", False) and timestamp_sec > 1_000_000_000:
            import datetime
            dt_ist = datetime.datetime.fromtimestamp(timestamp_sec, tz=datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
            h, m = dt_ist.hour, dt_ist.minute
            is_prime = (h > 13) or (h == 13 and m >= 30) or (h == 0) or (h == 1 and m == 0 and dt_ist.second == 0)
            if not is_prime:
                return None

        # Rejection cooldown check to eliminate millisecond retry spam loops
        if not self.initial_order_placed and self.rejection_cooldown_until.get("INITIAL", 0.0) > timestamp_sec:
            return None
        if self.initial_order_placed and not self.reversal_order_placed and self.rejection_cooldown_until.get("REVERSAL", 0.0) > timestamp_sec:
            return None

        # 1. Strict time-window enforcement
        # Waiting phase: first 180 seconds -> NO trades
        if elapsed < self.config.reversal_window_start_sec:
            return None

        # Closed phase for initial snipe: initial order MUST enter within snipe window (default <= 210s)
        snipe_cutoff = getattr(self.config, "initial_snipe_end_sec", getattr(self.config, "reversal_window_end_sec", 210.0))
        if not self.initial_order_placed and elapsed >= snipe_cutoff:
            return None

        # Closed phase: at or after 300 seconds -> window concluded, NO trades
        if elapsed >= 300.0:
            return None

        # 2. Extract books for Up and Down (supporting 'Up'/'Down' keys or side property)
        book_up = books.get("Up")
        book_down = books.get("Down")
        if book_up is None or book_down is None:
            for k, b in books.items():
                if k.lower() == "up" or getattr(b, "side", "").lower() == "up":
                    book_up = b
                elif k.lower() == "down" or getattr(b, "side", "").lower() == "down":
                    book_down = b

        # Extract best asks with prediction market complement derivation: ask(Up) = 1.0 - bid(Down)
        up_prob = book_up.best_ask() if book_up else None
        down_prob = book_down.best_ask() if book_down else None

        if up_prob is None and book_down and book_down.best_bid() is not None:
            up_prob = round(1.0 - book_down.best_bid(), 4)
        if down_prob is None and book_up and book_up.best_bid() is not None:
            down_prob = round(1.0 - book_up.best_bid(), 4)

        # If data is completely missing, do not trigger
        if up_prob is None and down_prob is None:
            return None

        # 3. Check INITIAL Entry (if not yet placed)
        if not self.initial_order_placed:
            for side, prob, counterpart_prob, book, opp_b in (
                ("Up", up_prob, down_prob, book_up, book_down),
                ("Down", down_prob, up_prob, book_down, book_up),
            ):
                if prob is None or book is None:
                    continue

                # Range check: 89% <= prob <= 90% (or configured range)
                if self.config.initial_prob_min <= prob <= self.config.initial_prob_max:
                    max_cp = getattr(self.config, "max_initial_counterpart_prob", None)
                    if max_cp is not None and counterpart_prob is not None and counterpart_prob > max_cp + 1e-5:
                        log.info(
                            "ReversalStrategy %s ask %.3f skipped: counterpart_prob %.3f > max %.3f (wide spread)",
                            side, prob, counterpart_prob, max_cp
                        )
                        continue
                    initial_stake = self.dynamic_initial_usd if self.dynamic_initial_usd is not None else self.config.initial_stake_usd
                    opp_bids = opp_b.get_sorted_bids() if opp_b else None
                    fill = book.simulate_buy(initial_stake, opposing_bids=opp_bids)
                    if fill is None:
                        log.info(
                            "ReversalStrategy %s ask %.3f in initial range [%.2f, %.2f] but depth thin for $%.2f",
                            side, prob, self.config.initial_prob_min, self.config.initial_prob_max,
                            initial_stake
                        )
                        continue

                    avg_price, shares, spent = fill
                    # Hard Price Ceiling check (Option B safeguard: never buy above price_ceiling)
                    price_ceil = getattr(self.config, "price_ceiling", 0.910)
                    if avg_price > price_ceil + 1e-5:
                        log.info(
                            "ReversalStrategy %s avg_price %.3f exceeds price ceiling %.3f (stake=$%.2f)",
                            side, avg_price, price_ceil, initial_stake
                        )
                        continue

                    fee = calculate_polymarket_5m_crypto_fee(shares, avg_price)
                    order_id = f"init-{int(timestamp_sec * 1000)}"

                    self.initial_order_placed = True
                    self.initial_side = side
                    self.initial_order_id = order_id
                    self.initial_order_ts = timestamp_sec
                    self.initial_shares = shares
                    self.initial_cost_usd = spent
                    self.shares_held[side] = shares
                    self.cost_spent[side] = spent
                    self.total_spent_usd = spent
                    self.current_side = side
                    self.reversal_stage = 0

                    log.info(
                        "REVERSAL_STRAT INITIAL BUY %s @ %.3f x %.2f shares ($%.2f) at elapsed=%.1fs (prob=%.3f)",
                        side, avg_price, shares, spent, elapsed, prob
                    )
                    return TradeSignal(
                        slug=f"btc-updown-5m-{self.window_start}",
                        side=side,
                        action="BUY",
                        order_type="taker",
                        price=avg_price,
                        shares=shares,
                        cost_usd=spent,
                        fee_usd=fee,
                        elapsed_sec=elapsed,
                        model_prob=prob,
                        expected_edge=0.0,
                        timestamp_sec=timestamp_sec,
                        signal_type="INITIAL",
                        trigger_prob=prob,
                        counterpart_prob=counterpart_prob or 0.0,
                        data_receipt_ts=receipt_ts,
                    )

        # 4. Check EARLY EXIT or REVERSAL Entry
        elif self.initial_order_placed and self.initial_side is not None:
            opp_side = "Down" if self.initial_side == "Up" else "Up"
            opp_book = book_down if self.initial_side == "Up" else book_up
            opp_prob = down_prob if self.initial_side == "Up" else up_prob
            initial_book = book_up if self.initial_side == "Up" else book_down
            init_current_prob = up_prob if self.initial_side == "Up" else down_prob

            early_exit_enabled = getattr(self.config, "early_exit", True)
            enable_rev = getattr(self.config, "enable_reversals", True)

            # Phase A: Check EARLY EXIT (Shield 2: Order Book Capital Salvage)
            if early_exit_enabled and not getattr(self, "early_exit_placed", False):
                if self.rejection_cooldown_until.get("EARLY_EXIT", 0.0) <= timestamp_sec:
                    exit_p = getattr(self.config, "exit_p", 0.35)
                    init_bid = initial_book.best_bid() if initial_book else None
                    should_early_exit = False
                    if init_bid is not None and init_bid <= exit_p:
                        should_early_exit = True
                    elif opp_prob is not None and opp_prob >= self.config.reversal_prob_min:
                        should_early_exit = True

                    if should_early_exit and initial_book and getattr(self, "initial_shares", 0.0) > 0:
                        sell_fill = initial_book.simulate_sell(self.initial_shares)
                        if sell_fill is not None:
                            avg_sell_price, shares_sold, received = sell_fill
                            fee = received * self.config.taker_fee_rate
                            self.early_exit_placed = True
                            self.early_exit_received = received
                            self.early_exit_loss = max(0.0, self.initial_cost_usd - received + fee)
                            log.info(
                                "REVERSAL_STRAT EARLY EXIT SELL %s @ %.3f x %.2f shares ($%.2f received, loss=$%.2f) at elapsed=%.1fs (init_bid=%.3f, opp_prob=%.3f)",
                                self.initial_side, avg_sell_price, shares_sold, received,
                                self.early_exit_loss, elapsed, init_bid or 0.0, opp_prob or 0.0
                            )
                            return TradeSignal(
                                slug=f"btc-updown-5m-{self.window_start}",
                                side=self.initial_side,
                                action="SELL",
                                order_type="taker",
                                price=avg_sell_price,
                                shares=shares_sold,
                                cost_usd=received,
                                fee_usd=fee,
                                elapsed_sec=elapsed,
                                model_prob=init_bid or 0.0,
                                expected_edge=0.0,
                                timestamp_sec=timestamp_sec,
                                signal_type="EARLY_EXIT",
                                linked_order_id=self.initial_order_id,
                                trigger_prob=init_bid or 0.0,
                                counterpart_prob=opp_prob or 0.0,
                                data_receipt_ts=receipt_ts,
                            )

            # Phase B: Check REVERSAL Entry (Shield 3: Multi-Stage Precision Recovery Ladder & Shield 4 Guardrails)
            max_stages = getattr(self.config, "max_reversal_stages", 2)
            if enable_rev and self.reversal_stage < max_stages:
                # If early exit is enabled, reversal only triggers AFTER early exit has executed!
                if early_exit_enabled and not getattr(self, "early_exit_placed", False):
                    return None

                flip_mode = getattr(self.config, "recovery_flip_mode", "fixed")

                # Determine target leg and direction based on current reversal stage
                if self.reversal_stage == 0:
                    target_side = opp_side
                    target_book = opp_book
                    target_prob = opp_prob
                    counterpart_p = init_current_prob
                    p_min = self.config.reversal_prob_min
                    p_max = self.config.reversal_prob_max
                    max_cutoff = getattr(self.config, "recovery_max_time_sec", 275.0)
                    sig_type = "REVERSAL_1" if flip_mode == "precision" else "REVERSAL"
                elif self.reversal_stage == 1:
                    target_side = self.initial_side
                    target_book = initial_book
                    target_prob = init_current_prob
                    counterpart_p = opp_prob
                    p_min = getattr(self.config, "reversal_stage2_prob_min", self.config.reversal_prob_min)
                    p_max = getattr(self.config, "reversal_stage2_prob_max", self.config.reversal_prob_max)
                    max_cutoff = getattr(self.config, "recovery_stage2_max_time_sec", 280.0)
                    sig_type = "REVERSAL_2"
                else:
                    return None

                if self.rejection_cooldown_until.get(sig_type, 0.0) > timestamp_sec or self.rejection_cooldown_until.get("REVERSAL", 0.0) > timestamp_sec:
                    return None

                # Hard Timing Cutoff
                if elapsed > max_cutoff:
                    log.debug("Reversal rejected: elapsed %.1fs exceeds cutoff %.1fs", elapsed, max_cutoff)
                    return None

                # Reversal debounce
                debounce_sec = getattr(self.config, "reversal_debounce_sec", 0.0)
                if debounce_sec > 0 and (timestamp_sec - self.initial_order_ts) < debounce_sec:
                    return None

                # Collapse check: counterpart side must have collapsed <= 0.35 (or early exit confirmed)
                if not getattr(self, "early_exit_placed", False):
                    if counterpart_p is not None and counterpart_p > 0.35:
                        return None

                # Spread safety guard: only block if synthetic spread is severely distorted (> 1.15)
                if target_prob is not None and counterpart_p is not None:
                    if (target_prob + counterpart_p) > 1.15:
                        return None

                if target_prob is not None and target_book is not None:
                    if p_min <= target_prob <= p_max:
                        # Binance Spot Lead & Persistence confirmation
                        if not self.check_spot_lead_confirmed(target_side, current_price, timestamp_sec):
                            return None

                        budget_limit = self.dynamic_reversal_usd if self.dynamic_reversal_usd is not None else self.config.reversal_stake_usd

                        if flip_mode == "precision":
                            reversal_stake = self.calculate_exact_recovery_stake(target_side, target_prob)
                            reversal_stake = min(reversal_stake, budget_limit)
                            # Enforce cumulative window risk cap for precision ladder
                            ladder_cap = getattr(self.config, "ladder_max_window_risk_usd", 10.0)
                            remaining_window_risk = max(0.0, ladder_cap - self.total_spent_usd)
                            if reversal_stake > remaining_window_risk:
                                if remaining_window_risk >= 1.0:
                                    reversal_stake = round(remaining_window_risk, 2)
                                else:
                                    log.info(
                                        "Reversal rejected: window risk cap reached ($%.2f / $%.2f)",
                                        self.total_spent_usd, ladder_cap
                                    )
                                    return None
                        else:
                            # Exact 10x Sizing ($1 initial -> $10 reversal, $2 initial -> $20 reversal)
                            reversal_mult = getattr(self.config, "reversal_multiplier", 10.0)
                            target_stake = round(self.initial_cost_usd * reversal_mult, 2)
                            reversal_stake = min(target_stake, budget_limit)
                            reversal_stake = max(1.0, reversal_stake)

                        opposing = initial_book if target_side == opp_side else opp_book
                        opp_bids = opposing.get_sorted_bids() if opposing else None
                        fill = target_book.simulate_buy(reversal_stake, opposing_bids=opp_bids)
                        if fill is None:
                            log.info(
                                "ReversalStrategy %s ask %.3f in reversal range [%.2f, %.2f] but depth thin for $%.2f",
                                target_side, target_prob, p_min, p_max, reversal_stake
                            )
                            return None

                        avg_price, shares, spent = fill
                        # Price ceiling check on reversal
                        price_ceil = getattr(self.config, "reversal_price_ceiling", 0.930)
                        if avg_price > price_ceil + 1e-5:
                            log.info("ReversalStrategy %s avg_price %.3f exceeds price ceiling %.3f", target_side, avg_price, price_ceil)
                            return None

                        fee = calculate_polymarket_5m_crypto_fee(shares, avg_price)
                        self.reversal_stage += 1
                        self.reversal_order_placed = True
                        self.shares_held[target_side] = self.shares_held.get(target_side, 0.0) + shares
                        self.cost_spent[target_side] = self.cost_spent.get(target_side, 0.0) + spent
                        self.total_spent_usd += spent
                        self.current_side = target_side
                        self.last_signal_spent = spent
                        self.last_signal_shares = shares
                        self.last_signal_side = target_side

                        log.info(
                            "REVERSAL_STRAT %s BUY %s @ %.3f x %.2f shares ($%.2f) at elapsed=%.1fs (prob=%.3f, total_spent=$%.2f, linked=%s)",
                            sig_type, target_side, avg_price, shares, spent, elapsed, target_prob, self.total_spent_usd, self.initial_order_id
                        )
                        return TradeSignal(
                            slug=f"btc-updown-5m-{self.window_start}",
                            side=target_side,
                            action="BUY",
                            order_type="taker",
                            price=avg_price,
                            shares=shares,
                            cost_usd=spent,
                            fee_usd=fee,
                            elapsed_sec=elapsed,
                            model_prob=target_prob,
                            expected_edge=0.0,
                            timestamp_sec=timestamp_sec,
                            signal_type=sig_type,
                            linked_order_id=self.initial_order_id,
                            trigger_prob=target_prob,
                            counterpart_prob=counterpart_p or 0.0,
                            data_receipt_ts=receipt_ts,
                        )

        return None

