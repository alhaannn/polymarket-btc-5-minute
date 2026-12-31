"""
Causal Point-in-Time Feature Extractors (`M16-M30` & `R16-R50` Dependencies).

Every class uses strictly incremental / rolling backward buffers keyed by timestamp_sec.
No look-ahead or future batch normalization is permitted anywhere in this module.
"""
from __future__ import annotations

import collections
import math
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee


class ParkinsonRangeTracker:
    """5-second bar Parkinson range volatility estimator (per sqrt-sec, M17)."""

    def __init__(self, bar_sec: float = 5.0, lookback_bars: int = 24):
        self.bar_sec = max(1.0, float(bar_sec))
        self.lookback_bars = max(2, int(lookback_bars))
        self._cur_bucket: Optional[int] = None
        self._cur_high: float = 0.0
        self._cur_low: float = 0.0
        self._completed_hl_sq: Deque[float] = collections.deque(maxlen=self.lookback_bars)

    def update(self, price: float, ts_sec: float) -> Optional[float]:
        if price <= 0 or not math.isfinite(price):
            return self.get_vol_per_sec()
        bucket = int(ts_sec // self.bar_sec)
        if self._cur_bucket is None:
            self._cur_bucket = bucket
            self._cur_high = price
            self._cur_low = price
            return self.get_vol_per_sec()

        if bucket == self._cur_bucket:
            self._cur_high = max(self._cur_high, price)
            self._cur_low = min(self._cur_low, price)
        else:
            if self._cur_low > 0 and self._cur_high >= self._cur_low:
                self._completed_hl_sq.append(math.log(self._cur_high / self._cur_low) ** 2)
            self._cur_bucket = bucket
            self._cur_high = price
            self._cur_low = price
        return self.get_vol_per_sec()

    def get_vol_per_sec(self) -> Optional[float]:
        if len(self._completed_hl_sq) < 2:
            return None
        w = len(self._completed_hl_sq)
        var_per_bar = sum(self._completed_hl_sq) / (4.0 * w * math.log(2.0))
        sigma_per_sec = math.sqrt(max(0.0, var_per_bar) / self.bar_sec)
        return max(1e-6, sigma_per_sec)


class OUEquilibriumTracker:
    """180s Binance VWAP, 60s SMA/Bollinger dispersion, and OU mean-reversion rate (M18, R22, R23)."""

    def __init__(self, eq_window_sec: float = 180.0, bb_window_sec: float = 60.0):
        self.eq_window_sec = eq_window_sec
        self.bb_window_sec = bb_window_sec
        self._samples_180s: Deque[Tuple[float, float, float]] = collections.deque()  # (ts, price, weight)
        self._samples_60s: Deque[Tuple[float, float]] = collections.deque()  # (ts, price)
        self._last_price: Optional[float] = None

    def update(self, price: float, qty: float, ts_sec: float) -> None:
        if price <= 0 or not math.isfinite(price):
            return
        w = max(qty, 1e-4)
        self._samples_180s.append((ts_sec, price, w))
        self._samples_60s.append((ts_sec, price))
        cutoff_180 = ts_sec - self.eq_window_sec
        while self._samples_180s and self._samples_180s[0][0] < cutoff_180:
            self._samples_180s.popleft()
        cutoff_60 = ts_sec - self.bb_window_sec
        while self._samples_60s and self._samples_60s[0][0] < cutoff_60:
            self._samples_60s.popleft()
        self._last_price = price

    def stats(self, theta_default: float = 0.008) -> Tuple[float, float, float, float, float]:
        """Returns (vwap_180s, std_180s, sma_60s, std_60s, theta_est)."""
        if not self._samples_180s:
            p = self._last_price or 0.0
            return p, 0.0, p, 0.0, theta_default

        total_w = sum(w for _, _, w in self._samples_180s)
        vwap = sum(p * w for _, p, w in self._samples_180s) / max(total_w, 1e-9)
        var_180 = sum(w * ((p - vwap) ** 2) for _, p, w in self._samples_180s) / max(total_w, 1e-9)
        std_180 = math.sqrt(max(0.0, var_180))

        prices_60 = [p for _, p in self._samples_60s] or [vwap]
        sma_60 = sum(prices_60) / len(prices_60)
        var_60 = sum((p - sma_60) ** 2 for p in prices_60) / len(prices_60)
        std_60 = math.sqrt(max(0.0, var_60))

        # Bounded causal AR(1) mean-reversion speed around log-VWAP equilibrium
        theta = theta_default
        if len(self._samples_60s) >= 12:
            xs = [math.log(max(p, 1e-9) / max(vwap, 1e-9)) for _, p in self._samples_60s]
            num = sum(xs[i] * (xs[i + 1] - xs[i]) for i in range(len(xs) - 1))
            den = sum(x * x for x in xs[:-1])
            if den > 1e-12:
                dt_avg = max(0.25, (self._samples_60s[-1][0] - self._samples_60s[0][0]) / (len(xs) - 1))
                est = max(0.001, min(0.03, -num / (den * dt_avg)))
                theta = est
        return vwap, std_180, sma_60, std_60, theta


class DriftTrendTracker:
    """
    Rolling directional drift, sub-minute EMAs, MACD, 120s Kaufman Efficiency Ratio,
    10s ROC, 5s/15s/30s velocities, Lo-MacKinlay VR(q=4), and 1s micro-jump cooldown.
    Covers M19, R09, R16, R17, R18, R19, R20, R21, R27, R32.
    """

    def __init__(self) -> None:
        self._history: Deque[Tuple[float, float]] = collections.deque()  # 180s raw points (ts, price)
        self._sec_bars: Deque[Tuple[int, float]] = collections.deque(maxlen=180)  # (sec_epoch, price)
        self._last_ts: Optional[float] = None
        self._last_price: Optional[float] = None

        self.ema_15s: Optional[float] = None
        self.ema_60s: Optional[float] = None
        self.ema_12s: Optional[float] = None
        self.ema_26s: Optional[float] = None
        self.macd_signal_9s: Optional[float] = None
        self.ewma_drift_15s: float = 0.0
        self.last_jump_ts: float = -1e12

    @staticmethod
    def _ema_step(prev: Optional[float], val: float, dt: float, span_sec: float) -> float:
        if prev is None or dt <= 0:
            return val
        alpha = 1.0 - math.exp(-dt / max(span_sec / 2.0, 0.25))
        return alpha * val + (1.0 - alpha) * prev

    def update(self, price: float, ts_sec: float, baseline_vol_180s: float) -> None:
        if price <= 0 or not math.isfinite(price):
            return
        dt = max(0.0, ts_sec - self._last_ts) if self._last_ts is not None else 0.0

        self.ema_15s = self._ema_step(self.ema_15s, price, dt, 15.0)
        self.ema_60s = self._ema_step(self.ema_60s, price, dt, 60.0)
        self.ema_12s = self._ema_step(self.ema_12s, price, dt, 12.0)
        self.ema_26s = self._ema_step(self.ema_26s, price, dt, 26.0)
        macd = self.ema_12s - self.ema_26s
        self.macd_signal_9s = self._ema_step(self.macd_signal_9s, macd, dt, 9.0)

        if self._last_price is not None and dt > 1e-4 and self._last_price > 0:
            ret_rate = math.log(price / self._last_price) / dt
            alpha_d = 1.0 - math.exp(-dt / 15.0)
            self.ewma_drift_15s = alpha_d * ret_rate + (1.0 - alpha_d) * self.ewma_drift_15s

        sec_idx = int(ts_sec)
        if not self._sec_bars or self._sec_bars[-1][0] != sec_idx:
            if self._sec_bars and self._sec_bars[-1][1] > 0:
                dt_bar = max(1, sec_idx - self._sec_bars[-1][0])
                r_bar = abs(math.log(price / self._sec_bars[-1][1]))
                sigma_bar = max(baseline_vol_180s * math.sqrt(dt_bar), 1e-7)
                if dt_bar <= 3 and (r_bar / sigma_bar) > 4.0:
                    self.last_jump_ts = ts_sec
            self._sec_bars.append((sec_idx, price))
        else:
            self._sec_bars[-1] = (sec_idx, price)

        self._history.append((ts_sec, price))
        cutoff = ts_sec - 180.0
        while self._history and self._history[0][0] < cutoff:
            self._history.popleft()

        self._last_ts = ts_sec
        self._last_price = price

    def price_ago(self, ts_sec: float, lookback_sec: float) -> Optional[float]:
        if not self._history:
            return None
        target = ts_sec - lookback_sec
        candidate = None
        for t, p in self._history:
            if t <= target:
                candidate = p
            else:
                break
        return candidate if candidate is not None else self._history[0][1]

    def macd_hist(self) -> float:
        if self.ema_12s is None or self.ema_26s is None or self.macd_signal_9s is None:
            return 0.0
        return (self.ema_12s - self.ema_26s) - self.macd_signal_9s

    def kaufman_er_120s(self, ts_sec: float) -> float:
        bars = [p for sec, p in self._sec_bars if sec >= int(ts_sec) - 120]
        if len(bars) < 5:
            return 1.0
        net = abs(bars[-1] - bars[0])
        path = sum(abs(bars[i] - bars[i - 1]) for i in range(1, len(bars)))
        return (net / path) if path > 1e-9 else 1.0

    def variance_ratio_q4(self, ts_sec: float) -> float:
        cutoff = int(ts_sec) - 120
        bars = [p for sec, p in self._sec_bars if sec >= cutoff]
        m = len(bars)
        if m < 20:
            return 1.0
        logs = [math.log(p if p > 1e-9 else 1e-9) for p in bars]
        n1 = m - 1
        s1 = 0.0
        s1_sq = 0.0
        for j in range(n1):
            d = logs[j + 1] - logs[j]
            s1 += d
            s1_sq += d * d
        v1 = (s1_sq / n1) - (s1 / n1) ** 2
        if v1 <= 1e-16:
            return 1.0
        n4 = m - 4
        s4 = 0.0
        s4_sq = 0.0
        for j in range(n4):
            d = logs[j + 4] - logs[j]
            s4 += d
            s4_sq += d * d
        v4 = (s4_sq / n4) - (s4 / n4) ** 2
        return v4 / (4.0 * v1)


class KalmanBasisFilter:
    """2-state Kalman filter tracking [x_t (Chainlink latent), b_t (Binance basis)] (M23)."""

    def __init__(
        self,
        q_price: float = 1.0,
        q_basis: float = 0.05,
        r_chainlink: float = 2.5,
        r_binance: float = 0.4,
    ):
        self.q_price = q_price
        self.q_basis = q_basis
        self.r_chainlink = r_chainlink
        self.r_binance = r_binance
        self._x: Optional[np.ndarray] = None  # [latent_cl, basis]
        self._p: np.ndarray = np.diag([25.0, 25.0])
        self._last_ts: Optional[float] = None

    def _predict(self, ts_sec: float) -> None:
        if self._last_ts is None:
            self._last_ts = ts_sec
            return
        dt = max(0.01, min(60.0, ts_sec - self._last_ts))
        self._last_ts = ts_sec
        self._p[0, 0] += self.q_price * dt
        self._p[1, 1] += self.q_basis * dt

    def _update_obs(self, y: float, h: np.ndarray, r: float) -> None:
        innov = y - float(h @ self._x)
        s = float(h @ self._p @ h) + r
        if s <= 1e-12:
            return
        k = (self._p @ h) / s
        self._x = self._x + k * innov
        self._p = (np.eye(2) - np.outer(k, h)) @ self._p

    def update(self, cl_price: Optional[float], bn_price: Optional[float], ts_sec: float) -> Tuple[float, float]:
        if self._x is None:
            init_cl = cl_price if (cl_price and cl_price > 0) else (bn_price or 0.0)
            init_b = (bn_price - init_cl) if (bn_price and init_cl and bn_price > 0) else 0.0
            self._x = np.array([init_cl, init_b], dtype=np.float64)
            self._last_ts = ts_sec
            return float(self._x[0]), float(self._x[1])

        self._predict(ts_sec)
        if cl_price is not None and cl_price > 0 and math.isfinite(cl_price):
            self._update_obs(cl_price, np.array([1.0, 0.0]), self.r_chainlink)
        if bn_price is not None and bn_price > 0 and math.isfinite(bn_price):
            self._update_obs(bn_price, np.array([1.0, 1.0]), self.r_binance)
        return float(self._x[0]), float(self._x[1])


class OrderflowHawkesTracker:
    """Sliding 5s/15s/30s signed Binance orderflow + Hawkes exponential decay intensity (M24, R02-03, R30-31)."""

    def __init__(self, decay_beta: float = 0.35):
        self.decay_beta = float(decay_beta)
        self._events: Deque[Tuple[float, float, float, float]] = collections.deque()  # (ts, qty, buy_q, sell_q)
        self.hawkes_intensity: float = 0.0
        self._last_ts: Optional[float] = None

    def update(self, qty: float, buy_qty: float, sell_qty: float, ts_sec: float) -> None:
        if self._last_ts is not None and ts_sec > self._last_ts:
            dt = ts_sec - self._last_ts
            self.hawkes_intensity *= math.exp(-self.decay_beta * dt)
        self._last_ts = ts_sec

        net_flow = float(buy_qty) - float(sell_qty)
        self.hawkes_intensity += net_flow
        if qty > 0 or buy_qty > 0 or sell_qty > 0:
            self._events.append((ts_sec, float(qty), float(buy_qty), float(sell_qty)))

        cutoff = ts_sec - 30.0
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def decay_to(self, ts_sec: float) -> float:
        if self._last_ts is not None and ts_sec > self._last_ts:
            self.hawkes_intensity *= math.exp(-self.decay_beta * (ts_sec - self._last_ts))
            self._last_ts = ts_sec
        return self.hawkes_intensity

    def signed_flows_and_volume(self, ts_sec: float) -> Tuple[float, float, float, float]:
        """Returns (ofi_5s, ofi_15s, ofi_30s, total_vol_15s)."""
        c5 = ts_sec - 5.0
        c15 = ts_sec - 15.0
        c30 = ts_sec - 30.0
        f5 = f15 = f30 = v15 = 0.0
        for t, q, bq, sq in self._events:
            net = bq - sq
            if t >= c30:
                f30 += net
            if t >= c15:
                f15 += net
                v15 += q
            if t >= c5:
                f5 += net
        return f5, f15, f30, v15


class ChangepointMomentTracker:
    """Page-Hinkley/CUSUM variance break detector + 120s clipped skewness & excess kurtosis (M26, M27)."""

    def __init__(self, k_cusum: float = 2.5, h_cusum: float = 12.0, fast_span_sec: float = 8.0):
        self.k_cusum = k_cusum
        self.h_cusum = h_cusum
        self.fast_span_sec = fast_span_sec
        self.cusum_stat: float = 0.0
        self.fast_var: float = 1e-8
        self.fast_mode_remaining_sec: float = 0.0
        self._last_ts: Optional[float] = None
        self._last_price: Optional[float] = None
        self._rets_120s: Deque[Tuple[float, float]] = collections.deque()

    def update(self, price: float, ts_sec: float, ewma_vol_per_sec: float) -> None:
        if price <= 0 or not math.isfinite(price):
            return
        if self._last_ts is not None and self._last_price is not None and ts_sec > self._last_ts:
            dt = ts_sec - self._last_ts
            self.fast_mode_remaining_sec = max(0.0, self.fast_mode_remaining_sec - dt)
            lr = math.log(price / self._last_price)
            rate_sq = (lr * lr) / dt
            ref_var = max(ewma_vol_per_sec ** 2, 1e-11)
            self.cusum_stat = max(0.0, self.cusum_stat + (rate_sq / ref_var) - self.k_cusum)

            alpha_fast = 1.0 - math.exp(-dt / max(self.fast_span_sec, 1.0))
            self.fast_var = alpha_fast * rate_sq + (1.0 - alpha_fast) * self.fast_var

            if self.cusum_stat > self.h_cusum:
                self.fast_mode_remaining_sec = 45.0
                self.cusum_stat = 0.0
                self.fast_var = max(self.fast_var, rate_sq)

            if dt <= 10.0:
                self._rets_120s.append((ts_sec, lr / math.sqrt(dt)))
            cutoff = ts_sec - 120.0
            while self._rets_120s and self._rets_120s[0][0] < cutoff:
                self._rets_120s.popleft()

        self._last_ts = ts_sec
        self._last_price = price

    def get_changepoint_vol(self, fallback_vol_per_sec: float) -> float:
        if self.fast_mode_remaining_sec > 0 and self.fast_var > 0:
            return math.sqrt(self.fast_var)
        return fallback_vol_per_sec

    def clipped_moments(self, max_abs_skew: float = 1.5, max_ex_kurt: float = 4.0) -> Tuple[float, float]:
        if len(self._rets_120s) < 20:
            return 0.0, 0.0
        arr = np.asarray([r for _, r in self._rets_120s], dtype=np.float64)
        mu = float(np.mean(arr))
        centered = arr - mu
        std = float(np.std(centered))
        if std <= 1e-12:
            return 0.0, 0.0
        z = centered / std
        skew = float(np.mean(z ** 3))
        ex_kurt = float(np.mean(z ** 4) - 3.0)
        return (
            max(-max_abs_skew, min(max_abs_skew, skew)),
            max(-1.0, min(max_ex_kurt, ex_kurt)),
        )


class PartialTwapTracker:
    """Tracks observed Chainlink ticks inside final [240s, 300s] settlement window (M28)."""

    def __init__(self) -> None:
        self._window_start: int = 0
        self._sum_px: float = 0.0
        self._count: int = 0

    def reset_window(self, window_start: int) -> None:
        self._window_start = window_start
        self._sum_px = 0.0
        self._count = 0

    def update(self, chainlink_spot: Optional[float], ts_sec: float) -> Tuple[float, Optional[float]]:
        elapsed = ts_sec - self._window_start
        if elapsed >= 240.0 and chainlink_spot is not None and chainlink_spot > 0 and math.isfinite(chainlink_spot):
            self._sum_px += float(chainlink_spot)
            self._count += 1
        alpha = max(0.0, min(1.0, (elapsed - 240.0) / 60.0))
        obs_mean = (self._sum_px / self._count) if self._count > 0 else None
        return alpha, obs_mean


@dataclass(frozen=True, slots=True)
class BookMetrics:
    """Compact slotted container for one side's L2 book metrics (dict-compatible)."""

    best_bid: float = math.nan
    best_ask: float = math.nan
    best_ask_usd: float = 0.0
    spread: float = math.nan
    mid: float = math.nan
    half_spread: float = math.nan
    microprice: float = math.nan
    obi_top3: float = 0.5
    top2_ask_usd: float = 0.0
    vwap_ask: float = math.nan
    effective_cost_per_share: float = math.nan

    def __getitem__(self, key: str) -> float:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: float = math.nan) -> float:
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key) and not key.startswith("_")

    def keys(self) -> Tuple[str, ...]:
        return (
            "best_bid",
            "best_ask",
            "best_ask_usd",
            "spread",
            "mid",
            "half_spread",
            "microprice",
            "obi_top3",
            "top2_ask_usd",
            "vwap_ask",
            "effective_cost_per_share",
        )

    def items(self) -> List[Tuple[str, float]]:
        return [(k, getattr(self, k)) for k in self.keys()]

    def to_dict(self) -> Dict[str, float]:
        return {k: getattr(self, k) for k in self.keys()}


