# RESEARCH_UNIVERSE_EXPANSION.md

## Phase 1: Quantitative Research Universe Expansion (`30 Models x 50 Rules x 10 Compounding Strategies`)

> **Phase Scope & Restrictions:** Strictly an **inventory expansion, architectural preparation, and research specification phase** (`Phase 1`). Zero full-scale backtests, zero parameter sweeps, zero winner selection, and zero edits to live or paper EC2 trading execution paths were performed.

---

## Section 1: Executive Summary

This document permanently records the Phase 1 expansion of the Polymarket BTC 5-Minute Quantitative Research Universe:

| Dimension | Baseline Count (Pre-Phase 1) | Expanded Count (Phase 1) | Additions | Architectural Guarantee |
|---|---:|---:|---:|---|
| **Models** | 15 (`M01-M15` / `M1_B0..M15_EarlyExit`) | **30** (`M01-M30`) | +15 | 100% legacy preservation + dual aliases (`M01` & `M1_B0` & `M01_B0`) |
| **Rules** | 15 (`R01-R15` / `R1_End245..R15_Retry3s`) | **50** (`R01-R50`) | +35 | Spans all 12 categories; all 13 metadata fields enforced; unlimited multi-rule arity |
| **Compounding Strategies** | 5 (`C01-C05` / `C1_Flat1..C5_VolAdapt`) | **10** (`C01-C10`) | +5 | Supports 1 `base_sizer` OR 1 `base_sizer` + 1 non-multiplicative `risk_overlay` |

### Architectural Achievements
1. **First-Class Package (`polybot/research/`):** Previously, the `15M x 15R x 5C` inventory lived inside an ad-hoc scratch script (`scratch/stage1_sim.py`). It is now promoted into a typed, modular, unit-tested package (`polybot/research/{models,rules,compounding,compatibility,composer}.py`).
2. **Zero Live Interference:** None of `polybot/strategy.py`, `polybot/main.py`, `polybot/execution/live.py`, `polybot/capital/manager.py`, or running EC2 services were modified.
3. **Unlimited Multi-Rule Composition:** `compose_configuration()` supports combining **ONE Model + N Compatible Rules (0 to 50, no hard cap at 5) + ONE or TWO Compatible Compounding Strategies**, automatically pruning mutually exclusive or conflicting pairings.
4. **Non-Multiplicative Dual Compounding:** Dual compounding pairing is restricted structurally to `(1 primary base_sizer + 1 non-expansive risk_overlay)` (`C08_EquityEMAOverlay` or `C10_DailyRiskCapOverlay`), guaranteeing overlays only dampen or cap risk and never multiply sizes blindly.
5. **100% Recorded-Feed Feasibility:** Every model (`M01-M30`), rule (`R01-R50`), and compounding mechanism (`C01-C10`) computes strictly from existing Polymarket 5m raw archive signals (`chainlink.jsonl`, `chainlink_twap`, `binance.jsonl` spot + `buy_qty`/`sell_qty`, `market.jsonl` Up/Down L1-L5 CLOB books, and local equity/trade state).

---

## Section 2: Complete Model Inventory (`M01-M30`)

### 2A. Existing Models Preserved Intact (15 Models: `M01-M15`)

| Code | Canonical ID | Legacy ID | Family | Window (s) | Ask Band | Min Edge | Min Z | Key Mechanisms | Research Justification |
|---|---|---|---|---|---|---|---|---|---|
| `M01` | `M01_B0` | `M1_B0` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.025 | 1.20 | Chainlink Brownian Platt (a=0.8727) | Legacy Day-1 baseline benchmark configuration (220-285s, ask 0.85-0.96, edge 2.5%, z>=1.2). |
| `M02` | `M02_B9` | `M2_B9` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.95] | 0.030 | 1.50 | Chainlink Brownian Platt (a=0.8727) | Conservative precision variant raising z_min=1.5, min_edge=3.0%, and tightening ask cap to 0.95. |
| `M03` | `M03_B11` | `M3_B11` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.040 | 1.50 | Chainlink Brownian Platt (a=0.8727) | High-margin selectivity baseline requiring 4.0% fee-adjusted edge. |
| `M04` | `M04_Wide180` | `M4_Wide180` | Brownian-TWAP-Platt | 180-285s | [0.82, 0.96] | 0.020 | 1.10 | Chainlink Brownian Platt (a=0.8727) | High-frequency early-window expansion (180-285s, floor 0.82) testing sample-volume vs reversal risk. |
| `M05` | `M05_180_245` | `M5_180_245` | Brownian-TWAP-Platt | 180-245s | [0.85, 0.96] | 0.025 | 1.20 | Chainlink Brownian Platt (a=0.8727) | Isolates early-to-mid session alpha prior to final-minute TWAP lock-in. |
| `M06` | `M06_200_255` | `M6_200_255` | Brownian-TWAP-Platt | 200-255s | [0.85, 0.96] | 0.025 | 1.20 | Chainlink Brownian Platt (a=0.8727) | Bridges pre-TWAP and early-TWAP regime avoiding tail illiquidity after 255s. |
| `M07` | `M07_E35_Z13` | `M7_E35_Z13` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.035 | 1.30 | Chainlink Brownian Platt (a=0.8727) | Intermediate grid point balancing trade frequency and post-fee margin. |
| `M08` | `M08_087_095` | `M8_087_095` | Brownian-TWAP-Platt | 220-285s | [0.87, 0.95] | 0.025 | 1.30 | Chainlink Brownian Platt (a=0.8727) | Core favorite zone restricting extreme long-odds (<0.87) and negative-asymmetry (>0.95) fills. |
| `M09` | `M09_088_094` | `M9_088_094` | Brownian-TWAP-Platt | 220-285s | [0.88, 0.94] | 0.025 | 1.30 | Chainlink Brownian Platt (a=0.8727) | Narrowest institutional price corridor eliminating tail exposure above 0.94 and below 0.88. |
| `M10` | `M10_Z16` | `M10_Z16` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.95] | 0.030 | 1.60 | Chainlink Brownian Platt (a=0.8727) | High signal-to-noise distance cutoff testing high-z win rate vs adverse selection. |
| `M11` | `M11_E45_Z11` | `M11_E45_Z11` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.045 | 1.10 | Chainlink Brownian Platt (a=0.8727) | Tests pure market-mispricing edge (4.5%) even at moderate Brownian z-scores. |
| `M12` | `M12_240_280` | `M12_240_280` | Brownian-TWAP-Platt | 240-280s | [0.88, 0.96] | 0.030 | 1.50 | Chainlink Brownian Platt (a=0.8727) | Enters strictly during final 60s TWAP aggregation window where spot variance decays fastest. |
| `M13` | `M13_BnLead` | `M13_BnLead` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.025 | 1.20 | Binance Spot Lead | Stage-4 historical baseline winner replacing stale Chainlink spot with low-latency Binance spot. |
| `M14` | `M14_PlattWF` | `M14_PlattWF` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.025 | 1.20 | Walk-Forward Platt | Replaces static (a=0.8727, b=0.0) calibration with causal expanding walk-forward MLE fit. |
| `M15` | `M15_EarlyExit` | `M15_EarlyExit` | Brownian-TWAP-Platt | 220-285s | [0.85, 0.96] | 0.025 | 1.20 | Early Exit (<0.35) | Baseline model augmented with active cut-loss exit if calibrated posterior falls below 0.35. |

### 2B. Newly Introduced Models (15 Models: `M16-M30`)

#### `M16_StudentT` (`M16`) - Student-t Heavy-Tail Survival Model
- **Origin:** New (Phase 1) | **Family:** `Heavy-Tail` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.25`, `prefer_binance_spot=False`
- **Mathematical Foundation:** Standardized Student-t survival with nu=5 deg freedom: z_t = sqrt(nu/(nu-2)) * ln(S_t/K) / (sigma_ewma * sqrt(tau_eff)), p = sigmoid(a * logit(F_nu(z_t)) + b).
- **Prediction Mechanism:** Replaces thin Gaussian tails with heavier Student-t tails so moderate distance shocks don't overstate 95%+ certainty.
- **Required Inputs:** `chainlink_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Symmetric leptokurtic crypto tick returns with finite variance (nu > 2).
- **Strengths:** Reduces false confidence near 0.90-0.96 during crypto fat-tail spikes without blanket ad-hoc penalty.
- **Weaknesses:** Slightly lower fill count in ultra-calm trending sessions if nu is set too low.
- **Computational Complexity:** `O(1) per tick`
- **Parameters:** `{'nu': 5.0, 'platt_a': 0.92, 'platt_b': 0.0}`
- **Research Justification:** Addresses Gaussian Brownian overconfidence observed in Day-4/Day-5 reversal losses.

#### `M17_ParkinsonRange` (`M17`) - Parkinson Range-Estimator Volatility Model
- **Origin:** New (Phase 1) | **Family:** `Range-Volatility` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.25`, `prefer_binance_spot=True`
- **Mathematical Foundation:** 5-second bar Parkinson range variance over trailing W=24 bars (120s): sigma_P^2 = (1 / (4 * W * ln(2))) * sum(ln(H_i / L_i)^2) / 5s.
- **Prediction Mechanism:** Drives Brownian/TWAP probability using range-based sigma_P rather than tick-bounce-sensitive tick EWMA.
- **Required Inputs:** `binance_spot`, `binance_5s_high`, `binance_5s_low`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Continuous diffusion within each 5s high-low bucket without severe unobserved gaps.
- **Strengths:** Up to 5x lower estimator variance than close-to-close EWMA and immune to bid-ask bounce noise.
- **Weaknesses:** Downward biased during sparse tick intervals when true H=L on illiquid seconds.
- **Computational Complexity:** `O(W) O(1) incremental ring buffer`
- **Parameters:** `{'bar_sec': 5.0, 'lookback_bars': 24, 'blend_ewma_weight': 0.25}`
- **Research Justification:** Provides cleaner volatility denominator for z-score stability across quiet and volatile regimes.

#### `M18_OUMeanRev` (`M18`) - Ornstein-Uhlenbeck Mean-Reversion Bridge
- **Origin:** New (Phase 1) | **Family:** `Mean-Reversion` | **Default Entry Band:** `210-285s`, Ask `[0.85, 0.95]`, `min_edge=0.028`, `z_min=1.25`, `prefer_binance_spot=True`
- **Mathematical Foundation:** OU terminal distribution relative to 180s VWAP equilibrium X_eq: E[X_T] = X_eq + (X_t - X_eq)*exp(-theta*tau_eff), Var[X_T] = (sigma^2 / (2*theta)) * (1 - exp(-2*theta*tau_eff)).
- **Prediction Mechanism:** Shrinks extreme transient deviations toward local equilibrium when short-horizon autocorrelation is negative.
- **Required Inputs:** `binance_spot`, `binance_vwap_180s`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Stationary mean-reverting deviation around local fair value in sideways/choppy regimes.
- **Strengths:** Naturally discounts unsustainable spikes right before entry, curbing late-window mean-reversion losses.
- **Weaknesses:** Under-estimates continuation probability during strong macro breakout trends.
- **Computational Complexity:** `O(1) rolling AR(1)/OU estimation`
- **Parameters:** `{'theta_default': 0.008, 'eq_window_sec': 180.0, 'max_theta': 0.03}`
- **Research Justification:** Direct probabilistic counterpart to random-walk Brownian assumption for choppy rangebound hours.

#### `M19_MomentumDrift` (`M19`) - Drift-Adjusted EWMA Momentum Model
- **Origin:** New (Phase 1) | **Family:** `Momentum-Drift` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Damped drift numerator: z = (ln(S_t/K) + rho * mu_hat_15s * tau_eff) / (1.15 * sigma * sqrt(tau_eff)), |mu_hat * tau_eff| clipped to <= 0.6 * sigma * sqrt(tau_eff).
- **Prediction Mechanism:** Incorporates directional BTC momentum when drift is persistent while strictly bounding drift contribution against blowups.
- **Required Inputs:** `binance_spot`, `binance_ewma_drift_15s`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Short-term directional autocorrelation persists with damping factor rho=0.25 over final minute.
- **Strengths:** Captures trending breakouts earlier and stays out when underlying spot drifts sharply against position.
- **Weaknesses:** Degrades in mean-reverting chop unless paired with a chop/efficiency rule.
- **Computational Complexity:** `O(1) per tick`
- **Parameters:** `{'drift_damping_rho': 0.25, 'drift_halflife_sec': 15.0, 'drift_cap_z': 0.6}`
- **Research Justification:** Explicitly models non-zero local drift missing from zero-drift martingales.

#### `M20_OrderbookMicroprice` (`M20`) - CLOB Microprice & Skew Imbalance Fair Value
- **Origin:** New (Phase 1) | **Family:** `Microstructure` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.022`, `z_min=1.15`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Microprice M = (Q_ask * P_bid + Q_bid * P_ask) / (Q_bid + Q_ask); p_fair = w_spot * p_brownian + (1 - w_spot) * clamp(M_norm, 0.01, 0.99), w_spot=0.70.
- **Prediction Mechanism:** Fuses external BTC Brownian fair value with Polymarket L1 orderbook pressure skew across Up/Down books.
- **Required Inputs:** `binance_spot`, `ewma_vol_30s`, `clob_up_l1`, `clob_down_l1`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Polymarket informed market makers embed private flow signals in bid/ask queue sizes.
- **Strengths:** Avoids trading against stacked informed CLOB liquidity and captures lagged book updates.
- **Weaknesses:** Vulnerable to spoofed top-of-book depth if not paired with depth/spread stability rules.
- **Computational Complexity:** `O(1) per tick`
- **Parameters:** `{'spot_blend_weight': 0.7, 'depth_levels': 3}`
- **Research Justification:** First model directly incorporating Polymarket orderbook microstructure alongside BTC spot.

