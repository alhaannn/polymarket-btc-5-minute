# KAGGLE_RESEARCH_ARCHITECTURE.md

> **Document Purpose:** Definitive technical blueprint for offloading large-scale quantitative research (`30 Models x 50 Rules x 10 Compounding Strategies`), multi-rule discovery, walk-forward validation, and `>= 10,000`-path Monte Carlo stress testing from the local workstation (`8 GB RAM`, `GTX 1650`) to **Kaggle**, backed directly by **AWS S3** historical market archives and returning reproducible research outputs into this repository for Antigravity analysis.
>
> **Strict Safety & Scope Boundary:** Architecture & engineering specification only. **Zero** live trading execution paths modified, **zero** production EC2 configs touched, **zero** real capital authorized (`$10-$20` seed / `$1` stake are future feasibility targets only), and **zero** large-scale backtest runs started in this phase.

---

## 1. Executive Summary

Our quantitative research program outgrew local laptop hardware for two measurable reasons verified in this repository:
1. **Data Expansion Ratio (Disk & RAM Constraint):** The Day 1–7 S3 archive holds **`1,978` `.tar.gz` windows (`5.788 GB` compressed)** in AWS `eu-west-1`. However, inspecting an actual archive (`data/raw_24h/1797016800.tar.gz`) reveals that a single 5-minute window's uncompressed `market.jsonl` alone is **`81.2 MB`** (driven by Polymarket L2 websocket book snapshots). Mass-extracting `~1,978+` windows onto disk would explode to **`~100–160 GB`** uncompressed JSONL, far exceeding Kaggle's working output disk and making naive Python JSON parsing impossibly slow on `8 GB RAM`.
2. **Combinatorial Search & Validation Scale:** Evaluating `30` models (`M01–M30`), unbounded compatible subsets across `50` rules (`R01–R50`, respecting compatibility exclusions rather than blind $2^{50}$ enumeration), and `10` compounding mechanisms (`C01–C10` + valid non-multiplicative `base_sizer + risk_overlay` pairs) with causal walk-forward refits and `>= 10,000`-path block-bootstrap Monte Carlo testing requires a decoupled two-stage architecture:
   - **Stage 0 (Streaming In-Memory ETL):** Stream `.tar.gz` directly from **AWS S3 (`s3://alphora-polymarket-btc-archive/raw/`)** into memory in bounded batches on Kaggle CPU, validate schemas/MD5 checksums, reconstruct Chainlink/Binance/CLOB streams, compute shared causal feature panels once, and persist compact **Apache Parquet / NumPy binary caches (`~1–2 GB`)** before discarding raw `.tar.gz` temp files.
   - **Accelerator-Matched Execution:** Run tick reconstruction, rule/filter evaluation, depth-walked fills, sequential equity compounding, and walk-forward loops on **Kaggle Multi-Core CPU**; offload batched matrix threshold sweeps, online logistic / calibration grids, and vectorized `10,000+`-path Monte Carlo matrix simulations to **Kaggle GPU (`T4`/`P100`)**; keep **TPU** excluded by default unless a future deep sequence model (`>50,000` windows) justifies XLA graph compilation.
   - **Audited Code Remediation First:** Our repository audit exposed **critical readiness blockers** in `polybot/backtest/loader.py`, `polybot/backtest/engine.py`, `polybot/execution/paper.py`, and missing runtime adapters for `M14–M30`, `R02–R03`, `R05–R08`, `R16–R50`, and `C02–C10`. None of these models/rules may be scored until their adapters and parity tests are implemented and verified.

```mermaid
flowchart LR
    S3Raw["AWS S3 Raw Archive (eu-west-1: raw/*.tar.gz)"] --> KIngest["Kaggle Stage 0 Streaming ETL (CPU, Batch Download + MD5 Check)"]
    KIngest --> ParquetCache["Binary Feature & L2 Book Store (Parquet / Memmap NumPy, ~1-2 GB)"]
    ParquetCache --> CPUStage["Kaggle CPU Engine (Stages A-D Sim, Depth-Walk Fills, WF OOS)"]
    ParquetCache --> GPUStage["Kaggle GPU Engine (ML Batch Grids, 10k+ Block-Bootstrap Monte Carlo)"]
    CPUStage --> Ckpt["SQLite + JSONL Checkpoint Store (Kaggle Working + S3 Periodic Sync)"]
    GPUStage --> Ckpt
    Ckpt --> S3Out["AWS S3 Research Prefix (research/runs/<run_id>/)"]
    S3Out --> LocalSync["Local Fetch Script -> data/research_results/<run_id>/"]
    LocalSync --> Antigravity["Antigravity Review & Committee Decision"]
```

---

## 2. Existing Project Architecture and Relevant File Paths

Verified repository modules directly relevant to data recording, S3 storage, probability modeling, strategy filtering, execution simulation, capital compounding, and the Phase 1 research universe:

| Domain | Verified Path | Key Classes / Functions | Architectural Role & Research Relevance |
|---|---|---|---|
| **Research Universe** | `polybot/research/models.py` | `ModelSpec`, `MODEL_REGISTRY`, `get_model`, `list_models` | Canonical `M01–M30` (`15` existing + `15` new) specifications |
| **Research Rules** | `polybot/research/rules.py` | `RuleSpec`, `RULE_CATEGORIES`, `RULE_REGISTRY`, `get_rule`, `list_rules` | Canonical `R01–R50` across all 12 categories with 13 required fields & conflict groups |
| **Research Compounding** | `polybot/research/compounding.py` | `CompoundingSpec`, `CompoundingState`, `compute_base_stake`, `apply_risk_overlay`, `compose_compounding_stake` | Mathematical evaluation of `C01–C10` with strict non-multiplicative `base_sizer + risk_overlay` pairing |
| **Compatibility Engine** | `polybot/research/compatibility.py` | `CompatibilityReport`, `validate_configuration`, `check_model_rule_compatibility`, `check_rule_pair_compatibility`, `check_compounding_compatibility` | Blocks `7/1500` Model–Rule, `10/1225` Rule–Rule, and all invalid Compounding pairings |
| **Config Composer** | `polybot/research/composer.py` | `ResearchConfiguration`, `compose_configuration`, `build_config_id` | Unlimited compatible rule count composition (`0..50` rules) + `to_strategy_overrides()` |
| **Phase 1 Spec** | `RESEARCH_UNIVERSE_EXPANSION.md` | Permanent Phase 1 record | Documents all 30M, 50R, 10C specs, equations, and `1,493/1,500` & `1,215/1,225` valid spaces |
| **Recorder & Archive Writer** | `polybot/recorder.py` | `WindowWriter`, `MarketRecorder`, `_compact_binance_tick`, `_compact_market_event`, `_rotate_and_compress` | Produces 5m directories & `.tar.gz` archives + `data/raw/manifest.json` |
| **S3 Sync & Verification** | `scripts/s3_nightly_sync.py` | `verify_local_tar_gz`, `create_s3_client`, `list_s3_prefix`, `upload_and_verify_object`, `backup_and_verify_sqlite`, `run_sync` | Syncs `raw/<ts>.tar.gz`, `raw/manifest.json`, `dbs/<date>/*.db`, `status/latest_sync.json` to S3 |
| **Historical Loader** | `polybot/backtest/loader.py` | `BacktestEvent`, `WindowData`, `WindowDataLoader`, `_compact_market_raw`, `_load_from_tar`, `_load_from_directory` | Parses window folders and `.tar.gz` files (`validity_index.json` cache) |
| **Backtest Replay Engine** | `polybot/backtest/engine.py` | `BacktestTrade`, `_NullLedger`, `BacktestEngine`, `run`, `run_batch_window` | Replays events on `0.25s` cadence using `PaperExecutionEngine` + `EdgeStrategy` |
| **Backtest CLI & Calibration** | `backtest.py`, `polybot/backtest/sweep.py`, `polybot/backtest/calibrate.py`, `polybot/backtest/report.py` | `ParameterSweeper`, `fit_platt_scaling`, `BacktestReporter`, `PerformanceSummary` | Grid sweeps (`StrategyConfig` flat replace), Platt MLE, Wilson CI reporting |
| **Production Model & Vol** | `polybot/model.py` | `RollingEWMAVol`, `ProbabilityModel`, `compute_probability`, `compute_twap_probability` | Brownian bridge + `1.15` fat-tail multiplier + log-odds Platt scaling |
| **Production Filters & Strategy** | `polybot/filters.py`, `polybot/strategy.py`, `polybot/config.py` | `FilterEngine`, `BaseStrategy`, `EdgeStrategy`, `LegacyStrategy`, `StrategyConfig` | Live signal engine; supports scalar `StrategyConfig` baseline (`M01–M13, M15`, subset of `R01–R15`) |
| **Execution, Fees & Orderbook** | `polybot/execution/paper.py`, `polybot/execution/fees.py`, `polybot/feeds/clob_ws.py`, `polybot/feeds/health.py` | `PaperExecutionEngine`, `FeeSchedule`, `calculate_fee`, `calculate_polymarket_5m_crypto_fee`, `TokenOrderBook`, `FeedHealthTracker` | `400ms` latency buffer, L2 ask/bid depth walk (`simulate_buy`), 5m fee formula, feed staleness tracking |
| **Capital Management** | `polybot/capital/manager.py`, `polybot/capital/sizing.py` | `CapitalManager`, vault milestone / active-pool sizing | Production SQLite capital ledger & vault sweeps (`C04`) — **not connected to `BacktestEngine`** |

---

## 3. Current Research-Universe Readiness Assessment

> **Audit Principle:** Registration in `polybot/research/` does **NOT** equal execution readiness. Every component below is evaluated against the actual executable code inside `polybot/backtest/`, `polybot/strategy.py`, `polybot/filters.py`, `polybot/model.py`, `polybot/execution/`, and `polybot/research/compounding.py`.