def extract_side_book_metrics(
    bids: Sequence[Tuple[float, float]],
    asks: Sequence[Tuple[float, float]],
    stake_usd: float = 2.0,
) -> BookMetrics:
    """
    Pure CLOB microstructure extractor for one side (Up or Down):
    L1 bid/ask, mid, spread, half_spread, microprice, top-3 OBI, top-2 ask depth USD,
    and depth-walked VWAP ask + 5m fee net cost for `stake_usd`.
    """
    valid_bids = [(float(p), float(s)) for p, s in bids if math.isfinite(p) and s > 0]
    valid_asks = [(float(p), float(s)) for p, s in asks if math.isfinite(p) and s > 0]

    best_bid = valid_bids[0][0] if valid_bids else math.nan
    best_bid_s = valid_bids[0][1] if valid_bids else 0.0
    best_ask = valid_asks[0][0] if valid_asks else math.nan
    best_ask_s = valid_asks[0][1] if valid_asks else 0.0

    spread = (best_ask - best_bid) if (math.isfinite(best_bid) and math.isfinite(best_ask)) else math.nan
    mid = 0.5 * (best_bid + best_ask) if (math.isfinite(best_bid) and math.isfinite(best_ask)) else math.nan
    half_spread = (best_ask - mid) if (math.isfinite(best_ask) and math.isfinite(mid)) else math.nan

    if math.isfinite(best_bid) and math.isfinite(best_ask) and (best_bid_s + best_ask_s) > 0:
        microprice = (best_ask_s * best_bid + best_bid_s * best_ask) / (best_bid_s + best_ask_s)
    else:
        microprice = mid

    top3_bid_usd = sum(p * s for p, s in valid_bids[:3])
    top3_ask_usd = sum(p * s for p, s in valid_asks[:3])
    denom_obi = top3_bid_usd + top3_ask_usd
    obi_top3 = (top3_bid_usd / denom_obi) if denom_obi > 0 else 0.5
    top2_ask_usd = sum(p * s for p, s in valid_asks[:2])
    top1_ask_usd = (best_ask * best_ask_s) if math.isfinite(best_ask) else 0.0

    # Walk asks for target stake_usd
    vwap_ask = best_ask
    eff_cost = math.nan
    if valid_asks and stake_usd > 0:
        rem = float(stake_usd)
        shares = 0.0
        spent = 0.0
        for p, s in valid_asks:
            if p <= 0:
                continue
            take_usd = min(rem, p * s)
            shares += take_usd / p
            spent += take_usd
            rem -= take_usd
            if rem <= 1e-9:
                break
        if rem <= 1e-6 and shares > 0:
            vwap_ask = spent / shares
            fee = calculate_polymarket_5m_crypto_fee(shares, vwap_ask)
            eff_cost = vwap_ask + (fee / shares)
        else:
            vwap_ask = math.nan

    return BookMetrics(
        best_bid=best_bid,
        best_ask=best_ask,
        best_ask_usd=top1_ask_usd,
        spread=spread,
        mid=mid,
        half_spread=half_spread,
        microprice=microprice,
        obi_top3=obi_top3,
        top2_ask_usd=top2_ask_usd,
        vwap_ask=vwap_ask,
        effective_cost_per_share=eff_cost,
    )
