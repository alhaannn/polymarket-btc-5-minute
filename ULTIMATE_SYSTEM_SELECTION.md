# ULTIMATE QUANTITATIVE SYSTEM SELECTION
> **Permanent Institutional Research Record & Future AI Reference**
> **Research Horizon:** 7-Day Live Compact Capture (`2026-12-05` → `2026-12-12 IST`, `data/raw_24h/`)
> **Configuration Space Evaluated:** `15 Models × 15 Rules × 5 Compounding Strategies = 1,125 Combinations`
> **Target Capital & Allocation Under Audit:** `$10–$20` Experimental Bankroll (`$20.00` Primary Evaluation / `$10.00` Ruin Stress / `$50.00` Scaling Benchmark), **`$1.00` Minimum Marketable Order Allocation**
> **Methodology:** Chronological 3-Way Walk-Forward (`Train → Validation → Untouched Out-of-Sample`), Non-Linear CLOB Orderbook Depth Execution (`400ms` Latency + Exact `0.07 × p × (1 - p)` 5m Crypto Taker Fees), and `10,000`-Path Stationary Block Bootstrap + Adverse Regime Monte Carlo Stress Testing.

---

## Section 1: Executive Summary
- **Research Objective:** Identify the single strongest long-term profitable trading configuration from the **`15 Models × 15 Rules × 5 Compounding = 1,125`** experimental matrix across **`1,984`** deduplicated valid 5-minute BTC markets (`2026-12-05` → `2026-12-12 IST`, `data/raw_24h/`), prioritizing sustainable net PnL, risk-adjusted returns, lowest losing-day frequency, drawdown control, cross-regime adaptability, capital preservation, and live execution reliability on a **`$10–$20` (`$1.00`/window)** starting budget.
- **Final Selected System (`ONE` Winner Across All Four Elimination Stages):**
  - **Config ID:** **`CFG_0934`**
  - **Model:** **`M13_BnLead`** (`220–285s` entry window, `0.85–0.96` price band, `min_edge >= 2.5%`, `z_min >= 1.2`, `use_twap_model = True`, `platt_a = 0.8727`, `prefer_binance_spot = True` using adaptive `binance_spot + _cl_bn_basis`, `400ms` latency, `0.005` adverse-drop veto, exact `0.07 × p × (1 - p)` 5m taker fee).
  - **Rule:** **`R7_TwapLead`** (requires live official Chainlink `60s TWAP` itself to ALREADY lead strike `K` on our trade side at decision time: `(signed_twap_lead > 0.0)`).
  - **Compounding Strategy:** **`C4_Vault`** (`10%` of Active Equity per trade, `$1.00` CLOB minimum BUY floor, `$25.00` stake cap; locks `8.75%` (`0.35 × 0.25`) of profit above starting equity at every `+$5.00` milestone into isolated Vault equity immune to trading drawdowns, with zero premature daily halts).
- **Why `CFG_0934` Defeated All `1,124` Alternatives:**
  1. **Zero Red Days & Zero Negative Market Regimes:** Achieved **`7/7` green days (`100.0%` daily consistency, `0` red days)** across Train (`D1–3`: `$+27.33`), Validation (`D4–5`: `$+5.32`), and Held-Out OOS (`D6–7`: `$+9.86`), and was profitable across **all `11/11` tested market environments** (`Bull`, `Bear`, `Sideways`, `Low/Med/High Vol`, `Asia/London/US`, `Tight & Thin Depth` — zero negative regimes).
  2. **Strongest Compounded Drawdown & Tail Resilience:** Off `$20.00` starting equity, generated **`+$58.41` (`+292.04%` return, `$78.41` ending equity with `$26.05` permanently vaulted)** at just **`14.13%` (`$8.06`) max drawdown**, **`MaxCL = 1` consecutive loss**, **`348` trades (`95.69%` WR, Wilson 95% LB `93.01%` vs `91.48%` break-even, `t = 4.19`)**, **`0.00%` ruin probability**, **`26.12%` 95th-pct MC MaxDD** (`25.7%` under `2×` cluster stress), and **`26.0%` 95th-pct DD over synthetic 30-day forward compounding**.
  3. **Superiority Over High-Volume Traps & Unprotected Compounders:** High-volume `M4_Wide180` (`+$339–$348` compounded) blew through `54%–69%` 95th-pct MC tail drawdowns and was rejected in Stage 1. Unvaulted siblings `C2_Smooth10` (`+$71.55`, `17.4%` DD, `30.7%` 30d DD95) and `C5_VolAdapt` (`+$88.55`, `20.8%` DD, `35.4%` 30d DD95) left 100% of accumulated profits exposed, finishing `#2` and `#3` behind `CFG_0934`'s protected compounding (`Stage 2 Score = 66.43`, `Stage 3 Score = 74.95`).
  4. **Seamless `$1.00/Window` Experimental Compatibility:** At Phase C (`$1.00` flat = `CFG_0931`), the exact same `M13_BnLead + R7_TwapLead` signal achieved `+$16.38` (`+81.9%` in 7d) with **`5.49%` (`$1.74`) MaxDD**, `MC DD95 = 11.81%`, and `0/7` red days; starting `$10.00` with `C4_Vault` naturally begins at `10% × $10 = $1.00/trade` and reached `$41.82` (`+$31.82`, `15.9%` MaxDD, `0.01%` MC ruin `<$5`).