### 3.1 Classification Definitions
- **`READY`:** Required historical inputs exist in S3 archives, parsing retains them accurately, mathematical implementation exists in codebase, and `BacktestEngine` / Strategy execution reproduces the behavior end-to-end.
- **`PARTIALLY READY`:** Historical inputs exist and partial code/evaluator exists (e.g., formula in `compounding.py`, Platt fit in `calibrate.py`, or live filter in `EdgeStrategy`), **but** a critical loader, backtest loop hook, or parameterization blocker breaks full evaluation today.
- **`NOT READY`:** Required executable model/rule/adapter implementation does not exist yet in repo (`ModelSpec`/`RuleSpec` metadata only, or required feed fields are stripped by `WindowDataLoader`).

### 3.2 Readiness Matrix: All 30 Models (`M01–M30`)

| Component | Required Inputs | Available in Historical Data? | Adapter Exists? | Backtest Integration? | Status |
|---|---|---|---|---|---|
| `M01_B0` .. `M12_240_280` (12 baseline Brownian models) | `chainlink_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K` (`priceToBeat`), `elapsed_sec` (`chainlink_twap_60s` used for TWAP mode) | Yes (except legacy dirs lacking `resolution.json` fallback to first Chainlink tick; compact S3 archives complete; `M01–M12` use `chainlink_twap` only if `use_twap_model=True`) | Yes (`ProbabilityModel` + `EdgeStrategy`) | Yes (`BacktestEngine` + `StrategyConfig`, **provided** `use_twap_model=False` or TWAP bug patched for TWAP mode) | **`READY`** *(Spot Brownian mode)* / **`PARTIALLY READY`** *(with TWAP model)* |
| `M13_BnLead` | `chainlink_spot`, `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec` | Yes | Yes (`EdgeStrategy` with `prefer_binance_spot=True`) | Yes (`BacktestEngine` line 185 triggers on Binance) | **`READY`** *(Spot mode)* |
| `M14_PlattWF` | `chainlink_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec`, historical window outcomes | Yes | Partial (`fit_platt_scaling` in `polybot/backtest/calibrate.py`) | No causal per-window / rolling refit hook in `BacktestEngine.run()` | **`PARTIALLY READY`** |
| `M15_EarlyExit` | `chainlink_spot`, `ewma_vol_30s`, `clob_best_ask`, `clob_best_bid`, `window_strike_K`, `elapsed_sec` | Yes | Yes (`EdgeStrategy.early_exit` + `exit_p`) | Yes (`BacktestEngine` line 209 & `PaperExecutionEngine` SELL exit) | **`READY`** |
| `M16_StudentT` | `chainlink_spot`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec` | Yes | No (`ModelSpec` only; no Student-t CDF in `model.py`) | No | **`NOT READY`** |
| `M17_ParkinsonRange` | `binance_spot`, `binance_5s_high`, `binance_5s_low`, `clob_best_ask`, `window_strike_K`, `elapsed_sec` | Yes (derivable from `binance.jsonl` `price` stream; legacy vs 100ms buckets) | No (no 5s Parkinson bar/range vol estimator) | No | **`NOT READY`** |
| `M18_OUMeanRev` | `binance_spot`, `binance_vwap_180s`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec` | Yes (`price` + `qty` exist in S3 compact `binance.jsonl`, **stripped** by `WindowDataLoader`) | No (no rolling VWAP / OU theta estimator) | No | **`NOT READY`** |
| `M19_MomentumDrift` | `binance_spot`, `binance_ewma_drift_15s`, `ewma_vol_30s`, `clob_best_ask`, `window_strike_K`, `elapsed_sec` | Yes | No (no damped EWMA drift predictor) | No | **`NOT READY`** |
| `M20_OrderbookMicroprice` | `binance_spot`, `ewma_vol_30s`, `clob_up_l1` (bid/ask price+size), `clob_down_l1`, `window_strike_K`, `elapsed_sec` | Yes (`market.jsonl` has L1/L2 snapshots + deltas) | No (no microprice & cross-book blend model) | No | **`NOT READY`** |
| `M21_OnlineLogistic` | `binance_spot`, `chainlink_twap_60s`, `binance_ofi_15s`, `ewma_vol_30s/180s`, `clob_best_ask`, `K`, `elapsed` | Yes (`chainlink_twap` in compact `chainlink.jsonl`; `buy_qty/sell_qty` in `binance.jsonl`, **dropped by loader/engine**) | No (no feature vector builder or causal FTRL/SGD learner) | No | **`NOT READY`** |
| `M22_BetaBinomial` | `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed`, online `cell_history_counts` | Yes (online counts built causally across settled replay windows) | No (no `(abs(z), tau)` conjugate Beta-Binomial state) | No | **`NOT READY`** |
| `M23_KalmanBasisLead` | `chainlink_spot`, `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed` | Yes | No (no 2-state cross-venue Kalman filter) | No | **`NOT READY`** |
| `M24_HawkesOrderflow` | `binance_spot`, `binance_buy_qty`, `binance_sell_qty`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed` | Yes in S3 compact archives (**dropped** by `WindowDataLoader`!) | No (no Hawkes exponential intensity tracker) | No | **`NOT READY`** |
| `M25_RegimeMixture` | `binance_spot`, `ewma_vol_30s`, `ewma_vol_180s`, `clob_best_ask`, `K`, `elapsed` | Yes (`RollingEWMAVol` tracks 30s/180s) | No (no soft-gated Brownian + Student-t mixture) | No | **`NOT READY`** |
| `M26_ChangepointVol` | `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed` | Yes | No (no CUSUM variance reset vol estimator) | No | **`NOT READY`** |
| `M27_CornishFisher` | `binance_spot`, `rolling_moments_120s`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed` | Yes | No (no rolling skew/kurtosis quantile expansion) | No | **`NOT READY`** |
| `M28_TWAPBridgeVol` | `chainlink_spot`, `chainlink_twap_partial_240`, `binance_spot`, `ewma_vol_30s`, `clob_best_ask`, `K`, `elapsed` | Yes (`chainlink.jsonl` ticks in `[240, t]` present in archive; `chainlink_twap` ignored in `BacktestEngine`) | No (no partial `[240, t]` TWAP bridge integral estimator) | No | **`NOT READY`** |
| `M29_NetUtilitySpread` | `binance_spot`, `ewma_vol_30s`, `clob_ask_ladder`, `stake_usd_estimate`, `K`, `elapsed` | Yes (`market.jsonl` holds L2 ladder up to all recorded levels) | No (model evaluates L1 `best_ask`, not pre-entry L2 depth-walk net utility) | No | **`NOT READY`** |
| `M30_StackedMeta` | `binance_spot`, `chainlink_twap_60s`, `ewma_vol_30s`, `clob_up_l1`, `clob_down_l1`, `clob_best_ask`, `K`, `elapsed` | Yes (compact archives; `chainlink_twap` missing in legacy pre-Dec-2 local archives) | No (depends on `M20`, `M21`, `M28`/Brownian + walk-forward simplex weights) | No | **`NOT READY`** |

**Model Readiness Totals:** **`14 READY`** (`M01–M13`, `M15` in spot Brownian mode), **`1 PARTIALLY READY`** (`M14_PlattWF`), **`15 NOT READY`** (`M16–M30`). Note: if running any of `M01–M13` or `M15` with `use_twap_model=True`, status downgrades to **`PARTIALLY READY`** until `BLK-01` (`chainlink_twap` skipped in `BacktestEngine`) is resolved.

### 3.3 Readiness Matrix: All 50 Rules (`R01–R50`)

