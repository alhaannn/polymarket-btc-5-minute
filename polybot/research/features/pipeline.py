"""
Unified Causal Point-in-Time Feature Pipeline (`CausalFeaturePipeline`).

Produces immutable `FeatureSnapshot` records strictly from past/current observations,
resolving `BLK-01` (TWAP health feed), `BLK-02` (Binance buy/sell flow), `BLK-03`
(last_trade_price + L2 depth), and `BLK-04` (warm cross-window state).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from polybot.research.features.extractors import (
    BookMetrics,
    ChangepointMomentTracker,
    DriftTrendTracker,
    KalmanBasisFilter,
    OUEquilibriumTracker,
    OrderflowHawkesTracker,
    ParkinsonRangeTracker,
    PartialTwapTracker,
    extract_side_book_metrics,
)
from polybot.research.features.session import SessionContext


@dataclass(frozen=True, slots=True)
class FeatureSnapshot:
    window_start: int
    window_end: int
    timestamp_ms: int
    elapsed_sec: float
    tau_sec: float
    strike_price_k: float

    # Prices & Feeds
    cl_spot: float
    cl_twap_60s: float
    bn_spot: float
    kalman_cl_latent: float
    kalman_basis: float

    # Volatility suite
    vol_30s: float
    vol_180s: float
    vol_ratio: float
    vol_parkinson: float
    vol_changepoint: float

    # Mean-reversion / OU / Bollinger
    vwap_180s: float
    std_180s: float
    sma_60s: float
    std_60s: float
    ou_theta: float

    # Trend / Drift / Momentum / Jumps
    ewma_drift_15s: float
    ema_15s: float
    ema_60s: float
    macd_hist: float
    kaufman_er_120s: float
    roc_10s_z: float
    vel_5s: float
    vel_15s: float
    delta_10s: float
    spot_30s_ago: float
    variance_ratio_q4: float
    sec_since_last_jump: float

    # Flow & Hawkes
    ofi_5s: float
    ofi_15s: float
    ofi_30s: float
    bn_vol_15s: float
    hawkes_intensity: float

    # Higher moments & exact TWAP settlement bridge
    skew_120s: float
    ex_kurt_120s: float
    twap_locked_alpha: float
    twap_partial_mean: Optional[float]

    # Confirmation & CLOB Microstructure
    persistent_up_sec: float
    persistent_down_sec: float
    up_last_trade_price: float
    down_last_trade_price: float
    max_feed_age_ms: float
    up_book: Any = field(default_factory=BookMetrics)
    down_book: Any = field(default_factory=BookMetrics)

    def side_book(self, side: str) -> Any:
        return self.up_book if side == "Up" else self.down_book


class CausalFeaturePipeline:
    """
    Incremental backward-looking feature generator maintained across a `SessionContext`.
    """

    def __init__(self, session: Optional[SessionContext] = None):
        self.session = session or SessionContext()
        self.parkinson = ParkinsonRangeTracker(bar_sec=5.0, lookback_bars=24)
        self.ou = OUEquilibriumTracker(eq_window_sec=180.0, bb_window_sec=60.0)
        self.trend = DriftTrendTracker()
        self.kalman = KalmanBasisFilter()
        self.flow = OrderflowHawkesTracker(decay_beta=0.35)
        self.moments = ChangepointMomentTracker()
        self.partial_twap = PartialTwapTracker()

        self._window_start: int = 0
        self._window_end: int = 300
        self._strike_k: float = 0.0
        self._up_hold_since: Optional[float] = None
        self._down_hold_since: Optional[float] = None
        self._last_cl_val: float = math.nan
        self._last_twap_val: float = math.nan
        self._last_bn_val: float = math.nan

    def on_window_start(self, window_start: int, strike_price_k: float, window_end: Optional[int] = None) -> None:
        self.session.begin_window(window_start)
        self._window_start = window_start
        self._window_end = window_end if window_end is not None else (window_start + 300)
        self._strike_k = float(strike_price_k)
        self._up_hold_since = None
        self._down_hold_since = None
        self.partial_twap.reset_window(window_start)

    def update(
        self,
        timestamp_ms: int,
        cl_spot: float = math.nan,
        cl_twap_60s: float = math.nan,
        bn_spot: float = math.nan,
        bn_qty: float = 0.0,
        bn_buy_qty: float = 0.0,
        bn_sell_qty: float = 0.0,
        up_bids: Sequence[Tuple[float, float]] = (),
        up_asks: Sequence[Tuple[float, float]] = (),
        down_bids: Sequence[Tuple[float, float]] = (),
        down_asks: Sequence[Tuple[float, float]] = (),
        up_last_trade_price: float = math.nan,
        down_last_trade_price: float = math.nan,
        stake_for_depth_usd: float = 2.0,
        emit_snapshot: bool = True,
    ) -> Optional[FeatureSnapshot]:
        ts_sec = timestamp_ms / 1000.0
        elapsed = max(0.0, ts_sec - self._window_start)
        tau = max(0.0, self._window_end - ts_sec)

        # Avoid diluting EWMA vol on silent carryforward bins (`bn_spot` & `cl_spot` unchanged & `bn_qty == 0`)
        cl_updated = math.isfinite(cl_spot) and cl_spot > 0 and (not math.isfinite(self._last_cl_val) or cl_spot != self._last_cl_val)
        bn_changed = math.isfinite(bn_spot) and bn_spot > 0 and (not math.isfinite(self._last_bn_val) or bn_spot != self._last_bn_val)

        if math.isfinite(cl_spot) and cl_spot > 0:
            self._last_cl_val = float(cl_spot)
            self.session.health.record_tick("chainlink", self._last_cl_val, timestamp_ms, now_ts=ts_sec)

        if math.isfinite(cl_twap_60s) and cl_twap_60s > 0:
            self._last_twap_val = float(cl_twap_60s)
            self.session.health.record_twap_tick(self._last_twap_val, timestamp_ms, now_ts=ts_sec)

        if math.isfinite(bn_spot) and bn_spot > 0:
            self._last_bn_val = float(bn_spot)
            self.session.health.record_tick("binance", self._last_bn_val, timestamp_ms, now_ts=ts_sec)
            if bn_qty > 0 or bn_changed:
                self.session.ewma_vol.update(self._last_bn_val, ts_sec)
        elif cl_updated:
            self.session.ewma_vol.update(self._last_cl_val, ts_sec)

        ref_spot = self._last_bn_val if (math.isfinite(self._last_bn_val) and self._last_bn_val > 0) else self._last_cl_val
        vol_30s = self.session.ewma_vol.get_short_vol_per_sec()
        vol_180s = self.session.ewma_vol.get_long_vol_per_sec()
        vol_ratio = self.session.ewma_vol.get_vol_spike_ratio()

        if math.isfinite(ref_spot) and ref_spot > 0:
            self.parkinson.update(ref_spot, ts_sec)
            self.ou.update(ref_spot, bn_qty, ts_sec)
            self.trend.update(ref_spot, ts_sec, vol_180s)
            self.moments.update(ref_spot, ts_sec, vol_30s)

            if self._strike_k > 0:
                if ref_spot > self._strike_k:
                    if self._up_hold_since is None:
                        self._up_hold_since = ts_sec
                    self._down_hold_since = None
                elif ref_spot < self._strike_k:
                    if self._down_hold_since is None:
                        self._down_hold_since = ts_sec
                    self._up_hold_since = None
                else:
                    self._up_hold_since = None
                    self._down_hold_since = None

        if bn_qty > 0 or bn_buy_qty > 0 or bn_sell_qty > 0:
            self.flow.update(bn_qty, bn_buy_qty, bn_sell_qty, ts_sec)
        else:
            self.flow.decay_to(ts_sec)

        kal_x, kal_b = self.kalman.update(
            self._last_cl_val if math.isfinite(self._last_cl_val) else None,
            self._last_bn_val if math.isfinite(self._last_bn_val) else None,
            ts_sec,
        )
        twap_alpha, twap_partial_mean = self.partial_twap.update(
            self._last_cl_val if math.isfinite(self._last_cl_val) else None,
            ts_sec,
        )

        if not emit_snapshot:
            return None

        vwap_180s, std_180s, sma_60s, std_60s, ou_theta = self.ou.stats()
        ofi_5s, ofi_15s, ofi_30s, bn_vol_15s = self.flow.signed_flows_and_volume(ts_sec)
        skew_120s, ex_kurt_120s = self.moments.clipped_moments()
        vol_parkinson = self.parkinson.get_vol_per_sec() or vol_30s
        vol_cp = self.moments.get_changepoint_vol(vol_30s)

        p_5ago = self.trend.price_ago(ts_sec, 5.0)
        p_10ago = self.trend.price_ago(ts_sec, 10.0)
        p_15ago = self.trend.price_ago(ts_sec, 15.0)
        p_30ago = self.trend.price_ago(ts_sec, 30.0)

        vel_5s = ((ref_spot - p_5ago) / 5.0) if (p_5ago and math.isfinite(ref_spot)) else 0.0
        vel_15s = ((ref_spot - p_15ago) / 15.0) if (p_15ago and math.isfinite(ref_spot)) else 0.0
        delta_10s = (ref_spot - p_10ago) if (p_10ago and math.isfinite(ref_spot)) else 0.0
        roc_10s_z = (
            abs(math.log(ref_spot / p_10ago)) / max(vol_30s * math.sqrt(10.0), 1e-7)
            if (p_10ago and p_10ago > 0 and math.isfinite(ref_spot) and ref_spot > 0)
            else 0.0
        )

        up_metrics = extract_side_book_metrics(up_bids, up_asks, stake_usd=stake_for_depth_usd)
        down_metrics = extract_side_book_metrics(down_bids, down_asks, stake_usd=stake_for_depth_usd)

        cl_state = self.session.health.chainlink
        bn_state = self.session.health.binance
        cl_age = (
            max(0.0, (ts_sec - cl_state.last_received_local_ts) * 1000.0)
            if (cl_state.last_price and cl_state.last_received_local_ts > 0)
            else 0.0
        )
        bn_age = (
            max(0.0, (ts_sec - bn_state.last_received_local_ts) * 1000.0)
            if (bn_state.last_price and bn_state.last_received_local_ts > 0)
            else 0.0
        )

        return FeatureSnapshot(
            window_start=self._window_start,
            window_end=self._window_end,
            timestamp_ms=timestamp_ms,
            elapsed_sec=elapsed,
            tau_sec=tau,
            strike_price_k=self._strike_k,
            cl_spot=self._last_cl_val,
            cl_twap_60s=self._last_twap_val,
            bn_spot=self._last_bn_val,
            kalman_cl_latent=kal_x,
            kalman_basis=kal_b,
            vol_30s=vol_30s,
            vol_180s=vol_180s,
            vol_ratio=vol_ratio,
            vol_parkinson=vol_parkinson,
            vol_changepoint=vol_cp,
            vwap_180s=vwap_180s,
            std_180s=std_180s,
            sma_60s=sma_60s,
            std_60s=std_60s,
            ou_theta=ou_theta,
            ewma_drift_15s=self.trend.ewma_drift_15s,
            ema_15s=self.trend.ema_15s or ref_spot,
            ema_60s=self.trend.ema_60s or ref_spot,
            macd_hist=self.trend.macd_hist(),
            kaufman_er_120s=self.trend.kaufman_er_120s(ts_sec),
            roc_10s_z=roc_10s_z,
            vel_5s=vel_5s,
            vel_15s=vel_15s,
            delta_10s=delta_10s,
            spot_30s_ago=p_30ago if p_30ago is not None else ref_spot,
            variance_ratio_q4=self.trend.variance_ratio_q4(ts_sec),
            sec_since_last_jump=max(0.0, ts_sec - self.trend.last_jump_ts),
            ofi_5s=ofi_5s,
            ofi_15s=ofi_15s,
            ofi_30s=ofi_30s,
            bn_vol_15s=bn_vol_15s,
            hawkes_intensity=self.flow.hawkes_intensity,
            skew_120s=skew_120s,
            ex_kurt_120s=ex_kurt_120s,
            twap_locked_alpha=twap_alpha,
            twap_partial_mean=twap_partial_mean,
            persistent_up_sec=(ts_sec - self._up_hold_since) if self._up_hold_since is not None else 0.0,
            persistent_down_sec=(ts_sec - self._down_hold_since) if self._down_hold_since is not None else 0.0,
            up_last_trade_price=float(up_last_trade_price),
            down_last_trade_price=float(down_last_trade_price),
            max_feed_age_ms=max(cl_age, bn_age),
            up_book=up_metrics,
            down_book=down_metrics,
        )