#### `M21_OnlineLogistic` (`M21`) - Online L2-Regularized Logistic Classifier
- **Origin:** New (Phase 1) | **Family:** `Online-ML` | **Default Entry Band:** `210-285s`, Ask `[0.84, 0.96]`, `min_edge=0.028`, `z_min=1.00`, `prefer_binance_spot=True`
- **Mathematical Foundation:** P(Y=1|x_t) = sigmoid(w^T x_t), trained online post-settlement via FTRL/SGD on log-loss + 0.5*lambda*||w||^2; x_t = [1, z_bn, z_twap, basis_z, ofi_15s, log_tau, vol_ratio].
- **Prediction Mechanism:** Learns multi-feature linear log-odds weights causally from settled historical windows with zero look-ahead.
- **Required Inputs:** `binance_spot`, `chainlink_twap_60s`, `binance_ofi_15s`, `ewma_vol_30s`, `ewma_vol_180s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Conditional log-odds are approximately linear in standardized distance, lead, flow, and time-decay features.
- **Strengths:** Jointly calibrates multi-feature interactions and naturally downweights weak signals via L2 shrinkage.
- **Weaknesses:** Cold-start uncertainty during the initial 50 settled training windows before prior settles.
- **Computational Complexity:** `O(d) with d=7 features (<5 microseconds)`
- **Parameters:** `{'l2_lambda': 1.0, 'learning_rate': 0.03, 'warmup_windows': 50}`
- **Research Justification:** Supervised discriminative ML baseline benchmarking against parametric Brownian assumptions.

#### `M22_BetaBinomial` (`M22`) - Bayesian Beta-Binomial Empirical Calibration
- **Origin:** New (Phase 1) | **Family:** `Bayesian` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Grid cell (|z|-bin, tau-bin) conjugate update: alpha_post = kappa*p_prior + W_cell, beta_post = kappa*(1-p_prior) + L_cell; conservative lower bound p_est = E[p] - 0.5*Std[p].
- **Prediction Mechanism:** Shrunk empirical probability backed by Brownian prior and penalized by posterior credible uncertainty.
- **Required Inputs:** `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`, `cell_history_counts`
- **Assumptions:** Conditional exchangeability within discrete (|z|, tau) state cells across market days.
- **Strengths:** Non-parametric adaptation to true empirical calibration curves with principled small-sample shrinkage.
- **Weaknesses:** Coarse discretization loses fine within-bin continuity compared to smooth logistic models.
- **Computational Complexity:** `O(1) hash-table cell lookup`
- **Parameters:** `{'prior_strength_kappa': 25.0, 'uncertainty_penalty_z': 0.5, 'z_bins': 8, 'tau_bins': 4}`
- **Research Justification:** Provides uncertainty-penalized Bayesian empirical calibration resilient to small sample bias.

#### `M23_KalmanBasisLead` (`M23`) - Kalman-Filtered Cross-Venue Basis Model
- **Origin:** New (Phase 1) | **Family:** `State-Space` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** 2-state Kalman filter tracking true Chainlink-aligned price x_t = S_cl_latent and dynamic basis b_t: obs_cl = x_t + eps_cl, obs_bn = x_t + b_t + eps_bn; uses filtered x_t|t for Chainlink settlement expectation.
- **Prediction Mechanism:** Tracks exact time-varying Binance-vs-Chainlink premium/discount so stale Chainlink jumps don't create false lead bias.
- **Required Inputs:** `chainlink_spot`, `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Cross-venue basis evolves as a slow random walk with known observation noise variances.
- **Strengths:** Fixes persistent structural basis shifts (e.g. USDT depeg/premium) that bias raw M13_BnLead.
- **Weaknesses:** Kalman gain tuning sensitivity during sudden exchange outage or feed gap events.
- **Computational Complexity:** `O(1) 2x2 matrix Kalman step`
- **Parameters:** `{'q_price': 1.0, 'q_basis': 0.05, 'r_chainlink': 2.5, 'r_binance': 0.4}`
- **Research Justification:** Direct architectural upgrade to M13_BnLead removing unadjusted cross-exchange basis error.

#### `M24_HawkesOrderflow` (`M24`) - Hawkes Self-Exciting Trade Flow Model
- **Origin:** New (Phase 1) | **Family:** `Orderflow-PointProcess` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.15`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Hawkes intensity difference I_t = lambda_buy(t) - lambda_sell(t) decaying at beta=0.35/s; drift shift delta_z = c_hawkes * tanh(I_t / I_scale) added cleanly to baseline log-odds.
- **Prediction Mechanism:** Detects clustered institutional buy/sell sweeps on Binance 100ms buckets to boost aligned continuation odds.
- **Required Inputs:** `binance_spot`, `binance_buy_qty`, `binance_sell_qty`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Aggressive market-order clustering temporarily biases short-horizon orderbook impact.
- **Strengths:** Captures sweep acceleration missed by slower price-only models.
- **Weaknesses:** Late-stage climax sweeps can signal exhaustion right before reversal unless clipped.
- **Computational Complexity:** `O(1) exponential decay update per 100ms tick`
- **Parameters:** `{'decay_beta': 0.35, 'c_hawkes': 0.25, 'i_scale_btc': 8.0}`
- **Research Justification:** Exploits recorded buy_qty/sell_qty flow fields inside binance.jsonl for sub-second alpha.

#### `M25_RegimeMixture` (`M25`) - Dual-Regime Mixture-of-Experts Model
- **Origin:** New (Phase 1) | **Family:** `Regime-Mixture` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Gating weight w_hi = sigmoid(3.0 * (vol_short / vol_long - 1.35)); p_mix = (1 - w_hi) * p_brownian_calm + w_hi * p_studentT_stressed.
- **Prediction Mechanism:** Continuously interpolates between calm Brownian pricing and heavy-tail Student-t pricing without brittle discrete regime cliffs.
- **Required Inputs:** `binance_spot`, `ewma_vol_30s`, `ewma_vol_180s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Market volatility cycles smoothly between calm diffusion and stressed jump-cluster regimes.
- **Strengths:** Retains full participation during quiet days while auto-tightening during volatility shocks.
- **Weaknesses:** Slightly lags instant black-swan candle opens until 30s EWMA rises.
- **Computational Complexity:** `O(1) per tick`
- **Parameters:** `{'gate_slope': 3.0, 'gate_threshold': 1.35, 'stressed_nu': 4.5}`
- **Research Justification:** Smooth differentiable alternative to hard binary regime halts.

#### `M26_ChangepointVol` (`M26`) - CUSUM Changepoint-Reset Volatility Model
- **Origin:** New (Phase 1) | **Family:** `Changepoint` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.028`, `z_min=1.25`, `prefer_binance_spot=True`
- **Mathematical Foundation:** CUSUM statistic C_t = max(0, C_{t-1} + (r_t^2 / sigma_{t-1}^2) - k_cusum); when C_t > h_cusum, resets vol half-life temporarily to 8s fast estimator.
- **Prediction Mechanism:** Eliminates slow 30s/180s EWMA lag after sudden regime transitions by detecting variance structural breaks.
- **Required Inputs:** `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Volatility regimes experience abrupt step transitions detectable via standardized squared innovations.
- **Strengths:** Reacts immediately at macro news releases instead of mispricing 20+ seconds post-shock.
- **Weaknesses:** Overly sensitive threshold can trigger false resets on isolated single-tick glitches.
- **Computational Complexity:** `O(1) per tick`
- **Parameters:** `{'k_cusum': 2.5, 'h_cusum': 12.0, 'fast_span_sec': 8.0}`
- **Research Justification:** Directly fixes EWMA sluggishness on abrupt volatility transitions.

#### `M27_CornishFisher` (`M27`) - Cornish-Fisher Skew/Kurtosis Probability Model
- **Origin:** New (Phase 1) | **Family:** `NonGaussian-Moment` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.026`, `z_min=1.25`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Modified quantile using rolling 120s skewness S and excess kurtosis K_ex: z_cf = z + (z^2 - 1)*S/6 + (z^3 - 3*z)*K_ex/24 - (2*z^3 - 5*z)*(S^2)/36, p = Phi(z_cf).
- **Prediction Mechanism:** Adjusts Normal exceedance probability analytically for directional crash skew and fat-tail kurtosis.
- **Required Inputs:** `binance_spot`, `rolling_moments_120s`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Third and fourth standardized moments of 5s returns are bounded (clipped |S|<=1.5, K_ex<=4.0) to preserve monotonicity.
- **Strengths:** Captures asymmetric crash risk (negative skew) that symmetric Brownian and Student-t ignore.
- **Weaknesses:** Higher-moment sample noise requires strict clipping to prevent non-monotonic polynomial inversion.
- **Computational Complexity:** `O(1) incremental central moments`
- **Parameters:** `{'moment_window_sec': 120.0, 'max_abs_skew': 1.5, 'max_ex_kurt': 4.0}`
- **Research Justification:** Exploits directional asymmetry between upside spikes and downside liquidation cascades.

#### `M28_TWAPBridgeVol` (`M28`) - Exact Discrete 60s TWAP Bridge Variance Model
- **Origin:** New (Phase 1) | **Family:** `Payoff-Exact` | **Default Entry Band:** `220-288s`, Ask `[0.85, 0.97]`, `min_edge=0.022`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** At t in (240, 300), final 60s TWAP = alpha*TWAP_obs(240..t) + (1-alpha)*E[TWAP_rem(t..300)], alpha=(t-240)/60; remaining integral variance sigma^2 * ((1-alpha)^3 * 60 / 3) replaces naive point approximation.
- **Prediction Mechanism:** Computes exact analytical conditional distribution of the partially locked 60s settlement TWAP after t=240s.
- **Required Inputs:** `chainlink_spot`, `chainlink_twap_partial_240`, `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Arithmetic continuous TWAP well-approximated by geometric log-average near strike.
- **Strengths:** Pinpoint accuracy in [245s, 288s] where naive spot-distance models ignore already-banked TWAP samples.
- **Weaknesses:** Requires accurate tracking of partial [240s, t] TWAP ticks; reverts to standard TWAP bridge prior to t=240s.
- **Computational Complexity:** `O(1) running accumulator inside [240s, 300s]`
- **Parameters:** `{'twap_window_sec': 60.0, 'variance_exact_cut_sec': 240.0}`
- **Research Justification:** Exact stochastic payoff formulation of Polymarket's 60-second Chainlink TWAP settlement oracle.

#### `M29_NetUtilitySpread` (`M29`) - Execution-Adjusted Net Utility Fair Value
- **Origin:** New (Phase 1) | **Family:** `Cost-Aware` | **Default Entry Band:** `215-285s`, Ask `[0.85, 0.96]`, `min_edge=0.020`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Effective fill cost c_eff = vwap_ask(stake) + fee(vwap_ask) + kappa_risk * p*(1-p)/liquidity_top2; signal triggers iff p_model - c_eff >= min_edge.
- **Prediction Mechanism:** Scores opportunities on true depth-walked net expected utility rather than L1 top-ask quote.
- **Required Inputs:** `binance_spot`, `ewma_vol_30s`, `clob_ask_ladder`, `stake_usd_estimate`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** CLOB ask ladder liquidity accurately reflects fillable shares within 250ms latency.
- **Strengths:** Prevents phantom edges on thin L1 books and cleanly scales across $1 to $25 compounding sizes.
- **Weaknesses:** Conservatively skips trades if MM refreshes L1 right after tick snapshot.
- **Computational Complexity:** `O(L) where L <= 5 orderbook ask levels`
- **Parameters:** `{'max_levels': 5, 'impact_kappa': 0.1, 'use_5m_crypto_fee': True}`
- **Research Justification:** Bridges theoretical probability edge with realistic L2 execution slippage.