| Component | Required Inputs | Available in Historical Data? | Adapter Exists? | Backtest Integration? | Status |
|---|---|---|---|---|---|
| `R01_End245` | `elapsed_sec` | Yes | Yes (`StrategyConfig.entry_end_sec=245`) | Yes | **`READY`** |
| `R02_FlowGtNeg5` | `binance_buy_qty`, `binance_sell_qty`, `candidate_side` | Yes (`buy_qty`/`sell_qty` in compact; `raw.q`/`raw.m` in legacy) | No (`WindowDataLoader` drops qty; no flow deque in `FilterEngine`) | No | **`NOT READY`** |
| `R03_FlowGt0` | `binance_buy_qty`, `binance_sell_qty`, `candidate_side` | Yes (same as `R02`) | No | No | **`NOT READY`** |
| `R04_Floor087` | `clob_best_ask` | Yes | Yes (`StrategyConfig.price_min=0.87`) | Yes | **`READY`** |
| `R05_RegimeWF` | `settled_trade_history`, `ewma_vol_30s` | Yes (cross-window cumulative replay state) | No (no rolling PF gate in `FilterEngine`/`BacktestEngine`) | No (`BacktestEngine` is window-independent for strategy) | **`NOT READY`** |
| `R06_Skip20_22` | `window_start_ts` | Yes | Partial (`prime_hours_only` in `tz.py` uses different IST hours, not UTC `{20,21,22}`) | No generic UTC hour block list | **`NOT READY`** |
| `R07_TwapLead` | `chainlink_twap_60s`, `K`, `candidate_side` | Yes in Dec 5–12 compact archives (`chainlink_twap` feed); **Missing** in Oct legacy dirs (`1793039100`) | Yes (`FilterEngine.check_twap_lead` + `require_twap_lead`) | **Broken** (`BacktestEngine` line 168 skips `chainlink_twap`!) | **`PARTIALLY READY`** |
| `R08_VolNormLead` | `spot_price`, `K`, `ewma_vol_30s` | Yes | No (`FilterEngine.check_lead_size` uses flat USD, not `sigma*sqrt(10)`) | No | **`NOT READY`** |
| `R09_Drift020` | `spot_price_history_30s`, `K`, `candidate_side` | Yes | Yes (`FilterEngine.check_adverse_drift` approx; check exact `\|S-K\|` ratio formula vs pct) | Partial (ratio denominator differs slightly from pct check in `filters.py`) | **`PARTIALLY READY`** |
| `R10_VolSpk20` | `ewma_vol_30s`, `ewma_vol_180s` | Yes | Yes (`FilterEngine.check_vol_spike`) | Yes (`vol_spike_ratio_max=2.0`) | **`READY`** |
| `R11_SprdDepth` | `clob_best_bid`, `clob_best_ask`, `clob_best_ask_size` | Yes | Partial (`spread_max=0.03` exists in `StrategyConfig`; `min_top_ask_usd=5.0` not explicit field) | Partial | **`PARTIALLY READY`** |
| `R12_Start225` | `elapsed_sec` | Yes | Yes (`StrategyConfig.entry_start_sec=225`) | Yes | **`READY`** |
| `R13_Cap094` | `clob_best_ask` | Yes | Yes (`StrategyConfig.price_max=0.94`) | Yes | **`READY`** |
| `R14_Maker` | `clob_best_bid`, `clob_best_ask`, `last_trade_price` prints | Yes (`last_trade_price` recorded by `MarketRecorder`, **dropped** by `WindowDataLoader._compact_market_raw`!) | Partial (`order_style="maker"` exists in `EdgeStrategy` & `_evaluate_maker`) | Partial (optimistic `best_ask <= order.price` check instead of trade-through print & queue model) | **`PARTIALLY READY`** |
| `R15_Retry3s` | `last_attempt_ts`, `current_ts`, `has_open_position` | Yes | Partial (`on_order_rejected` callback exists) | Partial (`engine.py:148` hardcodes `cooldown_sec=1.0`, not configurable `3.0s`) | **`PARTIALLY READY`** |
| `R16_EmaSlopeAlign` .. `R18_KamaEfficiency` (Trend) | `binance_spot` stream | Yes | No | No | **`NOT READY`** |
| `R19_RocSurgeGuard` .. `R21_Last10sNoReversal` (Momentum) | `binance_spot` history, `ewma_vol_30s`, `candidate_side` | Yes | No | No | **`NOT READY`** |
| `R22_ZScoreOverextCap` .. `R24_TwapSpotConvergence` (Mean-Rev) | `binance_spot`, `qty` (`VWAP_180s`), `chainlink_twap_60s`, `ewma_vol_30s` | Yes (`qty` dropped by `loader.py`; `chainlink_twap` skipped in `engine.py`) | No | No | **`NOT READY`** |
| `R25_VolFloorDeadband` .. `R28_ImpliedRealizedGap` (Volatility) | `ewma_vol_30s/180s`, `binance_1s_returns`, `model_prob`, L1 quotes | Yes | No | No | **`NOT READY`** |
| `R29_OrderbookImbalance` .. `R31_OFIAlignment` (Volume/Orderflow) | `clob_target_bids/asks_top3`, `buy_qty`, `sell_qty`, rolling 15s vol median | Yes (`buy_qty`/`sell_qty` dropped by `loader.py`) | No | No | **`NOT READY`** |
| `R32_TrendChopGate` .. `R34_HighVolDowngrade` (Regime) | `binance_1s_history_120s`, `window_start_ts`, rolling CLOB spread, `ewma_vol_30s` | Yes | No | No | **`NOT READY`** |
| `R35_DualFeedAgree` .. `R37_CrossBookMidCheck` (Confirmation) | `chainlink_spot`, `binance_spot`, `K`, `clob_up/down_mid`, `feed_ages_ms` | Yes | Partial (feed staleness in `FeedHealthTracker`, no `R35`/`R36`/parity check) | No | **`NOT READY`** |
| `R38_ConsecLossCooldown` .. `R41_SlippageBufferGate` (Risk-Mgmt) | Cross-window loss streak, day PnL, hourly trade timestamps, L2 `clob_ask_ladder`, `proposed_stake` | Yes | No (no session risk/cooldown state in `BacktestEngine`; `R41` partial in `simulate_buy`) | No | **`NOT READY`** |
| `R42_TighterLateWindow`, `R43_MidPriceSpreadCap` (Entry) | `elapsed_sec`, L1 bid/ask, `z_score` | Yes | No | No | **`NOT READY`** |
| `R44_DynamicProbStop`, `R45_ProfitLockTakeProfit`, `R46_TrailingProbStop` (Exit) | Open position state, `model_prob`, `peak_post_entry_prob`, `clob_best_bid`, `elapsed_sec` | Yes | Partial (`R44` has static `early_exit/exit_p` precedent in `EdgeStrategy`; no `tau>=25s`/`min_bid>=0.15`; zero `R45`/`R46`) | Partial (`R44`) / No (`R45`, `R46`) | **`PARTIALLY READY`** (`R44`) / **`NOT READY`** (`R45`, `R46`) |
| `R47_DepthCappedStake`, `R48_ConfidenceTierMultiplier` (Sizing) | `clob_asks_top2`, `expected_edge`, `z_score`, `compounded_stake` | Yes | No | No | **`NOT READY`** |
| `R49_AdaptiveEdgeFloor`, `R50_RollingWinRateThrottle` (Adaptive) | Cross-window trailing 20-trade Brier, WR, BE-WR | Yes (from sequential replay ledger) | No | No | **`NOT READY`** |

**Rule Readiness Totals:** **`5 READY`** (`R01`, `R04`, `R10`, `R12`, `R13`), **`6 PARTIALLY READY`** (`R07`, `R09`, `R11`, `R14`, `R15`, `R44`), **`39 NOT READY`** (`R02–R03`, `R05–R06`, `R08`, `R16–R43`, `R45–R50`).

### 3.4 Readiness Matrix: All 10 Compounding Strategies (`C01–C10`)

| Component | Required Inputs | Available in Historical Data? | Adapter Exists? | Backtest Integration? | Status |
|---|---|---|---|---|---|
| `C01_Flat1` | `$1.00` constant, `equity_usd` | Yes | Yes (`compute_base_stake` + `StrategyConfig.stake_usd=1.0`) | Yes (`BacktestEngine` static `stake_usd`) | **`READY`** |
| `C02_Smooth10`, `C03_EdgeKelly`, `C05_VolAdapt`, `C06_CPPDDThrottled`, `C07_InverseRiskBudget`, `C09_FixedRatioDelta` | Sequential `CompoundingState` (`equity_usd`, `peak_equity_usd`, `net_profit_usd`, `model_prob`, `entry_price`, `fee_rate`, `vol_ratio`) | Yes (updated chronologically window-by-window) | Yes (`polybot/research/compounding.py` computes exact stake; `capital/sizing.py` has partial live equivalents) | No (`BacktestEngine` uses fixed scalar `stake_usd` & never updates `CompoundingState`) | **`PARTIALLY READY`** |
| `C04_Vault` | `CompoundingState` + persistent active/vault milestone ratchet | Yes | Yes (`polybot/capital/manager.py` & `compounding.py`) | No (not wired into `BacktestEngine`) | **`PARTIALLY READY`** |
| `C08_EquityEMAOverlay`, `C10_DailyRiskCapOverlay` | Primary `base_stake` + `ema_equity_usd` / `day_loss_usd` | Yes | Yes (`apply_risk_overlay` & `compose_compounding_stake`) | No (`BacktestEngine` lacks dual-compounding ledger) | **`PARTIALLY READY`** |

---

## 4. AWS S3 → Kaggle Data Ingestion Architecture

