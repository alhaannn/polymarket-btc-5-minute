# RESEARCH_GUIDE.md — Quantitative Universe, Kaggle Pipeline & Validation Standard

> Consolidated standalone reference replacing `KAGGLE_RESEARCH_ARCHITECTURE.md`, `RESEARCH_UNIVERSE_EXPANSION.md`, `kaggle/README.md`, `ULTIMATE_SYSTEM_SELECTION.md`, `7_DAY_RESEARCH_RULES.md`, and `3_DAY_PROFITABILITY_PLAN.md`.
> - For current EC2 fleet state & deployed strategies: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - For codebase navigation: [AGENTS.md](./AGENTS.md)

---

## 1. Key Historical Findings (Why We Use What We Run Today)

1. **Resolution & Calibration:** Polymarket 5m BTC markets resolve on the `[240s, 300s]` **Chainlink 60s TWAP** vs `priceToBeat (K)`. Using `platt_a = 0.8727, platt_b = 0.0` + `RollingEWMAVol` + `400ms` simulated delay eliminated the earlier blind `0.89–0.91` Martingale bleed.
2. **Rejection of Legacy `M13` (`CFG_0934`) & Blind Circuit Breakers (`S2`):**
   - Earlier 7-day `15×15×5` testing picked `CFG_0934` (`M13_BnLead + R7 + C4`) under the old `0.07` fee. When re-tested in the strict `$10`-seed / `$1`-floor tournament (`paper_vs_challengers_w1`, `06_paper_vs_challengers_benchmark.ipynb`), `M13` collapsed to **`71.32%` MC ruin** and failed OOS gates, while **`M09__R07+R46`** swept the Top 5 (`2.043` OOS PF, `0.00%` MC ruin).
   - Premature daily halts (`S2`) hurt recovery profitability; instead, `C10` (`12%` cap / `$2.05` min budget) or `C08` (`20`-trade Equity EMA throttle) protect downside without blinding early-day variance.
3. **Week-2 `2,766`-Window Audit (`unified_w2_2766_final`) & Retirements:**
   - Top contenders: **`M08__R46__C11+C08`** (`54.00`, `+$4.24` OOS PF `1.202`, `0.00%` `$20` MC ruin), **`M09__R22+R46__C11`** (`52.19`), and incumbent **`M09__R07+R46`** (`C4+C08` strongest multi-day paper control).
   - **`M31_M09_M10_Confluence + R51_SpotCrossHardStop`** underperformed (`-$3.53` OOS, `PF 0.416`) and is retired from deployment.
4. **14-Day Certification Run (`kaggle_run_weekly_20261220`, `2026-12-21 IST`, `4,011`w / `15.87`d):**
   - **Verdict: `WINNER_SELECTED` (`FINAL_PROMOTION_CERTIFIED`):** **`M10__R5x_e57c49__C07+C10`** (`83.92 / 100`, `M10_Z16 + R01_End245 + R04_Floor087 + R46 + R48 + R50` + `C07+C10`), achieving `OOS +$22.83` (`85.2%` WR, `PF 3.16`, `4G:0R`), `$20` MC Median `$68.52` (`19.46%` DD, `0%` ruin), `$10` MC Median `$34.67` (`19.96%` DD, `0%` ruin).
   - **Top Non-M10 Challenger (`81.51`, `16G:1R = 94.1%`):** **`M05__R31+R46__C11+C08`** (`M05_180_245 + R31_OFIAlignment + R46 + C11+C08`), `+$29.32` flat (`$1.04` MaxDD), `OOS +$57.69` (`PF 2.45`, `5G:0R`), `$10` MC Median **`$175.13`** (`18.67%` DD, `0%` ruin).
   - **`R54_PersistedBidStop <= $0.30` vs `R46` & Runtime Wiring:** All `R54` models failed MC `p95 DD <= 35%` (`39.8%–48.5%`) because waiting to `$0.30` deepens losses to `-$0.70`..`-$0.88`; `M33_TWAPBridgeTight240` (`-$3.05` OOS) & `M36_HawkesTight230` (`-$3.98` Dev) are retired. Production runtime (`polybot/`) now supports **`R31_OFIAlignment`**, **`R48_ConfidenceTierMultiplier`**, **`R50_RollingWinRateThrottle`**, and **`C07_InverseRiskBudget`** (`inverse_risk`) alongside `C11`, `C04`, `C08`, and `C10`. See full audit in [ANTIGRAVITY_POST_RUN_AUDIT.md](./data/research_results/kaggle_run_weekly_20261220/ANTIGRAVITY_POST_RUN_AUDIT.md).
