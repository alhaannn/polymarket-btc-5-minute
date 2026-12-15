"""
Expanded Compounding Registry (C01-C10) for Phase 1 Quantitative Research Universe.

Preserves all 5 existing compounding strategies (C01-C05, legacy aliases C1_Flat1..C5_VolAdapt)
and introduces 5 complementary strategies (C06-C10), including explicit dual-strategy
NON-MULTIPLICATIVE composition semantics (base_sizer + risk_overlay).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class CompoundingSpec:
    compounding_id: str
    short_code: str
    legacy_id: Optional[str]
    name: str
    is_existing: bool
    role: str  # "base_sizer" | "base_sizer_with_ratchet" | "risk_overlay"
    math_formula: str
    capital_requirements: str
    exposure_growth: str
    drawdown_amplification: str
    losing_streak_sensitivity: str
    recovery_requirements: str
    risk_of_ruin: str
    min_trade_size_usd: float
    execution_feasibility: str
    compatible_partner_roles: Tuple[str, ...]
    parameters: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CompoundingState:
    equity_usd: float
    peak_equity_usd: float
    active_equity_usd: Optional[float] = None
    vault_equity_usd: float = 0.0
    ema_equity_usd: Optional[float] = None
    net_profit_usd: float = 0.0
    day_loss_usd: float = 0.0
    model_prob: float = 0.90
    entry_price: float = 0.90
    fee_rate: float = 0.005
    vol_ratio: float = 1.0  # current_vol / baseline_vol
    top2_ask_liquidity_usd: float = 100.0
    er_120s: float = 0.50


_COMPOUNDING_LIST: List[CompoundingSpec] = [
    # --- EXISTING 5 COMPOUNDING STRATEGIES (C01-C05) ---
    CompoundingSpec(
        compounding_id="C01_Flat1",
        short_code="C01",
        legacy_id="C1_Flat1",
        name="Flat $1.00 Baseline Sizing",
        is_existing=True,
        role="base_sizer",
        math_formula="stake = $1.00 constant per eligible window (if equity >= $1.00).",
        capital_requirements="Minimum $10.00 recommended (>=10 units); functional from $1.00.",
        exposure_growth="Zero compounding (linear arithmetic growth).",
        drawdown_amplification="None (1.0x fixed variance).",
        losing_streak_sensitivity="Lowest; 3 consecutive losses cost exactly -$3.00 regardless of prior profit.",
        recovery_requirements="Symmetric linear recovery: N losses require ceil(N / roi_win) wins at $1.",
        risk_of_ruin="Lowest (<0.1% at $20 initial capital and >90% win rate).",
        min_trade_size_usd=1.00,
        execution_feasibility="100% Polymarket CLOB compatible ($1.00 minimum order).",
        compatible_partner_roles=(),  # At $1 floor, risk overlays cannot downscale without blocking trade
        parameters={"fixed_stake_usd": 1.00},
    ),
    CompoundingSpec(
        compounding_id="C02_Smooth10",
        short_code="C02",
        legacy_id="C2_Smooth10",
        name="Smoothed 10% Fractional Equity",
        is_existing=True,
        role="base_sizer",
        math_formula="stake = clamp(0.10 * equity_usd, $1.00, $25.00).",
        capital_requirements="$10.00-$20.00 minimum so 10% scale activates smoothly above $10 equity.",
        exposure_growth="Linearly proportional 10% of equity up to $250 equity ($25 cap).",
        drawdown_amplification="Mild geometric dampening on drawdowns; symmetric beta=0.10 variance growth.",
        losing_streak_sensitivity="Moderate: 2 losses reduce equity ~19% from local peak before size shrinks.",
        recovery_requirements="Slight negative compounding drag (-0.9% on $10 after 1W/1L if full exposure).",
        risk_of_ruin="Very low above $15; converges smoothly to $1.00 floor below $10.",
        min_trade_size_usd=1.00,
        execution_feasibility="High up to ~$25 stake; above $15 benefits from depth cap guard.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"fraction": 0.10, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C03_EdgeKelly",
        short_code="C03",
        legacy_id="C3_EdgeKelly",
        name="Fee-Adjusted Quarter-Kelly Binary Sizer",
        is_existing=True,
        role="base_sizer",
        math_formula=(
            "c_eff = entry_price * (1 + fee_rate); b = (1 - c_eff) / c_eff; "
            "f* = max(0, (p*(b+1) - 1) / b); stake = clamp(min(0.25*f*, 0.15) * equity, $1.00, $25.00)."
        ),
        capital_requirements="$15.00+ recommended so edge discrimination distinguishes tiers above $1.00.",
        exposure_growth="Aggressive on high model edge (>5%), conservative on thin edge (2.5%).",
        drawdown_amplification="Elevated if model overestimates win probability (positive Platt miscalibration).",
        losing_streak_sensitivity="High if streak clusters around miscalibrated high-edge bets.",
        recovery_requirements="Fastest mathematical recovery when probability calibration is accurate.",
        risk_of_ruin="Moderate without overlay due to miscalibration tail; strictly improved by C08/C10.",
        min_trade_size_usd=1.00,
        execution_feasibility="Requires reliable probability calibration and L2 depth check on high stakes.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"kelly_fraction": 0.25, "max_bankroll_pct": 0.15, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C04_Vault",
        short_code="C04",
        legacy_id="C4_Vault",
        name="Active/Vault Profit-Ratchet Split (10% + $5 Sweep)",
        is_existing=True,
        role="base_sizer_with_ratchet",
        math_formula=(
            "Active capital feeds stake = clamp(0.10 * active_equity, $1.00, $25.00); "
            "each +$5.00 net profit milestone locks $2.50 into isolated Vault reserve."
        ),
        capital_requirements="$20.00 initial optimal ($10.00 minimum active buffer).",
        exposure_growth="Sub-exponential dampened growth preserving permanent profit ratchet.",
        drawdown_amplification="Strongly bounded: worst-case blowup touches only active bucket, sparing Vault.",
        losing_streak_sensitivity="Low-Moderate: active pool absorbs streak while locked Vault remains untouched.",
        recovery_requirements="Never loses swept milestone profits; active replenishment only if needed.",
        risk_of_ruin="Ultra-low; capital preservation champion across Stage-4 historical evaluation.",
        min_trade_size_usd=1.00,
        execution_feasibility="Deployed in production CFG_0934 via CapitalManager SQLite ledger.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"active_fraction": 0.10, "milestone_usd": 5.00, "vault_sweep_ratio": 0.50, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C05_VolAdapt",
        short_code="C05",
        legacy_id="C5_VolAdapt",
        name="Volatility-Adaptive Inverse-Ratio Equity Sizer",
        is_existing=True,
        role="base_sizer",
        math_formula="scale = clamp(1.0 / max(vol_ratio, 0.50), 0.50, 1.50); stake = clamp(0.10 * equity * scale, $1.00, $25.00).",
        capital_requirements="$15.00-$20.00 initial capital.",
        exposure_growth="Expands modestly (up to 15% equity) in calm regimes, halves (5% equity) in vol spikes.",
        drawdown_amplification="Inverse-vol scaling mitigates high-volatility drawdown clustering.",
        losing_streak_sensitivity="Low in explosive turbulence; slightly higher exposure during sleepy calm streaks.",
        recovery_requirements="Clean recovery when calm trend resumes; slower recovery if high-vol persists.",
        risk_of_ruin="Low when EWMA vol reacts promptly.",
        min_trade_size_usd=1.00,
        execution_feasibility="Fully live in CFG_0935.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"base_fraction": 0.10, "min_scale": 0.50, "max_scale": 1.50, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),

    # --- NEW 5 COMPOUNDING STRATEGIES (C06-C10) ---
    CompoundingSpec(
        compounding_id="C06_CPPDDThrottled",
        short_code="C06",
        legacy_id=None,
        name="Drawdown-Throttled CPPI Cushion Sizer",
        is_existing=False,
        role="base_sizer",
        math_formula=(
            "floor = 0.75 * peak_equity; cushion = max(0.0, equity - floor); "
            "raw = 0.35 * cushion; stake = clamp(raw, $1.00, $25.00) if equity >= floor + 1.0 else $0.0 (or $1.00 recovery)."
        ),
        capital_requirements="$15.00-$20.00 optimal so 25% peak cushion provides active sizing headroom.",
        exposure_growth="Starts near 8.75% at peak (`0.35 * 0.25 * E`) and automatically shrinks toward zero as drawdown nears -25%.",
        drawdown_amplification="Convex self-braking drawdown curve protecting 75% high-water floor.",
        losing_streak_sensitivity="Very Low: cuts bet size exponentially into losing runs instead of flat/linear degradation.",
        recovery_requirements="Needs small recovery buffer if cushioned down near floor (avoids total zero lock via $1 micro-recovery option).",
        risk_of_ruin="Near-zero theoretical ruin relative to soft 75% floor.",
        min_trade_size_usd=1.00,
        execution_feasibility="100% executable; smooth clamp to exchange $1.00 floor.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"floor_peak_ratio": 0.75, "cppi_multiplier": 0.35, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C07_InverseRiskBudget",
        short_code="C07",
        legacy_id=None,
        name="Loss-Probability Parity Sizer",
        is_existing=False,
        role="base_sizer",
        math_formula=(
            "loss_prob = max(0.04, 1.0 - model_prob); "
            "expected_loss_norm = 0.01 * equity / loss_prob; stake = clamp(expected_loss_norm, $1.00, min(0.15*equity, $25.00))."
        ),
        capital_requirements="$15.00-$20.00 initial capital.",
        exposure_growth="Allocates larger fraction to 95%+ certainty locks (~15% equity) and shrinks to ~6.7% at 85% probability.",
        drawdown_amplification="Equalizes expected loss per trade (`E[loss] ~= 1% equity`) across heterogeneous price bands.",
        losing_streak_sensitivity="Low-Moderate: rare 96c upset hurts slightly more in dollar terms, offset by lower prior hit freq.",
        recovery_requirements="Balanced recovery across both 0.86 and 0.94 buckets.",
        risk_of_ruin="Low under calibrated probability estimates.",
        min_trade_size_usd=1.00,
        execution_feasibility="Needs liquidity depth check R47/R41 when sizing near 15% on high-confidence 0.94 books.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"target_expected_loss_pct": 0.01, "max_bankroll_pct": 0.15, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C08_EquityEMAOverlay",
        short_code="C08",
        legacy_id=None,
        name="Equity-Curve 20-Trade EMA Risk Overlay",
        is_existing=False,
        role="risk_overlay",
        math_formula=(
            "gain_mult = 1.0 if equity >= ema_equity else clamp(0.50 + 0.50 * (equity / max(ema_equity, 1e-6) - 0.85) / 0.15, 0.50, 1.00); "
            "stake_final = max($1.00, round(base_stake * gain_mult, 2))."
        ),
        capital_requirements="Requires non-flat base sizer (>= $2 base stake before scaling becomes visible above $1 floor).",
        exposure_growth="Strictly non-expansive (`gain_mult <= 1.00`); NEVER amplifies base sizer.",
        drawdown_amplification="Actively suppresses drawdown prolongation when trading performance falls below 20-trade trend.",
        losing_streak_sensitivity="Cuts size up to 50% during equity-curve cold streaks.",
        recovery_requirements="Gradually restores 1.0x base allocation as equity crosses back above EMA_20.",
        risk_of_ruin="Strictly reduces ruin risk relative to standalone base_sizer.",
        min_trade_size_usd=1.00,
        execution_feasibility="Pure scalar overlay multiplier in [0.50, 1.00]; zero extra market data needed.",
        compatible_partner_roles=("base_sizer", "base_sizer_with_ratchet"),
        parameters={"ema_trades": 20, "min_multiplier": 0.50, "max_multiplier": 1.00},
    ),
    CompoundingSpec(
        compounding_id="C09_FixedRatioDelta",
        short_code="C09",
        legacy_id=None,
        name="Ryan Jones Fixed-Ratio Delta-Step Sizer",
        is_existing=False,
        role="base_sizer",
        math_formula=(
            "level = floor((1.0 + sqrt(1.0 + 8.0 * max(0.0, net_profit) / delta_usd)) / 2.0); "
            "stake = clamp(level * unit_usd, $1.00, $25.00), unit=$1.00, delta=$4.00."
        ),
        capital_requirements="$10.00-$20.00 ideal starting seed (`unit=$1, delta=$4` grows $1->$2 at +$4 net, $2->$3 at +$12 net).",
        exposure_growth="Deliberately sub-linear sqrt-profit step function preventing rapid geometric leverage spikes.",
        drawdown_amplification="Extremely controlled; drops step size immediately when cumulative profit retraces step boundary.",
        losing_streak_sensitivity="Very Low during early growth (high stability on $10-$50 small accounts).",
        recovery_requirements="Does not increase risk on drawdown; steady incremental step restoration.",
        risk_of_ruin="Very Low due to quadratic cumulative-profit hurdle per added $1 unit.",
        min_trade_size_usd=1.00,
        execution_feasibility="Clean integer/dollar unit sizing natively matching $1 Polymarket granularity.",
        compatible_partner_roles=("risk_overlay",),
        parameters={"unit_usd": 1.00, "delta_usd": 4.00, "min_stake_usd": 1.00, "max_stake_usd": 25.00},
    ),
    CompoundingSpec(
        compounding_id="C10_DailyRiskCapOverlay",
        short_code="C10",
        legacy_id=None,
        name="Intraday Loss-Budget & Reserve Cap Overlay",
        is_existing=False,
        role="risk_overlay",
        math_formula=(
            "daily_budget = max($2.00, 0.12 * peak_day_start_equity); "
            "rem_budget = max(0.0, daily_budget - day_loss_usd); "
            "stake_final = 0.0 if rem_budget < $1.00 else clamp(min(base_stake, rem_budget), $1.00, base_stake)."
        ),
        capital_requirements="$10.00-$20.00+ starting bankroll.",
        exposure_growth="Strictly upper-capped (`stake_final <= base_stake`); protects remaining daily loss budget.",
        drawdown_amplification="Hard caps maximum single-day equity loss regardless of base_sizer aggression.",
        losing_streak_sensitivity="Prevents tilted oversized martingale-like ruin within any single bad UTC day.",
        recovery_requirements="Resets cleanly at UTC midnight with intact capital.",
        risk_of_ruin="Mathematically bounds worst-case single-day destruction.",
        min_trade_size_usd=1.00,
        execution_feasibility="Pure upper-bound clamp overlay; composes cleanly without ever multiplying sizes.",
        compatible_partner_roles=("base_sizer", "base_sizer_with_ratchet"),
        parameters={"daily_loss_pct": 0.12, "min_daily_budget_usd": 2.00},
    ),
    CompoundingSpec(
        compounding_id="C11_RegimeFilteredKelly",
        short_code="C11",
        legacy_id=None,
        name="Regime-Filtered Fractional Kelly ($10 Seed / $1 Sub-$10 Floor)",
        is_existing=False,
        role="base_sizer",
        math_formula=(
            "If equity < $10.00 (and >= $1.00): stake = $1.00; else "
            "f_kelly = min(0.25 * f*, 0.15); er_scale = clip(0.35 + 0.90 * ER_120s, 0.35, 1.25); "
            "vol_scale = clip(1.0 / max(vol_ratio, 0.50), 0.50, 1.50); "
            "stake = clamp(min(0.15, f_kelly * er_scale * vol_scale) * equity, $1.00, $25.00)."
        ),
        capital_requirements="$10.00 starting bankroll with automatic $1.00 base-bet floor whenever equity dips below $10.00.",
        exposure_growth="Scales up capped quarter-Kelly in clean high-ER calm trends; contracts smoothly toward $1.00 in high-vol chop.",
        drawdown_amplification="Strongly bounded in turbulent sideways markets via dual ER + inverse-vol attenuation and sub-$10 floor.",
        losing_streak_sensitivity="Moderate: automatically drops stake to $1.00 below $10.00 and trims sizing when vol spikes or ER collapses.",
        recovery_requirements="Preserves compounding upside on high-edge calm breakouts without blowing up small accounts.",
        risk_of_ruin="Low under $10.00 seed + $1.00 floor; improves further when paired with C10/C08 risk overlays.",
        min_trade_size_usd=1.00,
        execution_feasibility="Depends only on calibrated probability, fee rate, EWMA vol_ratio, and causal ER_120s.",
        compatible_partner_roles=("risk_overlay",),
        parameters={
            "kelly_fraction": 0.25,
            "max_bankroll_pct": 0.15,
            "initial_equity_floor_usd": 10.00,
            "min_stake_usd": 1.00,
            "max_stake_usd": 25.00,
        },
    ),
]


COMPOUNDING_REGISTRY: Dict[str, CompoundingSpec] = {c.compounding_id: c for c in _COMPOUNDING_LIST}
COMPOUNDING_ALIASES: Dict[str, str] = {}
for _c in _COMPOUNDING_LIST:
    COMPOUNDING_ALIASES[_c.compounding_id] = _c.compounding_id
    COMPOUNDING_ALIASES[_c.short_code] = _c.compounding_id
    if _c.legacy_id:
        COMPOUNDING_ALIASES[_c.legacy_id] = _c.compounding_id


def get_compounding(identifier: str) -> CompoundingSpec:
    """Resolve compounding strategy by canonical ID, short code (C01..C10), or legacy ID."""
    key = COMPOUNDING_ALIASES.get(identifier)
    if key is None:
        raise KeyError(f"Unknown compounding identifier: {identifier!r}")
    return COMPOUNDING_REGISTRY[key]


def list_compounding(existing_only: Optional[bool] = None, role: Optional[str] = None) -> List[CompoundingSpec]:
    """Return compounding strategies in canonical order, optionally filtered by origin/role."""
    items = _COMPOUNDING_LIST
    if existing_only is not None:
        items = [c for c in items if c.is_existing is existing_only]
    if role is not None:
        items = [c for c in items if c.role == role]
    return list(items)


def _clamp_stake(val: float, min_usd: float = 1.00, max_usd: float = 25.00) -> float:
    return round(max(min_usd, min(max_usd, val)), 2)


def compute_base_stake(spec: CompoundingSpec, state: CompoundingState) -> float:
    """Evaluate a primary base_sizer (or base_sizer_with_ratchet) mathematically."""
    if spec.role == "risk_overlay":
        raise ValueError(f"{spec.compounding_id} is a risk_overlay and cannot size trades standalone.")

    eq = max(0.0, state.equity_usd)
    if eq < spec.min_trade_size_usd:
        return 0.0

    cid = spec.compounding_id
    if cid == "C01_Flat1":
        return 1.00

    if cid == "C02_Smooth10":
        return _clamp_stake(0.10 * eq, 1.00, 25.00)

    if cid == "C03_EdgeKelly":
        c_eff = max(0.01, min(0.99, state.entry_price * (1.0 + max(0.0, state.fee_rate))))
        b = (1.0 - c_eff) / c_eff
        p = max(0.0, min(1.0, state.model_prob))
        full_kelly = max(0.0, (p * (b + 1.0) - 1.0) / b) if b > 0 else 0.0
        frac = min(0.25 * full_kelly, 0.15)
        return _clamp_stake(frac * eq, 1.00, 25.00)

    if cid == "C04_Vault":
        active_eq = state.active_equity_usd if state.active_equity_usd is not None else max(0.0, eq - state.vault_equity_usd)
        return _clamp_stake(0.10 * active_eq, 1.00, 25.00)

    if cid == "C05_VolAdapt":
        scale = max(0.50, min(1.50, 1.0 / max(state.vol_ratio, 0.50)))
        return _clamp_stake(0.10 * eq * scale, 1.00, 25.00)

    if cid == "C06_CPPDDThrottled":
        peak = max(eq, state.peak_equity_usd)
        floor = 0.75 * peak
        cushion = max(0.0, eq - floor)
        raw = 0.35 * cushion
        return _clamp_stake(raw, 1.00, 25.00) if raw >= 0.50 else 1.00

    if cid == "C07_InverseRiskBudget":
        loss_prob = max(0.04, 1.0 - max(0.0, min(0.99, state.model_prob)))
        raw = (0.01 * eq) / loss_prob
        cap = min(25.00, max(1.00, 0.15 * eq))
        return _clamp_stake(raw, 1.00, cap)

    if cid == "C09_FixedRatioDelta":
        profit = max(0.0, state.net_profit_usd)
        delta = 4.00
        level = int(math.floor((1.0 + math.sqrt(1.0 + (8.0 * profit) / delta)) / 2.0))
        return _clamp_stake(float(level) * 1.00, 1.00, 25.00)

    if cid == "C11_RegimeFilteredKelly":
        floor_eq = float(spec.parameters.get("initial_equity_floor_usd", 10.00))
        if eq < floor_eq:
            return float(spec.min_trade_size_usd)
        c_eff = max(0.01, min(0.99, state.entry_price * (1.0 + max(0.0, state.fee_rate))))
        b = (1.0 - c_eff) / c_eff
        p = max(0.0, min(1.0, state.model_prob))
        full_kelly = max(0.0, (p * (b + 1.0) - 1.0) / b) if b > 0 else 0.0
        kelly_frac = min(0.25 * full_kelly, 0.15)
        er_val = max(0.0, min(1.0, float(state.er_120s)))
        er_scale = max(0.35, min(1.25, 0.35 + 0.90 * er_val))
        vol_scale = max(0.50, min(1.50, 1.0 / max(float(state.vol_ratio), 0.50)))
        eff_frac = min(0.15, kelly_frac * er_scale * vol_scale)
        return _clamp_stake(eff_frac * eq, 1.00, 25.00)

    raise KeyError(f"Unsupported base compounding strategy: {cid}")


def apply_risk_overlay(
    overlay: CompoundingSpec,
    base_stake: float,
    state: CompoundingState,
) -> float:
    """
    Apply a risk_overlay on top of a primary base_stake WITHOUT blind multiplication.
    Overlays are strictly non-expansive (output <= base_stake).
    """
    if overlay.role != "risk_overlay":
        raise ValueError(f"{overlay.compounding_id} is not a risk_overlay.")
    if base_stake < overlay.min_trade_size_usd:
        return 0.0

    oid = overlay.compounding_id
    if oid == "C08_EquityEMAOverlay":
        ema_eq = state.ema_equity_usd if state.ema_equity_usd is not None else state.equity_usd
        if state.equity_usd >= ema_eq or ema_eq <= 0:
            mult = 1.0
        else:
            ratio = state.equity_usd / ema_eq
            mult = max(0.50, min(1.00, 0.50 + 0.50 * (ratio - 0.85) / 0.15))
        return round(max(1.00, min(base_stake, base_stake * mult)), 2)

    if oid == "C10_DailyRiskCapOverlay":
        daily_budget = max(2.00, 0.12 * max(state.equity_usd, state.peak_equity_usd))
        rem_budget = max(0.0, daily_budget - max(0.0, state.day_loss_usd))
        if rem_budget < overlay.min_trade_size_usd:
            return 0.0
        return round(max(1.00, min(base_stake, rem_budget)), 2)

    raise KeyError(f"Unsupported overlay strategy: {oid}")


def compose_compounding_stake(
    compounding_ids: Tuple[str, ...] | List[str],
    state: CompoundingState,
) -> float:
    """
    Compute position size for 1 base_sizer or (1 base_sizer + 1 risk_overlay).
    Strictly rejects dual primary base_sizers or >2 compounding mechanisms.
    """
    if not compounding_ids or len(compounding_ids) > 2:
        raise ValueError("Configuration must specify exactly 1 or 2 compounding strategies.")
    specs = [get_compounding(cid) for cid in compounding_ids]
    bases = [s for s in specs if s.role != "risk_overlay"]
    overlays = [s for s in specs if s.role == "risk_overlay"]

    if len(bases) != 1:
        raise ValueError(
            f"Expected exactly 1 primary base_sizer, got {[s.compounding_id for s in bases]}."
        )
    if len(overlays) > 1:
        raise ValueError(
            f"Expected at most 1 risk_overlay, got {[s.compounding_id for s in overlays]}."
        )

    stake = compute_base_stake(bases[0], state)
    if overlays:
        stake = apply_risk_overlay(overlays[0], stake, state)
    return stake
