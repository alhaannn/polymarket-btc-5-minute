"""
Expanded Model Registry (M01-M30) for Phase 1 Quantitative Research Universe.

Preserves all 15 existing models (M01-M15, legacy aliases M1_B0..M15_EarlyExit)
and introduces 15 complementary statistical, volatility, microstructure,
state-space, machine-learning, and regime-adaptive models (M16-M30).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    short_code: str
    legacy_id: Optional[str]
    name: str
    is_existing: bool
    family: str
    # Core execution / entry band fields aligned with StrategyConfig
    entry_start_sec: float
    entry_end_sec: float
    price_min: float
    price_max: float
    min_edge: float
    z_min: float
    prefer_binance_spot: bool = False
    platt_a: float = 0.8727
    platt_b: float = 0.0
    walk_forward_platt: bool = False
    early_exit: bool = False
    exit_prob_threshold: float = 0.0
    # Research documentation fields
    math_foundation: str = ""
    prediction_mechanism: str = ""
    required_inputs: Tuple[str, ...] = ()
    assumptions: str = ""
    strengths: str = ""
    weaknesses: str = ""
    computational_cost: str = "O(1) per tick"
    research_justification: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    active_for_search: bool = True


def _baseline_brownian(
    model_id: str,
    short_code: str,
    legacy_id: str,
    name: str,
    entry_start_sec: float,
    entry_end_sec: float,
    price_min: float,
    price_max: float,
    min_edge: float,
    z_min: float,
    prefer_binance_spot: bool = False,
    walk_forward_platt: bool = False,
    early_exit: bool = False,
    exit_prob_threshold: float = 0.0,
    research_justification: str = "",
) -> ModelSpec:
    spot_source = "Binance BTCUSDT Spot (low-latency proxy)" if prefer_binance_spot else "Chainlink BTC/USD Spot"
    platt_desc = "expanding walk-forward Platt (a_t, b_t)" if walk_forward_platt else "fixed Platt (a=0.8727, b=0.0)"
    exit_note = (
        f" + early exit stop when P_model < {exit_prob_threshold:.2f}"
        if early_exit
        else ""
    )
    return ModelSpec(
        model_id=model_id,
        short_code=short_code,
        legacy_id=legacy_id,
        name=name,
        is_existing=True,
        family="Brownian-TWAP-Platt",
        entry_start_sec=entry_start_sec,
        entry_end_sec=entry_end_sec,
        price_min=price_min,
        price_max=price_max,
        min_edge=min_edge,
        z_min=z_min,
        prefer_binance_spot=prefer_binance_spot,
        platt_a=0.8727,
        platt_b=0.0,
        walk_forward_platt=walk_forward_platt,
        early_exit=early_exit,
        exit_prob_threshold=exit_prob_threshold,
        math_foundation=(
            "60s-TWAP Brownian Bridge: z = ln(S_t / K) / (1.15 * sigma_ewma * sqrt(tau_eff)), "
            "p_raw = Phi(z), calibrated via p_cal = sigmoid(a * logit(p_raw) + b)."
        ),
        prediction_mechanism=(
            f"Evaluates {spot_source} distance above/below K inside [{entry_start_sec:.0f}s, {entry_end_sec:.0f}s], "
            f"ask in [{price_min:.2f}, {price_max:.2f}], net edge >= {min_edge:.3f}, z >= {z_min:.2f}, {platt_desc}{exit_note}."
        ),
        required_inputs=(
            "chainlink_spot",
            "chainlink_twap_60s",
            "binance_spot" if prefer_binance_spot else "chainlink_spot",
            "ewma_vol_30s",
            "clob_best_ask",
            "window_strike_K",
            "elapsed_sec",
        ),
        assumptions="Log-normal continuous diffusion with 1.15 fat-tail inflation and symmetric TWAP variance.",
        strengths="Analytically tractable O(1), fast online evaluation, battle-tested baseline calibration.",
        weaknesses="Assumes Gaussian tails and stationary drift; ignores orderbook skew and jump clustering.",
        computational_cost="O(1) per tick",
        research_justification=research_justification,
        parameters={
            "fat_tail_multiplier": 1.15,
            "twap_horizon_sec": 60.0,
            "platt_a": 0.8727,
            "platt_b": 0.0,
            "walk_forward_platt": walk_forward_platt,
        },
    )


_MODELS_LIST: List[ModelSpec] = [
    # --- EXISTING 15 MODELS (M01-M15) ---
    _baseline_brownian(
        "M01_B0", "M01", "M1_B0", "Baseline Brownian B0",
        220.0, 285.0, 0.85, 0.96, 0.025, 1.2,
        research_justification="Legacy Day-1 baseline benchmark configuration (220-285s, ask 0.85-0.96, edge 2.5%, z>=1.2).",
    ),
    _baseline_brownian(
        "M02_B9", "M02", "M2_B9", "Tighter Edge & Z Brownian B9",
        220.0, 285.0, 0.85, 0.95, 0.030, 1.5,
        research_justification="Conservative precision variant raising z_min=1.5, min_edge=3.0%, and tightening ask cap to 0.95.",
    ),
    _baseline_brownian(
        "M03_B11", "M03", "M3_B11", "High-Edge Brownian B11",
        220.0, 285.0, 0.85, 0.96, 0.040, 1.5,
        research_justification="High-margin selectivity baseline requiring 4.0% fee-adjusted edge.",
    ),
    _baseline_brownian(
        "M04_Wide180", "M04", "M4_Wide180", "Wide Early Entry 180s",
        180.0, 285.0, 0.82, 0.96, 0.020, 1.1,
        research_justification="High-frequency early-window expansion (180-285s, floor 0.82) testing sample-volume vs reversal risk.",
    ),
    _baseline_brownian(
        "M05_180_245", "M05", "M5_180_245", "Mid-Window Exclusive 180-245s",
        180.0, 245.0, 0.85, 0.96, 0.025, 1.2,
        research_justification="Isolates early-to-mid session alpha prior to final-minute TWAP lock-in.",
    ),
    _baseline_brownian(
        "M06_200_255", "M06", "M6_200_255", "Mid-Late Window 200-255s",
        200.0, 255.0, 0.85, 0.96, 0.025, 1.2,
        research_justification="Bridges pre-TWAP and early-TWAP regime avoiding tail illiquidity after 255s.",
    ),
    _baseline_brownian(
        "M07_E35_Z13", "M07", "M7_E35_Z13", "Balanced Edge 3.5% Z1.3",
        220.0, 285.0, 0.85, 0.96, 0.035, 1.3,
        research_justification="Intermediate grid point balancing trade frequency and post-fee margin.",
    ),
    _baseline_brownian(
        "M08_087_095", "M08", "M8_087_095", "Tight Price Band 0.87-0.95",
        220.0, 285.0, 0.87, 0.95, 0.025, 1.3,
        research_justification="Core favorite zone restricting extreme long-odds (<0.87) and negative-asymmetry (>0.95) fills.",
    ),
    _baseline_brownian(
        "M09_088_094", "M09", "M9_088_094", "Ultra-Tight Band 0.88-0.94",
        220.0, 285.0, 0.88, 0.94, 0.025, 1.3,
        research_justification="Narrowest institutional price corridor eliminating tail exposure above 0.94 and below 0.88.",
    ),
    _baseline_brownian(
        "M10_Z16", "M10", "M10_Z16", "High-Conviction Z1.6",
        220.0, 285.0, 0.85, 0.95, 0.030, 1.6,
        research_justification="High signal-to-noise distance cutoff testing high-z win rate vs adverse selection.",
    ),
    _baseline_brownian(
        "M11_E45_Z11", "M11", "M11_E45_Z11", "Wide-Edge Low-Z 4.5%",
        220.0, 285.0, 0.85, 0.96, 0.045, 1.1,
        research_justification="Tests pure market-mispricing edge (4.5%) even at moderate Brownian z-scores.",
    ),
    _baseline_brownian(
        "M12_240_280", "M12", "M12_240_280", "Late-Window Sniper 240-280s",
        240.0, 280.0, 0.88, 0.96, 0.030, 1.5,
        research_justification="Enters strictly during final 60s TWAP aggregation window where spot variance decays fastest.",
    ),
    _baseline_brownian(
        "M13_BnLead", "M13", "M13_BnLead", "Binance Spot Lead Model",
        220.0, 285.0, 0.85, 0.96, 0.025, 1.2,
        prefer_binance_spot=True,
        research_justification="Stage-4 historical baseline winner replacing stale Chainlink spot with low-latency Binance spot.",
    ),
    _baseline_brownian(
        "M14_PlattWF", "M14", "M14_PlattWF", "Walk-Forward Platt Recalibrated",
        220.0, 285.0, 0.85, 0.96, 0.025, 1.2,
        walk_forward_platt=True,
        research_justification="Replaces static (a=0.8727, b=0.0) calibration with causal expanding walk-forward MLE fit.",
    ),
    _baseline_brownian(
        "M15_EarlyExit", "M15", "M15_EarlyExit", "Brownian + Early-Exit Defense",
        220.0, 285.0, 0.85, 0.96, 0.025, 1.2,
        early_exit=True,
        exit_prob_threshold=0.35,
        research_justification="Baseline model augmented with active cut-loss exit if calibrated posterior falls below 0.35.",
    ),

    # --- NEW 15 MODELS (M16-M30) ---
    ModelSpec(
        model_id="M16_StudentT",
        short_code="M16",
        legacy_id=None,
        name="Student-t Heavy-Tail Survival Model",
        is_existing=False,
        family="Heavy-Tail",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.25,
        math_foundation=(
            "Standardized Student-t survival with nu=5 deg freedom: "
            "z_t = sqrt(nu/(nu-2)) * ln(S_t/K) / (sigma_ewma * sqrt(tau_eff)), "
            "p = sigmoid(a * logit(F_nu(z_t)) + b)."
        ),
        prediction_mechanism="Replaces thin Gaussian tails with heavier Student-t tails so moderate distance shocks don't overstate 95%+ certainty.",
        required_inputs=("chainlink_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Symmetric leptokurtic crypto tick returns with finite variance (nu > 2).",
        strengths="Reduces false confidence near 0.90-0.96 during crypto fat-tail spikes without blanket ad-hoc penalty.",
        weaknesses="Slightly lower fill count in ultra-calm trending sessions if nu is set too low.",
        computational_cost="O(1) per tick",
        research_justification="Addresses Gaussian Brownian overconfidence observed in Day-4/Day-5 reversal losses.",
        parameters={"nu": 5.0, "platt_a": 0.92, "platt_b": 0.0},
    ),
    ModelSpec(
        model_id="M17_ParkinsonRange",
        short_code="M17",
        legacy_id=None,
        name="Parkinson Range-Estimator Volatility Model",
        is_existing=False,
        family="Range-Volatility",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.25,
        prefer_binance_spot=True,
        math_foundation=(
            "5-second bar Parkinson range variance over trailing W=24 bars (120s): "
            "sigma_P^2 = (1 / (4 * W * ln(2))) * sum(ln(H_i / L_i)^2) / 5s."
        ),
        prediction_mechanism="Drives Brownian/TWAP probability using range-based sigma_P rather than tick-bounce-sensitive tick EWMA.",
        required_inputs=("binance_spot", "binance_5s_high", "binance_5s_low", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Continuous diffusion within each 5s high-low bucket without severe unobserved gaps.",
        strengths="Up to 5x lower estimator variance than close-to-close EWMA and immune to bid-ask bounce noise.",
        weaknesses="Downward biased during sparse tick intervals when true H=L on illiquid seconds.",
        computational_cost="O(W) O(1) incremental ring buffer",
        research_justification="Provides cleaner volatility denominator for z-score stability across quiet and volatile regimes.",
        parameters={"bar_sec": 5.0, "lookback_bars": 24, "blend_ewma_weight": 0.25},
    ),
    ModelSpec(
        model_id="M18_OUMeanRev",
        short_code="M18",
        legacy_id=None,
        name="Ornstein-Uhlenbeck Mean-Reversion Bridge",
        is_existing=False,
        family="Mean-Reversion",
        entry_start_sec=210.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.95,
        min_edge=0.028,
        z_min=1.25,
        prefer_binance_spot=True,
        math_foundation=(
            "OU terminal distribution relative to 180s VWAP equilibrium X_eq: "
            "E[X_T] = X_eq + (X_t - X_eq)*exp(-theta*tau_eff), "
            "Var[X_T] = (sigma^2 / (2*theta)) * (1 - exp(-2*theta*tau_eff))."
        ),
        prediction_mechanism="Shrinks extreme transient deviations toward local equilibrium when short-horizon autocorrelation is negative.",
        required_inputs=("binance_spot", "binance_vwap_180s", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Stationary mean-reverting deviation around local fair value in sideways/choppy regimes.",
        strengths="Naturally discounts unsustainable spikes right before entry, curbing late-window mean-reversion losses.",
        weaknesses="Under-estimates continuation probability during strong macro breakout trends.",
        computational_cost="O(1) rolling AR(1)/OU estimation",
        research_justification="Direct probabilistic counterpart to random-walk Brownian assumption for choppy rangebound hours.",
        parameters={"theta_default": 0.008, "eq_window_sec": 180.0, "max_theta": 0.03},
    ),
    ModelSpec(
        model_id="M19_MomentumDrift",
        short_code="M19",
        legacy_id=None,
        name="Drift-Adjusted EWMA Momentum Model",
        is_existing=False,
        family="Momentum-Drift",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "Damped drift numerator: z = (ln(S_t/K) + rho * mu_hat_15s * tau_eff) / (1.15 * sigma * sqrt(tau_eff)), "
            "|mu_hat * tau_eff| clipped to <= 0.6 * sigma * sqrt(tau_eff)."
        ),
        prediction_mechanism="Incorporates directional BTC momentum when drift is persistent while strictly bounding drift contribution against blowups.",
        required_inputs=("binance_spot", "binance_ewma_drift_15s", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Short-term directional autocorrelation persists with damping factor rho=0.25 over final minute.",
        strengths="Captures trending breakouts earlier and stays out when underlying spot drifts sharply against position.",
        weaknesses="Degrades in mean-reverting chop unless paired with a chop/efficiency rule.",
        computational_cost="O(1) per tick",
        research_justification="Explicitly models non-zero local drift missing from zero-drift martingales.",
        parameters={"drift_damping_rho": 0.25, "drift_halflife_sec": 15.0, "drift_cap_z": 0.60},
    ),
    ModelSpec(
        model_id="M20_OrderbookMicroprice",
        short_code="M20",
        legacy_id=None,
        name="CLOB Microprice & Skew Imbalance Fair Value",
        is_existing=False,
        family="Microstructure",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.022,
        z_min=1.15,
        prefer_binance_spot=True,
        math_foundation=(
            "Microprice M = (Q_ask * P_bid + Q_bid * P_ask) / (Q_bid + Q_ask); "
            "p_fair = w_spot * p_brownian + (1 - w_spot) * clamp(M_norm, 0.01, 0.99), w_spot=0.70."
        ),
        prediction_mechanism="Fuses external BTC Brownian fair value with Polymarket L1 orderbook pressure skew across Up/Down books.",
        required_inputs=("binance_spot", "ewma_vol_30s", "clob_up_l1", "clob_down_l1", "window_strike_K", "elapsed_sec"),
        assumptions="Polymarket informed market makers embed private flow signals in bid/ask queue sizes.",
        strengths="Avoids trading against stacked informed CLOB liquidity and captures lagged book updates.",
        weaknesses="Vulnerable to spoofed top-of-book depth if not paired with depth/spread stability rules.",
        computational_cost="O(1) per tick",
        research_justification="First model directly incorporating Polymarket orderbook microstructure alongside BTC spot.",
        parameters={"spot_blend_weight": 0.70, "depth_levels": 3},
    ),
    ModelSpec(
        model_id="M21_OnlineLogistic",
        short_code="M21",
        legacy_id=None,
        name="Online L2-Regularized Logistic Classifier",
        is_existing=False,
        family="Online-ML",
        entry_start_sec=210.0,
        entry_end_sec=285.0,
        price_min=0.84,
        price_max=0.96,
        min_edge=0.028,
        z_min=1.0,
        prefer_binance_spot=True,
        math_foundation=(
            "P(Y=1|x_t) = sigmoid(w^T x_t), trained online post-settlement via FTRL/SGD on log-loss + 0.5*lambda*||w||^2; "
            "x_t = [1, z_bn, z_twap, basis_z, ofi_15s, log_tau, vol_ratio]."
        ),
        prediction_mechanism="Learns multi-feature linear log-odds weights causally from settled historical windows with zero look-ahead.",
        required_inputs=("binance_spot", "chainlink_twap_60s", "binance_ofi_15s", "ewma_vol_30s", "ewma_vol_180s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Conditional log-odds are approximately linear in standardized distance, lead, flow, and time-decay features.",
        strengths="Jointly calibrates multi-feature interactions and naturally downweights weak signals via L2 shrinkage.",
        weaknesses="Cold-start uncertainty during the initial 50 settled training windows before prior settles.",
        computational_cost="O(d) with d=7 features (<5 microseconds)",
        research_justification="Supervised discriminative ML baseline benchmarking against parametric Brownian assumptions.",
        parameters={"l2_lambda": 1.0, "learning_rate": 0.03, "warmup_windows": 50},
    ),
    ModelSpec(
        model_id="M22_BetaBinomial",
        short_code="M22",
        legacy_id=None,
        name="Bayesian Beta-Binomial Empirical Calibration",
        is_existing=False,
        family="Bayesian",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "Grid cell (|z|-bin, tau-bin) conjugate update: alpha_post = kappa*p_prior + W_cell, "
            "beta_post = kappa*(1-p_prior) + L_cell; conservative lower bound p_est = E[p] - 0.5*Std[p]."
        ),
        prediction_mechanism="Shrunk empirical probability backed by Brownian prior and penalized by posterior credible uncertainty.",
        required_inputs=("binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec", "cell_history_counts"),
        assumptions="Conditional exchangeability within discrete (|z|, tau) state cells across market days.",
        strengths="Non-parametric adaptation to true empirical calibration curves with principled small-sample shrinkage.",
        weaknesses="Coarse discretization loses fine within-bin continuity compared to smooth logistic models.",
        computational_cost="O(1) hash-table cell lookup",
        research_justification="Provides uncertainty-penalized Bayesian empirical calibration resilient to small sample bias.",
        parameters={"prior_strength_kappa": 25.0, "uncertainty_penalty_z": 0.50, "z_bins": 8, "tau_bins": 4},
    ),
    ModelSpec(
        model_id="M23_KalmanBasisLead",
        short_code="M23",
        legacy_id=None,
        name="Kalman-Filtered Cross-Venue Basis Model",
        is_existing=False,
        family="State-Space",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "2-state Kalman filter tracking true Chainlink-aligned price x_t = S_cl_latent and dynamic basis b_t: "
            "obs_cl = x_t + eps_cl, obs_bn = x_t + b_t + eps_bn; uses filtered x_t|t for Chainlink settlement expectation."
        ),
        prediction_mechanism="Tracks exact time-varying Binance-vs-Chainlink premium/discount so stale Chainlink jumps don't create false lead bias.",
        required_inputs=("chainlink_spot", "binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Cross-venue basis evolves as a slow random walk with known observation noise variances.",
        strengths="Fixes persistent structural basis shifts (e.g. USDT depeg/premium) that bias raw M13_BnLead.",
        weaknesses="Kalman gain tuning sensitivity during sudden exchange outage or feed gap events.",
        computational_cost="O(1) 2x2 matrix Kalman step",
        research_justification="Direct architectural upgrade to M13_BnLead removing unadjusted cross-exchange basis error.",
        parameters={"q_price": 1.0, "q_basis": 0.05, "r_chainlink": 2.5, "r_binance": 0.4},
    ),
    ModelSpec(
        model_id="M24_HawkesOrderflow",
        short_code="M24",
        legacy_id=None,
        name="Hawkes Self-Exciting Trade Flow Model",
        is_existing=False,
        family="Orderflow-PointProcess",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.15,
        prefer_binance_spot=True,
        math_foundation=(
            "Hawkes intensity difference I_t = lambda_buy(t) - lambda_sell(t) decaying at beta=0.35/s; "
            "drift shift delta_z = c_hawkes * tanh(I_t / I_scale) added cleanly to baseline log-odds."
        ),
        prediction_mechanism="Detects clustered institutional buy/sell sweeps on Binance 100ms buckets to boost aligned continuation odds.",
        required_inputs=("binance_spot", "binance_buy_qty", "binance_sell_qty", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Aggressive market-order clustering temporarily biases short-horizon orderbook impact.",
        strengths="Captures sweep acceleration missed by slower price-only models.",
        weaknesses="Late-stage climax sweeps can signal exhaustion right before reversal unless clipped.",
        computational_cost="O(1) exponential decay update per 100ms tick",
        research_justification="Exploits recorded buy_qty/sell_qty flow fields inside binance.jsonl for sub-second alpha.",
        parameters={"decay_beta": 0.35, "c_hawkes": 0.25, "i_scale_btc": 8.0},
    ),
    ModelSpec(
        model_id="M25_RegimeMixture",
        short_code="M25",
        legacy_id=None,
        name="Dual-Regime Mixture-of-Experts Model",
        is_existing=False,
        family="Regime-Mixture",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "Gating weight w_hi = sigmoid(3.0 * (vol_short / vol_long - 1.35)); "
            "p_mix = (1 - w_hi) * p_brownian_calm + w_hi * p_studentT_stressed."
        ),
        prediction_mechanism="Continuously interpolates between calm Brownian pricing and heavy-tail Student-t pricing without brittle discrete regime cliffs.",
        required_inputs=("binance_spot", "ewma_vol_30s", "ewma_vol_180s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Market volatility cycles smoothly between calm diffusion and stressed jump-cluster regimes.",
        strengths="Retains full participation during quiet days while auto-tightening during volatility shocks.",
        weaknesses="Slightly lags instant black-swan candle opens until 30s EWMA rises.",
        computational_cost="O(1) per tick",
        research_justification="Smooth differentiable alternative to hard binary regime halts.",
        parameters={"gate_slope": 3.0, "gate_threshold": 1.35, "stressed_nu": 4.5},
    ),
    ModelSpec(
        model_id="M26_ChangepointVol",
        short_code="M26",
        legacy_id=None,
        name="CUSUM Changepoint-Reset Volatility Model",
        is_existing=False,
        family="Changepoint",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.028,
        z_min=1.25,
        prefer_binance_spot=True,
        math_foundation=(
            "CUSUM statistic C_t = max(0, C_{t-1} + (r_t^2 / sigma_{t-1}^2) - k_cusum); "
            "when C_t > h_cusum, resets vol half-life temporarily to 8s fast estimator."
        ),
        prediction_mechanism="Eliminates slow 30s/180s EWMA lag after sudden regime transitions by detecting variance structural breaks.",
        required_inputs=("binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Volatility regimes experience abrupt step transitions detectable via standardized squared innovations.",
        strengths="Reacts immediately at macro news releases instead of mispricing 20+ seconds post-shock.",
        weaknesses="Overly sensitive threshold can trigger false resets on isolated single-tick glitches.",
        computational_cost="O(1) per tick",
        research_justification="Directly fixes EWMA sluggishness on abrupt volatility transitions.",
        parameters={"k_cusum": 2.5, "h_cusum": 12.0, "fast_span_sec": 8.0},
    ),
    ModelSpec(
        model_id="M27_CornishFisher",
        short_code="M27",
        legacy_id=None,
        name="Cornish-Fisher Skew/Kurtosis Probability Model",
        is_existing=False,
        family="NonGaussian-Moment",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.026,
        z_min=1.25,
        prefer_binance_spot=True,
        math_foundation=(
            "Modified quantile using rolling 120s skewness S and excess kurtosis K_ex: "
            "z_cf = z + (z^2 - 1)*S/6 + (z^3 - 3*z)*K_ex/24 - (2*z^3 - 5*z)*(S^2)/36, p = Phi(z_cf)."
        ),
        prediction_mechanism="Adjusts Normal exceedance probability analytically for directional crash skew and fat-tail kurtosis.",
        required_inputs=("binance_spot", "rolling_moments_120s", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Third and fourth standardized moments of 5s returns are bounded (clipped |S|<=1.5, K_ex<=4.0) to preserve monotonicity.",
        strengths="Captures asymmetric crash risk (negative skew) that symmetric Brownian and Student-t ignore.",
        weaknesses="Higher-moment sample noise requires strict clipping to prevent non-monotonic polynomial inversion.",
        computational_cost="O(1) incremental central moments",
        research_justification="Exploits directional asymmetry between upside spikes and downside liquidation cascades.",
        parameters={"moment_window_sec": 120.0, "max_abs_skew": 1.5, "max_ex_kurt": 4.0},
    ),
    ModelSpec(
        model_id="M28_TWAPBridgeVol",
        short_code="M28",
        legacy_id=None,
        name="Exact Discrete 60s TWAP Bridge Variance Model",
        is_existing=False,
        family="Payoff-Exact",
        entry_start_sec=220.0,
        entry_end_sec=288.0,
        price_min=0.85,
        price_max=0.97,
        min_edge=0.022,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "At t in (240, 300), final 60s TWAP = alpha*TWAP_obs(240..t) + (1-alpha)*E[TWAP_rem(t..300)], alpha=(t-240)/60; "
            "remaining integral variance sigma^2 * ((1-alpha)^3 * 60 / 3) replaces naive point approximation."
        ),
        prediction_mechanism="Computes exact analytical conditional distribution of the partially locked 60s settlement TWAP after t=240s.",
        required_inputs=("chainlink_spot", "chainlink_twap_partial_240", "binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Arithmetic continuous TWAP well-approximated by geometric log-average near strike.",
        strengths="Pinpoint accuracy in [245s, 288s] where naive spot-distance models ignore already-banked TWAP samples.",
        weaknesses="Requires accurate tracking of partial [240s, t] TWAP ticks; reverts to standard TWAP bridge prior to t=240s.",
        computational_cost="O(1) running accumulator inside [240s, 300s]",
        research_justification="Exact stochastic payoff formulation of Polymarket's 60-second Chainlink TWAP settlement oracle.",
        parameters={"twap_window_sec": 60.0, "variance_exact_cut_sec": 240.0},
    ),
    ModelSpec(
        model_id="M29_NetUtilitySpread",
        short_code="M29",
        legacy_id=None,
        name="Execution-Adjusted Net Utility Fair Value",
        is_existing=False,
        family="Cost-Aware",
        entry_start_sec=215.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.020,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "Effective fill cost c_eff = vwap_ask(stake) + fee(vwap_ask) + kappa_risk * p*(1-p)/liquidity_top2; "
            "signal triggers iff p_model - c_eff >= min_edge."
        ),
        prediction_mechanism="Scores opportunities on true depth-walked net expected utility rather than L1 top-ask quote.",
        required_inputs=("binance_spot", "ewma_vol_30s", "clob_ask_ladder", "stake_usd_estimate", "window_strike_K", "elapsed_sec"),
        assumptions="CLOB ask ladder liquidity accurately reflects fillable shares within 250ms latency.",
        strengths="Prevents phantom edges on thin L1 books and cleanly scales across $1 to $25 compounding sizes.",
        weaknesses="Conservatively skips trades if MM refreshes L1 right after tick snapshot.",
        computational_cost="O(L) where L <= 5 orderbook ask levels",
        research_justification="Bridges theoretical probability edge with realistic L2 execution slippage.",
        parameters={"max_levels": 5, "impact_kappa": 0.10, "use_5m_crypto_fee": True},
    ),
    ModelSpec(
        model_id="M30_StackedMeta",
        short_code="M30",
        legacy_id=None,
        name="Constrained Simplex Stacked Meta-Learner",
        is_existing=False,
        family="Ensemble",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.20,
        prefer_binance_spot=True,
        math_foundation=(
            "Simplex convex ensemble over calibrated base probabilities: "
            "p_meta = w1*p_twap_bridge + w2*p_online_logistic + w3*p_microprice, w_k >= 0, sum(w_k)=1."
        ),
        prediction_mechanism="Combines heterogeneous stochastic, ML, and microstructure estimators via walk-forward Brier-minimizing simplex weights.",
        required_inputs=("binance_spot", "chainlink_twap_60s", "ewma_vol_30s", "clob_up_l1", "clob_down_l1", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Component experts have imperfectly correlated errors, reducing out-of-sample variance.",
        strengths="Robust against individual model structural blind spots; variance reduction without free extrapolation.",
        weaknesses="Depends on availability of all 3 feed streams; falls back cleanly to weights over available experts.",
        computational_cost="O(1) linear combination of 3 O(1) experts",
        research_justification="Institutional meta-ensemble unifying analytical finance, ML, and CLOB microstructure.",
        parameters={"default_weights": (0.50, 0.30, 0.20), "brier_rebalance_windows": 100},
    ),
    ModelSpec(
        model_id="M31_M09_M10_Confluence",
        short_code="M31",
        legacy_id=None,
        name="Chainlink M09 + Binance M10 Dual-Z Confluence",
        is_existing=False,
        family="Confluence",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.30,
        prefer_binance_spot=False,
        math_foundation=(
            "Anchors on M09 Chainlink TWAP Brownian posterior inside ask band [0.88, 0.94] "
            "while requiring simultaneous dual-feed momentum confirmation: "
            "z_cl(side) >= 1.30 AND z_bn(side) >= 1.60 with directional agreement."
        ),
        prediction_mechanism=(
            "Computes M09 Chainlink TWAP probability and independent Binance spot z-score; "
            "gates entry strictly on dual-Z confluence while using Chainlink calibration."
        ),
        required_inputs=(
            "chainlink_spot",
            "chainlink_twap_60s",
            "binance_spot",
            "ewma_vol_30s",
            "clob_best_ask",
            "window_strike_K",
            "elapsed_sec",
        ),
        assumptions="High-conviction moves register simultaneously on both Chainlink oracle and Binance spot.",
        strengths="Retains M09 tight [0.88, 0.94] calibration while filtering Binance-only false breaks.",
        weaknesses="Higher selectivity trims trade count relative to solo M09.",
        computational_cost="O(1) per tick",
        research_justification="Mitigates Day-1 live false breakouts by requiring M09 Chainlink + M10 Binance dual-Z confluence.",
        parameters={"cl_z_min": 1.30, "bn_z_min": 1.60, "require_dual_momentum": True, "fat_tail_multiplier": 1.15},
    ),
    ModelSpec(
        model_id="M32_KalmanTight235",
        short_code="M32",
        legacy_id=None,
        name="Kalman State-Space Tight Late-Window [235-285s]",
        is_existing=False,
        family="State-Space",
        entry_start_sec=235.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.45,
        prefer_binance_spot=True,
        math_foundation=(
            "2-state Kalman filter extracting latent Chainlink fair price X_hat_t from noisy Chainlink + Binance "
            "observations inside tight [0.88, 0.94] ask band, 235-285s window, and Z >= 1.45."
        ),
        prediction_mechanism="Evaluates TWAP-adjusted Brownian posterior on Kalman-denoised spot with strict late-window gating.",
        required_inputs=("chainlink_spot", "binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Basis dynamics evolve smoothly and late-window >=235s suppresses early mean-reversion whipsaws.",
        strengths="Eliminates weak M23 early-window [215-235s] false entries while keeping cross-venue Kalman lead.",
        weaknesses="Lower trade count than wide-window M23 due to 235-285s & Z>=1.45 threshold.",
        computational_cost="O(1) scalar 2x2 Kalman step per tick",
        research_justification="Upgrades top-10 keeper M23_KalmanBasisLead to live M09/M10 tight [0.88, 0.94] precision.",
    ),
    ModelSpec(
        model_id="M33_TWAPBridgeTight240",
        short_code="M33",
        legacy_id=None,
        name="Settlement-Exact Conditional TWAP Bridge [240-285s]",
        is_existing=False,
        family="Settlement-Exact",
        entry_start_sec=240.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.40,
        prefer_binance_spot=True,
        math_foundation=(
            "Exact conditional settlement integral over [240s, t] + Brownian bridge variance reduction "
            "(1 - alpha)^3 * 60 / 3 for t >= 240s strictly inside [0.88, 0.94], Z >= 1.40."
        ),
        prediction_mechanism="Replaces unconstrained M28 wide band with strict final-minute [240s, 285s] TWAP lock physics.",
        required_inputs=("binance_spot", "chainlink_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Final 60s TWAP variance shrinks cubically once past t=240s.",
        strengths="Zero early-window [215-240s] exposure; exact settlement-window variance physics.",
        weaknesses="Enters only in the final minute [240-285s].",
        computational_cost="O(1) per tick",
        research_justification="Fixes M28_TWAPBridgeVol loose [0.85, 0.96] over-trading by constraining strictly to [240, 285s] / [0.88, 0.94].",
    ),
    ModelSpec(
        model_id="M34_KalmanStudentT",
        short_code="M34",
        legacy_id=None,
        name="Kalman State-Space + Student-t Heavy-Tail Fusion",
        is_existing=False,
        family="Heavy-Tail State-Space",
        entry_start_sec=225.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.50,
        prefer_binance_spot=True,
        platt_a=0.92,
        platt_b=0.0,
        math_foundation=(
            "Feeds 2-state Kalman filtered latent Chainlink price X_hat_t into a Student-t (nu=5) "
            "heavy-tail CDF inside [0.88, 0.94], 225-285s, Z >= 1.50."
        ),
        prediction_mechanism="Unifies M23 cross-venue denoising with M16 heavy-tail probability discounting.",
        required_inputs=("chainlink_spot", "binance_spot", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Sub-minute jump tails follow nu=5 Student-t decay around Kalman latent spot.",
        strengths="Guards against late-window thin-sigma overconfidence and sudden 5s reversal spikes.",
        weaknesses="Slightly conservative probabilities may skip borderline 0.88 ticks.",
        computational_cost="O(1) per tick",
        research_justification="Combines proven heavy-tail M16_StudentT and cross-venue M23_KalmanBasisLead into one precision predictor.",
        parameters={"nu": 5.0, "platt_a": 0.92, "platt_b": 0.0},
    ),
    ModelSpec(
        model_id="M35_LateZ16TWAP",
        short_code="M35",
        legacy_id=None,
        name="Late-Window High-Conviction Z>=1.60 TWAP Sniper",
        is_existing=False,
        family="Precision Brownian",
        entry_start_sec=235.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.95,
        min_edge=0.028,
        z_min=1.60,
        prefer_binance_spot=False,
        math_foundation=(
            "Standard 60s TWAP Chainlink Brownian posterior with strict Z >= 1.60, net_edge >= 2.8%, "
            "ask band [0.88, 0.95], and delayed entry [235s, 285s]."
        ),
        prediction_mechanism="Tightens M10_Z16 entry window from 220s to 235s and edge floor to 2.8% to filter borderline traps.",
        required_inputs=("chainlink_spot", "chainlink_twap_60s", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="High-Z late moves past t=235s carry stronger settlement persistence than t=220-235s spikes.",
        strengths="Combines M10 (#1 solo Dev score) Z-threshold with M09/M08 ask band and late timing.",
        weaknesses="Higher selectivity reduces trade frequency slightly vs M10_Z16.",
        computational_cost="O(1) per tick",
        research_justification="Precision late-entry upgrade to #1 Stage-A solo model M10_Z16.",
    ),
    ModelSpec(
        model_id="M36_HawkesTight230",
        short_code="M36",
        legacy_id=None,
        name="Tight Late Hawkes Order-Flow Tilt [230-285s]",
        is_existing=False,
        family="Microstructure",
        entry_start_sec=230.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.40,
        prefer_binance_spot=True,
        math_foundation=(
            "Brownian posterior tilted by self-exciting Hawkes buy/sell order-flow intensity "
            "Delta_z = c_H * tanh(I_signed / I_scale) constrained strictly to [0.88, 0.94], 230-285s, Z >= 1.40."
        ),
        prediction_mechanism="Requires both strong Brownian spot displacement and directional Binance tape aggression.",
        required_inputs=("binance_spot", "binance_buy_sell_volume", "ewma_vol_30s", "clob_best_ask", "window_strike_K", "elapsed_sec"),
        assumptions="Sustained taker bursts on Binance reflect genuine informed continuation rather than wash noise.",
        strengths="Fixes M24 wide-band false positives while keeping order-flow confirmation inside the predictor.",
        weaknesses="Dependent on uninterrupted Binance WebSocket flow ticks.",
        computational_cost="O(1) per tick",
        research_justification="Refines M24_HawkesOrderflow into tight [0.88, 0.94] / 230-285s / Z>=1.40 precision bounds.",
        parameters={"beta_decay": 0.35, "c_hawkes": 0.25, "i_scale_btc": 8.0},
    ),
    # --- HIGH-WR & VOLUME UPGRADE MODELS (M37-M46, Notebook 09) ---
    ModelSpec(
        model_id="M37_TwapLockLate88",
        short_code="M37",
        legacy_id=None,
        name="Late TWAP-Lock Bridge [245-285s | 0.88-0.96]",
        is_existing=False,
        family="TWAP-Partial-Bridge",
        entry_start_sec=245.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.40,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Exact partial [240s, t] Chainlink TWAP blended with remaining tau Brownian expectation.",
        prediction_mechanism="Starts at 245s (alpha >= 0.08 locked) to avoid 240s boundary noise while pricing true settlement TWAP.",
        required_inputs=("cl_spot", "twap_partial_mean", "twap_locked_alpha", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Remaining variance shrinks cubically after 245s.",
        strengths="Avoids M33's 240s un-locked instability while unlocking calm late-window wins.",
        weaknesses="Shorter 40s window requires strict book liquidity checks.",
        research_justification="Fixes M33_TWAPBridgeTight240 boundary failure while keeping exact [240s, t] TWAP anchor.",
        parameters={"min_alpha": 0.08},
    ),
    ModelSpec(
        model_id="M38_StrictConsensus88",
        short_code="M38",
        legacy_id=None,
        name="Dual Spot-Kalman Strict Consensus [225-285s | 0.88-0.95]",
        is_existing=False,
        family="Conservative-Consensus",
        entry_start_sec=225.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.40,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Conservative lower bound p_cal = min(P_chainlink, P_kalman_latent), z = min(z_cl, z_kf).",
        prediction_mechanism="Requires both raw Chainlink spot and 2-state Kalman latent spot to clear edge and Z thresholds.",
        required_inputs=("cl_spot", "kalman_cl_latent", "twap_partial_mean", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Transient feed spikes cause divergence between Chainlink and Kalman latent price.",
        strengths="Rejects single-tick spikes and false Binance lead traps.",
        weaknesses="Slightly fewer signals during rapid breakouts.",
        research_justification="Eliminates M13/spot-lead false positives by taking min probability across both estimators.",
    ),
    ModelSpec(
        model_id="M39_HighConv90_96",
        short_code="M39",
        legacy_id=None,
        name="High-Conviction Pocket [220-285s | 0.90-0.96]",
        is_existing=False,
        family="Brownian-TWAP-Platt",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.90,
        price_max=0.96,
        min_edge=0.020,
        z_min=1.50,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Brownian TWAP bridge restricted to 90-96c deep-in-the-money pocket with Z >= 1.50.",
        prediction_mechanism="Trades only strong favorite separation targeting >= 97% WR and minimal Bot 4/6 red days.",
        required_inputs=("cl_spot", "cl_twap_60s", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Higher entry prices retain positive net edge after 5m taker fees when Z >= 1.50.",
        strengths="Materially reduces loss clusters on Bot 6 / Bot 4 1L_MidStop.",
        weaknesses="Smaller per-win payout (+4% to +11%) amplifies impact of rare unstopped losses.",
        research_justification="Tests higher favorite floor vs M08 [0.87, 0.95] for max WR & Bot 6 survival.",
    ),
    ModelSpec(
        model_id="M40_UltraSafe91_97",
        short_code="M40",
        legacy_id=None,
        name="Ultra-Safe High-Prob [230-285s | 0.91-0.97]",
        is_existing=False,
        family="Brownian-TWAP-Platt",
        entry_start_sec=230.0,
        entry_end_sec=285.0,
        price_min=0.91,
        price_max=0.97,
        min_edge=0.015,
        z_min=1.65,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Late-window Brownian TWAP bridge targeting 91-97c outcomes with Z >= 1.65.",
        prediction_mechanism="Waits until 230s and demands 1.65 sigma lead to maximize raw WR >= 98%.",
        required_inputs=("cl_spot", "cl_twap_60s", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Deep favorites in the final 70s rarely reverse through K.",
        strengths="Fewest expected red days across choppy blocks.",
        weaknesses="Low trade frequency unless paired with relaxed ER/late unlocks.",
        research_justification="Benchmarks ultra-high-WR corner inside Bot 6/Bot 4 sprint compounding.",
    ),
    ModelSpec(
        model_id="M41_ChanVolBridge87",
        short_code="M41",
        legacy_id=None,
        name="Worst-Case Changepoint Vol [220-285s | 0.87-0.95]",
        is_existing=False,
        family="Conservative-Vol-Bridge",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.87,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.35,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Sets sigma_eff = max(vol_30s, vol_changepoint, vol_parkinson) inside TWAP Brownian bridge.",
        prediction_mechanism="Automatically inflates volatility upon fast 8s variance jumps or Parkinson range expansion.",
        required_inputs=("cl_spot", "vol_30s", "vol_changepoint", "vol_parkinson", "twap_partial_mean", "strike_K"),
        assumptions="Regime transitions show up immediately in fast 8s/Parkinson estimators before 30s EWMA.",
        strengths="Blocks sudden vol-explosion reversal entries without missing calm setups.",
        weaknesses="Lower trade count immediately following volatility spikes.",
        research_justification="Directly eliminates M08 losses caused by sluggish 30s EWMA vol lagging sudden regime shifts.",
    ),
    ModelSpec(
        model_id="M42_StudentT_Cons88",
        short_code="M42",
        legacy_id=None,
        name="Conservative Student-t Bridge [225-285s | 0.88-0.95]",
        is_existing=False,
        family="Heavy-Tail-Conservative",
        entry_start_sec=225.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.45,
        prefer_binance_spot=False,
        platt_a=0.90,
        platt_b=0.0,
        math_foundation="Student-t (nu=5) CDF driven by max(vol_30s, vol_changepoint) and partial TWAP blend.",
        prediction_mechanism="Combines fat-tail truncation protection with worst-case fast volatility and 0.88-0.95 band.",
        required_inputs=("cl_spot", "vol_30s", "vol_changepoint", "twap_partial_mean", "twap_locked_alpha", "strike_K"),
        assumptions="BTC 5m returns exhibit leptokurtic tails; nu=5 prevents overconfidence near K.",
        strengths="Fixes M16_StudentT over-trading while keeping heavy-tail reversal defense.",
        weaknesses="Strict edge threshold under high kurtosis.",
        research_justification="Rehabilitates heavy-tail Student-t physics into a precision conservative Tier-A challenger.",
        parameters={"nu": 5.0},
    ),
    ModelSpec(
        model_id="M43_WideVolTrend86",
        short_code="M43",
        legacy_id=None,
        name="Early-Window Volume Upgrade [200-285s | 0.86-0.95]",
        is_existing=False,
        family="TWAP-Partial-Bridge",
        entry_start_sec=200.0,
        entry_end_sec=285.0,
        price_min=0.86,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.35,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Expands window start to 200s and ask floor to 0.86 with exact partial TWAP support.",
        prediction_mechanism="Designed for Tier-B (+15% volume) when gated by causal chop/persistence filters R55-R57.",
        required_inputs=("cl_spot", "twap_partial_mean", "twap_locked_alpha", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Early 200-220s entries remain safe when VR_q4 and ER_120s confirm clean trend.",
        strengths="Targets >= +15% higher trade throughput than M08 with larger +10-16% gross payout.",
        weaknesses="Must be paired with R55/R56/R57/R46 or chop losses increase.",
        research_justification="Primary Tier-B volume candidate pairing early entry window with Stage-B anti-chop gates.",
    ),
    ModelSpec(
        model_id="M44_DualTwapAnchor87",
        short_code="M44",
        legacy_id=None,
        name="Alpha-Weighted Dual TWAP-Kalman [240-285s | 0.87-0.96]",
        is_existing=False,
        family="TWAP-Kalman-Blend",
        entry_start_sec=240.0,
        entry_end_sec=285.0,
        price_min=0.87,
        price_max=0.96,
        min_edge=0.022,
        z_min=1.35,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Blends locked [240s, t] twap_partial_mean and kalman_cl_latent inside exact TWAP variance bridge.",
        prediction_mechanism="Smoothly shifts pricing authority onto locked partial TWAP while filtering un-locked noise via Kalman.",
        required_inputs=("cl_spot", "kalman_cl_latent", "twap_partial_mean", "twap_locked_alpha", "vol_30s", "strike_K"),
        assumptions="Kalman latent tracks fair Chainlink drift better than raw noisy ticks.",
        strengths="Unlocks calm late-window trades (>= +15% volume candidate) with low slippage.",
        weaknesses="Sensitive to 240s entry bursts without R55/R61 confirmation.",
        research_justification="Tier-B late-window specialist leveraging alpha-weighted locked TWAP + Kalman anchor.",
    ),
    ModelSpec(
        model_id="M45_MicroBook88",
        short_code="M45",
        legacy_id=None,
        name="Book-Penalized Brownian [220-285s | 0.88-0.95]",
        is_existing=False,
        family="Orderbook-Adjusted",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.35,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Brownian TWAP p_cal penalized for wide CLOB spread and negative top-3 book imbalance.",
        prediction_mechanism="Subtracts slippage/adverse-selection penalty from p_cal when spread > 2c or book skews negative.",
        required_inputs=("cl_spot", "twap_partial_mean", "vol_30s", "clob_l2_book", "strike_K"),
        assumptions="Pulled bids and wide spreads precede adverse CLOB repricing and failed stops.",
        strengths="Favors liquid, tight books so R46 exits execute cleanly.",
        weaknesses="May skip sudden thin-book rallies.",
        research_justification="Directly addresses thin-book adverse fills observed in live/paper execution audits.",
        parameters={"spread_penalty": 0.35, "imbalance_penalty": 0.015},
    ),
    ModelSpec(
        model_id="M46_M08_Refined88",
        short_code="M46",
        legacy_id=None,
        name="Live M08 Refined [220-285s | 0.88-0.955]",
        is_existing=False,
        family="TWAP-Partial-Bridge",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.955,
        min_edge=0.026,
        z_min=1.38,
        prefer_binance_spot=False,
        platt_a=0.8727,
        platt_b=0.0,
        math_foundation="Brownian TWAP bridge with locked partial [240s, t] TWAP precision and surgical 88c floor.",
        prediction_mechanism="Refines live M08_087_095 by trimming 0.87-0.88 fragile corners while lifting ceiling to 0.955.",
        required_inputs=("cl_spot", "twap_partial_mean", "twap_locked_alpha", "vol_30s", "clob_best_ask", "strike_K"),
        assumptions="Marginal 0.87c / Z 1.30-1.38 trades carry disproportionate reversal risk vs 0.88-0.955.",
        strengths="Direct drop-in replacement candidate for M08_ER20 preserving ~85-95% trade count at higher WR.",
        weaknesses="Slightly lower per-trade ROI on 0.955c fills.",
        research_justification="Minimal-perturbation Tier-A refinement of current EC2 champion M08_087_095.",
    ),
]


HIGH_WR_MODEL_IDS: Tuple[str, ...] = (
    # Anchors retained for apples-to-apples Notebook 09 comparison
    "M08_087_095",
    "M05_180_245",
    "M10_Z16",
    # New purpose-built High-WR & Volume Upgrade models (M37-M46)
    "M37_TwapLockLate88",
    "M38_StrictConsensus88",
    "M39_HighConv90_96",
    "M40_UltraSafe91_97",
    "M41_ChanVolBridge87",
    "M42_StudentT_Cons88",
    "M43_WideVolTrend86",
    "M44_DualTwapAnchor87",
    "M45_MicroBook88",
    "M46_M08_Refined88",
)


ACTIVE_MODEL_IDS_15: Tuple[str, ...] = (
    # 10 proven Stage-A keepers from 9.6-day Dev leaderboard
    "M01_B0",
    "M05_180_245",
    "M07_E35_Z13",
    "M08_087_095",
    "M09_088_094",
    "M10_Z16",
    "M14_PlattWF",
    "M15_EarlyExit",
    "M16_StudentT",
    "M23_KalmanBasisLead",
    # 5 precision models (M32-M36)
    "M32_KalmanTight235",
    "M33_TWAPBridgeTight240",
    "M34_KalmanStudentT",
    "M35_LateZ16TWAP",
    "M36_HawkesTight230",
)
_ACTIVE_MODEL_SET = frozenset(ACTIVE_MODEL_IDS_15)
_MODELS_LIST = [
    replace(m, active_for_search=(m.model_id in _ACTIVE_MODEL_SET))
    for m in _MODELS_LIST
]


MODEL_REGISTRY: Dict[str, ModelSpec] = {m.model_id: m for m in _MODELS_LIST}
MODEL_ALIASES: Dict[str, str] = {}
for _m in _MODELS_LIST:
    MODEL_ALIASES[_m.model_id] = _m.model_id
    MODEL_ALIASES[_m.short_code] = _m.model_id
    if _m.legacy_id:
        MODEL_ALIASES[_m.legacy_id] = _m.model_id


def get_model(identifier: str) -> ModelSpec:
    """Resolve model by canonical ID, short code (M01..M30), or legacy ID (M1_B0..M15_EarlyExit)."""
    key = MODEL_ALIASES.get(identifier)
    if key is None:
        raise KeyError(f"Unknown model identifier: {identifier!r}")
    return MODEL_REGISTRY[key]


def list_models(
    existing_only: Optional[bool] = None,
    active_only: bool = False,
) -> List[ModelSpec]:
    """Return models in canonical order, optionally filtered by existing/new or active Stage-A search."""
    res = list(_MODELS_LIST)
    if existing_only is not None:
        res = [m for m in res if m.is_existing is existing_only]
    if active_only:
        res = [m for m in res if m.active_for_search]
    return res