5. **Polymarket Nov 20, 2026 Fee Update:** Taker fee formula in `polybot/execution/fees.py` is `shares * 0.05 * p * (1 - p)` (`POLYMARKET_5M_CRYPTO_FEE_COEFF = 0.05`, maker `0%`, rebates `0%`).

---

## 2. Research Universe (`polybot/research/`)

Implemented in `polybot/research/{models.py, rules.py, compounding.py, compatibility.py, composer.py}` with parity predictors/executors in `predictors/`, `features/`, and `engine/`:

### A. Models (`M01–M36`, Curated 15-Model Active Search)
- **M01–M15 (Brownian / Legacy & Core Anchors):**
  `M01_B0` (`220–285s`, `0.85–0.96`, `edge>=2.5%`, `z>=1.2`), `M02_B9` (`z>=1.5`, `3.0%`), `M03_B11` (`4.0%`), `M04_Wide180` (`180–285s`, `0.82–0.96`), `M05_180_245`, `M06_200_255`, `M07_E35_Z13`, **`M08_087_095`** (`0.87–0.95`, `edge>=2.5%`, `z>=1.3`), **`M09_088_094`** (`0.88–0.94`, `edge>=2.5%`, `z>=1.3`), `M10_Z16` (`z>=1.6`, `3.0%`), `M11_E45_Z11`, `M12_240_280`, `M13_BnLead`, `M14_PlattWF` (causal walk-forward Platt fit), `M15_EarlyExit` (`p_cal <= 0.35`).
- **M16–M31 (Statistical, Microstructure & ML Models):**
  `M16_StudentT` (`nu=5`), `M17_ParkinsonRange`, `M18_OUMeanRev` (180s VWAP OU equilibrium), `M19_MomentumDrift`, `M20_OrderbookMicroprice`, `M21_OnlineLogistic` (causal FTRL/SGD updated on settled windows only), `M22_BetaBinomial`, `M23_KalmanBasisLead` (2-state CL/BN filter), `M24_HawkesOrderflow` (`beta=0.35/s`), `M25_RegimeMixture`, `M26_ChangepointVol` (CUSUM reset), `M27_CornishFisher`, `M28_TWAPBridgeVol` (exact partial `[240s, t]` TWAP variance), `M29_NetUtilitySpread`, `M30_StackedMeta`, `M31_M09_M10_Confluence` *(archived/retired)*.
- **M32–M36 (Tight Late-Window Precision Upgrades):**
  `M32_KalmanTight235` (`KalmanBasisPredictor`, `235–285s`, `0.88–0.94`, `z>=1.45`), `M33_TWAPBridgeTight240` (`TWAPBridgeVolPredictor`, `240–285s`, `0.88–0.94`, `z>=1.40`), `M34_KalmanStudentT` (2-state Kalman latent spot + `nu=5` Student-t CDF, `225–285s`, `0.88–0.94`, `z>=1.50`), `M35_LateZ16TWAP` (`BrownianPlattPredictor`, `235–285s`, `0.88–0.95`, `edge>=2.8%`, `z>=1.60`), `M36_HawkesTight230` (`HawkesOrderflowPredictor`, `230–285s`, `0.88–0.94`, `z>=1.40`).
- **Curated 15-Model Active Search (`ACTIVE_MODEL_IDS_15`):** Stage A screens the 10 top historical keepers (`M01, M05, M07, M08, M09, M10, M14, M15, M16, M23`) + `M32–M36` (`15` total), retiring the bottom/redundant `21` models from active Stage A sweeps while keeping full `MODEL_REGISTRY` resolution (`M01–M36`).

### B. Trading Rules (`R01–R54`, Gated by `compatibility.py`)
- **Pre-Entry Filters:** `R05_RegimeWF`, `R06_Skip20_22`, `R33_SessionLiqFilter`, `R38_ConsecLossCooldown`, `R39_DailyLossBrake`, `R40_MaxTradesPerHourCap`.
- **Tick Confirmations (Non-destructive; blocked tick never locks out later ticks in window):**
  - Window / Price / Execution: `R01_End245`, `R04_Floor087`, `R11_SprdDepth`, `R12_Start225`, `R13_Cap094`, `R14_Maker` *(tagged `MAKER_QUEUE_ESTIMATED`)*, `R15_Retry3s`, `R41_SlippageBufferGate`, `R42_TighterLateWindow`, `R43_MidPriceSpreadCap`.
  - Trend / Momentum / Mean-Reversion: `R07_TwapLead`, `R09_Drift020`, `R16_EmaSlopeAlign`, `R17_MacdHistFilter`, `R18_KamaEfficiency`, `R19_RocSurgeGuard`, `R20_BinanceTickAccel`, `R21_Last10sNoReversal`, **`R22_ZScoreOverextCap`**, `R23_BollingerBandPullback`, `R24_TwapSpotConvergence`.
  - Volatility / Flow / Regime / Cross-Feed: `R02_FlowGtNeg5`, `R03_FlowGt0`, `R08_VolNormLead`, `R10_VolSpk20`, `R25_VolFloorDeadband`, `R26_VolRatioBand`, `R27_RealizedJumpFilter`, `R28_ImpliedRealizedGap`, `R29_OrderbookImbalance`, `R30_BinanceVolSurge`, `R31_OFIAlignment`, `R32_TrendChopGate`, `R34_HighVolDowngrade`, `R35_DualFeedAgree`, `R36_PersistentSideHold`, `R37_CrossBookMidCheck`, `R49_AdaptiveEdgeFloor`, `R50_RollingWinRateThrottle`, `R53_TightChopGuard` (`ER_120s >= 0.35`).
