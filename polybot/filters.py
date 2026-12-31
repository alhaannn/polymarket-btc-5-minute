"""
Pre-trade filters for polybot.
Guards against adverse drift, volatility spikes, illiquid order books,
feed staleness, and insufficient statistical edge.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from polybot.config import StrategyConfig
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker

log = logging.getLogger("polybot.filters")


@dataclass
class FilterResult:
    passed: bool
    reasons: List[str] = field(default_factory=list)

    def add_failure(self, reason: str) -> None:
        self.passed = False
        self.reasons.append(reason)


class FilterEngine:
    """Evaluates safety and liquidity filters prior to order placement."""

    def __init__(self, config: Optional[StrategyConfig] = None):
        self.config = config or StrategyConfig()
        self._lead_history: Dict[str, List[Tuple[float, float]]] = {"Up": [], "Down": []}
        self.lead_history = self._lead_history["Up"]  # [(timestamp_sec, lead_usd)]

    def record_lead(self, ts_sec: float, lead_usd: float, side: str = "Up") -> None:
        """Keep a rolling 90-second per-side history of leads for adverse drift detection."""
        hist = self._lead_history.setdefault(side, [])
        hist.append((ts_sec, lead_usd))
        cutoff = ts_sec - 90.0
        while hist and hist[0][0] < cutoff:
            hist.pop(0)

    def check_lead_size(
        self,
        z_score: float,
        lead_usd: float,
        z_min_override: Optional[float] = None,
    ) -> Optional[str]:
        if abs(lead_usd) < self.config.min_lead_usd:
            return f"Lead too small in dollars: ${abs(lead_usd):.2f} < ${self.config.min_lead_usd:.2f}"
        z_req = float(self.config.z_min) if z_min_override is None else float(z_min_override)
        if z_score < z_req:
            return f"Z-score too low: {z_score:.2f} < {z_req:.2f}"
        return None

    def check_adverse_drift(self, side: str, window_sec: float = 30.0) -> Optional[str]:
        """
        Check if the favorable lead has eroded by more than adverse_drift_max_pct
        over the last window_sec.
        """
        hist = self._lead_history.get(side, [])
        if len(hist) < 2:
            return None

        now = hist[-1][0]
        cur_lead = hist[-1][1]
        target_ts = now - window_sec

        # Find closest historical point
        past_point = min(hist, key=lambda x: abs(x[0] - target_ts))
        if now - past_point[0] < window_sec * 0.5:
            return None  # Not enough lookback history yet

        past_lead = past_point[1]
        # For 'Down', a positive lead for the position means price is below K
        # If lead shrunk from e.g. +$50 to +$20, erosion is (50 - 20) / 50 = 60%
        if past_lead > 0 and cur_lead < past_lead:
            erosion = (past_lead - cur_lead) / past_lead
            if erosion > self.config.adverse_drift_max_pct:
                return f"Adverse drift over {window_sec:.0f}s: lead eroded by {erosion * 100.0:.1f}% > {self.config.adverse_drift_max_pct * 100.0:.1f}%"

        return None

    def check_vol_spike(self, vol_spike_ratio: float) -> Optional[str]:
        if vol_spike_ratio > self.config.vol_spike_ratio_max:
            return f"Vol spike: short/long ratio {vol_spike_ratio:.2f} > {self.config.vol_spike_ratio_max:.2f}"
        return None

    def check_twap_lead(
        self,
        side: str,
        official_twap: Optional[float],
        strike_k: Optional[float],
    ) -> Optional[str]:
        """R7_TwapLead: requires official Chainlink 60s TWAP to lead strike K on trade side."""
        if not bool(getattr(self.config, "require_twap_lead", False)):
            return None
        if official_twap is None or official_twap <= 0 or strike_k is None or strike_k <= 0:
            return "Awaiting Chainlink 60s TWAP"
        sgn = 1.0 if side == "Up" else -1.0
        tw_lead = sgn * (official_twap - strike_k)
        if tw_lead <= 0.0:
            return f"R7 TWAP lead {tw_lead:+.2f} <= $0.00"
        return None

    def check_vwap_overextension(self, spot_vwap_z: Optional[float]) -> Optional[str]:
        """R22_ZScoreOverextCap: block extreme rubber-band spot extension beyond MAX_VWAP_Z sigma."""
        max_z = getattr(self.config, "max_vwap_z", None)
        if max_z is None or max_z <= 0 or spot_vwap_z is None:
            return None
        if spot_vwap_z > float(max_z):
            return f"R22 overextension z={spot_vwap_z:.2f} > {float(max_z):.2f}"
        return None

    def check_ofi_alignment(
        self,
        side: str,
        health: Optional[FeedHealthTracker],
        current_ts: Optional[float] = None,
    ) -> Optional[str]:
        """R31_OFIAlignment: requires signed 5s OFI > 0 and 30s OFI > -2.0 BTC on trade side."""
        if not bool(getattr(self.config, "require_ofi_align", False)):
            return None
        if health is None or not hasattr(health, "get_binance_ofi"):
            return "R31 OFI awaiting Binance flow"
        ofi_5s, ofi_30s, n_flow = health.get_binance_ofi(now_ts=current_ts)
        if n_flow <= 0:
            return "R31 OFI awaiting Binance flow"
        sgn = 1.0 if side == "Up" else -1.0
        s5 = sgn * ofi_5s
        s30 = sgn * ofi_30s
        if s5 > 0.0 and s30 > -2.0:
            return None
        return f"R31 OFI blocked ({side} 5s={s5:+.2f}, 30s={s30:+.2f})"

    def check_order_book(
        self,
        book: Optional[TokenOrderBook],
        stake_usd: float,
        current_ts: Optional[float] = None,
    ) -> Tuple[Optional[str], Optional[Tuple[float, float, float]]]:
        if book is None:
            return "Order book not initialized", None

        # Check staleness
        ref_ts = float(current_ts) if current_ts is not None else time.time()
        book_age = ref_ts - book.last_update_ts if book.last_update_ts > 0 else float("inf")
        if book_age > 5.0:
            return f"Order book stale: {book_age:.1f}s > 5.0s", None

        # Check spread
        spread = book.spread()
        if spread is None or spread > self.config.spread_max:
            sp_str = f"{spread:.3f}" if spread is not None else "None"
            return f"Spread too wide or empty: {sp_str} > {self.config.spread_max:.3f}", None

        # Check depth simulation
        fill = book.simulate_buy(stake_usd)
        if fill is None:
            return f"Insufficient ask depth for ${stake_usd:.2f} stake", None

        avg_price, shares, spent = fill
        best_ask = book.best_ask() or avg_price
        slippage = (avg_price - best_ask) / best_ask if best_ask > 0 else 0.0
        if slippage > self.config.max_slippage:
            return f"Slippage too high: {slippage * 100.0:.2f}% > {self.config.max_slippage * 100.0:.2f}%", None

        return None, fill

    def check_feed_health(
        self,
        health: Optional[FeedHealthTracker],
        current_ts: Optional[float] = None,
    ) -> Optional[str]:
        if health is None:
            return None
        is_healthy, reason = health.is_healthy(now_ts=current_ts)
        if not is_healthy:
            return f"Feed unhealthy: {reason}"
        return None

    def check_er_120s(
        self,
        er_120s: Optional[float],
        side: Optional[str] = None,
        elapsed_sec: Optional[float] = None,
        twap_locked_alpha: float = 0.0,
        twap_partial_mean: Optional[float] = None,
        strike_k: Optional[float] = None,
    ) -> Optional[str]:
        """R18/R55 chop gate: ER >= min_er_120s, or late locked-TWAP unlock when R55 is enabled."""
        min_er = float(getattr(self.config, "min_er_120s", 0.0) or 0.0)
        if min_er <= 0.0 or er_120s is None:
            return None
        er_val = float(er_120s)
        if er_val >= min_er:
            return None
        if bool(getattr(self.config, "r55_adaptive_er", False)) and side in ("Up", "Down"):
            unlock_sec = float(getattr(self.config, "r55_unlock_elapsed_sec", 255.0) or 255.0)
            min_alpha = float(getattr(self.config, "r55_min_twap_alpha", 0.25) or 0.25)
            relaxed_er = float(getattr(self.config, "r55_relaxed_er", 0.13) or 0.13)
            min_lead = float(getattr(self.config, "r55_min_twap_lead_usd", 10.0) or 10.0)
            if (
                elapsed_sec is not None
                and float(elapsed_sec) >= unlock_sec
                and float(twap_locked_alpha) >= min_alpha
                and er_val >= relaxed_er
                and twap_partial_mean is not None
                and math.isfinite(float(twap_partial_mean))
                and float(twap_partial_mean) > 0.0
                and strike_k is not None
                and float(strike_k) > 0.0
            ):
                sign = 1.0 if side == "Up" else -1.0
                if ((float(twap_partial_mean) - float(strike_k)) * sign) >= min_lead:
                    return None
        return f"R18 Chop gate: ER_120s {er_val:.3f} < {min_er:.2f}"

    def check_vr_q4(self, vr_q4: Optional[float]) -> Optional[str]:
        """R56_VarianceRatioTrend: block entries in mean-reverting chop (VR_q4 < threshold)."""
        min_vr = float(getattr(self.config, "min_vr_q4", 0.0) or 0.0)
        if min_vr <= 0.0 or vr_q4 is None:
            return None
        vr_val = float(vr_q4)
        if not math.isfinite(vr_val) or vr_val < min_vr:
            return f"R56 VR gate: VR_q4 {vr_val:.3f} < {min_vr:.2f}"
        return None

    def check_deep_book(self, book: Optional[TokenOrderBook]) -> Optional[str]:
        """R66_DeepBookSupport: require tight spread (<=2c), top-2 ask depth >= $25, OBI_top3 >= 0.42."""
        if not bool(getattr(self.config, "enable_r66_deep_book", False)):
            return None
        if book is None or not hasattr(book, "get_r66_metrics"):
            return "R66 DeepBook: book unavailable"
        m = book.get_r66_metrics()
        bb = m["best_bid"]
        ba = m["best_ask"]
        sp = m["spread"]
        top2 = m["top2_ask_usd"]
        obi = m["obi_top3"]
        max_sp = float(getattr(self.config, "r66_max_spread", 0.02) or 0.02)
        min_top2 = float(getattr(self.config, "r66_min_top2_usd", 25.0) or 25.0)
        min_obi = float(getattr(self.config, "r66_min_obi_top3", 0.42) or 0.42)
        if not (math.isfinite(bb) and math.isfinite(ba) and bb > 0.0 and ba > bb):
            return "R66 DeepBook: empty bid/ask"
        if not math.isfinite(sp) or sp > max_sp + 1e-9:
            return f"R66 DeepBook: spread {sp:.3f} > {max_sp:.2f}"
        if not math.isfinite(top2) or top2 < min_top2:
            return f"R66 DeepBook: top2_ask ${top2:.2f} < ${min_top2:.2f}"
        if not math.isfinite(obi) or obi < min_obi:
            return f"R66 DeepBook: OBI {obi:.3f} < {min_obi:.2f}"
        return None

    def check_basis_divergence(
        self,
        side: str,
        cl_spot: Optional[float],
        bn_spot: Optional[float],
        strike_k: Optional[float],
    ) -> Optional[str]:
        """R65_BasisDivergenceBlock: block weak Chainlink leads (< $15) when Binance spot flipped <= K."""
        if not bool(getattr(self.config, "enable_r65_basis_block", False)):
            return None
        if strike_k is None or float(strike_k) <= 0.0:
            return "R65 Basis: awaiting strike K"
        if cl_spot is None or bn_spot is None:
            return None
        cl_v = float(cl_spot)
        bn_v = float(bn_spot)
        if not (math.isfinite(cl_v) and cl_v > 0.0 and math.isfinite(bn_v) and bn_v > 0.0):
            return None
        sign = 1.0 if side == "Up" else -1.0
        close_lead = float(getattr(self.config, "r65_close_lead_usd", 15.0) or 15.0)
        cl_lead = (cl_v - float(strike_k)) * sign
        bn_lead = (bn_v - float(strike_k)) * sign
        if 0.0 < cl_lead < close_lead and bn_lead <= 0.0:
            return f"R65 Basis block: CL lead ${cl_lead:+.2f} < ${close_lead:.0f} while BN ${bn_lead:+.2f}"
        return None

    def evaluate_entry(
        self,
        side: str,
        z_score: float,
        lead_usd: float,
        vol_spike_ratio: float,
        book: Optional[TokenOrderBook],
        stake_usd: float,
        health: Optional[FeedHealthTracker],
        current_ts: Optional[float] = None,
        official_twap: Optional[float] = None,
        strike_k: Optional[float] = None,
        spot_vwap_z: Optional[float] = None,
        z_min_override: Optional[float] = None,
        er_120s: Optional[float] = None,
        vr_q4: Optional[float] = None,
        elapsed_sec: Optional[float] = None,
        twap_locked_alpha: float = 0.0,
        twap_partial_mean: Optional[float] = None,
    ) -> Tuple[FilterResult, Optional[Tuple[float, float, float]]]:
        """Runs the complete entry filter suite."""
        res = FilterResult(passed=True)

        # 1. Lead size
        f_lead = self.check_lead_size(z_score, lead_usd, z_min_override=z_min_override)
        if f_lead:
            res.add_failure(f_lead)

        # 2. R7 Official TWAP Lead alignment (when enabled)
        twap_val = official_twap
        if twap_val is None and health is not None and hasattr(health, "chainlink_twap"):
            twap_val = getattr(health.chainlink_twap, "last_price", None)
        f_twap = self.check_twap_lead(side, twap_val, strike_k)
        if f_twap:
            res.add_failure(f_twap)

        # 2b. R22 180s Overextension Cap (when MAX_VWAP_Z is set)
        f_vwap = self.check_vwap_overextension(spot_vwap_z)
        if f_vwap:
            res.add_failure(f_vwap)

        # 2c. R31 Signed Binance OFI Alignment (when REQUIRE_OFI_ALIGN is set)
        f_ofi = self.check_ofi_alignment(side, health, current_ts=current_ts)
        if f_ofi:
            res.add_failure(f_ofi)

        # 2d. R18/R55 120s Kaufman Efficiency Ratio Chop Gate
        f_er = self.check_er_120s(
            er_120s,
            side=side,
            elapsed_sec=elapsed_sec,
            twap_locked_alpha=twap_locked_alpha,
            twap_partial_mean=twap_partial_mean,
            strike_k=strike_k,
        )
        if f_er:
            res.add_failure(f_er)

        # 2e. R56 15s Variance Ratio Trend Gate
        f_vr = self.check_vr_q4(vr_q4)
        if f_vr:
            res.add_failure(f_vr)

        # 2f. R65 Binance-Chainlink Basis Divergence Block
        cl_sp = getattr(health.chainlink, "last_price", None) if health is not None and hasattr(health, "chainlink") else None
        bn_sp = getattr(health.binance, "last_price", None) if health is not None and hasattr(health, "binance") else None
        f_basis = self.check_basis_divergence(side, cl_sp, bn_sp, strike_k)
        if f_basis:
            res.add_failure(f_basis)

        # 2g. R66 Deep Book Support
        f_r66 = self.check_deep_book(book)
        if f_r66:
            res.add_failure(f_r66)

        # 3. Adverse drift
        f_drift = self.check_adverse_drift(side, window_sec=30.0)
        if f_drift:
            res.add_failure(f_drift)

        # 4. Volatility spike
        f_vol = self.check_vol_spike(vol_spike_ratio)
        if f_vol:
            res.add_failure(f_vol)

        # 5. Feed health
        f_feed = self.check_feed_health(health, current_ts=current_ts)
        if f_feed:
            res.add_failure(f_feed)

        # 6. Order book liquidity & depth
        f_book, fill = self.check_order_book(book, stake_usd, current_ts=current_ts)
        if f_book:
            res.add_failure(f_book)

        return res, fill