### 4.1 Discovered S3 Configuration vs Unknown / Required Values
From `scripts/s3_nightly_sync.py`, `PROJECT_STATE.md`, and `AWS_IRELAND_SETUP.md`:
- **Verified Bucket Name:** `alphora-polymarket-btc-archive` (`S3_ARCHIVE_BUCKET` env var)
- **Verified Region:** `eu-west-1` (`AWS_REGION` env var)
- **Verified Raw Archive Prefix:** `raw/` containing `<window_start>.tar.gz` (plus optional `raw/manifest.json`)
- **Verified Verified-Status Prefix:** `status/latest_sync.json`
- **Verified Ledger Backup Prefix:** `dbs/<YYYY-MM-DD>/{paper_ledger.db,paper1_ledger.db,paper2_ledger.db,live_ledger.db}`
- **Verified Production Count & Size:** `1,978` `.tar.gz` files verified through Day 7 (`5.788 GB` across Days 1–7, `~2.9 MB` compressed avg).
- **UNKNOWN / Pending Operational Configuration:**
  1. **Kaggle IAM Principal Credentials:** EC2 currently authenticates via instance role `EC2-Polymarket-S3-Sync` (zero static keys on EC2). A dedicated least-privilege IAM User (or STS temporary federation role) for Kaggle does **NOT** exist yet in repo and must be provisioned by the owner (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN`).
  2. **Research Output Prefix Allocation:** Currently `s3_nightly_sync.py` writes only to `raw/`, `dbs/`, and `status/`. Writing Kaggle outputs back to `research/runs/<run_id>/` is **proposed** and requires scoping IAM write permission solely to `research/*`.
  3. **Post-March Bucket Relocation:** Per `AWS_IRELAND_SETUP.md`, the current AWS account expires in March; Kaggle ingestion scripts must parameterize `S3_ARCHIVE_BUCKET` and `AWS_REGION` via Kaggle Secrets rather than hardcoding `alphora-polymarket-btc-archive`.

### 4.2 Archive Member Schemas (Verified Real Formats)
An ingestion pipeline MUST handle **both** observed archive generations transparently:

1. **Compact Production Archives (Dec 5, 2026 onward, e.g., `1797016800.tar.gz`):**
   - `metadata.json`: `slug`, `window_start`, `window_end`, `tokens: {"Up": id, "Down": id}`, `K` (spot fallback), `mid_window_join`, `discovered`.
   - `resolution.json`: `slug`, `winner` (`"Up"` | `"Down"`), `priceToBeat` (**authoritative settlement strike `K`**), `finalPrice` (final 60s TWAP), `resolved_at_iso`.
   - `chainlink.jsonl`: Lines contain `feed="chainlink"` (1s oracle price) and `feed="chainlink_twap"` (`window_seconds=60`), plus potential `{"event_type": "gap", ...}` records.
   - `binance.jsonl`: Coalesced `100ms` buckets: `{"received_at_ms", "timestamp_ms", "price", "qty", "buy_qty", "sell_qty", "n"}`, plus potential `{"event_type": "gap", ...}` records.
   - `market.jsonl`: Active-token compacted CLOB WS events (`event_type="book"` snapshots, `price_changes` deltas with `best_bid`/`best_ask`, and `event_type="last_trade_price"` trade prints). **Real measured uncompressed size: `~81 MB` for `market.jsonl` in one window.**
2. **Legacy Pre-Compact Local Folders/Archives (`1793039100/`, `1793038500.tar.gz`):**
   - May lack `chainlink_twap` ticks (`chainlink` only).
   - May lack `resolution.json` (non-backtestable without Gamma lookup — must be classified & excluded by manifest audit).
   - `binance.jsonl` uses raw uncoalesced Binance trade payload (`raw.q`, `raw.m`, `feed="binance"`).
3. **Rule on Missing Files:** Ingestion NEVER assumes every `.tar.gz` contains all 5 members or clean ticks. Every window receives a deterministic health classification (`COMPLETE`, `MISSING_RESOLUTION`, `MISSING_TWAP`, `MISSING_MARKET`, `CORRUPT_TAR`, `ZERO_TICK_FEED`).

### 4.3 Secure Authentication & Transfer Flow

```mermaid
sequenceDiagram
    participant KS as Kaggle Secrets Vault
    participant ETL as Kaggle Stage-0 S3 Ingestor
    participant S3 as AWS S3 (alphora-polymarket-btc-archive)
    participant LocalDisk as /kaggle/working & /kaggle/tmp

    KS->>ETL: Inject AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, S3_ARCHIVE_BUCKET, AWS_REGION
    Note over ETL: Never log, print, or serialize credentials to notebooks or artifacts
    ETL->>S3: list_objects_v2(Prefix="raw/") + get_object("status/latest_sync.json")
    S3-->>ETL: Canonical S3 object list [(Key, Size, ETag)]
    ETL->>LocalDisk: Load existing manifest_index.parquet (resume check)
    loop Batches of B=100 .tar.gz archives
        ETL->>S3: Download raw/<w>.tar.gz -> /kaggle/tmp/batch/<w>.tar.gz (Range resume if .part exists)
        ETL->>ETL: Verify byte Size == ContentLength AND md5(file) == ETag (single-part PUT) + tarfile integrity
        ETL->>ETL: Stream members directly in RAM -> Build 250ms Grid + Tick Feature Parquet/Memmap
        ETL->>LocalDisk: Atomic commit batch Parquet shard + update dataset_manifest.json
        ETL->>LocalDisk: Delete /kaggle/tmp/batch/<w>.tar.gz immediately (reclaim disk)
    end
```

### 4.4 Robust Retrieval Guarantees (Items 1–10)
1. **Resumable Atomic Downloads:** Download to `<w>.tar.gz.part`, verify expected `ContentLength` + S3 `ETag` MD5 (`s3_nightly_sync.py` uses single-part `put_object` with `ContentMD5`, so single-part `ETag` == hex MD5 for archives `<5 GB`), then atomically rename to `<w>.tar.gz`.
2. **Manifest & Hash Indexing (`dataset_manifest.json`):** Stores `{window_start, s3_key, size_bytes, s3_etag, status, has_chainlink, has_twap, has_binance, has_market, has_resolution, k_source, tick_counts, batch_id}` plus `dataset_manifest_sha256` hash tied to every downstream experiment record.
3. **Deduplication & Incremental Sync:** On session resume or Kaggle Dataset reload, compares S3 `(Key, Size, ETag)` against `dataset_manifest.json`; only fetches missing or updated archives.
4. **Corrupt/Duplicate Guard:** Quarantines corrupt `.tar.gz`, duplicate timestamps, or broken JSON lines into `quarantine_log.jsonl` without halting the batch pipeline.

---

## 5. Kaggle Storage and Data-Processing Strategy

### 5.1 Quantitative Resource Budget

| Storage / Compute Resource | Standard Kaggle Quota (Subject to Tier/Session) | Actual Workload Sizing Requirement | Mitigation Strategy |
|---|---|---|---|
| **`/kaggle/working` (Persistent Notebook Output)** | ~20 GB cap | Exported results + compact feature store **~1.5–3.0 GB** | Never store extracted JSONL or raw `.tar.gz` in `/kaggle/working`; store ONLY Parquet/memmap feature shards + experiment DBs |
| **`/kaggle/tmp` (Ephemeral Scratch)** | ~50–70 GB (session ephemeral) | Batch of `100` raw `.tar.gz` archives = **~300 MB compressed** | Process in `100`-window streaming batches and `unlink()` each `.tar.gz` right after Parquet emission |
| **System RAM (CPU Session)** | ~13–30 GB (30 GB typical CPU VM; ~16–29 GB GPU VM) | Full uncompressed 1,978 windows = **~160 GB** (OOM crash!) | Stream `tarfile.open(..., 'r:gz')` line-by-line per window (`peak RAM < 400 MB/worker`); final columnar Parquet `~1.5 GB` mmap-friendly |
| **Session Wall-Clock** | 9h–12h max interactive / commit run | Stage 0 ETL ~15–25 min; Full Stage A–D CPU/GPU runs batched via checkpoints | Persist Parquet cache as a **private Kaggle Dataset** (or S3 `research/cache/<manifest_sha>/`) so Stage A–D runs start in **<15 seconds** without re-downloading S3 `.tar.gz`! |

### 5.2 Lossless Compression Without Extraction Explosion — Flat L2 Parquet Schema
Inspecting `1797016800.tar.gz` (`81.2 MB` uncompressed `market.jsonl` vs `92 KB` `binance.jsonl` and `216 KB` `chainlink.jsonl`) proves `>99%` of byte volume is repetitive L2 CLOB JSON text. Converting archives via **in-memory stream -> flat columnar Parquet shards**:
- **Zero Nested Lists (Flat `float32` / `int64` Schema Only):** Store Top-5 Up/Down L2 book levels strictly as flat primitive `float32` columns (`up_bid_p0..4`, `up_bid_s0..4`, `up_ask_p0..4`, `up_ask_s0..4`, and `down_bid_p0..4`, `down_bid_s0..4`, `down_ask_p0..4`, `down_ask_s0..4`), paired with `window_start` (`int64`), `timestamp_ms` (`int64`), `elapsed_sec` (`float32`), `cl_spot` (`float64`), `cl_twap_60s` (`float64`), `bn_spot` (`float64`), `bn_qty` (`float32`), `bn_buy_qty` (`float32`), `bn_sell_qty` (`float32`), and `up_last_trade_price` / `down_last_trade_price` (`float32`). Flat primitive columns avoid Arrow nested-list decoding overhead and enable zero-copy NumPy/PyTorch tensor views.
- Cuts disk footprint from **`~160 GB` raw JSONL** (and `5.79 GB` gzipped `.tar.gz`) down to **`~1.2–2.0 GB` columnar Parquet**, allowing multi-core `PyArrow`/`NumPy` vectorized feature construction and zero-copy window replay.

---

## 6. CPU / GPU / TPU Workload Allocation

```mermaid
flowchart TB
    subgraph CPU["Kaggle Multi-Core CPU (4 vCPU, 30 GB RAM) - Primary Event & Replay Tier"]
        C1["Stage 0: S3 Streaming Fetch + In-Memory Tar Parse -> Parquet Cache"]
        C2["Sequential Indicators: Kalman Filter, CUSUM Changepoint, Hawkes Decay, Beta-Binomial"]
        C3["Event-Driven Simulator: Multi-Rule Gating, L2 Depth Walk, 400ms Latency, Early Exits"]
        C4["Sequential Stateful Capital: C01-C10 Compounding & Cross-Window Constraints"]
    end

    subgraph GPU["Kaggle GPU (Tesla T4 / P100, 16 GB VRAM) - Vectorized Matrix & MC Tier"]
        G1["Batched Probability Calibration & M21/M30 Logistic/Ensemble Grid Optimization"]
        G2["Vectorized Parameter Sensitivity Surfaces over Precomputed Window Feature Tensors"]
        G3["10,000+ Path Block-Bootstrap Monte Carlo Equity/DD Matrix Simulation (PyTorch/CuPy)"]
    end

    subgraph NO_TPU["TPU (v3-8) - Explicitly Deferred"]
        T1["Unusable Overhead for Sparse Python JSONL, Conditional Rule Trees, & Stateful Sequential Fills"]
    end
```

### Concrete Assignment Rules (Strict Causality Boundary)
1. **Remains Strictly CPU-Only (Stateful Chronological Execution):**
   - **S3 I/O & JSONL/tar.gz ETL (`Stage 0`):** Bound by zlib decompression, dict parsing, and network socket throughput; GPUs/TPUs sit 99% idle.
   - **Tick-by-Tick L2 Execution Replay & Compounding (`Stages A–D` exact sequential paths):** Any configuration containing path-dependent rules (`R05_RegimeWF`, `R38_ConsecLossCooldown`, `R39_DailyLossBrake`, `R40_MaxTradesPerHourCap`, `R49_AdaptiveEdgeFloor`, `R50_RollingWinRateThrottle`) OR online incremental learners (`M14_PlattWF`, `M21_OnlineLogistic`, `M22_BetaBinomial`, `M30_StackedMeta`), as well as stateful compounding (`C02–C10`), `400ms` latency queue, and early-exit monitors (`R44–R46`), **MUST execute on stateful chronological CPU replay** (parallelized across independent configs on multi-core workers, never flattened into GPU parallel window vectors).
2. **Accelerated on GPU (`T4`/`P100` Strictly Restricted to Offline & Matrix Workloads):**
   - **Offline Model & Calibration Grid Training (`M14`, `M21`, `M30`):** Regularized log-loss / Brier minimization over fixed training feature matrices.
   - **Stateless Coarse Threshold Pre-Screening:** Evaluating static `[price_min, price_max, min_edge, z_min]` masks strictly on stateless baseline components (`M01–M13, M16–M20`) BEFORE sequential rule/compounding verification.
   - **Monte Carlo Engine (`>= 10,000` Block-Bootstrap Paths):** Vectorized trajectory aggregation across `10,000 x N_trades` block-resampled trade outcomes in PyTorch/CuPy.
3. **TPU Policy:**
   - **Not selected for initial infrastructure.** Polymarket 5m datasets have `<10,000` discrete windows and heterogeneous branching rules incompatible with static XLA graph shapes without crippling padding/host-callback overhead. Only re-evaluate TPU if a future Phase adds multi-million-tick Transformer orderbook training **and** a benchmark proves `>=3x` throughput vs `T4` GPU.

---

## 7. Missing Adapter and Integration Inventory & Remediation Plan

Every gap discovered during inspection is documented below with exact remediation modules to be built cleanly inside `polybot/research/` (preserving live `polybot/strategy.py` and `polybot/execution/` undisturbed until explicit promotion):

### 7.1 Data & Replay Engine Blockers (Fixes `M01–M15` + Feeds)

| Blocker ID | Root Cause Observed in Repo | Affected Components | Remediation Module / Fix |
|---|---|---|---|
| **BLK-01** | `BacktestEngine.run_batch_window` (`polybot/backtest/engine.py:168-169`) has `elif ev_type == "chainlink_twap": continue` instead of calling `health.record_twap_tick(...)` | `R07_TwapLead`, `R24`, `M21`, `M28`, `M30`, TWAP mode `M01–M15` | Build `ResearchBacktestRunner` / patch `chainlink_twap` replay dispatch so recorded `chainlink_twap` ticks feed `FeedHealthTracker.record_twap_tick()` accurately |
| **BLK-02** | `WindowDataLoader` (`polybot/backtest/loader.py:271-280, 372-377`) strips `qty`, `buy_qty`, `sell_qty`, `n` from `binance.jsonl`, AND misses `event_type == "gap"` check on `binance.jsonl` | `R02`, `R03`, `R30`, `R31`, `M18`, `M21`, `M24` | New `ResearchArchiveReader` parsing BOTH compact (`buy_qty`, `sell_qty`, `qty`) and legacy (`raw.q`, `raw.m`) schemas + ignoring `gap` ticks cleanly |
| **BLK-03** | `WindowDataLoader._compact_market_raw` (`loader.py:61-96`) drops `last_trade_price` events recorded by `MarketRecorder._compact_market_event` (`recorder.py:385-396`) | `R14_Maker` realistic fill simulation | Retain `last_trade_price` prints in Stage-0 Parquet cache so maker simulation can test conservative trade-through fills (`trade_price <= bid_limit`) vs optimistic L1 cross |
| **BLK-04** | `BacktestEngine` runs each window with fresh `FeedHealthTracker`, fixed `stake_usd`, no cross-window history ledger | `M14`, `M21`, `M22`, `M30`, `R05`, `R38–R40`, `R49–R50`, `C02–C10` | Wrap `SessionRunner` keeping causal chronological state (`equity`, `vault`, `ema_equity`, `consec_losses`, `hourly_timestamps`, trailing 20-trade metrics, warm EWMA vol across adjacent windows) |

### 7.2 Missing Feature & Model Adapters (`M16–M30`)

1. **`CausalFeaturePipeline` (`polybot/research/features/`):**
   - **5s Parkinson Range Buffer (`M17`):** Incremental ring of 24 trailing 5s OHLC high-low buckets (`sigma_P`).
   - **180s Binance VWAP + OU Equilibrium Tracker (`M18`, `R22`, `R23`):** Volume-weighted mean/variance (`X_eq`, `theta` AR(1) decay) & 60s SMA/Bollinger std.
   - **Rolling Directional Drift & Trend Suite (`M19`, `R09`, `R16`, `R17`, `R18`, `R19`, `R20`, `R21`, `R32`):** Exact `15s` damped drift, `15s/60s` & `12s/26s/9s` EMAs, 120s Kaufman Efficiency Ratio `ER`, 10s ROC z-score, 5s vs 15s velocity, Lo-MacKinlay `VR(q=4)`.
   - **Cross-Venue Kalman State Filter (`M23`):** Exact 2-state `[x_t, b_t]` Kalman update fusing Chainlink & Binance spot prices.
   - **Binance Flow & Hawkes Accumulator (`M24`, `R02`, `R03`, `R30`, `R31`):** Exponentially decayed buy/sell intensity `I_t` (`beta=0.35/s`), 5s/15s/30s exact signed BTC flow windows, and causal rolling 15s volume median baseline.
   - **CUSUM Changepoint & Moment Calculators (`M26`, `M27`, `R27`):** Page-Hinkley/CUSUM squared-innovation detector + incremental 120s skewness/excess-kurtosis estimator + 1s jump detector.
   - **Exact Partial `[240s, t]` TWAP Settlement Bridge (`M28`):** Integrates observed Chainlink ticks inside `[window_start+240, t]` to compute locked $\alpha\cdot\text{TWAP}_{[240,t]}$ + remaining bridge variance.
   - **L1/L2 Microstructure & Net Utility Extractor (`M20`, `M29`, `R29`, `R41`, `R43`, `R47`):** Up/Down microprice $M$, Top-3 OBI share, Top-2 ask USD depth, and depth-walked net utility function `net_edge(stake_usd)`.
2. **`PredictorAdapters` (`polybot/research/predictors/`):** Concrete causal predictors implementing uniform `predict(tick_state, session_ctx) -> ModelPrediction(p_cal, z_score, raw_prob)` for `M14` (walk-forward Platt), `M16` (Student-t $\nu=5$), `M17..M20`, `M21` (online FTRL/SGD logistic), `M22` (Beta-Binomial grid), `M23..M30`.

### 7.3 Missing Rule Execution Stages & Hook Integration (`R01–R50`)
- **`PreEntryFilter` Stage (`session_risk` / `pre_entry_filter`):** Evaluates UTC hour / rolling spread (`R06`, `R33`), walk-forward regime PF (`R05`), 2-loss cooldown (`R38`), intraday -8% brake (`R39`), and hourly max-8 trade cap (`R40`) BEFORE tick scanning.
- **`TickConfirmationPipeline` Stage:** Evaluates ordered compatible active rules (`R01–R04`, `R07–R13`, `R16–R37`, `R41–R43`, `R49–R50`), enforcing rule-specific entry gates non-destructively (blocking a tick must NOT set `has_traded = True` until an actual BUY order fills/commits!).
- **`SizingModifier` Stage:** Executes `compose_compounding_stake(C_list, state)` FIRST, then applies bounded post-compounding modifiers `R47_DepthCappedStake` and `R48_ConfidenceTierMultiplier` clamped inside `[min_order_usd=$1.00, cap]`.
- **`PostEntryExitMonitor` Stage (`R44`, `R45`, `R46` + `M15`):** Tracks `peak_post_entry_prob` per open position on every tick after fill and fires early `SELL` limit/taker exits when stop/trailing/take-profit conditions trigger with remaining $\tau \ge \tau_{\min}$.

---

## 8. Research Engine Architecture

The Kaggle execution engine replaces ad-hoc per-window re-parsing with a **4-layer modular runtime** inside `polybot/research/`:

```mermaid
flowchart LR
    P["Parquet/NumPy Cache (Immutable Window Shards)"] --> F["CausalFeatureStream (Per-Window + Cross-Window Warmth)"]
    F --> M["Predictor[M01..M30] -> p_model, z_score"]
    M --> R["MultiRuleEvaluator[R_set] -> PASS / BLOCK / EXIT"]
    R --> S["CompoundingEngine[C_base, C_opt] -> target_stake_usd"]
    S --> E["RealisticSimBroker (400ms Latency, L2 Depth Walk, 5m Fees)"]
    E --> L["Session & Checkpoint Store (Trades, Daily Curve, SQLite)"]
    L -. "Closed Window Feedback" .-> F
    L -. "Equity/Vault/Loss Streak" .-> S
```

- **Strict Causality Invariant:** Feature tensors precomputed in Stage 0 are strictly **point-in-time backward-looking** (or exact `ts_ms`-indexed) within each window. Cross-window rolling statistics (`M14`, `M21`, `M22`, `M30`, `R05`, `R30`, `R33`, `R49`, `R50`, `C01–C10`) MUST be computed **strictly sequentially during replay** using ONLY settled outcomes up to `window_start - epsilon`.

---

## 9. Experiment Generation and Search Methodology

We DO NOT enumerate $30 \times 2^{50} \times 26$ naive configurations, and we DO NOT artificially restrict rule sets to $\le 5$ rules. Discovery operates across **4 disciplined, reproducible stages** gated every step by `validate_configuration()`:

### Stage A — Individual Baseline Profiling (`~90` Base Evaluations)
1. **30 Models (`M01–M30`)** paired with `[]` rules and baseline `C01_Flat1` (`$1.00` or `$5.00` constant linear benchmark). Purpose: isolate raw signal edge, Brier calibration, trade frequency, and win rate without compounding distortion.
2. **50 Rules (`R01–R50`)** ablated individually (+1 rule added) atop 3 diverse anchor models (`M01_B0`, `M13_BnLead`, `M23_KalmanBasisLead` or top Stage-A anchors) under `C01_Flat1`. Quantifies each rule's marginal delta (`ΔNetPnL`, `ΔWR`, `ΔMaxDD`, `ΔSharpe`, trade retention %). Reject clearly destructive rules that worsen drawdown AND expectancy across all anchors.
3. **10 Compounding Modes (`C01–C10`)** + valid `(base_sizer + C08/C10)` overlays (16 valid single+dual compounding configurations total per Table 6.3 in `RESEARCH_UNIVERSE_EXPANSION.md`) profiled atop top anchor baselines to isolate pure position-sizing risk/return geometry.

### Stage B — Compatibility-Filtered Multi-Rule Discovery (2, 3, and N Rules)
For top-performing Stage-A anchor models (`top ~8–10` models, ensuring structural diversity across Brownian, Kalman, Heavy-Tail, Microstructure, ML, and TWAP-exact families):
1. **Stage B1 (All Valid 2-Rule Pairs over Screened Rules):** Filter surviving rules by redundancy correlation (`corr(|pass_mask_A, pass_mask_B|) > 0.90` pairs pruned or flagged) and run valid compatible 2-rule pairs `(M, {r_a, r_b}, C01)` across the training partition.
2. **Stage B2 (3-Rule Expansion via Beam Search, beam width `B = 15`):** Expand top 2-rule seeds by adding 1 compatible rule from `R01–R50`, retaining only additions passing strict training-fold uplift (`ΔCalmar > 0` AND `trades >= N_min`).
3. **Stage B3 (Unbounded Greedy Forward Selection + Evolutionary Mutation, NO max-5 cap):** Continue expanding `k = 4, 5, 6, ...` compatible rules as long as out-of-fold validation (rolling CV *inside* the Train/Validation block — NEVER touching OOS!) shows genuine improvement. Enforce **Mandatory Leave-One-Out Rule Ablation** on every candidate `|R| >= 2`: any rule whose removal improves or leaves validation Sharpe/Calmar unchanged within noise is pruned immediately to kill complexity bloat.

### Stage C — Compounding & Non-Multiplicative Overlay Pairing
Top candidate `(Model + RuleSet)` signal streams are combined with all **`8` single `base_sizer`s** (`C01–C07, C09`) and **`14` valid `(base_sizer + C08/C10)` dual pairs** (`C01 + overlay` blocked as incompatible by `compatibility.py`!) — **`22` valid compounding settings per signal candidate** evaluated with identical signal logs AND realistic `$10–$20` + `$1.00`-floor capital replay!

### Stage D — Full Integrated Matrix & Selection-Bias Controls
Combine the surviving `(1 Model + K Compatible Rules + 1-2 Compatible Compounding)` configurations for full tick-level simulation + Monte Carlo + OOS testing.
- **Anti-Data-Mining & Multiple-Testing Control:** Track total hypotheses `M_total` tested on Train/Validation; compute **Deflated Sharpe Ratio (DSR)** / Benjamini-Hochberg adjusted p-values for Wilson win-rate edge above break-even, penalizing complex `k`-rule configurations with high trial counts before touching held-out OOS.

---

## 10. Backtesting and Execution Simulation Requirements

Realism rules enforced inside the Kaggle execution simulator (`PaperExecutionEngine`-compatible + friction upgrades):

1. **Order Fill Latency:** Preserve `latency_ms = 400.0` delay from decision tick (`created_at_ts + 0.40s` before book matching) matching `PaperExecutionEngine.process_pending_orders`.
2. **Taker Execution & L2 Book Walking:** Evaluate fills via `TokenOrderBook.simulate_buy(stake_usd, opposing_bids=opp_bids)` against top-`L` recorded ask levels (`+` complementary synthetic asks if needed), **not** flat L1 midpoint/top-ask alone. Record exact slippage vs signal-time ask (`slippage_cents = avg_fill - signal_ask`).
3. **Partial-Fill Sensitivity vs Current Behavior:** Explicitly note that current `PaperExecutionEngine._execute_taker` uses **all-or-nothing rejection** (`if remaining > 1e-6: return None`). Kaggle Stage-D verification must run **both** (a) strict production-parity all-or-nothing mode and (b) partial-fill capped to top-2 book depth (`R47`), reporting fill-rate impact cleanly.
4. **Polymarket 5-Minute Taker/Maker Fees:** Apply exact dynamic binary fee `fee_usd = shares * p * (1.0 - p) * fee_multiplier` matching `polybot/execution/fees.py` (`use_5m_crypto_fee=True`), plus sell-side fees on early exits (`R44–R46`).
5. **Minimum Order & Rounding Constraints:** Enforce Polymarket CLOB **`$1.00` minimum BUY order** (`min_trade_size_usd = 1.00`) and tick-size rounding (`0.01` price increment). Verify feasibility specifically at `$10–$20` initial bankroll (`C02`/`C03`/`C06`/`C09` naturally floor at `$1.00` per trade when `10%` of `$10` = `$1.00`, eliminating fractional scaling until bankroll grows above `~$10.50–$20.00`).
6. **Optimistic Maker Caveat (`R14_Maker`):** Because passive queue FIFO position cannot be observed directly from public L2 snapshots without user queue tracking, any `R14_Maker` backtest result MUST run a conservative **trade-through-or-strictly-better filter** (`last_trade_price <= bid_limit - 0.01` OR `best_ask <= bid_limit`) and be labeled explicitly with **`MAKER_QUEUE_ESTIMATED` caveat**.
7. **Authoritative Settlement (`K`):** Always settle against `resolution.json["winner"]` (`priceToBeat`, final 60s Chainlink TWAP). Exclude windows missing authoritative resolution (`NO_RESOLUTION`) from PnL claims rather than synthesizing outcomes.

---

## 11. Out-of-Sample and Walk-Forward Validation

Out-of-sample (OOS) survival is a **hard gating requirement**, never an optional bonus:

```
|<-------------------- Total Chronological Window Dataset (e.g. 7+ Days, 1,978+ Windows) -------------------->|
|======== Fold-Expanding Walk-Forward Training / Validation Block (~65–70%) ========|=== Held-Out OOS (~30–35%) ===|
|  Train Split 1 -> Val 1  |  Train 1..2 -> Val 2  |  Train 1..3 -> Val 3           |  STRICTLY UNTOUCHED UNTIL   |
|  (Platt / M21 / M22 / Beam Rule Discovery & Ablation happen strictly inside here)  |  FINAL COMMITTEE SIGN-OFF   |
```

1. **Zero-Leakage Chronological Partitioning:** Windows MUST remain sorted strictly by `window_start` epoch. Never use k-fold cross-validation across shuffled windows or intraday random splits (which leak shared volatility clusters and basis trends across boundaries).
2. **Expanding / Rolling Walk-Forward Inside Development:** All online learners (`M14_PlattWF`, `M21_OnlineLogistic`, `M22_BetaBinomial`, `M30_StackedMeta`) initialize from uninformative/neutral priors at `t = 0` and fit ONLY on `(resolved_window_end < current_window_start)`.
3. **Held-Out OOS Isolation:** Configuration hyperparameters, rule subsets (`Stage B`), and compounding pairings (`Stage C`) are frozen BEFORE scoring the final ~30–35% OOS slice (`e.g., Days 6–7+` or final unseen S3 days).
4. **Deterioration Metric & Gate:** Compute `OOS Retention Ratio = OOS_Daily_Sharpe / Dev_Daily_Sharpe` and `OOS Win-Rate Margin = OOS_WR - OOS_BreakEven_WR`. Any strategy whose OOS profit factor collapses `< 1.05`, whose OOS 95% lower Wilson CI drops below break-even (for sufficient N), or whose OOS degradation exceeds threshold is **automatically rejected**.

---

## 12. Monte Carlo Stress Testing

A strategy cannot pass on historical equity sequence luck alone. All Stage-D / Top-10 candidates undergo **`>= 10,000` simulated trajectories** (accelerated cleanly on Kaggle T4/P100 GPU or NumPy/Numba CPU workers):

1. **Dependence-Aware Block Bootstrap (Mandatory):**
   - Historical 5-minute BTC trades exhibit volatility clustering and bad-hour runs (so naive i.i.d. single-trade shuffling understates worst-case streaks!).
   - Sample contiguous **session blocks (`L = 6` to `24` consecutive hours / calendar day blocks, OR stationary bootstrap with expected block length matching empirical autocorrelation decay)** with replacement across `10,000` simulated 30-day (`~8,640` windows) and 7-day (`~2,016` windows) paths.
2. **Adverse Stress Overlay Scenarios (Run Separately & Labeled Synthetic):**
   - **Cost Shock:** Double effective taker slippage (+1 cent ask penalty / +50% fee buffer).
   - **Cold-Streak Injection:** Prepend 3 consecutive losing windows at `$10` / `$20` starting equity to verify CPPI (`C06`), Vault (`C04`), Smooth (`C02`), and Loss Cooldown (`R38`) survival.
   - **Win-Rate Haircut (-2.5% WR):** Randomly flip `2.5%` of marginal narrow-edge wins to losses to stress sensitivity to estimation noise.
3. **Mandatory Recorded Monte Carlo Percentiles (starting from `$20.00` AND `$10.00` seed):**
   - Median (`50th`), `5th`, `25th`, `75th`, `95th` percentile terminal equity & ROI
   - Median & `95th` percentile Maximum Drawdown (`$` and `%`)
   - Probability of Capital Depletion (`equity < $5.00` or `< 10x min $1.00 bet` / soft-floor breach)
   - Maximum simulated consecutive losing trades & consecutive losing days
   - Losing-day frequency distribution (`P(red_day)`) and Drawdown Recovery Time distribution (days/windows to new high-water mark).

---

## 13. Top 10 → Top 5 → Top 3 → Top 1 Elimination Process

Selection protects capital first while maximizing sustainable daily profit—never sacrificing ruin protection for backtest ROI:

### 13.1 Weighted Quantitative Scoring Framework (`0–100` Scale, Post-Gate Only)

| Evaluation Category | Weight | Concrete Quantitative Metrics Used |
|---|---:|---|
| **Net Profitability (Post-Friction)** | 20% | Net PnL, daily average net PnL, net ROI, Profit Factor, Expectancy/trade net of fees + L2 slippage |
| **Risk-Adjusted Returns** | 20% | Daily Sharpe Ratio, Daily Sortino Ratio, Calmar Ratio (`NetPnL / MaxDD`), Recovery Factor |
| **Drawdown & Capital Preservation** | 20% | Max Drawdown `%`, MC 95th-pct Max DD (`$20` & `$10` seed), Ulcer Index, Risk of Ruin (`< $5` depletion prob) |
| **Daily Consistency** | 15% | Green-day `%`, Red-day `%`, max consecutive red days, daily PnL CoV / stability across days |
| **Market Regime Adaptability** | 15% | Performance across Low/Med/High vol terciles, London/NYSE/Asia sessions, trending vs choppy windows |
| **Execution Realism & OOS Stability** | 10% | Walk-forward OOS retention ratio, fill rate under L2 depth walk, slippage sensitivity under +1c stress |

### 13.2 Hard Non-Compensatory Rejection Gates (Automatic Elimination)
Regardless of headline PnL or total score, any configuration failing ANY gate below is **rejected immediately**:
1. **OOS Gate Failure:** Unseen OOS Net PnL $\le 0$ OR OOS Profit Factor $< 1.05$ OR severe overfitting collapse (`OOS Expectancy < 0.35 * Dev Expectancy`).
2. **Monte Carlo Tail-Risk Failure:** `MC 5th-percentile 30-day terminal equity < starting capital * 0.70` OR `MC 95th-percentile Max Drawdown > 35%` OR `Risk of Ruin (< $5 seed breach) > 1.0%` at `$20` seed.
3. **Two-Tier Sample Size & Promotion Criteria (Interim vs Final Promotion):**
   - **Interim Discovery Tier (`7`-Day / `~1,978`-Window Archive):** Used strictly for Stage A–D candidate filtering and hypothesis triage on current data. Enforces scaled thresholds (`OOS N >= 20`, combined `N >= 60`) so high-selectivity rules (`R07`, `R11`, `R35`, `M12`) are not prematurely eliminated solely due to a 2-to-3 day OOS slice length; candidates passing here are stamped **`INTERIM_DISCOVERY_PASS`**.
   - **Final Promotion Tier (`>= 14–30` Accumulated S3 Days):** Mandatory before certifying daily consistency (`green-day %`, max consecutive red days) or authorizing live money consideration. Enforces full-scale statistical thresholds (`OOS N >= 50`, combined `N >= 150`, multi-week market-regime diversity) before granting **`FINAL_PROMOTION_CERTIFIED`**.
4. **Execution / Depth Unfeasibility:** Average order fill failure `> 20%` under L2 depth walk, or unverified `R14_Maker` queue dependency when conservative taker execution fails.
5. **Compounding Violation:** Any uncapped/martingale-like stake escalation or unapproved compatibility bypass.

### 13.3 Four-Stage Committee Funnel
- **Stage 1 (`All Searched Candidates → Top 10`):** Apply all Hard Rejection Gates, eliminate statistically weak / thin-depth / OOS-failing designs, diversify across model/rule families, select `Top 10` via weighted score. Record every elimination in `eliminated_stage1.jsonl`.
- **Stage 2 (`Top 10 → Top 5`):** Re-evaluate under +50% slippage & fee stress, rule ablation stability (ensure removing 1 rule doesn't crash edge completely -> no fragile single-parameter cliff), and intraday hour/regime variance. Eliminate 5 weakest.
- **Stage 3 (`Top 5 → Top 3`):** Apply extreme Monte Carlo stress overlays (cold-streak start, `-2.5%` WR haircut, high-vol subset performance, `$10` vs `$20` small-account rounding behavior). Eliminate 2 most fragile configurations.
- **Stage 4 (`Top 3 → Top 1`):** Final investment-committee review comparing long-term survival, operational simplicity (fewest fragile moving parts for equal OOS/MC quality), and live-readiness parity against `polybot/strategy.py` + `CapitalManager`. **If Top 2/3 remain statistically indistinguishable or evidence is insufficient, declare `NO CLEAR WINNER — ADDITIONAL DATA REQUIRED` rather than forcing a brittle selection.**

---

## 14. Checkpointing and Recovery Architecture

Kaggle sessions terminate at timeouts (9–12h) or preemption. The engine uses an **idempotent SQLite + JSONL ledger (`experiment_ledger.db` + `results.jsonl`)**:

### 14.1 Required Per-Experiment Schema
Every launched configuration writes an immutable record with:
- `experiment_id`: UUID / deterministic content hash
- `config_id`: Canonical `Mxx__R...__C...` ID from `build_config_id()`
- `model_id`, `rule_ids` (sorted tuple), `compounding_ids` (tuple of 1–2)
- `dataset_manifest_sha256`: Cryptographic hash of included S3 windows & counts
- `git_commit_sha`: Verified repo code hash (`dirty` flag prohibited for final Stage-D committee runs)
- `parameters_json`: Exact effective parameters + random seed (`seed_base`)
- `stage`: `"A" | "B1" | "B2" | "B3" | "C" | "D"`
- `status`: `"PENDING" | "RUNNING" | "COMPLETED" | "FAILED" | "REJECTED_GATE"`
- `started_at_utc`, `completed_at_utc`, `heartbeat_utc`
- `dev_metrics_json`, `oos_metrics_json`, `mc_metrics_json`, `validation_status` (`"VERIFIED" | "UNVERIFIED" | "FAILED_GATE"`)

### 14.2 Crash Recovery & Cloud Persistence
1. **Atomic Batch Flushing:** Checkpoint DB updates cleanly inside WAL transactions every `N = 25` experiments (or `60` seconds).
2. **Safe Resume:** On notebook restart, query `SELECT config_id FROM experiments WHERE status = 'COMPLETED' AND dataset_manifest_sha256 = ? AND git_commit_sha = ?`; skip finished work automatically and reset stale `RUNNING` rows (`heartbeat > 15m` old) back to `PENDING`.
3. **Off-Kaggle Periodic Backup:** Every `15` minutes (and before graceful exit), sync `experiment_ledger.db` + `results.jsonl` to `s3://<bucket>/research/checkpoints/<run_id>/` so even an abrupt Kaggle hardware wipe loses at most `<= 15` minutes of compute.

---

## 15. Results Pipeline — Kaggle → AWS S3 → Antigravity Local Project

Antigravity cannot connect directly to an ephemeral Kaggle VM filesystem. Therefore, **AWS S3 (`research/` prefix) acts as the deterministic bridge**, with manual Kaggle output download supported as fallback:

```mermaid
flowchart LR
    KOut["Kaggle Run Bundle (/kaggle/working/exports/<run_id>/)"] --> S3Push["Auto Upload to s3://<bucket>/research/runs/<run_id>/ (+ SHA256 Manifest)"]
    KOut -. "Manual Fallback Zip" .-> ManualZip["Kaggle Output UI Download"]
    S3Push --> FetchScript["Local Workstation: python scripts/fetch_kaggle_results.py --run-id <run_id>"]
    ManualZip --> LocalDir["Local Isolated Storage: data/research_results/<run_id>/ (Gitignored raw dumps)"]
    FetchScript --> LocalDir
    LocalDir --> AG["Antigravity Quantitative Inspection & Markdown Synthesis"]
    AG --> Reports["Versioned Summary Artifacts (Only light summaries committed; NEVER touch .env / live bots)"]
```

### Local Storage Protection (`--light` Default) & Export Bundle (`research/runs/<run_id>/`)
To protect the local `512 GB` SSD from heavy multi-gigabyte research dumps, `scripts/fetch_kaggle_results.py` operates strictly under **`--light` mode by default (`< 5 MB` per run)**:
- **`--light` Mode (Default, `< 5 MB` total):** Pulls ONLY `FINAL_RECOMMENDATION.md`, `validation_report.md`, `leaderboard_summary.csv`, `committee_selection.json`, and `dataset_manifest.json` (+ `reproducibility_meta.json`). Never downloads `.parquet` artifacts or full `.jsonl` trade-by-trade raw logs locally.
- **`--full` Mode (Explicit Opt-In Only):** Downloads the complete bundle including heavy `experiments.jsonl`, `elimination_log.jsonl`, `monte_carlo_summary.parquet`, and `equity_drawdown_curves.parquet` for deep offline inspection.

Full standardized Kaggle export bundle written to `s3://<bucket>/research/runs/<run_id>/`:
- `dataset_manifest.json` & `reproducibility_meta.json` (`git_commit_sha`, Python/NumPy/PyTorch/Arrow versions, random seeds, Kaggle hardware profile)
- `experiments.jsonl` & `elimination_log.jsonl` *(heavy — `--full` only)*
- `leaderboard_summary.csv`, `validation_report.md`, `committee_selection.json`, `FINAL_RECOMMENDATION.md` *(lightweight — synced in default `--light` mode)*
- `monte_carlo_summary.parquet` & `equity_drawdown_curves.parquet` *(heavy — `--full` only)*

---

## 16. Proposed Directory and Notebook Structure

*(Proposed future additions — NOT created in this architecture phase)*

```text
polymarketbot/
├── polybot/
│   └── research/
│       ├── __init__.py                 # [EXISTS]
│       ├── models.py                   # [EXISTS] 30 ModelSpecs
│       ├── rules.py                    # [EXISTS] 50 RuleSpecs
│       ├── compounding.py              # [EXISTS] 10 CompoundingSpecs + evaluators
│       ├── compatibility.py            # [EXISTS] Validation engine
│       ├── composer.py                 # [EXISTS] Multi-rule ResearchConfiguration
│       ├── ingestion/                  # [IMPLEMENTED - Phase 2A] S3 client, tar streaming, flat Parquet ETL, manifest builder
│       ├── features/                   # [PROPOSED] Causal Parkinson, OU, Kalman, Hawkes, TWAP bridge, CLOB L2 extractors
│       ├── predictors/                 # [PROPOSED] Concrete predictor implementations for M14, M16-M30
│       ├── engine/                     # [PROPOSED] Multi-rule pipeline, post-entry exits R44-46, SessionRunner, L2 sim
│       ├── search/                     # [PROPOSED] Stage A-D generators, forward/beam/genetic search, LOO ablation
│       ├── validation/                 # [PROPOSED] Chronological OOS splits, DSR, 10k block-bootstrap Monte Carlo (CPU/GPU)
│       └── checkpoint/                 # [PROPOSED] SQLite + JSONL atomic resume & S3 result exporter
├── kaggle/                             # [IMPLEMENTED - Phase 2A] Pure Kaggle execution scripts & orchestration notebooks
│   ├── README.md
│   ├── requirements-kaggle.txt
│   └── notebooks/
│       ├── 00_s3_etl_to_parquet.ipynb      # [IMPLEMENTED] Streaming S3 ingest -> Parquet feature/L2 store
│       ├── 01_parity_and_benchmarks.ipynb  # Parity verification vs local BacktestEngine + CPU/GPU timing
│       ├── 02_stage_ab_rule_discovery.ipynb# Stage A baselines + Stage B beam/ablation rule search
│       ├── 03_stage_cd_compounding_mc.ipynb# Stage C/D full eval + GPU 10k-path Monte Carlo + OOS
│       └── 04_committee_selection.ipynb    # Top 10->5->3->1 scoring, stress tests & S3 export bundle
├── scripts/
│   ├── s3_nightly_sync.py              # [EXISTS - keep production sync untouched]
│   ├── telegram_commander.py           # [EXISTS - keep untouched]
│   └── fetch_kaggle_results.py         # [IMPLEMENTED - Phase 2A] Pulls verified S3 research/runs/<id> -> data/research_results/ (--light default)
├── data/
│   └── research_results/               # [GITIGNORED] Downloaded Kaggle artifacts isolated from live DBs
└── tests/
    ├── test_research_universe.py       # [EXISTS] 6 tests passing
    ├── test_research_ingestion.py      # [IMPLEMENTED - Phase 2A] Synthetic tar, S3 resume, ETL & --light fetch tests
    └── test_research_engine_parity.py  # [PROPOSED] Exact causal/parity/MC/checkpoint tests
```

---

## 17. Required Kaggle Secrets and Configuration

Configure all secrets under **Kaggle Notebook -> Add-ons -> Secrets** (never paste keys inside code cells, notebook outputs, Markdown, or `.ipynb` widget state):

| Kaggle Secret Name | Purpose | Verified Value / Source | Required Scope / Policy |
|---|---|---|---|
| `AWS_ACCESS_KEY_ID` | IAM Access Key or STS temp key for Kaggle S3 client | **NEW IAM USER / STS REQUIRED** *(not yet created; EC2 uses instance role)* | Dedicated Kaggle IAM identity (separate from EC2 root/admin) |
| `AWS_SECRET_ACCESS_KEY` | IAM Secret Key paired with `AWS_ACCESS_KEY_ID` | **NEW IAM USER / STS REQUIRED** | Rotated periodically; never logged |
| `AWS_SESSION_TOKEN` | Optional temporary STS token if federated short-lived credentials are used | Optional *(blank if standard IAM key)* | Preferred security model if using STS AssumeRole |
| `S3_ARCHIVE_BUCKET` | Target S3 bucket holding `raw/` & `research/` | `alphora-polymarket-btc-archive` *(update if migrated in March)* | Configurable to avoid hardcoded bucket coupling |
| `AWS_REGION` | AWS S3 bucket region | `eu-west-1` | Ensures regional endpoint match |

### Recommended Least-Privilege IAM Policy for Kaggle Role/User
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadHistoricalMarketArchivesOnly",
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::alphora-polymarket-btc-archive",
      "Condition": {"StringLike": {"s3:prefix": ["raw/*", "status/*", "research/*"]}}
    },
    {
      "Sid": "DownloadRawArchivesAndStatus",
      "Effect": "Allow",
      "Action": ["s3:GetObject"],
      "Resource": [
        "arn:aws:s3:::alphora-polymarket-btc-archive/raw/*",
        "arn:aws:s3:::alphora-polymarket-btc-archive/status/*"
      ]
    },
    {
      "Sid": "ReadWriteResearchOutputsOnly",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::alphora-polymarket-btc-archive/research/*"
    }
  ]
}
```
Notice `dbs/*` (production SQLite ledgers) and `s3:DeleteObject` across `raw/*` are **explicitly denied / omitted** from Kaggle's IAM permissions.

---

## 18. Testing and Verification Plan

Before launching any full-scale discovery sweep on Kaggle, every adapter and engine component must pass strict local & Kaggle small-batch tests:

1. **Backtest Engine Parity Tests (`M01–M13, M15`):**
   - Replay a 50-window sample (`data/raw_24h/`) through both `BacktestEngine` (patched for `chainlink_twap` comparison) and the new `ResearchEngine` over Parquet cache -> assert exact match (`0` difference in trade timestamps, sides, fill prices, fees, and settled PnL to `$0.01`).
2. **Causal Leakage Invariance Tests:**
   - Shuffle/corrupt future window data after index `T` -> assert predictions, online learner weights (`M14`, `M21`, `M22`, `M30`), and trailing rule filters (`R05`, `R49`, `R50`) for all windows `<= T` remain **bit-for-bit identical**.
3. **Adapter Unit & Mathematical Sanity Tests:**
   - Verify Parkinson estimator `M17`, Kalman basis `M23` convergence on synthetic cointegrated step jumps, Hawkes intensity decay `M24`, partial `[240, t]` TWAP bridge `M28` variance decay to zero at `t = 300s`, Student-t `M16` tail symmetry, and exit triggers `R44–R46`.
4. **S3 ETL & Resume Fault-Injection Tests:**
   - Mock truncated downloads, corrupt `.tar.gz` bytes, missing `resolution.json`, and kill mid-batch -> verify MD5 mismatch quarantine, clean skip on resume, and zero duplicate Parquet rows.
5. **Dual-Compounding Non-Multiplicative Property Tests:**
   - Extend `tests/test_research_universe.py` over simulated multi-window equity paths to verify `C08` / `C10` overlays NEVER exceed `base_stake` and `C04_Vault` reserve sweeps remain strictly isolated from trading drawdowns.
6. **Hardware Benchmark Gate (Notebook 01):**
   - Benchmark 200 windows on Kaggle CPU vs Kaggle `T4` GPU to confirm exact wall-clock throughput before scaling to full Stage B/C/D runs.

---

## 19. Implementation Phases and Dependencies

```mermaid
flowchart LR
    P2A["Phase 2A: S3 IAM Setup + Streaming ETL & Parquet/Memmap Store"] --> P2B["Phase 2B: Blocker Patches (BLK-01..04) + Causal Feature & Predictor Adapters"]
    P2B --> P2C["Phase 2C: Multi-Rule Executor, Post-Entry Exits, Dual-Compounding & Parity Tests"]
    P2C --> P2D["Phase 2D: Checkpointer, GPU Monte Carlo & Stage A-D Discovery Notebooks"]
    P2D --> P2E["Phase 2E: Validation Execution on Kaggle -> S3 Fetch -> Committee Review"]
```

| Phase | Deliverables | Dependencies | Exit Criterion |
|---|---|---|---|
| **Phase 2A (Data Pipeline)** | `polybot/research/ingestion/`, Notebook `00_s3_etl_to_parquet.ipynb`, IAM Kaggle Read/Research policy | User creates Kaggle IAM Secrets & confirms S3 policy | Full S3 raw archive converts cleanly to verified Parquet cache (`~1–2 GB`) with 0 silent drops |
| **Phase 2B (Adapters & Fixes)** | Fix `BLK-01..04`, implement `polybot/research/features/` + `predictors/` (`M14, M16–M30`) | Phase 2A schema finalized | All 30 models & 50 rules transition to `READY` in automated unit & parity suite |
| **Phase 2C (Execution & Search Engine)** | Multi-rule executor, `R44–R46` exits, `C01–C10` session state loop, Stage A–D search | Phase 2B unit tests passing | 50-window exact parity test + zero-leakage test passing cleanly |
| **Phase 2D (MC, Checkpointing & Sync)** | `10,000`-path block-bootstrap MC engine (CPU/GPU), SQLite checkpointer, `scripts/fetch_kaggle_results.py`, Notebooks `01–04` | Phase 2C | Fault-injection resume test + Notebook 01 Kaggle benchmark pass |
| **Phase 2E (Authorized Research Runs)** | Full Kaggle research execution, S3 export bundle, Committee Selection & Local Report | Phase 2D + explicit user launch approval | Defensible Top 1 (or Inconclusive) report inspected locally in Antigravity |

---

## 20. Risks, Limitations, and Unresolved Decisions

1. **Historical Sample Horizon Limit:** As of `2026-12-12`, S3 holds `7` days (`1,978` verified windows) of compact live-recorded history. Seven days cannot span full secular BTC bull/bear/crash cycles; long-run regime robustness remains bounded until continuous 30+ day S3 archiving accumulates larger unseen OOS months (make sure `polybot-recorder` continuous prune mode keeps expanding S3 coverage!).
2. **Pre-Existing Baseline Test Suite Issue:** `tests/test_paper_soak.py` currently fails `3` legacy reversal-strategy soak tests (unrelated to `EdgeStrategy` and `polybot/research/`); must remain clearly documented so Phase 2 CI gates isolate cleanly.
3. **Maker Queue Position Unobservability (`R14_Maker`):** Archived `market.jsonl` lacks live user order-book FIFO queue state; passive maker simulations remain approximate estimates until validated via live paper fills.
4. **Small-Account Rounding Friction (`$10–$20` Seed / `$1.00` Floor):** At `$10–$20` starting equity, `10%` sizing (`$1.00–$2.00`) hits Polymarket's `$1.00` minimum share/order floor constantly, compressing differences between compounding curves (`C02`, `C04`, `C06`, `C09`) until account equity scales past `~$30–$50`.
5. **AWS March Account Migration:** Documented in `AWS_IRELAND_SETUP.md`; S3 bucket `alphora-polymarket-btc-archive` must be parameterized via Kaggle Secrets so bucket cutover breaks nothing.
6. **Unresolved Decisions Requiring User Approval Before Phase 2A Implementation:**
   - **UD-1:** Will you provision a dedicated least-privilege AWS IAM User (or STS Role) for Kaggle Secrets vs temporary manually rotated keys?
   - **UD-2:** Should Kaggle write experiment bundles back to `s3://alphora-polymarket-btc-archive/research/` automatically (requires `s3:PutObject` scoped strictly to `research/*`), or remain **strictly S3 read-only** (`GetObject`/`ListBucket`) while relying on Kaggle Notebook Output zip download?
   - **UD-3:** Are we committing the full `~1.5 GB` Stage-0 Parquet cache as a **private Kaggle Dataset** (fast `<15s` startup across Notebooks `01–04`) so Kaggle sessions only hit S3 once per new archive week?
   - **UD-4:** Confirm whether `research` baseline comparison runs should evaluate both `5-second`/`250ms` Polymarket parity (`latency_ms=400`, all-or-nothing) AND `$1.00`-stake `$20`-seed small-capital feasibility runs simultaneously in Stage C/D.