#### `M30_StackedMeta` (`M30`) - Constrained Simplex Stacked Meta-Learner
- **Origin:** New (Phase 1) | **Family:** `Ensemble` | **Default Entry Band:** `220-285s`, Ask `[0.85, 0.96]`, `min_edge=0.025`, `z_min=1.20`, `prefer_binance_spot=True`
- **Mathematical Foundation:** Simplex convex ensemble over calibrated base probabilities: p_meta = w1*p_twap_bridge + w2*p_online_logistic + w3*p_microprice, w_k >= 0, sum(w_k)=1.
- **Prediction Mechanism:** Combines heterogeneous stochastic, ML, and microstructure estimators via walk-forward Brier-minimizing simplex weights.
- **Required Inputs:** `binance_spot`, `chainlink_twap_60s`, `ewma_vol_30s`, `clob_up_l1`, `clob_down_l1`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`
- **Assumptions:** Component experts have imperfectly correlated errors, reducing out-of-sample variance.
- **Strengths:** Robust against individual model structural blind spots; variance reduction without free extrapolation.
- **Weaknesses:** Depends on availability of all 3 feed streams; falls back cleanly to weights over available experts.
- **Computational Complexity:** `O(1) linear combination of 3 O(1) experts`
- **Parameters:** `{'default_weights': (0.5, 0.3, 0.2), 'brier_rebalance_windows': 100}`
- **Research Justification:** Institutional meta-ensemble unifying analytical finance, ML, and CLOB microstructure.

---

## Section 3: Complete Rule Inventory (`R01-R50`)

Category coverage spans all 12 required categories: **Trend** (3), **Momentum** (4), **Mean-Reversion** (3), **Volatility** (5), **Volume/Orderflow** (5), **Regime** (5), **Confirmation** (5), **Risk-Management** (4), **Entry** (9), **Exit** (3), **Position-Sizing** (2), **Adaptive** (2).

### 3A. Existing Rules Preserved Intact (15 Rules: `R01-R15`)

| Code | Canonical ID | Legacy ID | Category | Stage | Summary Logic |
|---|---|---|---|---|---|
| `R01` | `R01_End245` | `R1_End245` | Entry | `tick_confirmation` | Window elapsed time elapsed_sec <= 245.0 seconds. |
| `R02` | `R02_FlowGtNeg5` | `R2_FlowGtNeg5` | Volume/Orderflow | `tick_confirmation` | Trailing 15s signed Binance volume imbalance strictly > -5.0 BTC in trade direction. |
| `R03` | `R03_FlowGt0` | `R3_FlowGt0` | Volume/Orderflow | `tick_confirmation` | Trailing 15s Binance orderflow strictly positive in candidate direction. |
| `R04` | `R04_Floor087` | `R4_Floor087` | Entry | `tick_confirmation` | Target side CLOB best ask >= $0.87. |
| `R05` | `R05_RegimeWF` | `R5_RegimeWF` | Regime | `session_risk` | Walk-forward historical regime state is active (not degraded). |
| `R06` | `R06_Skip20_22` | `R6_Skip20_22` | Regime | `pre_entry_filter` | Window start UTC hour not in {20, 21, 22}. |
| `R07` | `R07_TwapLead` | `R7_TwapLead` | Confirmation | `tick_confirmation` | Official Chainlink 60s TWAP strictly on winning side of strike K by >= $5.00. |
| `R08` | `R08_VolNormLead` | `R8_VolNormLead` | Confirmation | `tick_confirmation` | Absolute strike distance normalized by 10-second dollar volatility >= 0.85. |
| `R09` | `R09_Drift020` | `R9_Drift020` | Momentum | `tick_confirmation` | Trailing 30s price drift not strongly retreating back toward strike K (> 20% erasure rate). |
| `R10` | `R10_VolSpk20` | `R10_VolSpk20` | Volatility | `tick_confirmation` | Short/long EWMA volatility ratio <= 2.0x. |
| `R11` | `R11_SprdDepth` | `R11_SprdDepth` | Entry | `tick_confirmation` | CLOB bid-ask spread <= 3 cents and top ask liquidity >= $5.00. |
| `R12` | `R12_Start225` | `R12_Start225` | Entry | `tick_confirmation` | Window elapsed time elapsed_sec >= 225.0 seconds. |
| `R13` | `R13_Cap094` | `R13_Cap094` | Entry | `tick_confirmation` | Target side CLOB best ask <= $0.94. |
| `R14` | `R14_Maker` | `R14_Maker` | Entry | `execution_order` | Normal signal conditions + maker price strictly < best_ask. |
| `R15` | `R15_Retry3s` | `R15_Retry3s` | Entry | `execution_order` | current_ts - last_attempt_ts >= 3.0 seconds. |

### Complete 13-Attribute Specifications for All 50 Rules (`R01-R50`)

#### `R01_End245` (`R01`) - Entry Window Cutoff 245s [Existing (`R1_End245`)]
1. **Rule ID:** `R01_End245` (short code `R01`, legacy `R1_End245`)
2. **Rule Name:** Entry Window Cutoff 245s
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** effective_entry_end = min(model.entry_end_sec, 245.0); allow iff elapsed <= effective_entry_end.
5. **Required Inputs:** `elapsed_sec`
6. **Entry Conditions:** Window elapsed time elapsed_sec <= 245.0 seconds.
7. **Exit Conditions:** N/A (entry timing gate only).
8. **Expected Contribution:** Eliminates toxic late-window adverse selection inside final 55s TWAP lock-in.
9. **Potential Weaknesses:** Drops legitimate late-window high-z opportunities; collapses M12_240_280 to a 5-second window.
10. **Model Compatibility:** Compatible with all models except creates ultra-narrow 5s corridor with M12_240_280 and is redundant with M05_180_245.
11. **Compatibility with Other Rules:** Combines with volatility, flow, confirmation, exit, and sizing rules.
12. **Potential Conflicts:** Mutually redundant with M05_180_245; directly conflicts with late-entry ramp R42_TighterLateWindow (active >=260s).
13. **Computational Complexity:** `O(1)`

#### `R02_FlowGtNeg5` (`R02`) - Binance Signed Flow > -5 BTC [Existing (`R2_FlowGtNeg5`)]
1. **Rule ID:** `R02_FlowGtNeg5` (short code `R02`, legacy `R2_FlowGtNeg5`)
2. **Rule Name:** Binance Signed Flow > -5 BTC
3. **Category:** `Volume/Orderflow` (stage: `tick_confirmation`)
4. **Mathematical Logic:** flow_15s = sum_{t-15..t} (buy_qty - sell_qty); signed_flow = +flow_15s if Up else -flow_15s; require signed_flow > -5.0.
5. **Required Inputs:** `binance_buy_qty`, `binance_sell_qty`, `candidate_side`
6. **Entry Conditions:** Trailing 15s signed Binance volume imbalance strictly > -5.0 BTC in trade direction.
7. **Exit Conditions:** N/A (pre-trade orderflow gate).
8. **Expected Contribution:** Vetoes entries made directly into heavy opposing Binance sell/buy aggression.
9. **Potential Weaknesses:** Blocks occasional contrarian liquidity snaps that hold strike cleanly.
10. **Model Compatibility:** Compatible with all 30 models when Binance trade stream is live.
11. **Compatibility with Other Rules:** Pairs with Confirmation, Regime, Risk, Exit rules.
12. **Potential Conflicts:** Strict subset conflict (weaker threshold) with R03_FlowGt0 and R31_OFIAlignment (same signed-flow gate group).
13. **Computational Complexity:** `O(1) sliding window queue`

#### `R03_FlowGt0` (`R03`) - Binance Positive Signed Flow > 0 BTC [Existing (`R3_FlowGt0`)]
1. **Rule ID:** `R03_FlowGt0` (short code `R03`, legacy `R3_FlowGt0`)
2. **Rule Name:** Binance Positive Signed Flow > 0 BTC
3. **Category:** `Volume/Orderflow` (stage: `tick_confirmation`)
4. **Mathematical Logic:** signed_flow = (+1 if Up else -1) * sum_{t-15..t}(buy_qty - sell_qty) > 0.0.
5. **Required Inputs:** `binance_buy_qty`, `binance_sell_qty`, `candidate_side`
6. **Entry Conditions:** Trailing 15s Binance orderflow strictly positive in candidate direction.
7. **Exit Conditions:** N/A (pre-trade orderflow gate).
8. **Expected Contribution:** Enforces active net buyer/seller confirmation rather than neutral drift.
9. **Potential Weaknesses:** Significantly lowers trade frequency on quiet drifting markets.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs well with momentum/trend and late-window confirmation.
12. **Potential Conflicts:** Mutually exclusive with weaker threshold R02_FlowGtNeg5 and multi-horizon R31_OFIAlignment.
13. **Computational Complexity:** `O(1) sliding window queue`

#### `R04_Floor087` (`R04`) - Minimum Ask Floor >= 0.87 [Existing (`R4_Floor087`)]
1. **Rule ID:** `R04_Floor087` (short code `R04`, legacy `R4_Floor087`)
2. **Rule Name:** Minimum Ask Floor >= 0.87
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** effective_price_min = max(model.price_min, 0.87); require best_ask >= effective_price_min.
5. **Required Inputs:** `clob_best_ask`
6. **Entry Conditions:** Target side CLOB best ask >= $0.87.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Filters lower-probability [0.82, 0.87) fills that carry higher variance per dollar.
9. **Potential Weaknesses:** Cuts higher-margin fills when market temporarily underprices >0.90 probabilities.
10. **Model Compatibility:** Redundant no-op on M08_087_095, M09_088_094, M12_240_280 (already >= 0.87); valid everywhere.
11. **Compatibility with Other Rules:** Pairs cleanly with R13_Cap094 and all non-Entry rules.
12. **Potential Conflicts:** Redundant overlap with model price_min >= 0.87.
13. **Computational Complexity:** `O(1)`

#### `R05_RegimeWF` (`R05`) - Walk-Forward Volatility/Accuracy Regime Gate [Existing (`R5_RegimeWF`)]
1. **Rule ID:** `R05_RegimeWF` (short code `R05`, legacy `R5_RegimeWF`)
2. **Rule Name:** Walk-Forward Volatility/Accuracy Regime Gate
3. **Category:** `Regime` (stage: `session_risk`)
4. **Mathematical Logic:** Tracks causal trailing W=25 settled trades' net edge and vol accuracy; throttles/pauses entry when rolling PF < 1.0.
5. **Required Inputs:** `settled_trade_history`, `ewma_vol_30s`
6. **Entry Conditions:** Walk-forward historical regime state is active (not degraded).
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Disables execution automatically during sustained structural regime decay.
9. **Potential Weaknesses:** Slow to re-enable after halt unless damped cooldown is used; can underperform mean-reverting recovery.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with Confirmation, Entry, and Exit rules; shares session-throttle role with R39_DailyLossBrake.
12. **Potential Conflicts:** Overlaps conceptually with R50_RollingWinRateThrottle if stacked blindly (compound tightening).
13. **Computational Complexity:** `O(1) incremental ring state`

#### `R06_Skip20_22` (`R06`) - Skip UTC Hours 20:00-22:59 [Existing (`R6_Skip20_22`)]
1. **Rule ID:** `R06_Skip20_22` (short code `R06`, legacy `R6_Skip20_22`)
2. **Rule Name:** Skip UTC Hours 20:00-22:59
3. **Category:** `Regime` (stage: `pre_entry_filter`)
4. **Mathematical Logic:** utc_hour = floor((window_start % 86400) / 3600); block if utc_hour in {20, 21, 22}.
5. **Required Inputs:** `window_start_ts`
6. **Entry Conditions:** Window start UTC hour not in {20, 21, 22}.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Avoids documented low-liquidity / erratic crypto rollover window UTC 20-22.
9. **Potential Weaknesses:** Time-of-day overfitting risk if liquidity migrates across sessions.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all non-session-blocking rules.
12. **Potential Conflicts:** Overlaps/strictly contained in dynamic liquidity filter R33_SessionLiqFilter.
13. **Computational Complexity:** `O(1)`

#### `R07_TwapLead` (`R07`) - Official 60s TWAP Lead Confirmation (>= $5) [Existing (`R7_TwapLead`)]
1. **Rule ID:** `R07_TwapLead` (short code `R07`, legacy `R7_TwapLead`)
2. **Rule Name:** Official 60s TWAP Lead Confirmation (>= $5)
3. **Category:** `Confirmation` (stage: `tick_confirmation`)
4. **Mathematical Logic:** twap_lead = (twap_60s - K) if side=='Up' else (K - twap_60s); allow iff twap_lead >= 5.0.
5. **Required Inputs:** `chainlink_twap_60s`, `window_strike_K`, `candidate_side`
6. **Entry Conditions:** Official Chainlink 60s TWAP strictly on winning side of strike K by >= $5.00.
7. **Exit Conditions:** N/A (non-burning confirmation gate; window stays eligible if TWAP catches up later).
8. **Expected Contribution:** Eliminates premature entries when transient spot spikes ahead of slow 60s settlement TWAP.
9. **Potential Weaknesses:** Causes ~15-30% missed early-breakout fills when spot runs quickly and TWAP catches up late.
10. **Model Compatibility:** Compatible with all 30 models; synergistic flagship partner for M13_BnLead & M23_KalmanBasisLead.
11. **Compatibility with Other Rules:** Pairs smoothly with almost all Entry, Volatility, Exit, and Risk rules.
12. **Potential Conflicts:** None directly; note strong conservatism if stacked simultaneously with R01_End245 + R12_Start225.
13. **Computational Complexity:** `O(1)`

#### `R08_VolNormLead` (`R08`) - Volatility-Normalized Strike Lead Gate [Existing (`R8_VolNormLead`)]
1. **Rule ID:** `R08_VolNormLead` (short code `R08`, legacy `R8_VolNormLead`)
2. **Rule Name:** Volatility-Normalized Strike Lead Gate
3. **Category:** `Confirmation` (stage: `tick_confirmation`)
4. **Mathematical Logic:** norm_lead = |spot - K| / max(spot * sigma_ewma * sqrt(10.0), 1e-6); require norm_lead >= 0.85.
5. **Required Inputs:** `spot_price`, `window_strike_K`, `ewma_vol_30s`
6. **Entry Conditions:** Absolute strike distance normalized by 10-second dollar volatility >= 0.85.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Adapts dollar-lead requirement dynamically to quiet ($20 vol) vs stormy ($150 vol) BTC days.
9. **Potential Weaknesses:** Can reject good setups right after momentary vol spike inflates denominator.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Complements fixed-dollar R07_TwapLead cleanly.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R09_Drift020` (`R09`) - 30s Opposing Drift Guard <= 0.20 [Existing (`R9_Drift020`)]
1. **Rule ID:** `R09_Drift020` (short code `R09`, legacy `R9_Drift020`)
2. **Rule Name:** 30s Opposing Drift Guard <= 0.20
3. **Category:** `Momentum` (stage: `tick_confirmation`)
4. **Mathematical Logic:** drift_30s = (spot_t - spot_{t-30}) / max(|spot_t - K|, 1.0); reject if opposing candidate side by > 0.20.
5. **Required Inputs:** `spot_price_history_30s`, `window_strike_K`, `candidate_side`
6. **Entry Conditions:** Trailing 30s price drift not strongly retreating back toward strike K (> 20% erasure rate).
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Blocks catching falling knives when spot has already peaked and is bleeding back toward K.
9. **Potential Weaknesses:** Can miss slow consolidation pullbacks that re-accelerate safely above K.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs cleanly with R19_RocSurgeGuard and Trend rules.
12. **Potential Conflicts:** Slight overlap with R21_Last10sNoReversal (different horizon: 30s vs 10s; compatible).
13. **Computational Complexity:** `O(1) ring buffer`

#### `R10_VolSpk20` (`R10`) - EWMA Volatility Spike Cap <= 2.0x [Existing (`R10_VolSpk20`)]
1. **Rule ID:** `R10_VolSpk20` (short code `R10`, legacy `R10_VolSpk20`)
2. **Rule Name:** EWMA Volatility Spike Cap <= 2.0x
3. **Category:** `Volatility` (stage: `tick_confirmation`)
4. **Mathematical Logic:** vol_ratio = ewma_vol_30s / max(ewma_vol_180s, 1e-9); allow iff vol_ratio <= 2.0.
5. **Required Inputs:** `ewma_vol_30s`, `ewma_vol_180s`
6. **Entry Conditions:** Short/long EWMA volatility ratio <= 2.0x.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Halts entries during abrupt flash crashes / CPI spike turbulence where 5m outcomes flip randomly.
9. **Potential Weaknesses:** Locks out post-news trend continuations where vol ratio remains > 2.0 for 2-3 minutes.
10. **Model Compatibility:** Compatible with all 30 models; partially redundant with M25_RegimeMixture which already downweights high vol.
11. **Compatibility with Other Rules:** Pairs with most rules.
12. **Potential Conflicts:** Mutually exclusive with narrower vol-ratio band rule R26_VolRatioBand ([0.65, 1.75]).
13. **Computational Complexity:** `O(1)`

#### `R11_SprdDepth` (`R11`) - CLOB Spread <= 0.03 & Top Ask >= $5 [Existing (`R11_SprdDepth`)]
1. **Rule ID:** `R11_SprdDepth` (short code `R11`, legacy `R11_SprdDepth`)
2. **Rule Name:** CLOB Spread <= 0.03 & Top Ask >= $5
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** spread = best_ask - best_bid <= 0.03 AND (best_ask * best_ask_size) >= 5.0.
5. **Required Inputs:** `clob_best_bid`, `clob_best_ask`, `clob_best_ask_size`
6. **Entry Conditions:** CLOB bid-ask spread <= 3 cents and top ask liquidity >= $5.00.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents paying blown-out thin-book ask spreads during market-maker pulls.
9. **Potential Weaknesses:** May skip sudden repricing ticks momentarily showing 4-cent spread.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all rules; complements R29_OrderbookImbalance and R43_MidPriceSpreadCap.
12. **Potential Conflicts:** None (superset-friendly alongside R43_MidPriceSpreadCap).
13. **Computational Complexity:** `O(1)`

#### `R12_Start225` (`R12`) - Earliest Entry Start 225s [Existing (`R12_Start225`)]
1. **Rule ID:** `R12_Start225` (short code `R12`, legacy `R12_Start225`)
2. **Rule Name:** Earliest Entry Start 225s
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** effective_entry_start = max(model.entry_start_sec, 225.0); allow iff elapsed >= effective_entry_start.
5. **Required Inputs:** `elapsed_sec`
6. **Entry Conditions:** Window elapsed time elapsed_sec >= 225.0 seconds.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Trims highest-uncertainty [180s..225s) minutes to reduce variance.
9. **Potential Weaknesses:** Shortens available opportunity window and can miss early stable trends.
10. **Model Compatibility:** Overwrites early start of M04_Wide180/M05_180_245/M06_200_255; redundant on M12_240_280.
11. **Compatibility with Other Rules:** Pairs cleanly with all other non-window-boundary rules.
12. **Potential Conflicts:** Tightens window sharply if combined simultaneously with R01_End245 (leaves 225..245 only).
13. **Computational Complexity:** `O(1)`

