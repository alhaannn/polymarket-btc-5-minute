"""
Concrete Causal Multi-Rule Evaluator (`R01-R50`) Divided Into Explicit Execution Stages:
1. PreEntryFilter      (window-level session/risk/regime gates before scanning ticks)
2. TickConfirmation    (non-destructive tick-level gating; blocked ticks never burn window eligibility)
3. SizingModifier      (applied strictly AFTER compose_compounding_stake and clamped to [$1.00, cap])
4. PostEntryExitMonitor(post-fill early profit lock / stop / trailing prob exit monitoring)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
from polybot.research.composer import ResearchConfiguration
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.predictors.base import ModelPrediction


@dataclass(frozen=True)
class TickEvalDecision:
    passed: bool
    order_type: str = "taker"  # "taker" | "maker"
    limit_price: float = math.nan
    retry_cooldown_sec: float = 1.0
    effective_min_edge: float = 0.0
    effective_z_min: float = 0.0
    effective_price_min: float = 0.0
    effective_price_max: float = 1.0
    blocked_by: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ExitDecision:
    should_exit: bool
    reason: str = ""
    rule_id: str = ""


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


# ---------------------------------------------------------------------------
# Stage 1: PreEntryFilter (Window-level gating prior to tick loop)
# ---------------------------------------------------------------------------
def _pre_r05_regime_wf(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    lookback = int(params.get("lookback_trades", 25))
    min_pf = float(params.get("min_rolling_pf", 1.0))
    pf, n = session.trailing_profit_factor(lookback=lookback)
    if n >= 5 and pf < min_pf:
        return False, f"R05 rolling PF {pf:.2f} < {min_pf:.2f}"
    return True, ""


def _pre_r06_skip_hours(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    blocked = set(params.get("blocked_utc_hours", (20, 21, 22)))
    hour = (int(window_start) // 3600) % 24
    if hour in blocked:
        return False, f"R06 UTC hour {hour} blocked"
    return True, ""


def _pre_r33_session_liq(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    blocked = set(params.get("blocked_utc_hours", (20, 21, 22)))
    max_sp = float(params.get("max_session_spread", 0.025))
    hour = (int(window_start) // 3600) % 24
    if hour in blocked:
        return False, f"R33 UTC hour {hour} blocked"
    med_sp = session.rolling_median_spread(last_n=3, default_spread=0.01)
    if med_sp > max_sp:
        return False, f"R33 rolling spread {med_sp:.3f} > {max_sp:.3f}"
    return True, ""


def _pre_r38_consec_loss_cooldown(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    if session.cooldown_windows_remaining > 0:
        return False, f"R38 cooldown active ({session.cooldown_windows_remaining}w left)"
    return True, ""


def _pre_r39_daily_loss_brake(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    max_pct = float(params.get("max_daily_loss_pct", 0.08))
    min_floor = float(params.get("min_daily_loss_floor_usd", 2.00))
    max_loss = max(min_floor, max_pct * max(session.day_start_equity_usd, 1.0))
    if session.day_realized_pnl_usd <= -max_loss:
        return False, f"R39 daily loss {session.day_realized_pnl_usd:.2f} breached -{max_loss:.2f}"
    return True, ""


def _pre_r40_max_trades_hour(window_start: int, session: SessionContext, params: Dict[str, Any]) -> Tuple[bool, str]:
    cap = int(params.get("max_trades_per_hour", 8))
    cutoff = float(window_start) - 3600.0
    cnt = sum(1 for ts in session.recent_trade_timestamps if ts >= cutoff)
    if cnt >= cap:
        return False, f"R40 hourly trades {cnt} >= {cap}"
    return True, ""


_PRE_ENTRY_HANDLERS: Dict[str, Callable[[int, SessionContext, Dict[str, Any]], Tuple[bool, str]]] = {
    "R05_RegimeWF": _pre_r05_regime_wf,
    "R06_Skip20_22": _pre_r06_skip_hours,
    "R33_SessionLiqFilter": _pre_r33_session_liq,
    "R38_ConsecLossCooldown": _pre_r38_consec_loss_cooldown,
    "R39_DailyLossBrake": _pre_r39_daily_loss_brake,
    "R40_MaxTradesPerHourCap": _pre_r40_max_trades_hour,
}


# ---------------------------------------------------------------------------
# Stage 2: TickConfirmationPipeline (Non-destructive per-tick validation)
# ---------------------------------------------------------------------------
def _spot_price(snap: FeatureSnapshot, prefer_bn: bool = True) -> float:
    if prefer_bn and math.isfinite(snap.bn_spot) and snap.bn_spot > 0:
        return snap.bn_spot
    if math.isfinite(snap.cl_spot) and snap.cl_spot > 0:
        return snap.cl_spot
    return snap.bn_spot


def _signed_flow(val: float, side: str) -> float:
    return val if side == "Up" else -val


def _tick_r01_end245(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.elapsed_sec <= float(params.get("entry_end_sec", 245.0))


def _tick_r02_flow_gt_neg5(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return _signed_flow(snap.ofi_15s, pred.side) > float(params.get("min_signed_flow_btc", -5.0))


def _tick_r03_flow_gt0(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return _signed_flow(snap.ofi_15s, pred.side) > float(params.get("min_signed_flow_btc", 0.0))


def _tick_r04_floor087(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    floor_p = float(params.get("price_min", 0.87))
    ctx["price_min"] = max(ctx["price_min"], floor_p)
    return math.isfinite(pred.ask_price) and pred.ask_price >= floor_p


def _tick_r07_twap_lead(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if not math.isfinite(snap.cl_twap_60s) or snap.cl_twap_60s <= 0:
        return False
    lead = (snap.cl_twap_60s - snap.strike_price_k) if pred.side == "Up" else (snap.strike_price_k - snap.cl_twap_60s)
    return lead >= float(params.get("min_twap_lead_usd", 5.0))


def _tick_r08_vol_norm_lead(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    px = _spot_price(snap, prefer_bn=True)
    if not math.isfinite(px) or px <= 0:
        return False
    sigma_10 = max(px * snap.vol_30s * math.sqrt(float(params.get("horizon_sec", 10.0))), 1e-6)
    lead = (px - snap.strike_price_k) if pred.side == "Up" else (snap.strike_price_k - px)
    return (lead / sigma_10) >= float(params.get("min_norm_lead", 0.85))


def _tick_r09_drift020(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    px = _spot_price(snap, prefer_bn=True)
    if not math.isfinite(px) or not math.isfinite(snap.spot_30s_ago):
        return True
    signed_move = (px - snap.spot_30s_ago) if pred.side == "Up" else (snap.spot_30s_ago - px)
    denom = max(abs(px - snap.strike_price_k), 1.0)
    max_opposing = float(params.get("max_opposing_drift_ratio", 0.20))
    return (-signed_move / denom) <= max_opposing


def _tick_r10_vol_spk20(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.vol_ratio <= float(params.get("max_vol_spike_ratio", 2.0))


def _tick_r11_sprd_depth(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    sb = snap.side_book(pred.side)
    sp = sb.get("spread", math.nan)
    top_usd = sb.get("best_ask_usd", 0.0)
    return (
        math.isfinite(sp)
        and sp <= float(params.get("max_spread", 0.03))
        and top_usd >= float(params.get("min_top_ask_usd", 5.0))
    )


def _tick_r12_start225(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.elapsed_sec >= float(params.get("entry_start_sec", 225.0))


def _tick_r13_cap094(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    cap_p = float(params.get("price_max", 0.94))
    ctx["price_max"] = min(ctx["price_max"], cap_p)
    return math.isfinite(pred.ask_price) and pred.ask_price <= cap_p


def _tick_r14_maker(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    sb = snap.side_book(pred.side)
    bb = sb.get("best_bid", math.nan)
    ba = sb.get("best_ask", math.nan)
    if not (math.isfinite(bb) and math.isfinite(ba)):
        return False
    passive_bid = round(min(bb + 0.01, ba - 0.01), 2)
    if passive_bid < ctx["price_min"] or passive_bid > ctx["price_max"] or passive_bid >= ba:
        return False
    ctx["order_type"] = "maker"
    ctx["limit_price"] = passive_bid
    return True


def _tick_r15_retry3s(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    ctx["retry_cooldown_sec"] = float(params.get("retry_cooldown_sec", 3.0))
    return True


def _tick_r16_ema_slope(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    slope = snap.ema_15s - snap.ema_60s
    signed = slope if pred.side == "Up" else -slope
    px = _spot_price(snap, prefer_bn=True)
    sigma_15 = max(px * snap.vol_30s * math.sqrt(15.0), 1e-6)
    return signed > -float(params.get("tolerance_z", 0.5)) * sigma_15


def _tick_r17_macd(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    signed = snap.macd_hist if pred.side == "Up" else -snap.macd_hist
    return signed >= -1e-9


def _tick_r18_kama(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.kaufman_er_120s >= float(params.get("min_efficiency_ratio", 0.25))


def _tick_r19_roc_guard(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.roc_10s_z <= float(params.get("max_roc_z", 3.5))


def _tick_r20_tick_accel(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    v5 = snap.vel_5s if pred.side == "Up" else -snap.vel_5s
    v15 = snap.vel_15s if pred.side == "Up" else -snap.vel_15s
    return v5 >= v15 - float(params.get("tolerance_usd_per_sec", 0.5))


def _tick_r21_last10s_no_rev(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    px = _spot_price(snap, prefer_bn=True)
    sigma_10 = max(px * snap.vol_30s * math.sqrt(10.0), 1e-6)
    d10 = snap.delta_10s if pred.side == "Up" else -snap.delta_10s
    return d10 >= -float(params.get("max_opposing_z", 0.5)) * sigma_10


def _tick_r22_vwap_cap(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    px = _spot_price(snap, prefer_bn=True)
    if snap.std_180s <= 1e-6 or not math.isfinite(px):
        return True
    return abs(px - snap.vwap_180s) / snap.std_180s <= float(params.get("max_vwap_z", 2.8))


def _tick_r23_bb_band(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    px = _spot_price(snap, prefer_bn=True)
    if snap.std_60s <= 1e-6 or not math.isfinite(px):
        return True
    return abs(px - snap.sma_60s) / snap.std_60s <= float(params.get("max_bb_z", 2.1))


def _tick_r24_twap_spot_conv(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if not math.isfinite(snap.cl_twap_60s) or snap.cl_twap_60s <= 0:
        return True
    px = _spot_price(snap, prefer_bn=False)
    denom = max(px * snap.vol_30s * math.sqrt(60.0), 1e-6)
    return (abs(px - snap.cl_twap_60s) / denom) <= float(params.get("max_disp_z", 2.2))


def _tick_r25_vol_floor(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.vol_30s >= float(params.get("min_vol_per_sec", 1.5e-5))


def _tick_r26_vol_band(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return float(params.get("min_ratio", 0.65)) <= snap.vol_ratio <= float(params.get("max_ratio", 1.75))


def _tick_r27_jump_filter(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.sec_since_last_jump >= float(params.get("cooldown_sec", 15.0))


def _tick_r28_implied_gap(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    mid = snap.side_book(pred.side).get("mid", math.nan)
    if not math.isfinite(mid):
        return True
    gap = pred.p_cal - mid
    return (gap <= float(params.get("max_unbacked_gap", 0.14))) or (pred.z_score >= float(params.get("override_z", 2.2)))


def _tick_r29_obi(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.side_book(pred.side).get("obi_top3", 0.5) >= float(params.get("min_bid_share", 0.40))


def _tick_r30_bn_vol_surge(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    med = session.rolling_median_15s_volume(default_btc=0.1)
    if not session.rolling_15s_vol_samples:
        return True
    return snap.bn_vol_15s >= float(params.get("min_rel_volume", 0.35)) * med


def _tick_r31_ofi_align(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    s5 = _signed_flow(snap.ofi_5s, pred.side)
    s30 = _signed_flow(snap.ofi_30s, pred.side)
    return s5 > float(params.get("min_ofi_5s_btc", 0.0)) and s30 > float(params.get("min_ofi_30s_btc", -2.0))


def _tick_r32_vr_chop(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    return snap.variance_ratio_q4 >= float(params.get("min_vr", 0.85))


def _tick_r34_high_vol_downgrade(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if snap.vol_30s > float(params.get("high_vol_threshold", 3.0e-4)):
        elevated = float(params.get("elevated_price_min", 0.89))
        ctx["price_min"] = max(ctx["price_min"], elevated)
        return math.isfinite(pred.ask_price) and pred.ask_price >= elevated
    return True


def _tick_r35_dual_feed_agree(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if not (math.isfinite(snap.cl_spot) and math.isfinite(snap.bn_spot)):
        return False
    min_lead = float(params.get("min_dual_lead_usd", 3.0))
    cl_l = (snap.cl_spot - snap.strike_price_k) if pred.side == "Up" else (snap.strike_price_k - snap.cl_spot)
    bn_l = (snap.bn_spot - snap.strike_price_k) if pred.side == "Up" else (snap.strike_price_k - snap.bn_spot)
    return cl_l >= min_lead and bn_l >= min_lead


def _tick_r36_persist_hold(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    hold = snap.persistent_up_sec if pred.side == "Up" else snap.persistent_down_sec
    return hold >= float(params.get("min_hold_sec", 15.0))


def _tick_r37_cross_book_parity(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    m_up = snap.up_book.get("mid", math.nan)
    m_dn = snap.down_book.get("mid", math.nan)
    if not (math.isfinite(m_up) and math.isfinite(m_dn)):
        return False
    parity = m_up + m_dn
    return (
        float(params.get("parity_min", 0.96)) <= parity <= float(params.get("parity_max", 1.04))
        and snap.max_feed_age_ms <= float(params.get("max_feed_age_ms", 2500.0))
    )


def _tick_r41_slippage_buffer(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    eff_cost = snap.side_book(pred.side).get("effective_cost_per_share", math.nan)
    if not math.isfinite(eff_cost):
        return False
    return (pred.p_cal - eff_cost) >= ctx["min_edge"]


def _tick_r42_tighter_late(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if snap.elapsed_sec >= float(params.get("ramp_sec", 260.0)):
        lpmin = float(params.get("late_price_min", 0.90))
        lzmin = float(params.get("late_z_min", 1.45))
        ctx["price_min"] = max(ctx["price_min"], lpmin)
        ctx["z_min"] = max(ctx["z_min"], lzmin)
        return math.isfinite(pred.ask_price) and pred.ask_price >= lpmin and pred.z_score >= lzmin
    return True


def _tick_r43_half_spread_cap(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    hs = snap.side_book(pred.side).get("half_spread", math.nan)
    return math.isfinite(hs) and hs <= float(params.get("max_half_spread", 0.015))


def _tick_r49_adaptive_edge(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    brier = session.trailing_brier_20(default_brier=0.08)
    bump = _clip(
        float(params.get("slope", 0.25)) * (brier - float(params.get("baseline_brier", 0.08))),
        0.0,
        float(params.get("max_bump", 0.025)),
    )
    ctx["min_edge"] = max(ctx["min_edge"], ctx["base_min_edge"] + bump)
    return pred.net_edge >= ctx["min_edge"]


def _tick_r50_wr_throttle(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    wr, be, n = session.trailing_wr_and_be_20()
    if n < 5:
        return True
    deficit = max(0.0, (be - float(params.get("margin_buffer", 0.02))) - wr)
    bump = _clip(2.0 * deficit, 0.0, float(params.get("max_z_bump", 0.40)))
    ctx["z_min"] = max(ctx["z_min"], ctx["base_z_min"] + bump)
    return pred.z_score >= ctx["z_min"]


def _tick_r53_tight_chop_guard(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    min_er = float(params.get("min_er_120s", 0.35))
    if not math.isfinite(snap.kaufman_er_120s) or snap.kaufman_er_120s < min_er:
        return False
    sb = snap.side_book(pred.side)
    bb = sb.get("best_bid", math.nan)
    ba = sb.get("best_ask", math.nan)
    if not (math.isfinite(bb) and math.isfinite(ba) and bb >= 0.01 and ba > bb):
        return False
    sp = sb.get("spread", ba - bb)
    max_sp = float(params.get("max_spread", 0.035))
    max_hs = float(params.get("max_half_spread", 0.020))
    half_spread = ba - 0.5 * (bb + ba)
    return (not math.isfinite(sp) or sp <= max_sp) and (half_spread <= max_hs)


def _tick_r55_adaptive_er_twap_lock(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    er = snap.kaufman_er_120s
    if not math.isfinite(er):
        return False
    min_er = float(params.get("min_er", 0.20))
    if er >= min_er:
        return True
    unlock_sec = float(params.get("unlock_elapsed_sec", 255.0))
    min_alpha = float(params.get("min_twap_alpha", 0.25))
    relaxed_er = float(params.get("relaxed_er", 0.13))
    min_lead_usd = float(params.get("min_twap_lead_usd", 10.0))
    if (
        snap.elapsed_sec >= unlock_sec
        and snap.twap_locked_alpha >= min_alpha
        and er >= relaxed_er
        and snap.twap_partial_mean is not None
        and math.isfinite(snap.twap_partial_mean)
        and snap.twap_partial_mean > 0.0
        and snap.strike_price_k > 0.0
    ):
        sign = 1.0 if pred.side == "Up" else -1.0
        lead_usd = (snap.twap_partial_mean - snap.strike_price_k) * sign
        return lead_usd >= min_lead_usd
    return False


def _tick_r56_variance_ratio_trend(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    min_vr = float(params.get("min_vr_q4", 0.98))
    return math.isfinite(snap.variance_ratio_q4) and snap.variance_ratio_q4 >= min_vr


def _tick_r57_side_persistence(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    min_p = float(params.get("min_persist_sec", 15.0))
    pers = snap.persistent_up_sec if pred.side == "Up" else snap.persistent_down_sec
    return math.isfinite(pers) and pers >= min_p


def _tick_r58_jump_cooldown(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    min_cd = float(params.get("min_cooldown_sec", 20.0))
    return math.isfinite(snap.sec_since_last_jump) and snap.sec_since_last_jump >= min_cd


def _tick_r59_dual_spot_twap_agree(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if snap.strike_price_k <= 0.0:
        return False
    min_buf = float(params.get("min_buffer_usd", 5.0))
    sign = 1.0 if pred.side == "Up" else -1.0
    for val in (snap.cl_spot, snap.cl_twap_60s, snap.kalman_cl_latent):
        if not (math.isfinite(val) and val > 0.0):
            return False
        if ((val - snap.strike_price_k) * sign) < min_buf:
            return False
    return True


def _tick_r60_book_imbalance_align(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    sb = snap.side_book(pred.side)
    bb = sb.get("best_bid", math.nan)
    ba = sb.get("best_ask", math.nan)
    if not (math.isfinite(bb) and math.isfinite(ba) and bb > 0.0 and ba > bb):
        return False
    sp = sb.get("spread", ba - bb)
    raw_imb = sb.get("imbalance", math.nan)
    if math.isfinite(raw_imb):
        imb = float(raw_imb)
    else:
        obi_top3 = sb.get("obi_top3", math.nan)
        imb = (2.0 * float(obi_top3) - 1.0) if math.isfinite(obi_top3) else math.nan
    max_sp = float(params.get("max_spread", 0.03))
    min_imb = float(params.get("min_imbalance", -0.05))
    return (math.isfinite(sp) and sp <= max_sp) and (math.isfinite(imb) and imb >= min_imb)


def _tick_r61_twap_lead_strength(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    start_sec = float(params.get("start_sec", 245.0))
    if snap.elapsed_sec < start_sec:
        return True
    if (
        snap.twap_partial_mean is None
        or not math.isfinite(snap.twap_partial_mean)
        or snap.twap_partial_mean <= 0.0
        or snap.strike_price_k <= 0.0
    ):
        return False
    sign = 1.0 if pred.side == "Up" else -1.0
    log_dist = sign * math.log(snap.twap_partial_mean / snap.strike_price_k)
    vol = max(snap.vol_30s, 1e-6)
    z_twap = log_dist / max(vol * math.sqrt(max(snap.tau_sec, 1e-6)), 1e-9)
    return z_twap >= float(params.get("min_twap_z", 0.35))


def _tick_r63_momentum_decay_block(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    sign = 1.0 if pred.side == "Up" else -1.0
    max_vel = float(params.get("max_adverse_vel5", -1.5))
    max_roc_z = float(params.get("max_adverse_roc_z", -0.50))
    max_ofi = float(params.get("max_adverse_ofi15", -0.10))
    v5 = snap.vel_5s * sign if math.isfinite(snap.vel_5s) else 0.0
    d10_sign = (1.0 if snap.delta_10s >= 0.0 else -1.0) if math.isfinite(snap.delta_10s) else 1.0
    signed_roc_z = (snap.roc_10s_z * d10_sign * sign) if math.isfinite(snap.roc_10s_z) else 0.0
    ofi15 = snap.ofi_15s * sign if math.isfinite(snap.ofi_15s) else 0.0
    return not (v5 < max_vel and signed_roc_z < max_roc_z and ofi15 < max_ofi)


def _tick_r64_vol_expansion_block(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    max_cp_ratio = float(params.get("max_cp_ratio", 1.45))
    max_vol_ratio = float(params.get("max_vol_ratio", 1.35))
    vol_30 = max(snap.vol_30s, 1e-6) if math.isfinite(snap.vol_30s) else 1e-6
    cp_ratio = (snap.vol_changepoint / vol_30) if math.isfinite(snap.vol_changepoint) else 1.0
    vr = snap.vol_ratio if math.isfinite(snap.vol_ratio) else 1.0
    return cp_ratio <= max_cp_ratio and vr <= max_vol_ratio


def _tick_r65_basis_divergence_block(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if snap.strike_price_k <= 0.0:
        return False
    if not (math.isfinite(snap.cl_spot) and snap.cl_spot > 0.0 and math.isfinite(snap.bn_spot) and snap.bn_spot > 0.0):
        return True
    sign = 1.0 if pred.side == "Up" else -1.0
    close_lead = float(params.get("close_lead_usd", 15.0))
    cl_lead = (snap.cl_spot - snap.strike_price_k) * sign
    bn_lead = (snap.bn_spot - snap.strike_price_k) * sign
    if 0.0 < cl_lead < close_lead and bn_lead <= 0.0:
        return False
    return True


def _tick_r66_deep_book_support(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    sb = snap.side_book(pred.side)
    bb = sb.get("best_bid", math.nan)
    ba = sb.get("best_ask", math.nan)
    if not (math.isfinite(bb) and math.isfinite(ba) and bb > 0.0 and ba > bb):
        return False
    sp = sb.get("spread", ba - bb)
    top2 = sb.get("top2_ask_usd", 0.0)
    obi = sb.get("obi_top3", 0.5)
    return (
        math.isfinite(sp)
        and sp <= float(params.get("max_spread", 0.02))
        and math.isfinite(top2)
        and top2 >= float(params.get("min_top2_usd", 25.0))
        and math.isfinite(obi)
        and obi >= float(params.get("min_obi_top3", 0.42))
    )


def _tick_r67_anti_whipsaw_shield(snap: FeatureSnapshot, pred: ModelPrediction, session: SessionContext, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    if snap.strike_price_k <= 0.0:
        return False
    pers = snap.persistent_up_sec if pred.side == "Up" else snap.persistent_down_sec
    if not (math.isfinite(pers) and pers >= float(params.get("min_persist_sec", 12.0))):
        return False
    if not (math.isfinite(snap.sec_since_last_jump) and snap.sec_since_last_jump >= float(params.get("min_jump_sec", 15.0))):
        return False
    min_buf = float(params.get("min_buffer_usd", 2.0))
    sign = 1.0 if pred.side == "Up" else -1.0
    for val in (snap.cl_spot, snap.cl_twap_60s, snap.kalman_cl_latent):
        if not (math.isfinite(val) and val > 0.0):
            return False
        if ((val - snap.strike_price_k) * sign) < min_buf:
            return False
    return True


_TICK_HANDLERS: Dict[str, Callable[[FeatureSnapshot, ModelPrediction, SessionContext, Dict[str, Any], Dict[str, Any]], bool]] = {
    "R01_End245": _tick_r01_end245,
    "R02_FlowGtNeg5": _tick_r02_flow_gt_neg5,
    "R03_FlowGt0": _tick_r03_flow_gt0,
    "R04_Floor087": _tick_r04_floor087,
    "R07_TwapLead": _tick_r07_twap_lead,
    "R08_VolNormLead": _tick_r08_vol_norm_lead,
    "R09_Drift020": _tick_r09_drift020,
    "R10_VolSpk20": _tick_r10_vol_spk20,
    "R11_SprdDepth": _tick_r11_sprd_depth,
    "R12_Start225": _tick_r12_start225,
    "R13_Cap094": _tick_r13_cap094,
    "R14_Maker": _tick_r14_maker,
    "R15_Retry3s": _tick_r15_retry3s,
    "R16_EmaSlopeAlign": _tick_r16_ema_slope,
    "R17_MacdHistFilter": _tick_r17_macd,
    "R18_KamaEfficiency": _tick_r18_kama,
    "R19_RocSurgeGuard": _tick_r19_roc_guard,
    "R20_BinanceTickAccel": _tick_r20_tick_accel,
    "R21_Last10sNoReversal": _tick_r21_last10s_no_rev,
    "R22_ZScoreOverextCap": _tick_r22_vwap_cap,
    "R23_BollingerBandPullback": _tick_r23_bb_band,
    "R24_TwapSpotConvergence": _tick_r24_twap_spot_conv,
    "R25_VolFloorDeadband": _tick_r25_vol_floor,
    "R26_VolRatioBand": _tick_r26_vol_band,
    "R27_RealizedJumpFilter": _tick_r27_jump_filter,
    "R28_ImpliedRealizedGap": _tick_r28_implied_gap,
    "R29_OrderbookImbalance": _tick_r29_obi,
    "R30_BinanceVolSurge": _tick_r30_bn_vol_surge,
    "R31_OFIAlignment": _tick_r31_ofi_align,
    "R32_TrendChopGate": _tick_r32_vr_chop,
    "R34_HighVolDowngrade": _tick_r34_high_vol_downgrade,
    "R35_DualFeedAgree": _tick_r35_dual_feed_agree,
    "R36_PersistentSideHold": _tick_r36_persist_hold,
    "R37_CrossBookMidCheck": _tick_r37_cross_book_parity,
    "R41_SlippageBufferGate": _tick_r41_slippage_buffer,
    "R42_TighterLateWindow": _tick_r42_tighter_late,
    "R43_MidPriceSpreadCap": _tick_r43_half_spread_cap,
    "R49_AdaptiveEdgeFloor": _tick_r49_adaptive_edge,
    "R50_RollingWinRateThrottle": _tick_r50_wr_throttle,
    "R53_TightChopGuard": _tick_r53_tight_chop_guard,
    "R55_AdaptiveER_TwapLock": _tick_r55_adaptive_er_twap_lock,
    "R56_VarianceRatioTrend": _tick_r56_variance_ratio_trend,
    "R57_SidePersistence15s": _tick_r57_side_persistence,
    "R58_JumpCooldown20s": _tick_r58_jump_cooldown,
    "R59_DualSpotTwapAgree": _tick_r59_dual_spot_twap_agree,
    "R60_BookImbalanceAlign": _tick_r60_book_imbalance_align,
    "R61_TwapLeadStrength": _tick_r61_twap_lead_strength,
    "R63_MomentumDecayBlock": _tick_r63_momentum_decay_block,
    "R64_VolExpansionBlock": _tick_r64_vol_expansion_block,
    "R65_BasisDivergenceBlock": _tick_r65_basis_divergence_block,
    "R66_DeepBookSupport": _tick_r66_deep_book_support,
    "R67_AntiWhipsawShield": _tick_r67_anti_whipsaw_shield,
}


# ---------------------------------------------------------------------------
# Stage 3: SizingModifier (Applied strictly AFTER compose_compounding_stake)
# ---------------------------------------------------------------------------
def apply_rule_sizing_modifiers(
    stake_usd: float,
    snapshot: FeatureSnapshot,
    pred: ModelPrediction,
    config: ResearchConfiguration,
    min_order_usd: float = 1.00,
    max_stake_cap_usd: float = 25.00,
) -> float:
    """Apply R47/R48 strictly after compounding sizing and clamp to [$1.00, cap]."""
    if stake_usd < min_order_usd:
        return 0.0

    adjusted = float(stake_usd)
    for r in config.rules:
        if r.rule_id == "R48_ConfidenceTierMultiplier":
            e_hi = float(r.parameters.get("edge_high", 0.055))
            z_hi = float(r.parameters.get("z_high", 1.6))
            if pred.net_edge < 0.030:
                mult = float(r.parameters.get("low_mult", 0.75))
            elif pred.net_edge >= e_hi and pred.z_score >= z_hi:
                mult = float(r.parameters.get("high_mult", 1.25))
            else:
                mult = float(r.parameters.get("mid_mult", 1.00))
            adjusted = _clip(adjusted * mult, min_order_usd, max_stake_cap_usd)

        elif r.rule_id == "R47_DepthCappedStake":
            share_cap = float(r.parameters.get("max_top2_depth_share", 0.35))
            min_usd = float(r.parameters.get("min_order_usd", min_order_usd))
            top2_depth = float(snapshot.side_book(pred.side).get("top2_ask_usd", 0.0))
            cap_usd = share_cap * top2_depth
            if cap_usd < min_usd:
                return 0.0
            adjusted = min(adjusted, cap_usd)

    if adjusted < min_order_usd:
        return 0.0
    return round(min(adjusted, max_stake_cap_usd), 2)


# ---------------------------------------------------------------------------
# Stage 4: PostEntryExitMonitor (Early stops / profit locks)
# ---------------------------------------------------------------------------
def evaluate_post_entry_exits(
    snapshot: FeatureSnapshot,
    side: str,
    entry_price: float,
    current_model_prob: float,
    peak_post_entry_prob: float,
    config: ResearchConfiguration,
    adverse_cross_ticks: int = 0,
    adverse_cross_sec: float = 0.0,
    bid_stop_sec: float = 0.0,
    r46_persist_sec: float = 0.0,
) -> ExitDecision:
    """Check M15 built-in stop + R44/R45/R46/R51/R54 post-fill early exit triggers."""
    best_bid = snapshot.side_book(side).get("best_bid", math.nan)
    if not (math.isfinite(best_bid) and best_bid > 0):
        return ExitDecision(False)

    if config.model.early_exit and current_model_prob < config.model.exit_prob_threshold:
        return ExitDecision(True, reason=f"M15 prob {current_model_prob:.3f} < {config.model.exit_prob_threshold:.2f}", rule_id="M15_EarlyExit")

    for r in config.rules:
        if r.rule_id == "R44_DynamicProbStop":
            tau_min = float(r.parameters.get("min_remaining_sec", 25.0))
            stop_p = float(r.parameters.get("stop_prob", 0.38))
            min_bid = float(r.parameters.get("min_bid", 0.15))
            if snapshot.tau_sec >= tau_min and current_model_prob < stop_p and best_bid >= min_bid:
                return ExitDecision(True, reason=f"R44 stop prob {current_model_prob:.3f} < {stop_p:.2f} @ bid {best_bid:.2f}", rule_id="R44_DynamicProbStop")

        elif r.rule_id == "R45_ProfitLockTakeProfit":
            tau_min = float(r.parameters.get("min_remaining_sec", 25.0))
            tp_bid = float(r.parameters.get("take_profit_bid", 0.985))
            if snapshot.tau_sec >= tau_min and best_bid >= tp_bid:
                fee_1 = calculate_polymarket_5m_crypto_fee(1.0, best_bid)
                net_bid = best_bid - fee_1
                target_net = entry_price + 0.75 * max(0.0, 1.0 - entry_price)
                if net_bid >= target_net:
                    return ExitDecision(True, reason=f"R45 TP bid {best_bid:.3f} >= {tp_bid:.3f}", rule_id="R45_ProfitLockTakeProfit")

        elif r.rule_id in ("R46_TrailingProbStop", "R62_TwapGuardedR46Exit", "R68_TwapVelocityGuardExit"):
            tau_min = float(r.parameters.get("min_remaining_sec", 20.0))
            guard_alpha = float(r.parameters.get("guard_min_alpha", 0.20))
            guard_z = float(r.parameters.get("guard_twap_z", 0.40))
            twap_guarded = False
            if (
                r.rule_id in ("R62_TwapGuardedR46Exit", "R68_TwapVelocityGuardExit")
                and snapshot.twap_locked_alpha >= guard_alpha
                and snapshot.twap_partial_mean is not None
                and math.isfinite(snapshot.twap_partial_mean)
                and snapshot.twap_partial_mean > 0.0
                and snapshot.strike_price_k > 0.0
            ):
                sign = 1.0 if side == "Up" else -1.0
                twap_z = (sign * math.log(snapshot.twap_partial_mean / snapshot.strike_price_k)) / max(
                    max(snapshot.vol_30s, 1e-6) * math.sqrt(max(snapshot.tau_sec, 1e-6)),
                    1e-9,
                )
                twap_guarded = twap_z >= guard_z

            if r.rule_id == "R68_TwapVelocityGuardExit" and not twap_guarded and snapshot.tau_sec >= tau_min and snapshot.twap_locked_alpha < guard_alpha:
                sign = 1.0 if side == "Up" else -1.0
                c_bid = float(r.parameters.get("collapse_max_bid", 0.45))
                c_vel = float(r.parameters.get("collapse_vel_15s", -2.5))
                c_del = float(r.parameters.get("collapse_delta_10s", -25.0))
                vel15_dir = (snapshot.vel_15s * sign) if math.isfinite(snapshot.vel_15s) else 0.0
                del10_dir = (snapshot.delta_10s * sign) if math.isfinite(snapshot.delta_10s) else 0.0
                if best_bid <= c_bid and vel15_dir <= c_vel and del10_dir <= c_del:
                    return ExitDecision(
                        True,
                        reason=f"R68 collapse rescue bid={best_bid:.3f} vel15={vel15_dir:.2f} delta10={del10_dir:.1f}",
                        rule_id=r.rule_id,
                    )

            drop = float(r.parameters.get("trailing_drop", 0.28))
            min_edge_exit = float(r.parameters.get("min_exit_edge", 0.05))
            max_exit_p = r.parameters.get("max_exit_prob")
            persist_sec = max(0.0, float(r.parameters.get("persist_sec", 0.0) or 0.0))
            if (
                not twap_guarded
                and snapshot.tau_sec >= tau_min
                and (peak_post_entry_prob - current_model_prob) >= drop
                and (best_bid - current_model_prob) >= min_edge_exit
                and (max_exit_p is None or float(max_exit_p) <= 0.0 or current_model_prob <= float(max_exit_p))
                and (persist_sec <= 0.0 or r46_persist_sec >= persist_sec)
            ):
                return ExitDecision(
                    True,
                    reason=f"{r.rule_id} trailing prob {current_model_prob:.3f} dropped from peak {peak_post_entry_prob:.3f}",
                    rule_id=r.rule_id,
                )

        elif r.rule_id == "R51_SpotCrossHardStop":
            min_adverse_usd = float(r.parameters.get("min_adverse_usd", 12.0))
            min_consec_ticks = int(r.parameters.get("min_consec_ticks", 6))
            min_consec_sec = float(r.parameters.get("min_consec_sec", 1.5))
            min_bid = float(r.parameters.get("min_bid", 0.45))
            if best_bid < min_bid or snapshot.strike_price_k <= 0:
                continue
            spot = _spot_price(snapshot, prefer_bn=True)
            if not math.isfinite(spot) or spot <= 0:
                continue
            adverse_cross_usd = (snapshot.strike_price_k - spot) if side == "Up" else (spot - snapshot.strike_price_k)
            if adverse_cross_usd > 0.0 and (
                adverse_cross_usd >= min_adverse_usd
                or adverse_cross_ticks >= min_consec_ticks
                or adverse_cross_sec >= min_consec_sec
            ):
                return ExitDecision(
                    True,
                    reason=(
                        f"R51 spot-cross exit adv=${adverse_cross_usd:.2f} "
                        f"ticks={adverse_cross_ticks} dur={adverse_cross_sec:.2f}s @ bid {best_bid:.2f}"
                    ),
                    rule_id="R51_SpotCrossHardStop",
                )

        elif r.rule_id == "R54_PersistedBidStop":
            tau_min = float(r.parameters.get("min_remaining_sec", 20.0))
            max_bid = float(r.parameters.get("max_bid", 0.30))
            min_bid = float(r.parameters.get("min_bid", 0.05))
            persist_sec = max(0.0, float(r.parameters.get("persist_sec", 2.0)))
            req_adv_spot = bool(r.parameters.get("require_adverse_spot", False))
            spot_adv_ok = True
            if req_adv_spot:
                cl_spot = _spot_price(snapshot, prefer_bn=False)
                if not math.isfinite(cl_spot) or cl_spot <= 0 or snapshot.strike_price_k <= 0:
                    spot_adv_ok = False
                else:
                    spot_lead = (cl_spot - snapshot.strike_price_k) if side == "Up" else (snapshot.strike_price_k - cl_spot)
                    spot_adv_ok = spot_lead <= 0.0
            if (
                snapshot.tau_sec >= tau_min
                and min_bid <= best_bid <= max_bid
                and bid_stop_sec >= persist_sec
                and spot_adv_ok
            ):
                return ExitDecision(
                    True,
                    reason=(
                        f"R54 persisted bid stop bid={best_bid:.3f} <= {max_bid:.2f} "
                        f"for {bid_stop_sec:.1f}s (tau={snapshot.tau_sec:.1f}s, adv={req_adv_spot})"
                    ),
                    rule_id="R54_PersistedBidStop",
                )

    return ExitDecision(False)


class MultiRuleEvaluator:
    """Orchestrates all 4 execution stages for a composed `ResearchConfiguration`."""

    IMPLEMENTED_RULE_IDS: FrozenSet[str] = frozenset(
        set(_PRE_ENTRY_HANDLERS.keys())
        | set(_TICK_HANDLERS.keys())
        | {"R47_DepthCappedStake", "R48_ConfidenceTierMultiplier"}
        | {"R44_DynamicProbStop", "R45_ProfitLockTakeProfit", "R46_TrailingProbStop", "R51_SpotCrossHardStop", "R54_PersistedBidStop", "R62_TwapGuardedR46Exit", "R68_TwapVelocityGuardExit"}
    )

    def __init__(self, config: ResearchConfiguration):
        self.config = config
        self._pre_rules = [r for r in config.rules if r.rule_id in _PRE_ENTRY_HANDLERS]
        self._tick_rules = [r for r in config.rules if r.rule_id in _TICK_HANDLERS]
        self.r54_params: Optional[Tuple[float, float, float]] = None
        self.r54_req_adv_spot: bool = False
        self.r46_params: Optional[Tuple[float, float, float, Optional[float], float]] = None
        for r in config.rules:
            if r.rule_id == "R54_PersistedBidStop":
                self.r54_params = (
                    float(r.parameters.get("min_bid", 0.05)),
                    float(r.parameters.get("max_bid", 0.30)),
                    float(r.parameters.get("min_remaining_sec", 20.0)),
                )
                self.r54_req_adv_spot = bool(r.parameters.get("require_adverse_spot", False))
            elif r.rule_id in ("R46_TrailingProbStop", "R62_TwapGuardedR46Exit", "R68_TwapVelocityGuardExit"):
                mx_p = r.parameters.get("max_exit_prob")
                self.r46_params = (
                    float(r.parameters.get("trailing_drop", 0.28)),
                    float(r.parameters.get("min_exit_edge", 0.05)),
                    float(r.parameters.get("min_remaining_sec", 20.0)),
                    float(mx_p) if (mx_p is not None and float(mx_p) > 0.0) else None,
                    max(0.0, float(r.parameters.get("persist_sec", 0.0) or 0.0)),
                )

    def evaluate_pre_entry(self, window_start: int, session: SessionContext) -> Tuple[bool, str]:
        for r in self._pre_rules:
            ok, reason = _PRE_ENTRY_HANDLERS[r.rule_id](window_start, session, r.parameters)
            if not ok:
                return False, reason
        return True, ""

    def evaluate_tick(
        self,
        snapshot: FeatureSnapshot,
        pred: ModelPrediction,
        session: SessionContext,
    ) -> TickEvalDecision:
        ctx: Dict[str, Any] = {
            "order_type": "taker",
            "limit_price": pred.ask_price,
            "retry_cooldown_sec": 1.0,
            "base_min_edge": self.config.effective_min_edge,
            "min_edge": self.config.effective_min_edge,
            "base_z_min": self.config.effective_z_min,
            "z_min": self.config.effective_z_min,
            "price_min": self.config.effective_price_min,
            "price_max": self.config.effective_price_max,
        }
        blocked: List[str] = []
        for r in self._tick_rules:
            fn = _TICK_HANDLERS[r.rule_id]
            if not fn(snapshot, pred, session, r.parameters, ctx):
                blocked.append(r.rule_id)

        # Ensure model time-window & dynamically raised thresholds also gate candidate
        if not (self.config.effective_entry_start_sec <= snapshot.elapsed_sec <= self.config.effective_entry_end_sec):
            blocked.append("MODEL_TIME_WINDOW")
        if pred.net_edge < ctx["min_edge"]:
            blocked.append("MODEL_MIN_EDGE")
        if pred.z_score < ctx["z_min"]:
            blocked.append("MODEL_Z_MIN")
        if ctx["order_type"] == "taker":
            if not (math.isfinite(pred.ask_price) and ctx["price_min"] <= pred.ask_price <= ctx["price_max"]):
                blocked.append("MODEL_PRICE_BAND")

        return TickEvalDecision(
            passed=(len(blocked) == 0),
            order_type=str(ctx["order_type"]),
            limit_price=float(ctx["limit_price"]),
            retry_cooldown_sec=float(ctx["retry_cooldown_sec"]),
            effective_min_edge=float(ctx["min_edge"]),
            effective_z_min=float(ctx["z_min"]),
            effective_price_min=float(ctx["price_min"]),
            effective_price_max=float(ctx["price_max"]),
            blocked_by=tuple(blocked),
        )