- **Sizing Modifiers (Applied post-compounding, clamped to `[min $1.00, cap]`):** `R47_DepthCappedStake`, `R48_ConfidenceTierMultiplier`.
- **Post-Entry Exits:** `R44_DynamicProbStop`, `R45_ProfitLockTakeProfit`, **`R46_TrailingProbStop`** (prob-drop stop: `peak_p - p_cal >= 0.28`, `best_bid - p_cal >= 0.05`, `tau >= 20s`; kept separately in Kaggle checkpoints for clean historical parity), **`R54_PersistedBidStop`** (deployed EC2 live/paper `R46` BidStop implementation: `0.05 <= best_bid <= 0.30` sustained continuously for `>= 2.0s` with `tau >= 20s`, achieving `6/7` loss saves & `0/130` false alarms in the 137-window Live audit), `R51_SpotCrossHardStop` *(retired)*.

### C. Compounding & Overlays (`C01–C11`)
- **Primary Policies:** `C01_Flat1`, `C02_Smooth10`, `C03_EdgeKelly`, **`C04_Vault`** (`10%` active, `$1` floor, `8.75%` skim at `+$5` milestones), `C05_VolAdapt`, `C06_CPPDDThrottled`, `C07_InverseRiskBudget`, `C09_FixedRatioDelta`, **`C11_RegimeFilteredKelly`** (`ER_120s` & inverse-vol scaled fractional Kelly).
- **Non-Multiplicative Overlays (Dual-compatible):** **`C08_EquityEMAOverlay`** (20-trade EMA drawdown throttle, min `0.50x`), **`C10_DailyRiskCapOverlay`** (`12%` daily cap, `$2.05` floor).

---

## 3. Kaggle S3 → Parquet → Research Workflow