#### `R13_Cap094` (`R13`) - Maximum Entry Ask Cap <= 0.94 [Existing (`R13_Cap094`)]
1. **Rule ID:** `R13_Cap094` (short code `R13`, legacy `R13_Cap094`)
2. **Rule Name:** Maximum Entry Ask Cap <= 0.94
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** effective_price_max = min(model.price_max, 0.94); allow iff best_ask <= effective_price_max.
5. **Required Inputs:** `clob_best_ask`
6. **Entry Conditions:** Target side CLOB best ask <= $0.94.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Caps extreme negative payoff asymmetry (risking $0.95-$0.96 to make $0.04-$0.05).
9. **Potential Weaknesses:** Excludes safest near-lock [0.95, 0.96] trades that contribute steady low-variance hits.
10. **Model Compatibility:** Compatible with all 30 models (redundant on M09_088_094).
11. **Compatibility with Other Rules:** Pairs with all non-conflicting Entry/Risk/Exit rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R14_Maker` (`R14`) - Passive Post-Only Maker Execution [Existing (`R14_Maker`)]
1. **Rule ID:** `R14_Maker` (short code `R14`, legacy `R14_Maker`)
2. **Rule Name:** Passive Post-Only Maker Execution
3. **Category:** `Entry` (stage: `execution_order`)
4. **Mathematical Logic:** Submit passive LIMIT bid at min(best_bid + tick, best_ask - tick) instead of crossing ask; zero maker fee.
5. **Required Inputs:** `clob_best_bid`, `clob_best_ask`
6. **Entry Conditions:** Normal signal conditions + maker price strictly < best_ask.
7. **Exit Conditions:** Stale quote cancelled after maker_timeout_sec if unfilled.
8. **Expected Contribution:** Saves taker fee (~0.2%-0.7%) and captures spread if queue fills.
9. **Potential Weaknesses:** Severe adverse-selection risk: fills mostly when BTC turns against the quote; misses runaway winners.
10. **Model Compatibility:** Compatible with all 30 models except M29_NetUtilitySpread (which prices taker ask-ladder impact).
11. **Compatibility with Other Rules:** Requires non-aggressive fill timeout; complements R15_Retry3s.
12. **Potential Conflicts:** Conflicts with taker-assumption model M29_NetUtilitySpread and taker-markup filter R43_MidPriceSpreadCap.
13. **Computational Complexity:** `O(1) order-state handling`

#### `R15_Retry3s` (`R15`) - 3-Second Signal Cooldown & Retry [Existing (`R15_Retry3s`)]
1. **Rule ID:** `R15_Retry3s` (short code `R15`, legacy `R15_Retry3s`)
2. **Rule Name:** 3-Second Signal Cooldown & Retry
3. **Category:** `Entry` (stage: `execution_order`)
4. **Mathematical Logic:** If order submission rejected or maker timed out unfilled, enforce cooldown_sec = 3.0 before re-evaluating.
5. **Required Inputs:** `last_attempt_ts`, `current_ts`, `has_open_position`
6. **Entry Conditions:** current_ts - last_attempt_ts >= 3.0 seconds.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents rapid duplicate submission spam on transient FOK/post-only rejections while preserving window recovery.
9. **Potential Weaknesses:** May miss immediate next-tick fill if spread compresses inside 3 seconds.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Especially complementary with R14_Maker and liquidity gates R11_SprdDepth / R47_DepthCappedStake.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R16_EmaSlopeAlign` (`R16`) - Dual-Horizon EMA Slope Alignment [New (Phase 1)]
1. **Rule ID:** `R16_EmaSlopeAlign` (short code `R16`)
2. **Rule Name:** Dual-Horizon EMA Slope Alignment
3. **Category:** `Trend` (stage: `tick_confirmation`)
4. **Mathematical Logic:** ema_slope = (EMA_15s - EMA_60s); allow Up iff ema_slope > -0.5*sigma_15s, Down iff -ema_slope > -0.5*sigma_15s.
5. **Required Inputs:** `binance_ema_15s`, `binance_ema_60s`, `ewma_vol_30s`, `candidate_side`
6. **Entry Conditions:** Fast 15s EMA not steeply inverted beneath 60s EMA relative to side.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Filters counter-trend fades where BTC temporarily bounces across K inside a downtrend.
9. **Potential Weaknesses:** Lags early V-shaped reversals right after macro inflection.
10. **Model Compatibility:** Compatible with all 30 models; weak synergy with pure M18_OUMeanRev counter-trend bets.
11. **Compatibility with Other Rules:** Pairs with Confirmation, Entry, and Risk rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) incremental EMA update`

#### `R17_MacdHistFilter` (`R17`) - Sub-Minute MACD Histogram Confirmation [New (Phase 1)]
1. **Rule ID:** `R17_MacdHistFilter` (short code `R17`)
2. **Rule Name:** Sub-Minute MACD Histogram Confirmation
3. **Category:** `Trend` (stage: `tick_confirmation`)
4. **Mathematical Logic:** MACD = EMA_12s - EMA_26s; Hist = MACD - EMA_9s(MACD); require signed(Hist) >= 0.
5. **Required Inputs:** `binance_spot`, `candidate_side`
6. **Entry Conditions:** Sub-minute MACD histogram non-negative in candidate trade direction.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Ensures underlying micro-trend acceleration has not already rolled over prior to entry.
9. **Potential Weaknesses:** Three cascaded EMAs can filter too many stable low-slope drifts.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Complements R16_EmaSlopeAlign or replaces it in Trend sweeps.
12. **Potential Conflicts:** High redundancy if combined directly with R16_EmaSlopeAlign.
13. **Computational Complexity:** `O(1)`

#### `R18_KamaEfficiency` (`R18`) - Kaufman Path-Efficiency Trend Gate [New (Phase 1)]
1. **Rule ID:** `R18_KamaEfficiency` (short code `R18`)
2. **Rule Name:** Kaufman Path-Efficiency Trend Gate
3. **Category:** `Trend` (stage: `tick_confirmation`)
4. **Mathematical Logic:** ER_120s = |S_t - S_{t-120}| / sum_{i=1..120} |S_i - S_{i-1}|; allow iff ER_120s >= 0.25.
5. **Required Inputs:** `binance_1s_history_120s`
6. **Entry Conditions:** 120-second Kaufman Efficiency Ratio >= 0.25 (clean directional path vs choppy noise).
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Distinguishes clean trending windows from high-whipsaw sideways chopping sessions.
9. **Potential Weaknesses:** Quiet flat consolidations far above K can exhibit low ER even when strike is safe.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Strong complement to M19_MomentumDrift and R09_Drift020.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) sliding sum of 1s absolute deltas`

#### `R19_RocSurgeGuard` (`R19`) - Anti-Chase 10s ROC Blowoff Guard [New (Phase 1)]
1. **Rule ID:** `R19_RocSurgeGuard` (short code `R19`)
2. **Rule Name:** Anti-Chase 10s ROC Blowoff Guard
3. **Category:** `Momentum` (stage: `tick_confirmation`)
4. **Mathematical Logic:** z_roc10 = |ln(S_t / S_{t-10})| / max(sigma_ewma * sqrt(10.0), 1e-6); reject if z_roc10 > 3.5.
5. **Required Inputs:** `binance_spot_10s_ago`, `binance_spot`, `ewma_vol_30s`
6. **Entry Conditions:** Trailing 10s absolute price velocity <= 3.5 volatility standard deviations.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Avoids buying immediate post-wick extremes right before market makers snap price back.
9. **Potential Weaknesses:** Skips legitimate breakout news surges that never pull back.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Complements R20_BinanceTickAccel and R22_ZScoreOverextCap.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R20_BinanceTickAccel` (`R20`) - 5s-vs-15s Directional Impulse Acceleration [New (Phase 1)]
1. **Rule ID:** `R20_BinanceTickAccel` (short code `R20`)
2. **Rule Name:** 5s-vs-15s Directional Impulse Acceleration
3. **Category:** `Momentum` (stage: `tick_confirmation`)
4. **Mathematical Logic:** v5 = (S_t - S_{t-5})/5; v15 = (S_t - S_{t-15})/15; allow iff signed(v5) >= signed(v15) - eps.
5. **Required Inputs:** `binance_spot_history_15s`, `candidate_side`
6. **Entry Conditions:** Short-horizon 5s directional velocity not decelerating sharply below 15s velocity.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Detects early momentum exhaustion before 30s drift crosses zero.
9. **Potential Weaknesses:** Noisy on low-volume flat seconds; requires small tolerance eps.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Clean partner for R09_Drift020 and M24_HawkesOrderflow.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R21_Last10sNoReversal` (`R21`) - Final-10s Counter-Move Block [New (Phase 1)]
1. **Rule ID:** `R21_Last10sNoReversal` (short code `R21`)
2. **Rule Name:** Final-10s Counter-Move Block
3. **Category:** `Momentum` (stage: `tick_confirmation`)
4. **Mathematical Logic:** delta10 = (S_t - S_{t-10}) * (+1 if Up else -1); reject if delta10 < -0.5 * sigma_dollar_10s.
5. **Required Inputs:** `binance_spot_10s_ago`, `binance_spot`, `ewma_vol_30s`, `candidate_side`
6. **Entry Conditions:** Immediate past 10s spot change not materially moving against intended side.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Stops entries firing on trailing stale signal while BTC has already begun flipping.
9. **Potential Weaknesses:** Can reject healthy shallow pullbacks far inside profitable zone.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs well with R07_TwapLead and R35_DualFeedAgree.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R22_ZScoreOverextCap` (`R22`) - 180s VWAP Z-Score Overextension Cap [New (Phase 1)]
1. **Rule ID:** `R22_ZScoreOverextCap` (short code `R22`)
2. **Rule Name:** 180s VWAP Z-Score Overextension Cap
3. **Category:** `Mean-Reversion` (stage: `tick_confirmation`)
4. **Mathematical Logic:** z_vwap = |S_t - VWAP_180s| / max(std_180s, 1e-6); reject extreme rubber-band z_vwap > 2.8.
5. **Required Inputs:** `binance_spot`, `binance_vwap_180s`, `binance_std_180s`
6. **Entry Conditions:** Spot displacement from 180s VWAP <= 2.8 standard deviations.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Protects against short-term mean-reversion snaps back through strike after parabolic moves.
9. **Potential Weaknesses:** May clip highest-z breakout runs in strong macro news.
10. **Model Compatibility:** Compatible with all 30 models; partially embedded inside M18_OUMeanRev.
11. **Compatibility with Other Rules:** Pairs with Trend and Confirmation rules.
12. **Potential Conflicts:** Mutually overlapping with tighter Bollinger band R23_BollingerBandPullback.
13. **Computational Complexity:** `O(1) running VWAP/variance`

#### `R23_BollingerBandPullback` (`R23`) - 60s Bollinger Band Containment Gate [New (Phase 1)]
1. **Rule ID:** `R23_BollingerBandPullback` (short code `R23`)
2. **Rule Name:** 60s Bollinger Band Containment Gate
3. **Category:** `Mean-Reversion` (stage: `tick_confirmation`)
4. **Mathematical Logic:** bb_z = (S_t - SMA_60s) / max(std_60s, 1e-6); allow trade only when |bb_z| <= 2.1.
5. **Required Inputs:** `binance_spot`, `binance_sma_60s`, `binance_std_60s`
6. **Entry Conditions:** Current spot lies inside [-2.1, +2.1] sigma 60s Bollinger corridor.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Requires price to stabilize within local dispersion envelope rather than chasing band breakout.
9. **Potential Weaknesses:** Drops genuine rapid trend breaks where |bb_z| > 2.1 persists for >20s.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs cleanly with R07_TwapLead.
12. **Potential Conflicts:** Exclusive within vwap_band_cap against wider R22_ZScoreOverextCap.
13. **Computational Complexity:** `O(1) 60s circular buffer`

#### `R24_TwapSpotConvergence` (`R24`) - Spot-vs-TWAP Dispersion Convergence Cap [New (Phase 1)]
1. **Rule ID:** `R24_TwapSpotConvergence` (short code `R24`)
2. **Rule Name:** Spot-vs-TWAP Dispersion Convergence Cap
3. **Category:** `Mean-Reversion` (stage: `tick_confirmation`)
4. **Mathematical Logic:** disp_z = |spot - twap_60s| / max(spot * sigma_ewma * sqrt(60.0), 1e-6); require disp_z <= 2.2.
5. **Required Inputs:** `spot_price`, `chainlink_twap_60s`, `ewma_vol_30s`
6. **Entry Conditions:** Gap between instantaneous spot and 60s Chainlink TWAP <= 2.2 1-minute volatility sigmas.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents entering when spot has spiked violently away from trailing 60s TWAP settlement anchor.
9. **Potential Weaknesses:** Slows entry immediately after huge clean structural jumps.
10. **Model Compatibility:** Compatible with all 30 models; synergistic partner for M28_TWAPBridgeVol and R07_TwapLead.
11. **Compatibility with Other Rules:** Pairs with all non-conflicting rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R25_VolFloorDeadband` (`R25`) - Minimum Volatility Noise Floor [New (Phase 1)]
1. **Rule ID:** `R25_VolFloorDeadband` (short code `R25`)
2. **Rule Name:** Minimum Volatility Noise Floor
3. **Category:** `Volatility` (stage: `tick_confirmation`)
4. **Mathematical Logic:** allow iff ewma_vol_30s >= min_vol_per_sec (e.g., 1.5e-5 per sqrt-sec).
5. **Required Inputs:** `ewma_vol_30s`
6. **Entry Conditions:** Realized 30s EWMA volatility >= deadband minimum threshold.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents artificially inflated Brownian z-scores during artificially frozen/quiet tick periods.
9. **Potential Weaknesses:** Can block calm stable weekend grinds if threshold set too high.
10. **Model Compatibility:** Compatible with all 30 models (especially stabilizing for pure Brownian M01-M15).
11. **Compatibility with Other Rules:** Complements R10_VolSpk20 / R26_VolRatioBand (caps bottom vs top tail).
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R26_VolRatioBand` (`R26`) - Tight EWMA Vol Ratio Corridor [0.65, 1.75] [New (Phase 1)]
1. **Rule ID:** `R26_VolRatioBand` (short code `R26`)
2. **Rule Name:** Tight EWMA Vol Ratio Corridor [0.65, 1.75]
3. **Category:** `Volatility` (stage: `tick_confirmation`)
4. **Mathematical Logic:** vol_ratio = ewma_vol_30s / max(ewma_vol_180s, 1e-9); allow iff 0.65 <= vol_ratio <= 1.75.
5. **Required Inputs:** `ewma_vol_30s`, `ewma_vol_180s`
6. **Entry Conditions:** Short/long volatility ratio inside [0.65, 1.75].
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Stricter expansion of R10_VolSpk20 also rejecting sudden vol collapse (<0.65x).
9. **Potential Weaknesses:** Rejects more trades during volatility expansion transitions.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with Trend/Confirmation/Sizing rules.
12. **Potential Conflicts:** Mutually exclusive with R10_VolSpk20 (shares vol_ratio_band group).
13. **Computational Complexity:** `O(1)`

#### `R27_RealizedJumpFilter` (`R27`) - 4-Sigma Micro-Jump Cooldown Filter [New (Phase 1)]
1. **Rule ID:** `R27_RealizedJumpFilter` (short code `R27`)
2. **Rule Name:** 4-Sigma Micro-Jump Cooldown Filter
3. **Category:** `Volatility` (stage: `tick_confirmation`)
4. **Mathematical Logic:** If max_{t-15..t}(|r_1s| / sigma_1s) > 4.0, mark jump_cooldown until t + 15s.
5. **Required Inputs:** `binance_1s_returns`, `ewma_vol_180s`, `current_ts`
6. **Entry Conditions:** No >4.0 sigma 1-second jump within trailing 15 seconds.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Enforces 15-second dust-settling buffer after liquidation wicks or flash ticks.
9. **Potential Weaknesses:** Adds 15s delay that may push late-window signals past entry_end_sec.
10. **Model Compatibility:** Compatible with all 30 models; highly synergistic with M26_ChangepointVol.
11. **Compatibility with Other Rules:** Pairs smoothly with all rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R28_ImpliedRealizedGap` (`R28`) - CLOB Implied-vs-Realized Dispersion Guard [New (Phase 1)]
1. **Rule ID:** `R28_ImpliedRealizedGap` (short code `R28`)
2. **Rule Name:** CLOB Implied-vs-Realized Dispersion Guard
3. **Category:** `Volatility` (stage: `tick_confirmation`)
4. **Mathematical Logic:** mid = 0.5*(best_bid+best_ask); p_model - mid <= max_divergence (reject phantom mispricing > 0.14 unless z >= 2.2).
5. **Required Inputs:** `model_prob`, `clob_best_bid`, `clob_best_ask`, `z_score`
6. **Entry Conditions:** Model-vs-market probability gap <= 0.14 OR structural z_score >= 2.2.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Guards against stale-feed false alpha where market quotes reflect unseen real-world news.
9. **Potential Weaknesses:** Occasionally caps legitimate huge edge in broken CLOB liquidity pauses.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all Confirmation and Risk rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R29_OrderbookImbalance` (`R29`) - CLOB Top-3 Book Bid-Side Support [New (Phase 1)]
1. **Rule ID:** `R29_OrderbookImbalance` (short code `R29`)
2. **Rule Name:** CLOB Top-3 Book Bid-Side Support
3. **Category:** `Volume/Orderflow` (stage: `tick_confirmation`)
4. **Mathematical Logic:** obi = sum_top3_bid_usd / (sum_top3_bid_usd + sum_top3_ask_usd); allow iff obi >= 0.40 on target token.
5. **Required Inputs:** `clob_target_bids_top3`, `clob_target_asks_top3`
6. **Entry Conditions:** Target winning token top-3 bid depth share >= 40% (no pure ask wall smothering book).
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Avoids stepping in front of massive informed sell walls on Polymarket CLOB.
9. **Potential Weaknesses:** CLOB depth flickers fast around 270s-285s as market makers cancel quotes.
10. **Model Compatibility:** Compatible with all 30 models (partially correlated with M20_OrderbookMicroprice).
11. **Compatibility with Other Rules:** Complements R11_SprdDepth and R47_DepthCappedStake.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) over top-3 levels`