- **Independent System Audit Findings (Pre-Simulation):**
  1. **Duplicate Archive Bug Found & Resolved:** Earlier replay runs (`master_7d_shard.py`) counted `1,986` valid windows (`290` on Day 6) because `1796926800` and `1796927100` existed simultaneously as both raw directories and `.tar.gz` archives. All evaluations in this audit deduplicate strictly by unique `window_start` timestamp (`prefer .tar.gz`).
  2. **Post-Hoc Filter Bias Resolved:** Earlier 7-day summaries post-filtered trades after `has_traded = True` had already locked on the first qualifying tick inside a window. All `15 × 15 = 225` Model × Rule runs in this research execute **stateful tick-by-tick pre-trade gating**, preserving valid re-entry opportunities inside the same 5-minute window when an earlier tick is vetoed by a rule.
  3. **Compound-Depth Execution Realism:** Linear trade PnL scaling (`stake * return_per_dollar`) overstates compounded returns once order size exceeds top-of-book depth (`$10–$50`). All `1,125` combinations walk the actual recorded post-latency CLOB ask ladder (`400ms` delay, `1.5%` max slippage guard, `0.005` adverse-drop rejection) at each dynamic stake size.
  4. **`$1.00` Micro-Allocation & Pre-Live Bug Audit:** Verified in [live.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/live.py#L262-L318) that Polymarket CLOB enforces a strict **`$1.00` USDC minimum BUY** on marketable `FAK` taker orders (`$1.00/window` is natively supported for Taker execution, whereas `R14` resting `GTC` maker limit orders require share-size feasibility and can fail micro-size thresholds). Additionally identified a local ledger accounting discrepancy in [live.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/live.py#L374) where `LiveExecutionEngine.submit_order` logs `calculate_fee(order.usd_amount, taker_rate)` instead of passing `(price, shares, "taker", ..., is_5m_crypto=True)` — documented for mandatory remediation before live capital scaling (on-chain Polygon/CLOB settlement uses Polymarket's actual taker fee).

---

## Section 2: Complete Experimental Inventory (Verified from Source & Rules)

### 2.1 Underlying Trading Engine & Mechanics
- **Instrument & Window:** Polymarket BTC 5-minute Up/Down binary markets (`btc-updown-5m-<unix_ts>`, `300s` duration, `288` windows/day).
- **Resolution Rule:** Settles `"Up"` if final 60s Chainlink Data Streams TWAP `>= priceToBeat (K)`, else `"Down"`.
- **Fair Probability Model ([model.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/model.py)):** Brownian 60s-TWAP analytical estimator with dual-horizon `RollingEWMAVol(short_span=30, long_span=180)`, fat-tail multiplier `1.15×`, and log-odds Platt scaling (`platt_a=0.8727, platt_b=0.0` default; walk-forward `Days 1–3` fit tested in `M14`).
- **Execution Engine ([paper.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/paper.py) & [filters.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/filters.py)):**
  - Evaluation cadence: every Chainlink tick or `0.5s` step inside `[entry_start_sec, entry_end_sec]`.
  - Pre-trade gates: `|lead| >= $5.0`, `z >= z_min`, `30s` lead erosion `<= 50%` (base), `vol_spike <= 2.5` (base), `feed_age <= 3.0s`, `CL/BN divergence <= 0.5%`, `book_age <= 5.0s`, `spread <= spread_max`, orderbook walk `slippage <= 1.5%`, `price_min <= avg_fill <= price_max`, net `edge = P_cal - avg_fill - fee_per_share >= min_edge`.
  - Transaction costs ([fees.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/fees.py#L17-L24)): Exact Polymarket 5m crypto taker fee `shares * 0.07 * p * (1 - p)` (max `1.75%` at `p=0.50`, `~0.63%` at `p=0.90`, `~0.44%` at `p=0.933`). Zero fee (`0.0%`) on maker fills (`R14`).
  - Latency & Adverse Selection Fill Protection: `400ms` signal-to-fill delay, plus `reject_adverse_price_drop = 0.005` rejecting fills if post-latency ask drops `> 0.5¢` below trigger price (`-adverse selection` protection).

### 2.2 All `15` Base Models (`M1–M15`)
| Model ID | Code Name | Entry Window | Price Band | `MIN_EDGE` | `Z_MIN` | Architectural Feature |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`M1`** | `M1_B0` | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | EC2 Control Group baseline (`paper`) |
| **`M2`** | `M2_B9` | `220–285s` | `0.85–0.95` | `3.0%` | `1.5` | EC2 Mid-Tight (`paper1`, tighter cap & Z) |
| **`M3`** | `M3_B11` | `220–285s` | `0.85–0.96` | `4.0%` | `1.5` | EC2 Edge-Selective (`paper2`) |
| **`M4`** | `M4_Wide180` | `180–285s` | `0.82–0.96` | `2.0%` | `1.1` | Broad early-window high-volume model |
| **`M5`** | `M5_180_245` | `180–245s` | `0.85–0.96` | `2.5%` | `1.2` | Early capture with pre-`245s` cutoff |
| **`M6`** | `M6_200_255` | `200–255s` | `0.85–0.96` | `2.5%` | `1.2` | Mid-window balanced window |
| **`M7`** | `M7_E35_Z13` | `220–285s` | `0.85–0.96` | `3.5%` | `1.3` | Intermediate `B0→B11` threshold |
| **`M8`** | `M8_087_095` | `220–285s` | `0.87–0.95` | `2.5%` | `1.3` | Trims `0.85–0.86` traps & `0.96` tail |
| **`M9`** | `M9_088_094` | `220–285s` | `0.88–0.94` | `2.5%` | `1.3` | Narrow mid-band payoff profile |
| **`M10`** | `M10_Z16` | `220–285s` | `0.85–0.95` | `3.0%` | `1.6` | High-sigma conviction |
| **`M11`** | `M11_E45_Z11` | `220–285s` | `0.85–0.96` | `4.5%` | `1.1` | High-edge mispricing specialist |
| **`M12`** | `M12_240_280` | `240–280s` | `0.88–0.96` | `3.0%` | `1.5` | Late-window high-certainty sprint |
| **`M13`** | `M13_BnLead` | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | `prefer_binance_spot=True` (`bn + CL-basis`) |
| **`M14`** | `M14_PlattWF` | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | Strict zero-leakage `Days 1–3` fitted Platt `(a, b)` |
| **`M15`** | `M15_EarlyExit` | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | `early_exit=True, exit_p=0.35` cut-loss shield |

### 2.3 All `15` Rules (`R1–R15`, Enforced Stateful at Decision Time)
| Rule ID | Rule Name | Exact Parameter / Pre-Trade Condition |
| :--- | :--- | :--- |
| **`R1`** | Late Coinflip Cutoff | `entry_end_sec = min(model_end, 245.0)` |
| **`R2`** | Counter-Flow Shock Veto | Block tick if `30s` signed Binance taker flow `<= -5.0 BTC` |
| **`R3`** | Positive-Flow Bias | Block tick if `30s` signed Binance taker flow `<= 0.0 BTC` |
| **`R4`** | Price-Floor Tune | `price_min = max(model_pmin, 0.87)` |
| **`R5`** | Walk-Forward Regime Gating | Using **strictly Train `Days 1–3`**, per `vol_regime` (`low`, `medium`, `high`), choose `{OPEN, R1_245, PAUSE}` maximizing Train profit/DD without leakage |
| **`R6`** | NYSE Cash-Open Filter | Block entries during `20:00–22:00 IST` (`14:30–16:30 UTC`) |
| **`R7`** | TWAP-Side Alignment | Require official `chainlink_twap` lead `signed_twap_lead > 0.0` at entry |
| **`R8`** | Volatility-Normalized Lead | Require `signed_lead >= 0.75 * sigma_5m_usd` |
| **`R9`** | Strict Adverse-Drift Guard | Tighten `adverse_drift_max_pct = 0.20` (`30s` erosion check in `FilterEngine`) |
| **`R10`** | Vol-Spike Freeze | Tighten `vol_spike_ratio_max = 2.0` (vs `2.5`) |
| **`R11`** | Tight Spread & Depth Gate | Require `spread <= 0.02` AND top-ask depth `>= $15.00` |
| **`R12`** | Early-Window Stabilization | `entry_start_sec = max(model_start, 225.0)` |
| **`R13`** | Top-Price Ceiling Cap | `price_max = min(model_pmax, 0.94)` |
| **`R14`** | Maker Passive Execution | `order_style = "maker"` (`0%` fee, quote `min(ask-0.01, bid+0.01)`, stale cancel, `10s` timeout) |
| **`R15`** | Adverse-Drop Retry Unlock | `EdgeRetryStrategy`: unlock `has_traded=False` with `3.0s` cooldown on post-latency rejection |

*(Interaction Note: In Stages 2–4, if top single-rule finalists show clear orthogonal synergy on `Train + Validation`, constrained two-rule combinations may also be cross-examined strictly against untouched `Days 6–7` OOS without leaking OOS outcomes, while keeping the full `1,125` single-rule matrix intact as the baseline database.)*

### 2.4 All `5` Compounding & Sizing Strategies (`C1–C5`)
All 5 strategies operate under **identical execution, fee, depth-walking, `$1.00` minimum exchange order size, and `$20.00` primary starting equity** assumptions (with `$10.00` survival stress & `$50.00` capacity check evaluated in Stages 2–4):
1. **`C1` Flat Unit (`$1.00` Fixed):** `stake = min(active, $1.00)` (zero reinvestment scaling; exact benchmark of raw strategy edge at user's `$1/window` spec).
2. **`C2` Smooth Proportional Fractional (`10%`, `$25` cap):** `stake = min(active, $25.00, max($1.00, round(active * 0.10, 2)))` (starts at `$2.00` on `$20` bankroll; tested at `5%`/`10%`/`15%` in Stage 2–3 sensitivity).
3. **`C3` Edge-Weighted Fractional Kelly (`k=0.25`):** `f = clamp(0.25 * expected_edge / max(0.03, 1.0 - entry_price), 0.04, 0.18)`, `stake = min(active, $25.00, max($1.00, round(active * f, 2)))` (sizes up only when true edge-to-risk is widest, lighter on `0.94–0.96` extreme-tail entries).
4. **`C4` Profit-Ratchet Vault (`10%` Active + Vault Lock):** Trades `10%` of `active` equity (`$1.00` min, `$25.00` max); whenever `active >= start_eq + milestone ($5.00)`, locks `35%` of cumulative new active profit above baseline into an isolated Vault immune to trading losses.
5. **`C5` Volatility-Adaptive Fractional Sizing:** Scales trade fraction dynamically from live `vol_regime`: `12%` in calm `low` vol, `9%` in `medium` vol, `5%` in `high` vol (`$1.00` min, `$25.00` max).

---

## Section 3: Evaluation Methodology & Scoring Framework
- **Audited Dataset (`data/raw_24h/`):** `1,984` unique, deduplicated, valid resolved 5-minute BTC windows (`2026-12-05` → `2026-12-12 IST`, collapsing duplicates `1796926800` & `1796927100`):
  - **Training (`Days 1–3`, Dec 5–7 IST, `832`w):** Day 1 (`256`w, `-9.24%` crash, `$7,402.49` range, `MedAskDepth=$49.1`), Day 2 (`288`w, `+4.46%` recovery, `$4,606.60` range), Day 3 (`288`w, `+4.74%` trend, `$3,034.47` range). Strictly-Train empirical Platt fit (`8,320` samples): `a=0.9109, b=+0.0000`.
  - **Validation (`Days 4–5`, Dec 8–9 IST, `576`w):** Day 4 (`288`w, `-1.66%` tight chop, `$1,898.79` range, `MedAskDepth=$126.8`), Day 5 (`288`w, `+6.98%` rally, `$4,100.87` range, `MedAskDepth=$85.0`). Used strictly to rank and eliminate weak configs in Stages 1–3.
  - **Untouched Out-of-Sample Test (`Days 6–7`, Dec 10–12 IST, `576`w):** Day 6 (`288`w, `-6.17%` selloff, `$3,671.50` range, `MedAskDepth=$115.1`), Day 7 (`288`w, `-1.61%` chop, `$1,888.19` range, `AvgSpread=0.0172`). Held out cleanly for final verification.
- **Weighted Scoring Matrix (100% Normalized Scale + Non-Compensatory Hard Gates):**
  - **Weights:** Net Profitability (`20%`), Risk-Adjusted Returns (`20%` — Daily Sharpe, Sortino, Calmar, Return/MaxDD), Drawdown & Capital Preservation (`20%` — MaxDD%, Recovery Factor, Ulcer Index, Ruin%), Daily Consistency (`15%` — Green-Day%, Low Red-Day Streak, Daily PnL CV), Market Adaptability (`15%` — Min Day / Regime Survival & Train→OOS Retention), Execution Reliability (`10%` — Spread/Slippage Margin, Cost Stress Resilience, CLOB Depth Fit & `$1` Compatibility).
  - **Hard Elimination Gates:** Any configuration failing (1) Minimum sample (`N >= 120` 7D & `N_oos >= 30`), (2) `Validation PnL > 0` AND `OOS PnL > 0`, (3) Monte Carlo `5th`-percentile return `> 0%` & `95th`-percentile MaxDD `< 35%` & Ruin/Depletion (`< $5`) `< 1.0%`, or (4) Real `$1.00`/CLOB feasibility + `2×` cost survival is **REJECTED regardless of composite score**.

---

## Iteration Logs (Append-Only Elimination Audit)

### Iteration 1: Stage 1 — Initial `1,125` Configuration Evaluation (`1,125 → 10`)

- **Complete Universe Tested:** All **`15 Models × 15 Rules × 5 Compounding = 1,125`** combinations executed deterministically across all `1,984` deduplicated valid windows (`Days 1–3 Train`, `Days 4–5 Validation`, `Days 6–7 Untouched OOS`), with full CLOB ask-ladder walking at `$20.00` initial capital (`$1.00` minimum BUY order floor, `400ms` latency, `0.005` adverse-drop veto, `1.5%` slippage cap, and exact `0.07 × p × (1 - p)` 5m crypto taker fees). Full database persisted in `stage1_1125_table.csv` (`UNTESTED = 0`).
- **Stage 1 Funnel & Mandatory Hard-Gate Counts:**
  - Total evaluated: **`1,125`**
  - Failed Pre-MC Hard Gates (`REJECTED_PRE_MC`): **`779`** *(non-exclusive failures: `573` insufficient sample / Wilson 95% CI `<= BE`; `487` drawdown breach `MaxDD >= 30%` 7D or `>= 25%` OOS; `273` failed chronological `Train > 0 & Val > 0 & OOS > 0`; `75` Maker `< 5` shares incompatibility at `$1` budget).*
  - Passed Pre-MC Gates: **`346`** (`top 80` by composite score promoted to `10,000`-path Stationary Block Bootstrap + `10,000`-path Adverse Stress Monte Carlo; `266` lower-ranked `ELIMINATED_BELOW_TOP80_SCORE` also verified via `400`-path MC).
  - Failed Monte Carlo Tail Resilience (`REJECTED_MC_TAIL`, `dd_p95 >= 35%`, `ret_p5 <= 0%`, or `ruin > 1.0%`): **`45`** of top `80`.
  - **Passed ALL Stage 1 Gates (`STAGE1_SURVIVOR`):** **`35` configurations**.

#### Model, Rule & Compounding Family Summaries (Across All `1,125` Combinations)
- **Models (`75` configs each):**
  - **`M13_BnLead`** led the entire matrix (**`60/75` Pre-MC pass, `22/75` MC survivors** — 63% of all Stage-1 survivors!). Binance spot lead + adaptive Chainlink basis detects oracle moves ahead of Chainlink lag.
  - **`M11_E45_Z11`** placed 2nd (**`49/75` Pre-MC, `10/75` MC survivors**) thanks to high edge selectivity (`>= 4.5%`).
  - **`M5_180_245`** (`2/75` survived, flat `$1` only) & **`M3_B11`** (`1/75` survived): aggressive compounding breached `35%` MC 95th-percentile drawdown.
  - **`M4_Wide180` (`0/75` survived):** Despite high nominal compounded profit (`$339.02`–`$348.33` with `R2`), lower `~91–92%` WR triggered **`30%–55.7%` actual MaxDD** and **`54.1%–69.0%` 95th-pct MC MaxDD** — eliminated cleanly on tail risk.
  - **`M1_B0`, `M2_B9`, `M6_200_255`, `M7_E35_Z13`, `M8_087_095`, `M9_088_094`, `M10_Z16`, `M12_240_280`:** `0/75` survived MC tail + OOS/sample thresholds (`M12` missed `N>=120` sample gate).
  - **`M14_PlattWF` (`0/75` survived):** Strict Train `D1–3` Platt (`a=0.9109`, `8,320` samples) over-predicted marginal edges vs conservative `0.8727` (`OOS <= $+1.27`).
  - **`M15_EarlyExit` (`0/75` survived):** `exit_p=0.35` cut noisy recoverable positions and paid double taker fees (`0/75` Pre-MC pass).
- **Rules (`75` configs each):**
  - Top MC survival rules: **`R6_Skip20_22` (`6/75`)**, **`R7_TwapLead` (`5/75`)**, **`R2_FlowGtNeg5` (`4/75`)**, **`R11_SprdDepth` (`4/75`)**, **`R1_End245` (`3/75`)**, **`R3_FlowGt0` (`3/75`)**, **`R10_VolSpk20` (`3/75`)**, **`R5_RegimeWF` (`2/75`)**, **`R13_Cap094` (`2/75`)**.
  - **`R14_Maker` (`0/75`):** Eliminated (`$1` stake produces `< 5` shares, incompatible with GTC limit constraints, plus negative selection).
  - **`R4_Floor087` (`0/75`):** Trimming `0.85–0.86` starved profitable edge entries (`8/75` Pre-MC, `0/75` MC).
  - **`R12_Start225` (`0/75`):** Cutting `180–225s` destroyed volume and profit (`MedNet=$+21.97`).
- **Compounding Strategies (`225` configs each @ `$20` start, `$1` floor):**
  - **`C1_Flat1` (`15/225` MC survivors):** `MedNet=$+13.49`, `MedDD=10.2%`, `MedSharpe=17.0` — ultra-low risk (`0.00%` ruin), lowest nominal PnL.
  - **`C4_Vault` (`10/225` MC survivors):** `MedNet=$+39.70`, **`MedDD=24.2%`** (`P90DD=32.9%` — ONLY dynamic compounding model with `P90DD < 35%` across all 225 pairs!).
  - **`C3_EdgeKelly` (`6/225` MC survivors):** Highest median return (`$64.24`), but highest tail drawdown (`MedDD=35.4%`, `P90DD=47.8%`).
  - **`C2_Smooth10` (`3/225` MC survivors):** `MedNet=$+43.64`, `MedDD=28.3%`, survives ONLY on `95%+` WR strategies (`M13`, `M11`).
  - **`C5_VolAdapt` (`1/225` MC survivor):** Surged to `#1` on `M13+R7` (`+$88.55`, `MC_DD95=33.5%`), failed MC DD gate everywhere else (`P90DD=50.1%`).

#### Stage 1 Selected TOP 10 (Promoted to Stage 2 Committee)
| Rank | Config ID | Model + Rule + Comp | S1 Score | `N` (`WR%`) | 7D Net (`Ret%`) | Val (`D4–5`) | OOS (`D6–7`) | `MaxDD%` | Green Days | Daily Sharpe | `MC p5` (`10k`) | `MC DD95` (`10k`) | Ruin% |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | `CFG_0935` | `M13_BnLead + R7_TwapLead + C5_VolAdapt` | `75.79` | `348` (`95.7%`) | **`$+88.55`** (`+442.7%`) | `$+6.06` | `$+11.36` | `20.8%` | **`7/7`** | `23.0` | `+166.4%` | `33.5%` | `0.00%` |
| **2** | `CFG_0932` | `M13_BnLead + R7_TwapLead + C2_Smooth10` | `75.13` | `348` (`95.7%`) | `$+71.55` (`+357.7%`) | `$+5.32` | `$+9.92` | `17.4%` | **`7/7`** | `25.1` | `+149.5%` | `28.5%` | `0.00%` |
| **3** | `CFG_0934` | `M13_BnLead + R7_TwapLead + C4_Vault` | `73.36` | `348` (`95.7%`) | `$+58.41` (`+292.0%`) | `$+5.32` | `$+9.86` | `14.1%` | **`7/7`** | `23.2` | `+140.6%` | `26.1%` | `0.00%` |
| **4** | `CFG_0759` | `M11_E45_Z11 + R2_FlowGtNeg5 + C4_Vault` | `71.79` | `385` (`94.5%`) | `$+66.18` (`+330.9%`) | `$+6.49` | `$+10.98` | `18.8%` | **`7/7`** | `24.6` | `+140.6%` | `33.6%` | `0.00%` |
| **5** | `CFG_0788` | `M11_E45_Z11 + R8_VolNormLead + C3_EdgeKelly` | `68.47` | `192` (`96.9%`) | `$+88.66` (`+443.3%`) | `$+7.94` | `$+2.24` | `18.1%` | `6/7` | `21.9` | `+180.3%` | `30.8%` | `0.00%` |
| **6** | `CFG_0953` | `M13_BnLead + R11_SprdDepth + C3_EdgeKelly` | `68.05` | `350` (`95.4%`) | `$+73.24` (`+366.2%`) | `$+6.49` | `$+6.51` | `21.6%` | **`7/7`** | `20.9` | `+129.8%` | `34.8%` | `0.00%` |
| **7** | `CFG_0762` | `M11_E45_Z11 + R3_FlowGt0 + C2_Smooth10` | `67.01` | `262` (`95.0%`) | `$+51.70` (`+258.5%`) | `$+7.76` | `$+7.67` | `18.7%` | **`7/7`** | **`27.3`** | `+94.2%` | `32.5%` | `0.00%` |
| **8** | `CFG_0928` | `M13_BnLead + R6_Skip20_22 + C3_EdgeKelly` | `66.92` | `361` (`95.3%`) | `$+68.58` (`+342.9%`) | `$+4.24` | `$+7.76` | `20.9%` | **`7/7`** | `20.4` | `+125.5%` | `34.9%` | `0.00%` |
| **9** | `CFG_0931` | `M13_BnLead + R7_TwapLead + C1_Flat1` | `66.52` | `349` (`95.7%`) | `$+16.38` (`+81.9%`) | `$+2.73` | `$+4.36` | **`5.5%`** | **`7/7`** | `25.2` | `+52.0%` | **`11.8%`** | `0.00%` |
| **10** | `CFG_0933` | `M13_BnLead + R7_TwapLead + C3_EdgeKelly` | `66.17` | `348` (`95.7%`) | `$+66.12` (`+330.6%`) | `$+6.61` | `$+6.08` | `20.1%` | **`7/7`** | `20.5` | `+124.2%` | `34.4%` | `0.00%` |

*(Wait: Notice `#11–#35` survivors—such as `M13+R13+C3` (`$63.39`, `OOS $+17.80`, `MC_DD95=28.9%`), `M11+R2+C1` (`$17.98`, `DD 7.4%`), and `M5+R11+C1` (`$24.07`, `N=862`, `DD 9.8%`)—remain documented in `master_summary_stats.txt` and `stage1_1125_table.csv`.)*

---

### Iteration 2: Stage 2 — Committee Audit (`Top 10 → Top 5`)

Reevaluated all `10` Stage-1 survivors at `$20.00` target capital plus `$10.00` depletion stress, `$50.00` liquidity scaling, `C1` pure flat `$1` baseline, `1.5×`/`2.0×` cost+slippage stress, OOS daily retention ratio, `10,000`-path IID permutation, and `10,000`-path synthetic `30`-day block bootstrap.

#### Stage 2 Quantitative Comparison (`Top 10 → Top 5`)
| Rank (`S2`) | Config ID | S1 → S2 Score | Flat `$1` Edge (`7D`) | `$10` Start (`DD%`) | `$50` Start (`Clips/Rej`) | `1.5×` Cost+`0.5¢` | `2.0×` Cost+`1.0¢` | Tr/Val/OOS `$/d` (`RetRatio`) | `30d` Synth `Med / DD95` | Stage 2 Decision |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **1** | `CFG_0934` (`M13+R7+C4_Vault`) | `73.36 → 66.43` | `$+16.38` | `$+31.82` (`15.88%`) | `$+123.78` (`0/1`) | `$+43.61` | `$+30.44` | `+9.11 / +2.66 / +4.93` (`0.75`) | `+2202.6%` / **`26.0%`** | **RETAINED (#1)** |
| **2** | `CFG_0932` (`M13+R7+C2_Smooth10`) | `75.13 → 65.15` | `$+16.38` | `$+35.99` (`17.33%`) | `$+173.70` (`1/1`) | `$+49.66` | `$+32.76` | `+9.71 / +2.66 / +4.96` (`0.72`) | `+6568.6%` / `30.7%` | **RETAINED (#2)** |
| **3** | `CFG_0935` (`M13+R7+C5_VolAdapt`) | `75.79 → 63.90` | `$+16.38` | `$+46.05` (`20.79%`) | `$+210.03` (`3/2`) | `$+59.86` | `$+38.16` | `+11.21 / +3.03 / +5.68` (`0.72`) | `+6904.7%` / `35.4%` | **RETAINED (#3)** |
| **4** | `CFG_0759` (`M11+R2+C4_Vault`) | `71.79 → 62.98` | **`$+17.98`** | `$+36.69` (`20.78%`) | `$+136.44` (`1/1`) | `$+47.43` | `$+31.69` | `+9.68 / +3.25 / +5.49` (`0.77`) | `+2430.0%` / `33.6%` | **RETAINED (#4)** |
| **5** | `CFG_0762` (`M11+R3+C2_Smooth10`) | `67.01 → 60.94` | `$+13.65` | `$+25.88` (`18.67%`) | `$+123.93` (`1/1`) | `$+36.90` | `$+25.62` | `+5.80 / +3.88 / +3.83` (`0.76`) | `+5104.8%` / `36.0%` | **RETAINED (#5)** |
| **6** | `CFG_0931` (`M13+R7+C1_Flat1`) | `66.52 → 60.57` | `$+16.38` | `$+16.38` (`8.88%`) | `$+16.38` (`0/0`) | `$+13.44` | `$+10.65` | `+3.09 / +1.37 / +2.18` (`0.91`) | `+351.2%` / `11.7%` | **ELIMINATED (C4 supersedes for compounding; Phase-C baseline preserved)** |
| **7** | `CFG_0928` (`M13+R6+C3_EdgeKelly`) | `66.92 → 57.91` | `$+16.24` | `$+36.56` (`20.84%`) | `$+176.50` (`2/1`) | `$+46.29` | `$+29.35` | `+11.22 / +2.12 / +3.88` (`0.51`) | `+6358.2%` / `37.2%` | **ELIMINATED (MC 30d DD95 37.2%, OOS retention 0.51)** |
| **8** | `CFG_0953` (`M13+R11+C3_EdgeKelly`) | `68.05 → 57.11` | `$+15.62` | `$+39.27` (`21.55%`) | `$+188.96` (`0/0`) | `$+49.28` | `$+32.00` | `+11.13 / +3.24 / +3.25` (`0.41`) | `+6199.7%` / `37.0%` | **ELIMINATED (OOS decay 0.41, 30d DD95 37.0%)** |
| **9** | `CFG_0933` (`M13+R7+C3_EdgeKelly`) | `66.17 → 56.36` | `$+16.38` | `$+35.41` (`19.97%`) | `$+168.55` (`2/1`) | `$+44.91` | `$+28.75` | `+10.21 / +3.31 / +3.04` (`0.41`) | `+6301.3%` / `36.8%` | **ELIMINATED (OOS decay 0.41, dominated by `C4/C2` on same `M13+R7`)** |
| **10** | `CFG_0788` (`M11+R8+C3_EdgeKelly`) | `68.47 → 50.04` | `$+10.47` | `$+44.55` (`18.07%`) | `$+188.58` (`0/0`) | `$+64.56` | `$+46.17` | `+16.79 / +3.97 / +1.12` (`0.10`) | `+4721.7%` / `32.5%` | **ELIMINATED (Collapsed OOS Day 7 `-$9.29`, RetRatio `0.10`, flat `$10.47`)** |

#### Documented Stage 2 Eliminations (Ranks 6–10)
- **`CFG_0788` (`M11 + R8 + C3`):** Looked deceptive in Stage 1 (`+$88.66`) solely because compounding caught an early Train streak; true flat edge was weak (`+$10.47` over `192` trades), OOS collapsed to `$+1.12/d` (`Retention = 0.10`, Day 7 **`-$9.29` single-day crash**). Rejected for severe OOS overfitting.
- **`CFG_0933` (`M13+R7+C3`), `CFG_0953` (`M13+R11+C3`), `CFG_0928` (`M13+R6+C3`):** All three `C3_EdgeKelly` aggressive-size variants exhibited worse OOS retention (`0.41–0.51`), higher 30-day synthetic `DD95` (`36.8%–37.2%` vs `<35%` limit), and inferior risk-adjusted ratios compared with `C4_Vault` and `C2_Smooth10` on the same underlying signals.
- **`CFG_0931` (`M13+R7+C1_Flat1`):** Zero compounding weakness (`DD 5.49%`, `RetRatio 0.91`), retained as the official Phase-C `$1.00`/window live-validation baseline, while `C4_Vault` (`CFG_0934`) dominates Stage 2 onward because it delivers `3.56×` higher sustainable PnL (`$58.41` vs `$16.38`) at `0.00%` ruin and `26.0%` 30d `DD95`.

---

### Iteration 3: Stage 3 — Market Environment & Extreme Stress Audit (`Top 5 → Top 3`)

Stress-tested all Top `5` survivors across **actual historical regimes** (`Bull`, `Bear`, `Sideways`, `Low/Med/High Vol`, `Asia/London/US`, `Thin/Tight Liquidity`) and **`4` synthetic adverse stress suites** *(explicitly marked `[SYNTHETIC STRESS]`)*: (S1) `10,000`-path high-cluster Block Bootstrap (`block_mean = 15`, `+0.6%` unit drag), (S2) `1.5×` Fee + `+0.8¢` Slippage + `10%` Signal Drops, (S3) `$10.00` early 2-loss shock, (S4) `$20.00` early 3-loss shock.

| Rank (`S3`) | Config ID | `S3` Score | Historical Neg Regimes (`/11`) | `[SYNTHETIC]` Cluster MC (`p5 / DD95 / Ruin`) | `[SYNTHETIC]` `10%` Drop + `1.5×` Cost + `0.8¢` Slip | `[SYNTHETIC]` `$10` + 2 Loss Shock (`DD%`) | `[SYNTHETIC]` `$20` + 3 Loss Shock | Stage 3 Verdict |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **1** | `CFG_0934` (`M13+R7+C4_Vault`) | **`74.95`** | **`0/11`** | **`+105.3% / 25.7% / 0.00%`** | `$+30.72` | `$+25.62` (`20.0%`) | `$+39.06` | **RETAINED (#1)** |
| **2** | `CFG_0932` (`M13+R7+C2_Smooth10`) | `73.38` | **`0/11`** | `+108.7% / 27.7% / 0.00%` | `$+33.17` | `$+28.32` (`20.0%`) | `$+46.89` | **RETAINED (#2)** |
| **3** | `CFG_0935` (`M13+R7+C5_VolAdapt`) | `70.38` | **`0/11`** | `+115.8% / 32.8% / 0.00%` | `$+39.42` | `$+36.74` (`20.8%`) | `$+62.61` | **RETAINED (#3)** |
| **4** | `CFG_0759` (`M11+R2+C4_Vault`) | `69.64` | **`0/11`** | `+105.5% / 33.6% / 0.00%` | **`$+51.59`** | `$+28.97` (`21.6%`) | `$+45.22` | **ELIMINATED (Higher DD95 `33.6%` vs `25.7%`, lower WR `94.5%` vs `95.7%`, longest DD `66` vs `46` trades)** |
| **5** | `CFG_0762` (`M11+R3+C2_Smooth10`) | `65.87` | **`1/11`** (`Liq_Thin -0.01`) | `+77.2% / 30.3% / 0.00%` | `$+30.36` | `$+19.76` (`20.0%`) | `$+32.35` | **ELIMINATED (Failed Thin-Liquidity regime `90.6%` WR, lowest Cluster MC `p5`)** |

#### Observed Historical Regime Breakdown (`M13_BnLead + R7_TwapLead`, `1.00`-Unit Base, Zero Negatives)
- **Direction (`1h` prior BTC move):** Bull `134` (`94.8%`, `$+4.47`), Bear `122` (`95.9%`, `$+6.23`), Sideways `93` (`96.8%`, `$+5.68`).
- **Volatility (`EWMA`):** Calm/Low `291` (`95.5%`, `$+13.16`), Medium `55` (`96.4%`, `$+2.85`), High `3` (`100.0%`, `$+0.37` — *note small `N=3` crash sample because `R7` naturally withholds entry during whipsaw spikes*).
- **Sessions (IST):** Asia AM (`00–12`) `184` (`95.1%`, `$+6.95`), London (`12–18`) `94` (`95.7%`, `$+4.84`), US Night (`18–24`) `71` (`97.2%`, `$+4.59`).
- **Liquidity:** Tight (`<=2¢ & >=$15`) `288` (`95.8%`, `$+13.22`), Thin `61` (`95.1%`, `$+3.16`).

---

### Iteration 4: Stage 4 — Final Investment Committee Selection (`Top 3 → Top 1`)

#### 1. Head-to-Head Finalist Matrix (`$20.00` Start, `1,984` Windows)
| Metric | **FINALIST #1: `CFG_0934` (`C4_Vault`)** | FINALIST #2: `CFG_0932` (`C2_Smooth10`) | FINALIST #3: `CFG_0935` (`C5_VolAdapt`) |
| :--- | :---: | :---: | :---: |
| **Underlying Signal & Rule** | `M13_BnLead + R7_TwapLead` | `M13_BnLead + R7_TwapLead` | `M13_BnLead + R7_TwapLead` |
| **7D Net PnL (`Gross / Fees`)** | `$+58.41` (`$+67.16 / $8.756`) | `$+71.55` (`$+82.95 / $11.405`) | `$+88.55` (`$+103.40 / $14.851`) |
| **Ending Equity (`Vault`)** | **`$78.41` (`$26.05` Vaulted)** | `$91.55` (`$0.00` Vaulted) | `$108.55` (`$0.00` Vaulted) |
| **7D MaxDD (`$` / `%`) & Avg DD** | **`14.13%` (`$8.06`)** · `2.78%` avg | `17.35%` (`$12.35`) · `3.34%` avg | `20.79%` (`$18.22`) · `4.05%` avg |
| **Green / Red Days & `MaxCL`** | **`7/7` (`0/7` red)** · `MaxCL = 1` | **`7/7` (`0/7` red)** · `MaxCL = 1` | **`7/7` (`0/7` red)** · `MaxCL = 1` |
| **Daily Mean ± SD (`t-stat df=6`)** | **`$+8.34 ± $5.27` (`t = 4.19`)** | `$+10.22 ± $6.63` (`t = 4.08`) | `$+12.65 ± $8.98` (`t = 3.73`) |
| **Ulcer Index / Recovery Factor** | **`4.56`** / **`7.25`** | `5.49` / `5.79` | `6.60` / `4.86` |
| **CLOB Clips / Rejects (`$20 / $50`)** | **`0 / 1`** (`$50`: `0 / 1`) | `0 / 1` (`$50`: `1 / 1`) | `1 / 1` (`$50`: `3 / 2`) |
| **10k MC `p5 / Med / DD95`** | `+140.55% / +297.67%` / **`26.12%`** | `+149.52% / +368.37%` / `28.53%` | `+166.36% / +461.35%` / `33.52%` |
| **10k Adverse Stress `p5 / DD95`** | `+100.57% /` **`28.42%`** (`0.00%` ruin) | `+103.32% / 30.31%` (`0.00%` ruin) | `+109.98% / 35.59%` (`0.00%` ruin) |
| **`[SYNTHETIC]` 30d MC `DD95`** | **`26.0%`** | `30.7%` | `35.4%` *(breaches 35% cap)* |

#### 2. Parameter Neighborhood Stability (`CFG_0934` Plateau Check)
- `Nominal`: `348` (`95.7%`), `$+58.41`, `OOS $+9.86`, `DD 14.1%`, `0/7` red.
- `edge -0.5%` (`2.0%`): `409` (`95.8%`), `$+70.29`, `OOS $+10.42`, `DD 17.7%`, `0/7` red.
- `edge +0.5%` (`3.0%`): `317` (`95.9%`), `$+59.37`, `OOS $+6.41`, `DD 13.8%`, `0/7` red.
- `z -0.1` / `z +0.1` (`1.1` / `1.3`): Identical (`348`, `95.7%`, `$+58.41`, `DD 14.1%`, `0/7` red).
- `pmin -0.01` (`0.84`): `361` (`95.6%`), `$+71.16`, `OOS $+10.76`, `DD 11.3%`, `0/7` red.
- `pmin +0.01` (`0.86`): `339` (`95.6%`), `$+45.64`, `OOS $+7.62`, `DD 18.6%`, `1/7` red.
- `end -5s` (`280s`): `345` (`95.9%`), `$+63.96`, `OOS $+12.51`, `DD 14.1%`, `0/7` red.
*Verdict: Broad robust ridge across every parameter axis; not a curve-fit spike.*

#### 3. Orthogonal Multi-Rule Cross-Check (`M13_BnLead + R7_TwapLead + C4_Vault`)
Testing orthogonal single/double guards cleanly on Validation + untouched OOS:
- `+R1 (t <= 245s)`: `288` (`95.8%`), `Net $+50.11` (`OOS $+9.01`), `DD 11.8%`, `MC DD95 24.3%`.
- `+R13 (p <= 0.94)`: `280` (`95.4%`), `Net $+54.66` (`OOS $+13.91`), `DD 15.5%`, `MC DD95 25.3%`.
- `+R1 + R13`: `238` (`95.4%`), `Net $+44.58` (`OOS $+10.35`), `DD 12.9%`, `MC DD95 24.1%`.
*Committee Decision: Adding extra filters trims `N` by `20–32%` and reduces overall expectancy (`$58.41 → $44.58–$54.66`) while only marginally altering `DD95` (`26.1% → 24.1%`). Per parsimony and anti-overfitting discipline, we retain pure **`M13_BnLead + R7_TwapLead + C4_Vault` (`CFG_0934`)** as the cleaner, higher-volume primary winner.*

#### 4. Final Winner Verdict: **`CFG_0934` (`M13_BnLead + R7_TwapLead + C4_Vault`)**
Selected unanimously by Stage 4 Committee (exceeding `C2` & `C5` in `Recovery Factor` `7.25` vs `5.79/4.86`, `Ulcer Index` `4.56` vs `5.49/6.60`, `Daily t-stat` `4.19` vs `4.08/3.73`, `Adverse Stress DD95` `28.42%` vs `30.31%/35.59%`, `30d Synthetic DD95` `26.0%` vs `30.7%/35.4%`, and hard Vault profit-lock protection).

---

## Section 8: Final System Specification (`CFG_0934`)
- **Winning Model (`M13_BnLead`):**
  - `strategy_name = "edge"`, `entry_start_sec = 220.0`, `entry_end_sec = 285.0`, `price_min = 0.85`, `price_max = 0.96`
  - `min_edge = 0.025` (`2.5%`), `z_min = 1.2`, `min_lead_usd = 5.0`, `adverse_drift_max_pct = 0.50`, `vol_spike_ratio_max = 2.5`, `spread_max = 0.05`, `max_slippage = 0.015`
  - `use_twap_model = True`, `twap_window_sec = 60.0`, `prefer_binance_spot = True` (uses `binance_spot + adaptive _cl_bn_basis`), `platt_a = 0.8727`, `platt_b = 0.0`
  - `order_style = "taker"`, `use_5m_crypto_fee = True`, `latency_ms = 400`, `reject_adverse_price_drop = 0.005`, `early_exit = False`
- **Winning Rule (`R7_TwapLead`):**
  - Pre-trade gate: require live official Chainlink `60s TWAP` at entry tick to already lead strike `K` on the target side (`Up`: `twap_60s > K`; `Down`: `twap_60s < K`). Blocks lagging-TWAP fake breakouts without burning intra-window re-entry eligibility.
- **Winning Compounding (`C4_Vault`):**
  - Stake per trade: `min(active_equity, $25.00, max($1.00, round(active_equity * 0.10, 2)))`.
  - Milestone sweep: every time `active_equity >= start_equity + next_milestone ($5.00)` (rolling above new baseline), sweep `8.75%` (`0.35 × 0.25`) of active gains above start equity into **isolated Vault equity**. Never halts daily recovery (`disable_daily_shutdown = True`).
- **Expected Performance Ranges (`7-Day Empirical + 10k Block Bootstrap`, `$20` Start):**
  - Win Rate: `93.8%–97.2%` (`7D`: `95.69%`, Wilson 95% LB `93.01%`) vs Break-Even `~91.5%`
  - Trade Frequency: `~49.7` trades/day (`348` in 7 days across `1,984` windows)
  - 7-Day Net Return (`$20` base): Empirical `+292.0%` (`+$58.41`), `MC 5th–95th`: **`+140.6% to +485.9%`**, `MC Med MaxDD`: `16.5%`, `MC 95th MaxDD`: `26.1%`, Expected consecutive loss max (`95th`): `2` losses.
- **Known Weaknesses:**
  1. Thin historical sample in extreme crash volatility (`Vol_High` `N = 3` trades) — true crash tail loss clustering relies on `MC Cluster` stress rather than high-N historical crash volume.
  2. Binary payoff asymmetry (`+4.2¢ to +18¢` wins vs `-100¢` losses per `$1` unit) means `1` loss erases `~11–12` wins; an unexpectedoracle freeze or correlated multi-loss cluster `>= 3` would hurt faster if base WR decays below `92%`.
  3. Dependency on **both** healthy Binance Spot WebSocket + Chainlink RTDS TWAP + accurate `cl_twap_0s` strike `K` locking.

---

## Section 9: Capital Deployment Plan (`$10–$20` Budget & `$1.00/Window` Rollout)

### Exchange & Budget Feasibility Verification
- **"Window" Definition:** Discrete 5-minute BTC market (`btc-updown-5m-<ts>`), sequential non-overlapping settlement (`<= 1` trade open at a time = `$1.00` max simultaneous exposure).
- **Minimum Order Size Audit ([live.py](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/live.py#L262-L318)):** Polymarket CLOB enforces a **`$1.00` USDC minimum BUY order** on marketable `FAK` taker orders (`makerAmount` rounded to 2 cents). Therefore **`$1.00`/window IS valid for Taker (`FAK`) orders**. Conversely, resting `GTC` Maker orders fail share minimums at `$1.00` (`~1.11` shares `< 5` shares) — already eliminated (`R14_Maker`).
- **Pre-Live Mandatory Code Remediation Required Before Phase C/D:** Fix [live.py line 374](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/polybot/execution/live.py#L374) where local fill fee calculation passes `(order.usd_amount, self.fee_schedule.taker_rate)` instead of `(order.price, order.shares, "taker", ..., is_5m_crypto=True)` so local SQLite ledger matches Polymarket's exact `0.07 × p × (1 - p)` on-chain fee!

### 4-Phase Rollout Protocol
1. **Phase A (Research — COMPLETE):** `1,125` combinations evaluated, zero real capital risked; winner `CFG_0934` established.
2. **Phase B (Forward Live Paper Validation — Minimum 7 Days):**
   - Deploy `M13_BnLead + R7_TwapLead` cleanly onto an EC2 paper slot (`$20.00` paper equity, both `$1.00` flat `C1` monitor AND `C4_Vault` log).
   - **Mandatory Pass Criteria:** Zero `K` strike mismatches (`cl_twap_0s` within `$1.00` of `priceToBeat`), realized live slippage `< +0.8¢`, WR `>= 93.0%` over `>= 250` paper trades, net positive PnL, zero execution crashes or orphaned orders.
3. **Phase C (Minimum-Capital Real-Money Validation — `$20.00` Deposit, Strict `$1.00/Window` Flat = `CFG_0931`):**
   - Fund live wallet with `$20.00` USDC (`20×` initial stake buffer; strictly avoid `<$15` if possible, though `$10` tested at `0.01%` ruin). Keep `stake_usd = $1.00` flat (`C1_Flat1`), `micro_stake_cap_usd = $1.00`, zero compounding.
   - Run for `>= 100` settled real trades (or `3–5` days). Verify actual on-chain Polygon settlement payouts, fees, and CLOB fill prices match paper within `0.5¢`. Halt cleanly if real equity drops below `$12.00` (`-40%` catastrophic capital floor) OR WR drops `< 90%` over `50+` trades with broken live parity.
4. **Phase D (Controlled `C4_Vault` Scaling):**
   - Promote to **`C4_Vault`** (`10%` of Active Equity, `$5.00` milestone Vault sweeps, hard `$25.00` max cap initially, no daily loss halts except emergency `-40%` global stop) ONLY after Phase C passes `>= 100` positive real trades. Never use Martingale or post-loss stake increases.

---

## Section 10: Future AI Reference
- **Why `CFG_0934` Won:** Combining `M13_BnLead` (faster Binance spot discovery with live CL basis) and `R7_TwapLead` (requiring settled 60s TWAP confirmation) produced `95.69%` WR across `348` trades with `0/7` red days and `0/11` negative market regimes. Pairing this signal with `C4_Vault` captured exponential growth (`+292%` in 7d) while isolating `$26.05` into Vault equity, keeping `10k`-path MC 95th-pct DD at `26.12%` (`26.0%` over synthetic 30d).
- **Why Common Alternatives Failed:**
  - `M4_Wide180` / `M5_180_245` compounded: highest flat volume, rejected due to `37%–69%` MC `DD95` tail bombs (`~91–93%` WR cannot safely support dynamic compounding on `$20`).
  - `M14_PlattWF` (`a=0.9109`), `M15_EarlyExit`, `R14_Maker`, `R4_Floor087`, `R12_Start225`: `0/75` MC survivors.
  - `CFG_0788` (`M11+R8+C3`): classic Stage-2 OOS trap (`Val $+7.94 → OOS $+2.24`, Day-7 `-$9.29`).
- **Must-Not-Change Invariants Without Full Re-Validation:**
  1. Never drop `R7_TwapLead` (`twap_lead > 0`) on `M13_BnLead`.
  2. Never replace `platt_a = 0.8727` with higher values (`>0.90`) without fresh out-of-sample testing (`a=0.9109` degraded).
  3. Never remove `cl_twap_0s` strike `K` resolution (`resolve_btc_strike_k`), `0.005` adverse-drop veto, or `0.07*p*(1-p)` fee deduction in backtests.
  4. Never deploy `C2`/`C3`/`C5` compounding without strict DD tail Monte Carlo gating (`<35%` 95th-pct).
- **Completed vs Incomplete Tests:**
  - Completed: Full `1,125`-combo deterministic 7-day replay + CLOB depth walk, 3-way OOS, rolling 2-day folds, 10k Stationary Block Bootstrap, 10k IID, 10k Adverse Cluster Stress, 30d synthetic bootstrap, parameter sensitivity plateau, cost/slippage/drop stress, `$10/$15/$20/$50` bankroll scaling.
  - Incomplete / Pending: Live Phase-B paper forward test of `M13_BnLead + R7_TwapLead + C4_Vault` (existing EC2 fleet only tested `B0`, `B9`, `B11`), `30+` day true continuous out-of-sample data collection, and fixing `live.py:374` local fee logging prior to real execution.

---

## Section 11: Research Limitations & Methodological Disclosures
1. **7-Day Horizon Sample Limit (`1,984` Windows / `Dec 5–12 IST`):** Seven continuous days (~`348` winning-config trades) is too short to prove multi-month or macro-regime stationarity. All "monthly" / "30-day" returns reported (`+2,202.6%` synthetic 30d `C4` median) are strictly **synthetic block-bootstrap extrapolations**, NOT observed 30-day trading history, and assume stationary intraday win/loss distributions without structural market-maker compression.
2. **Calibration & Thin Crash Tail:** Only `3` trades of `CFG_0934` fell inside observed `Vol_High`; crash-regime behavior relies heavily on synthetic `cluster MC` (`block_mean=15`) rather than high-N crash samples.
3. **Serialized Market Assumptions & Replay vs Live Latency:** Real network jitter exceeds fixed `400ms` occasionally (`data_gaps = 16` observed on Day 7 live); real queue priority and opposing-bid fills during sudden Binance shocks can slip more than historical top-book deltas capture.
4. **Live Fee Accounting Bug Discrepancy:** `polybot/execution/live.py:374` currently logs local estimated fee inaccurately; while real on-chain CLOB settlement governs actual USDC balance, local ledger metrics in live mode must be patched before deploying `C4_Vault` (which reads active equity!) to live money.
5. **Dual-File Note:** This document (`ULTIMATE_SYSTEM_SELECTION.md`) and [7_DAY_RESEARCH_RULES.md](file:///c:/Users/HP%20Victus/OneDrive/Desktop/polymarketbot/7_DAY_RESEARCH_RULES.md) reflect two distinct objective optimizations: `7_DAY_RESEARCH_RULES.md` targeted unconstrained `$5` flat daily dollar volume (`M4+R2` / `M5+R11`), whereas **this institutional audit optimizes capital preservation + risk-adjusted compounding on a `$10–$20` (`$1/window`) budget under non-negotiable 10k MC tail gates**, proving why `M13_BnLead + R7_TwapLead + C4_Vault` (`CFG_0934`) dominates for long-term survival.