### Required Kaggle Secrets (Never Hardcode or Commit)
Configure under Kaggle **Add-ons → Secrets** with **Internet = On**:
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` *(optional `AWS_SESSION_TOKEN`)* — read `raw/*` & `status/*`, read/write `research/*`
- `S3_ARCHIVE_BUCKET` (default `alphora-polymarket-btc-archive`), `AWS_REGION` (default `eu-west-1`)

### Notebook Workflow (`kaggle/notebooks/`)
1. **Primary Weekly Run — `05_unified_research_pipeline.ipynb` (`RUN_MODE="weekend_incremental"`):**
   - Copies prior attached `parquet_cache` (`/kaggle/input/...`) and fetches **only new** `raw/<ws>.tar.gz` archives into flat `float32`/`int64` L2 Parquet shards (`B=100` batches, deletes `.tar.gz` immediately after each batch).
   - Phase-separated RAM architecture: precomputes slotted `dev_panels` (compact `float32` `l2_packed`) + strips head raw arrays → `A_MODEL` (15 active models) + single-anchor `A_RULE` screen (all 53 rules once) -> Curated Top-16 Rule Pool (`6` pinned core rules + top `A_RULE` winners) -> Stage B (`TOP_K_MODELS=4`, `BEAM_WIDTH=4`, `MAX_RULE_DEPTH=6`, `EXPANSION_STEPS=4`) + Leave-One-Out pruning (SQLite + S3 checkpoints every 12 configs) → frees `dev_panels` + `malloc_trim(0)` → precomputes `oos_panels` → Stage C/D (all 25 compounding policies under `$10`/`$20` seed, `sub_initial_base_bet=True`, `$1` floor) → `10,000`-path chunked block-bootstrap Monte Carlo (`$10` & `$20` + cost/cold-streak/WR-haircut stress) → Committee Funnel (`Top 10 -> 5 -> 3 -> 1`) → exports 10 artifacts to `s3://<bucket>/research/runs/<export_run_id>/`.
   - `FORCE_INCLUDE_SPECS` always includes legacy `R46` baselines (`M08__R46`, `M09__R22+R46`, `M09__R07+R46`) plus **`R54_PersistedBidStop`** contenders (`M08__R54`, `M09__R22+R54`, `M09__R07+R54`, `M10__R54`, `M32__R54`, `M33__R54`) head-to-head.
   - Note: Attach refreshed `polymarketbot` repo (or `git clone -b feature/new-5m-strategy` into `/kaggle/working/polymarketbot`) so Kaggle executes latest code.
2. **Tournament / Custom Benchmark — `06_paper_vs_challengers_benchmark.ipynb`:** Compares EC2 incumbents vs challengers with overfitting diagnostics (`pf_retention_ratio`, `wr_decay_pct`).
3. **Live/Paper Exit & ER Ablation — `07_live_paper_exit_and_er_ablation.ipynb` (`exit_and_er_benchmark.py`):** Evaluates `Hold / BidStop / SpotAdv / R46` exits and `KAUFMAN_ER_120S` (`0.00..0.35`) across 4 rolling chronological sub-periods.
4. **Six Capital-Splitting Bots & Withdrawal Benchmark — `08_six_bots_withdrawal_benchmark.ipynb` (`six_bots_withdrawal_benchmark.py`):** Zero-edit `weekend_incremental` S3 ETL + L2 extraction (`Live M08+ER20+R46P50` + `ER15/ER25/Bid30/SpotAdv50/Paper2`) replaying all **6 Bots** (`Bot 1..6` across `1L MidStop / 2L/d / NoStop`, `$25/$50/$250` caps, `$10/$20` seeds) × **5 Daily Profit-Skim Policies** (`0%`, `20%`, `35%`, `50%`, `Dynamic Milestone Ladder`) + **`$10 / $20 / $35 / $50 / $100 / $250` Daily Withdrawal Schedule** (`10,000`-path MC + `45s` heartbeats), exporting `six_bots_*.csv` pullable via `scripts/fetch_kaggle_results.py --light`.
5. **High-WR (`M37–M46`) & Anti-Chop (`R55–R62`) Upgrade — `09_high_wr_volume_upgrade.ipynb` (`high_wr_upgrade_benchmark.py`):** Forensic `M08` loss breakdown (`m08_forensic_losses.csv`) + Stage A/B evaluation of 10 dedicated High-WR / Volume-Upgrade models (`M37–M46`) & 8 anti-chop/TWAP-lock/TWAP-guarded exit rules (`R55–R62`, including `R62_TwapGuardedR46Exit`), scored directly inside `Bot 6 (33/67, 1L, W35 $10 Floor)` & `Bot 4 (20/80, 1L, W35 $10 Floor)` across **Tier A (`>= 85%` M08 trades)** and **Tier B (`>= 115%` M08 trades)**, exporting `high_wr_*.csv` + `PAPER2_SHADOW_RECOMMENDATION.md`.
6. **Standalone Modular Notebooks (`00..04`):** `00_s3_etl_to_parquet.ipynb` (ETL only) and `01..04` (individual stage notebooks).

### Validation & Promotion Gates
- **Two-Tier OOS Sample Standard (`oos_validator.py`):**
  - *Interim Discovery (`INTERIM_DISCOVERY_PASS`):* `< 14` days archive — exploratory ranking only.
  - *Final Promotion (`FINAL_PROMOTION_CERTIFIED`):* **`>= 14` days** (`~4,032+` windows) required before certifying daily consistency & live promotion.
- **Committee Rubric (`committee.py`, 0–100 weighted):** Net Profit `20%` + Risk-Adj (`Sharpe`/`Calmar`) `20%` + Preservation (`p95 DD`/`Ruin`) `20%` + Daily Consistency `15%` + Regime Balance `15%` + Execution/OOS Retention `10%`. Hard non-compensatory gates reject negative OOS PnL, `OOS PF < 1.05`, expectancy retention collapse `< 0.35`, or MC ruin failures; ties emit `INCONCLUSIVE`.
- **Zero-Leakage & CPU/GPU Rule:** Causal online models (`M14`, `M21`, `M22`, `M30`) and path-dependent rules (`R05`, `R38–R40`, `R49–R50`) always execute on chronological stateful CPU replay; GPU (`auto`) accelerates `10,000`-path Monte Carlo.

### Sync Lightweight Results Back Locally
```bash
# Default --light (<5 MB: FINAL_RECOMMENDATION.md, validation_report.md, leaderboard_summary.csv, committee_selection.json, dataset_manifest.json, etc.)
python scripts/fetch_kaggle_results.py --run-id <export_run_id>
```
Pass `--full` only when raw `.parquet`/`.jsonl` dumps are explicitly required.