#### `R30_BinanceVolSurge` (`R30`) - Binance Minimum Activity Floor [New (Phase 1)]
1. **Rule ID:** `R30_BinanceVolSurge` (short code `R30`)
2. **Rule Name:** Binance Minimum Activity Floor
3. **Category:** `Volume/Orderflow` (stage: `tick_confirmation`)
4. **Mathematical Logic:** vol_15s = sum_{t-15..t}(buy_qty + sell_qty); allow iff vol_15s >= 0.35 * rolling_median_15s_vol.
5. **Required Inputs:** `binance_buy_qty`, `binance_sell_qty`, `rolling_median_15s_volume`
6. **Entry Conditions:** Binance 15s total traded BTC volume >= 35% of trailing baseline median.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Ensures active spot price discovery rather than dead weekend book drift.
9. **Potential Weaknesses:** Normal low-volume Asian session hours can fall just under median threshold.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R31_OFIAlignment` (`R31`) - Dual-Horizon Binance OFI Alignment [New (Phase 1)]
1. **Rule ID:** `R31_OFIAlignment` (short code `R31`)
2. **Rule Name:** Dual-Horizon Binance OFI Alignment
3. **Category:** `Volume/Orderflow` (stage: `tick_confirmation`)
4. **Mathematical Logic:** signed(OFI_5s) > 0 AND signed(OFI_30s) > -2.0 BTC in trade direction.
5. **Required Inputs:** `binance_buy_qty`, `binance_sell_qty`, `candidate_side`
6. **Entry Conditions:** Immediate 5s orderflow positive AND 30s orderflow non-negative above -2.0 BTC.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Confirms both immediate tick pressure and intermediate accumulation agree on direction.
9. **Potential Weaknesses:** More restrictive than R02_FlowGtNeg5 / R03_FlowGt0.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with Trend, Confirmation, and Exit rules.
12. **Potential Conflicts:** Mutually exclusive with single-window gates R02_FlowGtNeg5 and R03_FlowGt0.
13. **Computational Complexity:** `O(1)`

#### `R32_TrendChopGate` (`R32`) - Lo-MacKinlay Variance Ratio Chop Filter [New (Phase 1)]
1. **Rule ID:** `R32_TrendChopGate` (short code `R32`)
2. **Rule Name:** Lo-MacKinlay Variance Ratio Chop Filter
3. **Category:** `Regime` (stage: `tick_confirmation`)
4. **Mathematical Logic:** VR(4) = Var(4s return) / (4 * Var(1s return)) over 120s; allow iff VR(4) >= 0.85.
5. **Required Inputs:** `binance_1s_history_120s`
6. **Entry Conditions:** 120s Variance Ratio VR(q=4) >= 0.85 (rejects heavy mean-reverting whip regimes).
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Detects negatively autocorrelated choppy whipsaw sessions statically invisible to EWMA vol.
9. **Potential Weaknesses:** Noisy over short 120s sample when 1s returns have microstructure bid-ask bounce.
10. **Model Compatibility:** Compatible with all 30 models; do NOT pair blindly with mean-reversion fading assumptions.
11. **Compatibility with Other Rules:** Complements R18_KamaEfficiency cleanly.
12. **Potential Conflicts:** Conceptual tension with M18_OUMeanRev (which specifically targets mean-reverting regimes).
13. **Computational Complexity:** `O(1) circular variance accumulators`

#### `R33_SessionLiqFilter` (`R33`) - Dynamic Hour & Liquidity Session Gate [New (Phase 1)]
1. **Rule ID:** `R33_SessionLiqFilter` (short code `R33`)
2. **Rule Name:** Dynamic Hour & Liquidity Session Gate
3. **Category:** `Regime` (stage: `pre_entry_filter`)
4. **Mathematical Logic:** Block UTC hours {20, 21, 22} OR rolling 3-window median spread > 0.025.
5. **Required Inputs:** `window_start_ts`, `rolling_clob_median_spread`
6. **Entry Conditions:** Valid session hour AND healthy multi-window CLOB liquidity.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Generalizes fixed-hour R06_Skip20_22 with live market-maker withdrawal awareness.
9. **Potential Weaknesses:** Can stay paused for 1-2 windows after sudden liquidity recovery.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all non-session-hour rules.
12. **Potential Conflicts:** Supersedes and conflicts with static R06_Skip20_22.
13. **Computational Complexity:** `O(1)`

#### `R34_HighVolDowngrade` (`R34`) - High-Vol Quartile Price Floor Elevation [New (Phase 1)]
1. **Rule ID:** `R34_HighVolDowngrade` (short code `R34`)
2. **Rule Name:** High-Vol Quartile Price Floor Elevation
3. **Category:** `Regime` (stage: `tick_confirmation`)
4. **Mathematical Logic:** If vol_30s > high_vol_threshold (3.0e-4/s), tighten dynamic price_min = max(price_min, 0.89).
5. **Required Inputs:** `ewma_vol_30s`, `clob_best_ask`
6. **Entry Conditions:** Standard floor in normal vol; elevated >= $0.89 floor when volatility exceeds top quartile.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Preserves calm-market fill volume while raising safety margin strictly during volatile hours.
9. **Potential Weaknesses:** Fewer trades when volatile regime already offers high edge near 0.86.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs cleanly with R04_Floor087 and R42_TighterLateWindow.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R35_DualFeedAgree` (`R35`) - Chainlink + Binance Dual-Feed Agreement [New (Phase 1)]
1. **Rule ID:** `R35_DualFeedAgree` (short code `R35`)
2. **Rule Name:** Chainlink + Binance Dual-Feed Agreement
3. **Category:** `Confirmation` (stage: `tick_confirmation`)
4. **Mathematical Logic:** signed(chainlink_spot - K) >= 3.0 AND signed(binance_spot - K) >= 3.0.
5. **Required Inputs:** `chainlink_spot`, `binance_spot`, `window_strike_K`, `candidate_side`
6. **Entry Conditions:** Both Chainlink spot and Binance spot simultaneously >= $3.00 on winning side of strike K.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents cross-exchange desync whipsaws when Binance spikes past K while Chainlink lags on wrong side.
9. **Potential Weaknesses:** Delays entry by 1-3 seconds until Chainlink heartbeat catches up.
10. **Model Compatibility:** Compatible with all 30 models; high-value safety guard for M13_BnLead / M19 / M23.
11. **Compatibility with Other Rules:** Pairs smoothly with R07_TwapLead.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R36_PersistentSideHold` (`R36`) - 15s Continuous Side-of-Strike Hold [New (Phase 1)]
1. **Rule ID:** `R36_PersistentSideHold` (short code `R36`)
2. **Rule Name:** 15s Continuous Side-of-Strike Hold
3. **Category:** `Confirmation` (stage: `tick_confirmation`)
4. **Mathematical Logic:** hold_duration_sec = continuous time current candidate side remained strictly beyond K; require >= 15.0s.
5. **Required Inputs:** `spot_price`, `window_strike_K`, `current_ts`, `candidate_side`
6. **Entry Conditions:** Spot has continuously stayed on candidate side of strike K for >= 15.0 seconds.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Eliminates pin-risk coin-flip entries right as price oscillates back and forth across strike K.
9. **Potential Weaknesses:** Lags late breakouts that cross strike around t=250s.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Complements R07_TwapLead and R35_DualFeedAgree.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) timestamp tracker`

#### `R37_CrossBookMidCheck` (`R37`) - Up+Down CLOB Parity Integrity Check [New (Phase 1)]
1. **Rule ID:** `R37_CrossBookMidCheck` (short code `R37`)
2. **Rule Name:** Up+Down CLOB Parity Integrity Check
3. **Category:** `Confirmation` (stage: `tick_confirmation`)
4. **Mathematical Logic:** parity_sum = up_mid + down_mid; allow iff 0.96 <= parity_sum <= 1.04 AND max_feed_age_ms <= 2500.
5. **Required Inputs:** `clob_up_mid`, `clob_down_mid`, `feed_ages_ms`
6. **Entry Conditions:** Binary complementary books sum within [0.96, 1.04] and feeds fresh <= 2.5s.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Detects one-sided frozen Polymarket websocket updates or stale cross-book corruption.
9. **Potential Weaknesses:** Can reject brief moments when one side updates 100ms ahead of counterpart.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Universal feed hygiene check; pairs with all rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R38_ConsecLossCooldown` (`R38`) - 2-Loss Consecutive Window Cooldown [New (Phase 1)]
1. **Rule ID:** `R38_ConsecLossCooldown` (short code `R38`)
2. **Rule Name:** 2-Loss Consecutive Window Cooldown
3. **Category:** `Risk-Management` (stage: `session_risk`)
4. **Mathematical Logic:** On consec_losses >= 2, skip next 2 resolved 5-minute windows (10-min cooling period) then reset.
5. **Required Inputs:** `consecutive_losses`, `windows_since_last_loss`
6. **Entry Conditions:** Consecutive loss streak < 2 OR cooldown windows >= 2 already elapsed.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Breaks tilt/regime-clustering streaks during sudden adverse turbulence without permanent shutdown.
9. **Potential Weaknesses:** Can skip immediate rebound winner after 2 isolated variance losses.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with C02-C10 compounding and all Entry/Exit rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R39_DailyLossBrake` (`R39`) - Daily Intraday Drawdown Soft Brake (-8%) [New (Phase 1)]
1. **Rule ID:** `R39_DailyLossBrake` (short code `R39`)
2. **Rule Name:** Daily Intraday Drawdown Soft Brake (-8%)
3. **Category:** `Risk-Management` (stage: `session_risk`)
4. **Mathematical Logic:** intraday_dd = (day_pnl_usd / max(day_start_equity, 1.0)); halt remaining day if intraday_dd <= -0.08.
5. **Required Inputs:** `day_realized_pnl_usd`, `day_start_equity_usd`
6. **Entry Conditions:** Intraday realized loss better than -8.0% of start-of-day equity.
7. **Exit Conditions:** N/A (resets at UTC midnight).
8. **Expected Contribution:** Hard worst-case daily tail loss floor preventing catastrophic bad-day bleed.
9. **Potential Weaknesses:** If triggered early on a small $10 account (-$0.80 = 1 loss), blocks rest of day -> floor uses max($2.00, 8%).
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Complements C06/C08/C10 compounding cleanly.
12. **Potential Conflicts:** Overlaps monotonically with C10_DailyRiskCapOverlay (stacking works safely via stricter min).
13. **Computational Complexity:** `O(1)`

#### `R40_MaxTradesPerHourCap` (`R40`) - Rolling 1-Hour Frequency Cap (<= 8) [New (Phase 1)]
1. **Rule ID:** `R40_MaxTradesPerHourCap` (short code `R40`)
2. **Rule Name:** Rolling 1-Hour Frequency Cap (<= 8)
3. **Category:** `Risk-Management` (stage: `session_risk`)
4. **Mathematical Logic:** count(trades inside [t-3600, t]) < 8.
5. **Required Inputs:** `recent_trade_timestamps`, `current_ts`
6. **Entry Conditions:** Strictly fewer than 8 entries executed during trailing 60 minutes.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Caps hourly cluster exposure during back-to-back volatile windows.
9. **Potential Weaknesses:** Leaves profitable calm streaks untapped if >8 out of 12 hour-windows trigger.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) bounded deque (len <= 12)`

#### `R41_SlippageBufferGate` (`R41`) - Depth-Walked Slippage & Margin Gate [New (Phase 1)]
1. **Rule ID:** `R41_SlippageBufferGate` (short code `R41`)
2. **Rule Name:** Depth-Walked Slippage & Margin Gate
3. **Category:** `Risk-Management` (stage: `tick_confirmation`)
4. **Mathematical Logic:** vwap_fill = walk_ask_book(target_stake); allow iff model_prob - vwap_fill - fee(vwap_fill) >= min_edge.
5. **Required Inputs:** `model_prob`, `clob_ask_ladder`, `proposed_stake_usd`
6. **Entry Conditions:** Expected edge net of full orderbook depth walk + fee remains >= model min_edge.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Essential for compounding > $5/trade so large sizes don't cross thin levels into negative EV.
9. **Potential Weaknesses:** Requires current proposed stake from compounding sizer before final tick approval.
10. **Model Compatibility:** Compatible with all 30 models (embedded in M29_NetUtilitySpread; safe extra guard everywhere).
11. **Compatibility with Other Rules:** Strong companion for R47_DepthCappedStake and C02-C09 growth sizing.
12. **Potential Conflicts:** Cannot evaluate taker ask ladder under pure passive R14_Maker.
13. **Computational Complexity:** `O(L) top-5 ask levels`

#### `R42_TighterLateWindow` (`R42`) - Late-Window Price Floor Ramp (>= 260s) [New (Phase 1)]
1. **Rule ID:** `R42_TighterLateWindow` (short code `R42`)
2. **Rule Name:** Late-Window Price Floor Ramp (>= 260s)
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** If elapsed >= 260.0, require best_ask >= max(price_min, 0.90) AND z >= max(z_min, 1.45).
5. **Required Inputs:** `elapsed_sec`, `clob_best_ask`, `z_score`
6. **Entry Conditions:** Inside [260s, entry_end]: elevated ask >= $0.90 & z >= 1.45; before 260s: model default.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Allows normal selectivity in [220s, 260s) while demanding higher lock certainty late in window.
9. **Potential Weaknesses:** Reduces late-window marginal fills.
10. **Model Compatibility:** Redundant/unused on models ending <= 260s (M05_180_245, M06_200_255); strong on [220..285s] models.
11. **Compatibility with Other Rules:** Pairs with non-early-cutoff rules.
12. **Potential Conflicts:** Conflicts with R01_End245 (which already shuts off all entries at 245s) and M05_180_245.
13. **Computational Complexity:** `O(1)`

#### `R43_MidPriceSpreadCap` (`R43`) - Taker Half-Spread Markup Limit (<= 0.015) [New (Phase 1)]
1. **Rule ID:** `R43_MidPriceSpreadCap` (short code `R43`)
2. **Rule Name:** Taker Half-Spread Markup Limit (<= 0.015)
3. **Category:** `Entry` (stage: `tick_confirmation`)
4. **Mathematical Logic:** half_spread = best_ask - 0.5*(best_bid + best_ask); allow iff half_spread <= 0.015.
5. **Required Inputs:** `clob_best_bid`, `clob_best_ask`
6. **Entry Conditions:** Immediate taker half-spread cost <= 1.5 cents per share.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Keeps taker entry friction strictly tight without relying purely on passive maker queueing.
9. **Potential Weaknesses:** Can reject valid signals briefly when bid lags ask downward move.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs well with R11_SprdDepth.
12. **Potential Conflicts:** Conflicts with passive maker mode R14_Maker.
13. **Computational Complexity:** `O(1)`

#### `R44_DynamicProbStop` (`R44`) - Time-Gated Probability Stop-Loss (< 0.38) [New (Phase 1)]
1. **Rule ID:** `R44_DynamicProbStop` (short code `R44`)
2. **Rule Name:** Time-Gated Probability Stop-Loss (< 0.38)
3. **Category:** `Exit` (stage: `post_entry_exit`)
4. **Mathematical Logic:** While holding active position and tau >= 25s: exit via market/limit bid if model_prob < 0.38 and best_bid >= 0.15.
5. **Required Inputs:** `position_side`, `model_prob`, `elapsed_sec`, `clob_best_bid`
6. **Entry Conditions:** N/A (post-entry active trade management).
7. **Exit Conditions:** Remaining time >= 25s AND calibrated model_prob < 0.38 AND recoverable bid >= 0.15.
8. **Expected Contribution:** Recovers 20%-35% salvage value on clear mid-window reversals instead of riding to -$1.00 zero.
9. **Potential Weaknesses:** Can cut occasional dramatic final-20s comebacks early.
10. **Model Compatibility:** Compatible with all 30 models; note redundant overlap with M15_EarlyExit built-in 0.35 stop.
11. **Compatibility with Other Rules:** Can run alongside R45_ProfitLockTakeProfit; mutually exclusive stop mechanism vs R46_TrailingProbStop.
12. **Potential Conflicts:** Conflicts with R46_TrailingProbStop (dual stop ambiguity); redundant overlap with M15_EarlyExit.
13. **Computational Complexity:** `O(1) per tick while position open`

#### `R45_ProfitLockTakeProfit` (`R45`) - Near-Lock Bid Take-Profit Salvage (0.985) [New (Phase 1)]
1. **Rule ID:** `R45_ProfitLockTakeProfit` (short code `R45`)
2. **Rule Name:** Near-Lock Bid Take-Profit Salvage (0.985)
3. **Category:** `Exit` (stage: `post_entry_exit`)
4. **Mathematical Logic:** If active position best_bid >= 0.985 and net_bid_after_fee >= entry_price + 0.75*(1 - entry_price) with tau >= 25s, sell early.
5. **Required Inputs:** `clob_best_bid`, `entry_price`, `elapsed_sec`
6. **Entry Conditions:** N/A (post-entry profit lock).
7. **Exit Conditions:** Bid reaches >= $0.985 with >= 25s remaining, locking >= 75%+ of max profit eliminating last-second tail risk.
8. **Expected Contribution:** Monetizes near-certain winners early when market pays 98.5c+, avoiding black-swan final-15s flips.
9. **Potential Weaknesses:** Gives up ~1.5 cents theoretical EV minus small sell fee when holding to settlement wins.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs cleanly with R44_DynamicProbStop OR R46_TrailingProbStop.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1)`

#### `R46_TrailingProbStop` (`R46`) - Peak-Probability Trailing Drawdown Stop [New (Phase 1)]
1. **Rule ID:** `R46_TrailingProbStop` (short code `R46`)
2. **Rule Name:** Peak-Probability Trailing Drawdown Stop
3. **Category:** `Exit` (stage: `post_entry_exit`)
4. **Mathematical Logic:** Track peak_prob = max(peak_prob, model_prob); exit if peak_prob - model_prob >= 0.28 AND best_bid - model_prob >= 0.05 with tau >= 20s.
5. **Required Inputs:** `model_prob`, `peak_post_entry_prob`, `clob_best_bid`, `elapsed_sec`
6. **Entry Conditions:** N/A (post-entry trailing stop).
7. **Exit Conditions:** Posterior decays >= 0.28 from peak AND market bid overvalues token vs model by >= 5 cents with tau >= 20s.
8. **Expected Contribution:** Sells reversal early specifically when CLOB buyers still bid above deteriorating model probability.
9. **Potential Weaknesses:** More sensitive to vol spikes momentarily dipping model_prob.
10. **Model Compatibility:** Compatible with all 30 models except redundant/conflicting with M15_EarlyExit.
11. **Compatibility with Other Rules:** Pairs with R45_ProfitLockTakeProfit.
12. **Potential Conflicts:** Mutually exclusive with fixed-threshold stop R44_DynamicProbStop; overlaps M15_EarlyExit.
13. **Computational Complexity:** `O(1)`

#### `R47_DepthCappedStake` (`R47`) - Top-2 Ask Liquidity Depth Stake Cap (<= 35%) [New (Phase 1)]
1. **Rule ID:** `R47_DepthCappedStake` (short code `R47`)
2. **Rule Name:** Top-2 Ask Liquidity Depth Stake Cap (<= 35%)
3. **Category:** `Position-Sizing` (stage: `sizing_modifier`)
4. **Mathematical Logic:** stake_eff = min(stake_compounded, 0.35 * top2_ask_liquidity_usd); skip if stake_eff < $1.00.
5. **Required Inputs:** `clob_asks_top2`, `compounded_stake_usd`
6. **Entry Conditions:** Available capped stake >= $1.00 exchange minimum.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Prevents large compounding stakes from sweeping thin multi-level asks and blowing up fill price.
9. **Potential Weaknesses:** Limits capital velocity once account equity scales above $200 unless liquidity deepens.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Essential sizing guard alongside R41_SlippageBufferGate and C02-C10 compounding.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) over top-2 ask levels`

#### `R48_ConfidenceTierMultiplier` (`R48`) - Bounded Edge Conviction Multiplier [0.75x, 1.25x] [New (Phase 1)]
1. **Rule ID:** `R48_ConfidenceTierMultiplier` (short code `R48`)
2. **Rule Name:** Bounded Edge Conviction Multiplier [0.75x, 1.25x]
3. **Category:** `Position-Sizing` (stage: `sizing_modifier`)
4. **Mathematical Logic:** mult = 0.75 if edge < 0.030 else (1.25 if edge >= 0.055 and z >= 1.6 else 1.0); stake = clamp(base * mult, $1, max_cap).
5. **Required Inputs:** `expected_edge`, `z_score`, `compounded_stake_usd`
6. **Entry Conditions:** Model passes base edge/z thresholds.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Tilts risk slightly toward fat-margin signals without multiplying compounding engines blindly.
9. **Potential Weaknesses:** Marginal correlation if paired with Kelly sizer C03_EdgeKelly (already scales by edge -> double-edge sensitivity).
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Designed for fixed/fractional sizers (C01-C02, C04-C07, C09); redundant tilt with edge-Kelly C03_EdgeKelly.
12. **Potential Conflicts:** Not additive/recommended atop edge-Kelly C03_EdgeKelly unless strictly capped.
13. **Computational Complexity:** `O(1)`

#### `R49_AdaptiveEdgeFloor` (`R49`) - Rolling-Brier Adaptive Min-Edge Elevation [New (Phase 1)]
1. **Rule ID:** `R49_AdaptiveEdgeFloor` (short code `R49`)
2. **Rule Name:** Rolling-Brier Adaptive Min-Edge Elevation
3. **Category:** `Adaptive` (stage: `tick_confirmation`)
4. **Mathematical Logic:** brier_20 = mean_20((p_i - y_i)^2); dyn_min_edge = model.min_edge + clip(0.25 * (brier_20 - 0.08), 0.0, 0.025).
5. **Required Inputs:** `rolling_20_brier_score`, `expected_edge`
6. **Entry Conditions:** Net expected edge >= dynamically calibration-adjusted dyn_min_edge.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Automatically demands higher safety margin whenever recent probability calibration degrades.
9. **Potential Weaknesses:** Two consecutive tail losses spike trailing 20-trade Brier and tighten entries for ~15 windows.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Pairs with all non-exit and exit rules.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) 20-element ring mean`

#### `R50_RollingWinRateThrottle` (`R50`) - Trailing 20-Trade Break-Even Z-Threshold Throttle [New (Phase 1)]
1. **Rule ID:** `R50_RollingWinRateThrottle` (short code `R50`)
2. **Rule Name:** Trailing 20-Trade Break-Even Z-Threshold Throttle
3. **Category:** `Adaptive` (stage: `tick_confirmation`)
4. **Mathematical Logic:** wr_deficit = max(0, (avg_be_wr_20 - 0.02) - wr_20); dyn_z_min = model.z_min + clip(2.0 * wr_deficit, 0.0, 0.40).
5. **Required Inputs:** `rolling_20_win_rate`, `rolling_20_be_win_rate`, `z_score`
6. **Entry Conditions:** Candidate z_score >= dyn_z_min.
7. **Exit Conditions:** N/A.
8. **Expected Contribution:** Gradually tightens z-score selectivity during losing stretches instead of binary halt cliffs.
9. **Potential Weaknesses:** Can reduce sample throughput slightly during recovery.
10. **Model Compatibility:** Compatible with all 30 models.
11. **Compatibility with Other Rules:** Clean softer alternative or partner to R05_RegimeWF.
12. **Potential Conflicts:** None.
13. **Computational Complexity:** `O(1) 20-element ring accumulator`

---

## Section 4: Complete Compounding Inventory (`C01-C10`)

- **Existing (`C01-C05`, 5):** `C01_Flat1`, `C02_Smooth10`, `C03_EdgeKelly`, `C04_Vault`, `C05_VolAdapt`
- **Newly Introduced (`C06-C10`, 5):** `C06_CPPDDThrottled`, `C07_InverseRiskBudget`, `C08_EquityEMAOverlay`, `C09_FixedRatioDelta`, `C10_DailyRiskCapOverlay`

### `C01_Flat1` (`C01`) - Flat $1.00 Baseline Sizing [Existing (`C1_Flat1`)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('None (standalone)',)`
- **Mathematical Behavior:** `stake = $1.00 constant per eligible window (if equity >= $1.00).`
- **Capital Requirements:** Minimum $10.00 recommended (>=10 units); functional from $1.00.
- **Exposure Growth:** Zero compounding (linear arithmetic growth).
- **Drawdown Amplification:** None (1.0x fixed variance).
- **Losing-Streak Sensitivity:** Lowest; 3 consecutive losses cost exactly -$3.00 regardless of prior profit.
- **Recovery Requirements:** Symmetric linear recovery: N losses require ceil(N / roi_win) wins at $1.
- **Risk of Ruin:** Lowest (<0.1% at $20 initial capital and >90% win rate).
- **Execution Feasibility:** 100% Polymarket CLOB compatible ($1.00 minimum order).
- **Parameters:** `{'fixed_stake_usd': 1.0}`

### `C02_Smooth10` (`C02`) - Smoothed 10% Fractional Equity [Existing (`C2_Smooth10`)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `stake = clamp(0.10 * equity_usd, $1.00, $25.00).`
- **Capital Requirements:** $10.00-$20.00 minimum so 10% scale activates smoothly above $10 equity.
- **Exposure Growth:** Linearly proportional 10% of equity up to $250 equity ($25 cap).
- **Drawdown Amplification:** Mild geometric dampening on drawdowns; symmetric beta=0.10 variance growth.
- **Losing-Streak Sensitivity:** Moderate: 2 losses reduce equity ~19% from local peak before size shrinks.
- **Recovery Requirements:** Slight negative compounding drag (-0.9% on $10 after 1W/1L if full exposure).
- **Risk of Ruin:** Very low above $15; converges smoothly to $1.00 floor below $10.
- **Execution Feasibility:** High up to ~$25 stake; above $15 benefits from depth cap guard.
- **Parameters:** `{'fraction': 0.1, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C03_EdgeKelly` (`C03`) - Fee-Adjusted Quarter-Kelly Binary Sizer [Existing (`C3_EdgeKelly`)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `c_eff = entry_price * (1 + fee_rate); b = (1 - c_eff) / c_eff; f* = max(0, (p*(b+1) - 1) / b); stake = clamp(min(0.25*f*, 0.15) * equity, $1.00, $25.00).`
- **Capital Requirements:** $15.00+ recommended so edge discrimination distinguishes tiers above $1.00.
- **Exposure Growth:** Aggressive on high model edge (>5%), conservative on thin edge (2.5%).
- **Drawdown Amplification:** Elevated if model overestimates win probability (positive Platt miscalibration).
- **Losing-Streak Sensitivity:** High if streak clusters around miscalibrated high-edge bets.
- **Recovery Requirements:** Fastest mathematical recovery when probability calibration is accurate.
- **Risk of Ruin:** Moderate without overlay due to miscalibration tail; strictly improved by C08/C10.
- **Execution Feasibility:** Requires reliable probability calibration and L2 depth check on high stakes.
- **Parameters:** `{'kelly_fraction': 0.25, 'max_bankroll_pct': 0.15, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C04_Vault` (`C04`) - Active/Vault Profit-Ratchet Split (10% + $5 Sweep) [Existing (`C4_Vault`)]
- **Composition Role:** `base_sizer_with_ratchet` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `Active capital feeds stake = clamp(0.10 * active_equity, $1.00, $25.00); each +$5.00 net profit milestone locks $2.50 into isolated Vault reserve.`
- **Capital Requirements:** $20.00 initial optimal ($10.00 minimum active buffer).
- **Exposure Growth:** Sub-exponential dampened growth preserving permanent profit ratchet.
- **Drawdown Amplification:** Strongly bounded: worst-case blowup touches only active bucket, sparing Vault.
- **Losing-Streak Sensitivity:** Low-Moderate: active pool absorbs streak while locked Vault remains untouched.
- **Recovery Requirements:** Never loses swept milestone profits; active replenishment only if needed.
- **Risk of Ruin:** Ultra-low; capital preservation champion across Stage-4 historical evaluation.
- **Execution Feasibility:** Deployed in production CFG_0934 via CapitalManager SQLite ledger.
- **Parameters:** `{'active_fraction': 0.1, 'milestone_usd': 5.0, 'vault_sweep_ratio': 0.5, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C05_VolAdapt` (`C05`) - Volatility-Adaptive Inverse-Ratio Equity Sizer [Existing (`C5_VolAdapt`)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `scale = clamp(1.0 / max(vol_ratio, 0.50), 0.50, 1.50); stake = clamp(0.10 * equity * scale, $1.00, $25.00).`
- **Capital Requirements:** $15.00-$20.00 initial capital.
- **Exposure Growth:** Expands modestly (up to 15% equity) in calm regimes, halves (5% equity) in vol spikes.
- **Drawdown Amplification:** Inverse-vol scaling mitigates high-volatility drawdown clustering.
- **Losing-Streak Sensitivity:** Low in explosive turbulence; slightly higher exposure during sleepy calm streaks.
- **Recovery Requirements:** Clean recovery when calm trend resumes; slower recovery if high-vol persists.
- **Risk of Ruin:** Low when EWMA vol reacts promptly.
- **Execution Feasibility:** Fully live in CFG_0935.
- **Parameters:** `{'base_fraction': 0.1, 'min_scale': 0.5, 'max_scale': 1.5, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C06_CPPDDThrottled` (`C06`) - Drawdown-Throttled CPPI Cushion Sizer [New (Phase 1)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `floor = 0.75 * peak_equity; cushion = max(0.0, equity - floor); raw = 0.35 * cushion; stake = clamp(raw, $1.00, $25.00) if equity >= floor + 1.0 else $0.0 (or $1.00 recovery).`
- **Capital Requirements:** $15.00-$20.00 optimal so 25% peak cushion provides active sizing headroom.
- **Exposure Growth:** Starts near 8.75% at peak (`0.35 * 0.25 * E`) and automatically shrinks toward zero as drawdown nears -25%.
- **Drawdown Amplification:** Convex self-braking drawdown curve protecting 75% high-water floor.
- **Losing-Streak Sensitivity:** Very Low: cuts bet size exponentially into losing runs instead of flat/linear degradation.
- **Recovery Requirements:** Needs small recovery buffer if cushioned down near floor (avoids total zero lock via $1 micro-recovery option).
- **Risk of Ruin:** Near-zero theoretical ruin relative to soft 75% floor.
- **Execution Feasibility:** 100% executable; smooth clamp to exchange $1.00 floor.
- **Parameters:** `{'floor_peak_ratio': 0.75, 'cppi_multiplier': 0.35, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C07_InverseRiskBudget` (`C07`) - Loss-Probability Parity Sizer [New (Phase 1)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `loss_prob = max(0.04, 1.0 - model_prob); expected_loss_norm = 0.01 * equity / loss_prob; stake = clamp(expected_loss_norm, $1.00, min(0.15*equity, $25.00)).`
- **Capital Requirements:** $15.00-$20.00 initial capital.
- **Exposure Growth:** Allocates larger fraction to 95%+ certainty locks (~15% equity) and shrinks to ~6.7% at 85% probability.
- **Drawdown Amplification:** Equalizes expected loss per trade (`E[loss] ~= 1% equity`) across heterogeneous price bands.
- **Losing-Streak Sensitivity:** Low-Moderate: rare 96c upset hurts slightly more in dollar terms, offset by lower prior hit freq.
- **Recovery Requirements:** Balanced recovery across both 0.86 and 0.94 buckets.
- **Risk of Ruin:** Low under calibrated probability estimates.
- **Execution Feasibility:** Needs liquidity depth check R47/R41 when sizing near 15% on high-confidence 0.94 books.
- **Parameters:** `{'target_expected_loss_pct': 0.01, 'max_bankroll_pct': 0.15, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C08_EquityEMAOverlay` (`C08`) - Equity-Curve 20-Trade EMA Risk Overlay [New (Phase 1)]
- **Composition Role:** `risk_overlay` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('base_sizer', 'base_sizer_with_ratchet')`
- **Mathematical Behavior:** `gain_mult = 1.0 if equity >= ema_equity else clamp(0.50 + 0.50 * (equity / max(ema_equity, 1e-6) - 0.85) / 0.15, 0.50, 1.00); stake_final = max($1.00, round(base_stake * gain_mult, 2)).`
- **Capital Requirements:** Requires non-flat base sizer (>= $2 base stake before scaling becomes visible above $1 floor).
- **Exposure Growth:** Strictly non-expansive (`gain_mult <= 1.00`); NEVER amplifies base sizer.
- **Drawdown Amplification:** Actively suppresses drawdown prolongation when trading performance falls below 20-trade trend.
- **Losing-Streak Sensitivity:** Cuts size up to 50% during equity-curve cold streaks.
- **Recovery Requirements:** Gradually restores 1.0x base allocation as equity crosses back above EMA_20.
- **Risk of Ruin:** Strictly reduces ruin risk relative to standalone base_sizer.
- **Execution Feasibility:** Pure scalar overlay multiplier in [0.50, 1.00]; zero extra market data needed.
- **Parameters:** `{'ema_trades': 20, 'min_multiplier': 0.5, 'max_multiplier': 1.0}`

### `C09_FixedRatioDelta` (`C09`) - Ryan Jones Fixed-Ratio Delta-Step Sizer [New (Phase 1)]
- **Composition Role:** `base_sizer` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('risk_overlay',)`
- **Mathematical Behavior:** `level = floor((1.0 + sqrt(1.0 + 8.0 * max(0.0, net_profit) / delta_usd)) / 2.0); stake = clamp(level * unit_usd, $1.00, $25.00), unit=$1.00, delta=$4.00.`
- **Capital Requirements:** $10.00-$20.00 ideal starting seed (`unit=$1, delta=$4` grows $1->$2 at +$4 net, $2->$3 at +$12 net).
- **Exposure Growth:** Deliberately sub-linear sqrt-profit step function preventing rapid geometric leverage spikes.
- **Drawdown Amplification:** Extremely controlled; drops step size immediately when cumulative profit retraces step boundary.
- **Losing-Streak Sensitivity:** Very Low during early growth (high stability on $10-$50 small accounts).
- **Recovery Requirements:** Does not increase risk on drawdown; steady incremental step restoration.
- **Risk of Ruin:** Very Low due to quadratic cumulative-profit hurdle per added $1 unit.
- **Execution Feasibility:** Clean integer/dollar unit sizing natively matching $1 Polymarket granularity.
- **Parameters:** `{'unit_usd': 1.0, 'delta_usd': 4.0, 'min_stake_usd': 1.0, 'max_stake_usd': 25.0}`

### `C10_DailyRiskCapOverlay` (`C10`) - Intraday Loss-Budget & Reserve Cap Overlay [New (Phase 1)]
- **Composition Role:** `risk_overlay` | **Min Trade Size:** `$1.00` | **Compatible Partner Roles:** `('base_sizer', 'base_sizer_with_ratchet')`
- **Mathematical Behavior:** `daily_budget = max($2.00, 0.12 * peak_day_start_equity); rem_budget = max(0.0, daily_budget - day_loss_usd); stake_final = 0.0 if rem_budget < $1.00 else clamp(min(base_stake, rem_budget), $1.00, base_stake).`
- **Capital Requirements:** $10.00-$20.00+ starting bankroll.
- **Exposure Growth:** Strictly upper-capped (`stake_final <= base_stake`); protects remaining daily loss budget.
- **Drawdown Amplification:** Hard caps maximum single-day equity loss regardless of base_sizer aggression.
- **Losing-Streak Sensitivity:** Prevents tilted oversized martingale-like ruin within any single bad UTC day.
- **Recovery Requirements:** Resets cleanly at UTC midnight with intact capital.
- **Risk of Ruin:** Mathematically bounds worst-case single-day destruction.
- **Execution Feasibility:** Pure upper-bound clamp overlay; composes cleanly without ever multiplying sizes.
- **Parameters:** `{'daily_loss_pct': 0.12, 'min_daily_budget_usd': 2.0}`

---

## Section 5: Mathematical Specifications

### 5.1 Probability & Settlement Foundations (Existing Baseline vs New Extensions)
Polymarket BTC 5-minute markets settle on whether the final 60-second Chainlink settlement TWAP $T_{300} = \frac{1}{60}\int_{240}^{300} S_{\text{CL}}(u)\,du$ exceeds strike $K$.

- **Baseline Brownian-TWAP Bridge (`M01-M15`):**
$$z_t = \frac{\ln(S_t / K)}{1.15 \cdot \sigma_{\text{EWMA}} \cdot \sqrt{\tau_{\text{eff}}}}, \quad p_{\text{cal}} = \sigma\left(a \cdot \operatorname{logit}(\Phi(z_t)) + b\right)$$
- **Student-t Heavy-Tail Survival (`M16_StudentT`, $\nu=5$):**
$$z_{\nu} = \sqrt{\frac{\nu}{\nu - 2}} \cdot \frac{\ln(S_t / K)}{\sigma_{\text{EWMA}}\sqrt{\tau_{\text{eff}}}}, \quad p = \sigma\left(a \cdot \operatorname{logit}(F_{\nu}(z_{\nu})) + b\right)$$
- **Parkinson Range Volatility (`M17_ParkinsonRange`, 5s high-low bars):**
$$\hat{\sigma}_P^2 = \frac{1}{4 W \ln 2 \cdot \Delta t} \sum_{i=1}^{W} \left(\ln\frac{H_i}{L_i}\right)^2, \quad \Delta t = 5\text{s}$$
- **Ornstein-Uhlenbeck Mean-Reversion Bridge (`M18_OUMeanRev`):**
$$\mathbb{E}[X_T | X_t] = X_{\text{eq}} + (X_t - X_{\text{eq}}) e^{-\theta \tau_{\text{eff}}}, \quad \operatorname{Var}[X_T | X_t] = \frac{\sigma^2}{2\theta}\left(1 - e^{-2\theta\tau_{\text{eff}}}\right)$$
- **Bounded Momentum Drift (`M19_MomentumDrift`):**
$$z_t = \frac{\ln(S_t/K) + \operatorname{clip}(\rho \hat{\mu}_{15\text{s}} \tau_{\text{eff}},\, -0.6\sigma\sqrt{\tau_{\text{eff}}},\, +0.6\sigma\sqrt{\tau_{\text{eff}}})}{1.15\sigma\sqrt{\tau_{\text{eff}}}}, \quad \rho = 0.25$$
- **CLOB Microprice & Skew Imbalance (`M20_OrderbookMicroprice`):**
$$M = \frac{Q_{\text{ask}} P_{\text{bid}} + Q_{\text{bid}} P_{\text{ask}}}{Q_{\text{bid}} + Q_{\text{ask}}}, \quad p_{\text{fair}} = 0.70\, p_{\text{brownian}} + 0.30\,\operatorname{clamp}(M, 0.01, 0.99)$$
- **Online L2 Logistic (`M21_OnlineLogistic`):**
$$P(Y=1|\mathbf{x}_t) = \sigma(\mathbf{w}^\top \mathbf{x}_t), \quad \min_{\mathbf{w}} \sum_{i} \ell_{\log}(y_i, \mathbf{w}^\top \mathbf{x}_i) + \frac{\lambda}{2}\|\mathbf{w}\|_2^2$$
- **Bayesian Beta-Binomial Empirical Calibration (`M22_BetaBinomial`):**
$$\alpha_{\text{post}} = \kappa p_{\text{prior}} + W_{\text{cell}}, \quad \beta_{\text{post}} = \kappa(1-p_{\text{prior}}) + L_{\text{cell}}, \quad \hat{p} = \mathbb{E}[p] - 0.5\operatorname{Std}[p]$$
- **2-State Kalman Cross-Venue Basis (`M23_KalmanBasisLead`):**
$$\mathbf{s}_t = \begin{bmatrix} x_t \\ b_t \end{bmatrix} = \mathbf{s}_{t-1} + \boldsymbol{\eta}_t, \quad y_{\text{CL}} = x_t + \varepsilon_{\text{CL}}, \quad y_{\text{BN}} = x_t + b_t + \varepsilon_{\text{BN}}$$
- **Hawkes Flow Intensity (`M24_HawkesOrderflow`):**
$$I_t = \sum_{t_k \le t} (q^{\text{buy}}_k - q^{\text{sell}}_k) e^{-\beta (t - t_k)}, \quad \Delta z = c_{\text{H}} \tanh(I_t / I_{\text{scale}})$$
- **Dual-Regime Mixture-of-Experts (`M25_RegimeMixture`):**
$$w_{\text{hi}} = \sigma\left(3.0\left(\frac{\sigma_{30\text{s}}}{\sigma_{180\text{s}}} - 1.35\right)\right), \quad p_{\text{mix}} = (1-w_{\text{hi}}) p_{\text{calm}} + w_{\text{hi}} p_{\text{Student-}t}$$
- **CUSUM Changepoint Volatility (`M26_ChangepointVol`):**
$$C_t = \max\left(0,\, C_{t-1} + \frac{r_t^2}{\sigma_{t-1}^2} - k_{\text{cusum}}\right); \quad C_t > h_{\text{cusum}} \implies \text{halflife} \leftarrow 8\text{s}$$
- **Cornish-Fisher Moment Expansion (`M27_CornishFisher`):**
$$z_{\text{CF}} = z + \frac{z^2-1}{6}S + \frac{z^3-3z}{24}K_{\text{ex}} - \frac{2z^3-5z}{36}S^2, \quad p = \Phi(z_{\text{CF}})$$
- **Exact Discrete 60s TWAP Settlement Integral (`M28_TWAPBridgeVol`):** For $t \in (240, 300)$ with $\alpha = (t-240)/60$ already observed:
$$T_{300} = \alpha \cdot \text{TWAP}_{[240,t]} + (1-\alpha)\cdot T_{[t,300]}, \quad \operatorname{Var}(T_{300} \mid \mathcal{F}_t) \approx S_t^2 \sigma^2 \frac{(1-\alpha)^3 \cdot 60}{3}$$
- **Depth-Adjusted Net Utility (`M29_NetUtilitySpread`) & Constrained Stacked Meta (`M30_StackedMeta`):**
$$\text{edge}_{\text{net}}(q) = p_{\text{model}} - \text{VWAP}_{\text{ask}}(q) - \text{fee}(\text{VWAP}) - \kappa\frac{p(1-p)}{D_{\text{top2}}}, \quad p_{\text{meta}} = \sum_{k=1}^{3} \alpha_k p_k \; (\alpha_k \ge 0, \sum \alpha_k = 1)$$

### 5.2 New Compounding Mathematics & Non-Multiplicative Dual Composition (`C06-C10`)
- **Dual Composition Rule (STRICTLY NON-MULTIPLICATIVE):** For a valid configuration `(base_sizer B, optional risk_overlay O)`:
$$s_{\text{final}} = \begin{cases} B(E_t, \text{state}_t) & \text{if single compounding} \\ O\big(B(E_t, \text{state}_t),\, \text{state}_t\big) \le B(E_t, \text{state}_t) & \text{if paired with overlay } O \in \{\text{C08}, \text{C10}\} \end{cases}$$
- **Drawdown-Throttled CPPI (`C06`):** $F_t = 0.75 \cdot \text{PeakEquity}_t$, $s_t = \operatorname{clamp}(0.35 \cdot \max(0, E_t - F_t),\, \$1.00,\, \$25.00)$.
- **Loss-Probability Parity (`C07`):** $s_t = \operatorname{clamp}\left(\frac{0.01 \cdot E_t}{\max(0.04, 1 - p_{\text{model}})},\, \$1.00,\, \min(0.15 E_t, \$25.00)\right)$.
- **Equity-Curve EMA Overlay (`C08`):** $g_t = 1$ if $E_t \ge \text{EMA}_{20}(E)$ else $\operatorname{clamp}(0.50 + 0.50\frac{E_t/\text{EMA}_{20} - 0.85}{0.15}, 0.50, 1.00)$; $s_{\text{final}} = \max(\$1.00, g_t \cdot s_{\text{base}})$.
- **Fixed-Ratio Delta-Step (`C09`):** $N_t = \left\lfloor \frac{1 + \sqrt{1 + 8\cdot\max(0, \text{NetProfit}_t)/\$4.00}}{2} \right\rfloor$, $s_t = \operatorname{clamp}(N_t \cdot \$1.00,\, \$1.00,\, \$25.00)$.
- **Daily Risk-Budget Cap Overlay (`C10`):** $B_{\text{day}} = \max(\$2.00, 0.12 \cdot \text{PeakDayStart})$, $R_t = \max(0, B_{\text{day}} - \text{DayLoss}_t)$, $s_{\text{final}} = 0$ if $R_t < \$1.00$ else $\min(s_{\text{base}}, R_t)$.

---

## Section 6: Compatibility Matrix

### 6.1 Model-Rule Hard Incompatibilities & Conditional Redundancies

Out of `30 x 50 = 1,500` Model-Rule pairs, **1493 pairs are compatible** (`6` flagged with benign parameter-overlap warnings), and **7 pairs are blocked**:

| Model | Rule | Status | Technical Justification |
|---|---|---|---|
| `M05_180_245` | `R42_TighterLateWindow` | **INVALID** | Rule R42_TighterLateWindow is incompatible with model M05_180_245: Redundant/unused on models ending <= 260s (M05_180_245, M06_200_255); strong on [220..285s] models. |
| `M06_200_255` | `R42_TighterLateWindow` | **INVALID** | Rule R42_TighterLateWindow is incompatible with model M06_200_255: Redundant/unused on models ending <= 260s (M05_180_245, M06_200_255); strong on [220..285s] models. |
| `M12_240_280` | `R01_End245` | **INVALID** | Rule R01_End245 is incompatible with model M12_240_280: Compatible with all models except creates ultra-narrow 5s corridor with M12_240_280 and is redundant with M05_180_245. |
| `M15_EarlyExit` | `R44_DynamicProbStop` | **INVALID** | Rule R44_DynamicProbStop is incompatible with model M15_EarlyExit: Compatible with all 30 models; note redundant overlap with M15_EarlyExit built-in 0.35 stop. |
| `M15_EarlyExit` | `R46_TrailingProbStop` | **INVALID** | Rule R46_TrailingProbStop is incompatible with model M15_EarlyExit: Compatible with all 30 models except redundant/conflicting with M15_EarlyExit. |
| `M18_OUMeanRev` | `R32_TrendChopGate` | **INVALID** | Rule R32_TrendChopGate is incompatible with model M18_OUMeanRev: Compatible with all 30 models; do NOT pair blindly with mean-reversion fading assumptions. |
| `M29_NetUtilitySpread` | `R14_Maker` | **INVALID** | Rule R14_Maker is incompatible with model M29_NetUtilitySpread: Compatible with all 30 models except M29_NetUtilitySpread (which prices taker ask-ladder impact). |
| `M05_180_245` | `R01_End245` | WARNING (Redundant) | Rule R01_End245 is redundant with M05_180_245 (already ends at 245s). |
| `M08_087_095` | `R04_Floor087` | WARNING (Redundant) | Rule R04_Floor087 is redundant on M08_087_095 (model price_min=0.87 >= 0.87). |
| `M09_088_094` | `R04_Floor087` | WARNING (Redundant) | Rule R04_Floor087 is redundant on M09_088_094 (model price_min=0.88 >= 0.87). |
| `M09_088_094` | `R13_Cap094` | WARNING (Redundant) | Rule R13_Cap094 is redundant on M09_088_094 (model price_max=0.94 <= 0.94). |
| `M12_240_280` | `R04_Floor087` | WARNING (Redundant) | Rule R04_Floor087 is redundant on M12_240_280 (model price_min=0.88 >= 0.87). |
| `M12_240_280` | `R12_Start225` | WARNING (Redundant) | Rule R12_Start225 is redundant on M12_240_280 (model entry_start=240s >= 225s). |

### 6.2 Rule-Rule Conflict Matrix & Mutual Exclusion Groups

Out of `50 * 49 / 2 = 1,225` unordered rule pairs, **1215 pairs are mutually compatible** and **10 pairs are blocked**:

| Rule A | Rule B | Conflict Type | Reason |
|---|---|---|---|
| `R01_End245` | `R42_TighterLateWindow` | `explicit` | Rules R01_End245 and R42_TighterLateWindow have an explicit technical conflict. |
| `R02_FlowGtNeg5` | `R03_FlowGt0` | `signed_flow_15s` | Rules R02_FlowGtNeg5 and R03_FlowGt0 belong to mutually exclusive group 'signed_flow_15s'. |
| `R02_FlowGtNeg5` | `R31_OFIAlignment` | `signed_flow_15s` | Rules R02_FlowGtNeg5 and R31_OFIAlignment belong to mutually exclusive group 'signed_flow_15s'. |
| `R03_FlowGt0` | `R31_OFIAlignment` | `signed_flow_15s` | Rules R03_FlowGt0 and R31_OFIAlignment belong to mutually exclusive group 'signed_flow_15s'. |
| `R06_Skip20_22` | `R33_SessionLiqFilter` | `utc_hour_filter` | Rules R06_Skip20_22 and R33_SessionLiqFilter belong to mutually exclusive group 'utc_hour_filter'. |
| `R10_VolSpk20` | `R26_VolRatioBand` | `vol_ratio_band` | Rules R10_VolSpk20 and R26_VolRatioBand belong to mutually exclusive group 'vol_ratio_band'. |
| `R14_Maker` | `R41_SlippageBufferGate` | `execution_mode` | Rules R14_Maker and R41_SlippageBufferGate have an explicit technical conflict. |
| `R14_Maker` | `R43_MidPriceSpreadCap` | `execution_mode` | Rules R14_Maker and R43_MidPriceSpreadCap have an explicit technical conflict. |
| `R22_ZScoreOverextCap` | `R23_BollingerBandPullback` | `vwap_band_cap` | Rules R22_ZScoreOverextCap and R23_BollingerBandPullback belong to mutually exclusive group 'vwap_band_cap'. |
| `R44_DynamicProbStop` | `R46_TrailingProbStop` | `prob_stop_exit` | Rules R44_DynamicProbStop and R46_TrailingProbStop belong to mutually exclusive group 'prob_stop_exit'. |

### 6.3 Compounding Compatibility Matrix (Single & Non-Multiplicative Dual Pairs)

| Primary (`C_base`) | Solo Valid? | + `C08_EquityEMAOverlay` | + `C10_DailyRiskCapOverlay` | + Any Second `base_sizer` (`C01-C07, C09`) |
|---|---|---|---|---|
| `C01_Flat1` | VALID | INVALID (C01_Flat1 cannot pair with C08_EquityEMAOverlay: fixed $1.00 floor leaves no room for non-blocking risk downscaling.) | INVALID (C01_Flat1 cannot pair with C10_DailyRiskCapOverlay: fixed $1.00 floor leaves no room for non-blocking risk downscaling.) | **INVALID** (Dual primary base sizers rejected) |
| `C02_Smooth10` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C03_EdgeKelly` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C04_Vault` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C05_VolAdapt` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C06_CPPDDThrottled` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C07_InverseRiskBudget` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |
| `C09_FixedRatioDelta` | VALID | VALID (Non-multiplicative `min`/dampen) | VALID (Daily loss cap) | **INVALID** (Dual primary base sizers rejected) |

---

## Section 7: Future Configuration Architecture

Configurations are represented as typed `ResearchConfiguration` objects built via `polybot.research.compose_configuration(model_id, rule_ids, compounding_ids)` supporting:
- **1 Model** (`M01-M30`)
- **N Compatible Rules** (`R01-R50`, zero artificial ceiling like `max_rules <= 5`; accepts 0, 1, 3, 8, or more compatible rules)
- **1 or 2 Compatible Compounding Strategies** (`1 base_sizer` OR `1 base_sizer + 1 risk_overlay`)

```python
from polybot.research import compose_configuration, CompoundingState

# Example 1: 1 Model + 1 Rule + 1 Compounding
cfg_a = compose_configuration('M01_B0', ['R03_FlowGt0'], ['C02_Smooth10'])

# Example 2: 1 Model + 2 Rules + 1 Compounding
cfg_b = compose_configuration('M13_BnLead', ['R03_FlowGt0', 'R07_TwapLead'], ['C04_Vault'])

# Example 3: 1 Model + 8 Rules (no 5-rule cap!) + 2 Non-Multiplicative Compounding
cfg_multi = compose_configuration(
    'M23_KalmanBasisLead',
    ['R07_TwapLead', 'R11_SprdDepth', 'R16_EmaSlopeAlign', 'R19_RocSurgeGuard',
     'R24_TwapSpotConvergence', 'R35_DualFeedAgree', 'R38_ConsecLossCooldown', 'R45_ProfitLockTakeProfit'],
    ['C04_Vault', 'C10_DailyRiskCapOverlay'],
)
stake_usd = cfg_multi.evaluate_stake(CompoundingState(equity_usd=90.0, peak_equity_usd=100.0, active_equity_usd=90.0, day_loss_usd=8.0))
```

---

## Section 8: Implementation Changes

All changes are isolated strictly inside the new research namespace, test suite, and documentation file. Zero live/paper trading modules were modified:

| File Path | Change Type | Purpose |
|---|---|---|
| `polybot/research/__init__.py` | New file | Public exports for registries, validation, composer, and compounding evaluation |
| `polybot/research/models.py` | New file | Canonical `ModelSpec` and `MODEL_REGISTRY` (`M01-M30`, 15 existing + 15 new) with alias resolution |
| `polybot/research/rules.py` | New file | Canonical `RuleSpec` with all 13 documented fields and `RULE_REGISTRY` (`R01-R50`, 15 existing + 35 new) |
| `polybot/research/compounding.py` | New file | `CompoundingSpec` (`C01-C10`), exact mathematical formulas, and non-multiplicative dual-compounding logic |
| `polybot/research/compatibility.py` | New file | Deterministic Model-Rule, Rule-Rule, and Compounding compatibility validation engine |
| `polybot/research/composer.py` | New file | `ResearchConfiguration` builder supporting arbitrary rule counts and strategy-config overrides |
| `tests/test_research_universe.py` | New file | Unit tests validating exact 30/50/10 counts, preservation, 13 fields, >5 rules, conflicts, and overlay math |
| `RESEARCH_UNIVERSE_EXPANSION.md` | New file | Permanent Phase 1 research expansion reference |

---

## Section 9: Verification

### Verified Phase 1 Checklist
- Registered Models: **30** (`15` existing preserved + `15` newly introduced)
- Registered Rules: **50** (`15` existing preserved + `35` newly introduced)
- Registered Compounding Strategies: **10** (`5` existing preserved + `5` newly introduced)
- Multi-rule composition verified up to `8+` simultaneous compatible rules without hard cap (`test_multi_rule_composition_has_no_arbitrary_max_five_limit`).
- Dual compounding composition (`1 base_sizer + 1 risk_overlay`) verified non-multiplicative (`test_compounding_compatibility_and_non_multiplicative_behavior`).
- Live trading configurations & EC2 production bots: **Untouched**.

### Executed Test Results
```text
1) python -m pytest tests/test_research_universe.py -v -> 6 passed in 0.18s
2) python -m pytest -q -> 246 passed, 5 skipped, 3 failed in 19.84s
   Pre-existing failures (unrelated to Phase 1 polybot.research):
   - tests/test_paper_soak.py::test_soak_canonical_growth_and_execution
   - tests/test_paper_soak.py::test_soak_milestone_activation_and_profit_split
   - tests/test_paper_soak.py::test_soak_daily_shutdown_and_option_b_release
```

### Remaining Limitations for Next Phase
- Existing `BacktestEngine` / `EdgeStrategy` execute scalar `StrategyConfig` baseline parameters (`M01-M15` + baseline `R01-R15`); Phase 2 evaluation scripts will need feature adapters (Parkinson 5s bars, OU equilibrium tracker, online logistic trainer, Kalman filter, Hawkes accumulator, and post-fill exit hooks) to execute new `M16-M30` and `R16-R50` tick-by-tick over archived windows.
- Three pre-existing legacy reversal-strategy soak assertions in `tests/test_paper_soak.py` (unrelated to `polybot/research/` or `EdgeStrategy`) remain failing in the repository as documented previously.

---

## Section 10: Future Research Instructions (Phase 2+ Protocol)

When instructed in subsequent phases to run research, discovery, and selection over the expanded `30M x 50R x 10C` universe, follow this disciplined quantitative protocol:

1. **Feature Precomputation Cache (Stage 0 Engine Optimization):**
   - Precompute window-level shared feature streams once per historical `.tar.gz` window (5s Parkinson high/low, 15s/30s/60s EMAs, Binance 5s/15s/30s OFI & Hawkes intensity, Kalman filtered basis, L1/L2 CLOB microprice & depth ladders, partial TWAP[240..t]) before sweeping configurations.
2. **Multi-Rule Discovery (Do NOT Exhaustively Enumerate $2^{50}$ Combinations):**
   - Combinatorial rule subsets exceed $10^{15}$ states. Use **Staged Greedy + Regularized Beam / Forward-Backward Feature Selection** filtered first by `validate_configuration()`.
   - Permit arbitrary compatible rule counts (1, 2, 4, 8+) ONLY when each marginal added rule demonstrates positive out-of-sample ΔSharpe / ΔNet-PnL / ΔDrawdown reduction.
3. **Mandatory Rule Ablation Testing (Leave-One-Out):**
   - Every surviving rule inside a multi-rule candidate MUST pass leave-one-out ablation across training folds; prune any rule that adds complexity without statistically meaningful marginal lift.
4. **Strict Chronological Out-of-Sample & Walk-Forward Validation:**
   - Maintain strict causal chronological splits (`Train -> Validation -> Untouched Holdout OOS`) plus expanding/rolling walk-forward folds. Never fit `M14`/`M21`/`M22`/`M30` parameters on future windows.
5. **Block-Bootstrap Monte Carlo Stress Testing (>= 10,000 Paths):**
   - Use chronological day/session block bootstrap (not naive i.i.d. trade shuffling when clustering exists) across `10,000+` paths to measure 5th-percentile return, 95th-percentile max drawdown, max consecutive losses, and ruin probability on `$10-$20` initial seed capital.
6. **Non-Multiplicative Compounding & Fee-Slippage Gate:**
   - Compare `C01-C10` + valid `(base_sizer + C08/C10)` overlays under realistic Polymarket `$1.00` min order rounding, dynamic 5m crypto fees, and depth-walked slippage (`R41` / `R47`).
7. **Iterative Elimination Pipeline:**
   - Stage 1 (Model x Core Rule screening) -> Stage 2 (Greedy/Beam Multi-Rule expansion + Ablation) -> Stage 3 (Compounding & Overlay pairing + Stress Regimes) -> Stage 4 (Final OOS + 10k-path Monte Carlo Committee Selection).
