# Project State & Context Handoff

> **Read this file first** whenever starting a new session or after context compaction.  
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored)*  
> - Daily 7-day quantitative tracking & candidate rules (`R1`–`R6`, `S1`, `S2`): [7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)

---

## 1. Current Status & Roadmap (Updated `2026-12-16 IST` — Live `M09+R7+R46` + `C04+C10` Migration)

We completed the **`1,321`-trial expanded Kaggle discovery (`kaggle_run_phase2_final`)** and the **`6`-model `$10`-seed / `$1`-floor Head-to-Head Tournament (`paper_vs_challengers_w1`)** across the 7-day (`2,011` window / `6.98` day) archive, ported **`R46_TrailingProbStop`** + **`C10_DailyRiskCapOverlay`** + **`C08_EquityEMAOverlay`** behind opt-in production flags, upgraded the EC2 paper fleet (`polybot-paper`, `polybot-paper1`, `polybot-paper2`, `$10.00` clean reset), and migrated **`polybot-live`** (`id 13`, `/`, `127.0.0.1:8080`, `data/live_ledger.db`) to **`M09__R07+R46__C04+C10`** (`$10.00` clean reset, preserved **`PAUSED`** state awaiting wallet funding & manual dashboard **Run**).

### What We Have Built & Deployed So Far
1. **Kaggle Discovery & Head-to-Head Tournament Findings (`2026-12-14` – `2026-12-15`):**
   - **`kaggle_run_phase2_final` (`05_unified_research_pipeline.ipynb`):** Evaluated `30 × 50 × 10` space using slotted low-RAM precomputation + 10k-path block-bootstrap MC. Verdict: **`INCONCLUSIVE` (`INTERIM_DISCOVERY_PASS`)** awaiting `>= 14–30` days of data, with Top-3 **`M09__R07+R46__C04+C10`** (`73.48`), **`M09__R07+R46__C04`** (`73.40`), and **`M09__R07+R46__C04+C08`** (`73.34`).
   - **`paper_vs_challengers_w1` (`06_paper_vs_challengers_benchmark.ipynb`, `$10` start / `$1` sub-`$10` floor):**
     - **EC2 `M13__R07` Raw (`CFG_0934`/`0932`/`0935`) Failed Hard Gates (`REJECTED_HARD_GATE`):** Dropped `$10.00 → $4.80–$4.86` (`74.7%–75.3%` MaxDD, `1.025` OOS PF, `3` red Dev days, **`71.32%` `$10`-seed ruin**).
     - **EC2 `M13` + 4 Rules (`paper_plus4`/`1_plus4`/`2_plus4`) Overfitted Dev:** Earned `+$25–$40` in Dev but collapsed Out-of-Sample (`0.827–0.969` compounded OOS PF).
     - **Top 3 `M09__R07+R46` Swept Top 5 (`STAGE_4_RUNNER_UP`, `74.06`):** `0` red days out of 6 Dev + 3 OOS UTC buckets (`100%` green days historically), `$10.00 → $29.33` (`$10.00` Vaulted), `2.043` OOS PF (`86.17%` WR), `11.68%` MaxDD, **`0.00%` MC ruin** (`$34.94` median / `$23.27` `p05` terminal equity on `$10` start).
2. **Production Port of `R46`, `C10`, `C08` & EC2 Paper Fleet Upgrade (`2026-12-15`):**
   - **Strategy & Config (`polybot/config.py`, `strategy.py`):** Added opt-in `TRAILING_PROB_STOP` (`R46`: triggers taker `SELL` / `EARLY_EXIT` when `tau >= 20s`, `peak_p - p_cal >= 0.28`, and `best_bid - p_cal >= 0.05` using `use_5m_crypto_fee`), keeping `StrategyConfig` default `False` (`polybot-live` unaffected).
   - **Capital Overlays (`polybot/capital/ledger.py`, `manager.py`):** Added opt-in `RISK_OVERLAY` (`c10_daily_cap` `12%` / `$2.00` UTC daily loss cap; `c08_equity_ema` 20-trade EMA drawdown throttle), plus early-exit arbiter/open-position handling in `polybot/main.py` and Telegram labels (`M09·C4+10`, `M09·C4`, `M09·C4+08`) in `scripts/s3_nightly_sync.py` & `telegram_commander.py`.
   - **EC2 Rollout (`$10.00` Clean Reset, History Preserved):** Backed up `.env.paper*` (`*.bak_m13_before_m09`), reset `paper_ledger.db`, `paper1_ledger.db`, `paper2_ledger.db` cleanly to `$10.00` (`$1.00` base floor), and restarted `polybot-paper`, `polybot-paper1`, `polybot-paper2`, and `polybot-telegram` (verified by `47/47` local tests and `19/19` EC2 pytest checks).
3. **Live `polybot-live` Migration to `M09__R07+R46__C04+C10` (`2026-12-16 IST`):**
   - **Strategy & Capital Config (`.env`):** Mirrored `M09_088_094` (Chainlink spot + 60s TWAP, `[0.88, 0.94]`, `220–285s`, `edge >= 2.5%`, `Z >= 1.3`, `400ms` latency, `USE_5M_CRYPTO_FEE=true`) + `R07_TwapLead` + `R46_TrailingProbStop` (`EARLY_EXIT=false`, `TRAILING_PROB_STOP=true`, `tau_min=20s`, cushion `0.05`) + `C04_Vault` (`$10.00` seed, `$1.00` base/sub-`$10` floor, first sweep at `$15.00`) + `C10_DailyRiskCapOverlay` (`12%`, **`$2.05` min daily loss floor** so one `-$1.01` loss leaves `$1.04 >= $1.00` for a second recovery trade before UTC daily pause).
   - **Operational Safety & Persistence:** Backed up `.env` & `data/live_ledger.db`, reset `live_ledger.db` non-destructively to `$10.00` (`Active $10.00 / Vault $0.00 / Next Sweep $15.00`, `91` prior rows preserved as `PRE-RESET`), persisted `PAUSED` operational state (`data/live_control_state.json`), and fixed synchronous CLOB `R46` early-exit settlement & `C4`-preserving wallet sync in `polybot/main.py` + `capital/manager.py`.
   - **Live UI & Telegram Reporting:** Updated `/` dashboard to display `M09_R7_R46_C4_C10`, `$10` seed, `$1.00` stake, `$15.00` next sweep, and live `C10` cap status; wired `TelegramAlerter` (`polybot/monitor.py`) for live entry, settlement, `R46` early exit, `C04` sweep, and `C10` pause alerts; added `scripts/live_daily_digest.py` (`00:00 IST` cron) and `/pnl` / `/losses` / `/logs live` support in `scripts/telegram_commander.py` (leaving `scripts/s3_nightly_sync.py` completely unchanged).
4. **Dec 13 Execution Latency & WebSocket Patch (`cf800f7`):**
   - Guarded post-latency fill prices against upward price spikes (`price_max` + minimum post-latency edge check) across `polybot/execution/paper.py`, `base.py`, `backtest/engine.py`.
4. **Quantitative Research Universe Expansion & Kaggle Infrastructure (`polybot/research/`, `kaggle/`):**
   - Expanded from `15 × 15 × 5` to **`30 Models × 50 Rules × 10 Compounding Strategies`** ([RESEARCH_UNIVERSE_EXPANSION.md](./RESEARCH_UNIVERSE_EXPANSION.md)) with compatibility gating (`polybot/research/compatibility.py`, `composer.py`).
   - Built [KAGGLE_RESEARCH_ARCHITECTURE.md](./KAGGLE_RESEARCH_ARCHITECTURE.md) & `polybot/research/`: streaming S3→Parquet ETL (`00_s3_etl_to_parquet.ipynb`), chunked feature precomputation, causal `M01–M30 × R01–R50 × C01–C10` multi-core simulation, Two-Tier OOS validation, 10k-path block-bootstrap MC, SQLite+S3 checkpointing, zero-edit weekly **`05_unified_research_pipeline.ipynb`** (`weekend_incremental`), **`06_paper_vs_challengers_benchmark.ipynb`**, and `scripts/fetch_kaggle_results.py` (`--light` includes `head_to_head_table.csv` / `.json`).
5. **Continuous 24/7 Pruned Recorder, Live S3 Usage & Cost Estimator (`polybot/s3_billing.py`, `2026-12-14`):**
   - Switched `polybot-recorder` to **24/7 continuous capture** (`--max-hours 0 --min-free-gb 1.5`) paired with cron **`--enable-prune --prune-hours 48`** and live full-bucket S3 usage & monthly bill estimator at `/recorder/`.

### What Remains / Next Priorities
1. **Fund & Resume `polybot-live` (`PAUSED`):**
   - Deposit `$10.00+ USDC.e` to `0x5923CFc24AA6f876f27bc9257890126a8c3E72B6` and click **Run** on `/` when ready to trade live under `M09__R07+R46__C04+C10`.
2. **Accumulate `>= 14–30` Days & Run Weekly Notebook `05`:**
   - Run `kaggle/notebooks/05_unified_research_pipeline.ipynb` (`weekend_incremental`) once `>= 14` days of S3 archives accumulate; review `FINAL_PROMOTION_CERTIFIED` status.
3. **Before March AWS Account Expiry (Migration):**
   - Sync `s3://alphora-polymarket-btc-archive` inside `eu-west-1` and cut over EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs to the new AWS account.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-16 IST` — Live `M09+R7+R46` + Paper Fleet + 24/7 Recorder)

| PM2 Name | Route / Port | Ledger / Data | Status / Config Summary |
| :--- | :---: | :--- | :--- |
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | Online (**`PAUSED`**), **`M09_R7_R46_C4_C10`**: `M09` (`0.88–0.94`, Chainlink, `z>=1.3`, `edge>=2.5%`) + `R7` + `R46` + `C4 Vault` + `C10 DailyCap 12%` (`$10.00` start / `$2.05` daily floor) |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **`M09_R7_R46_C4_C10`**: `M09` (`0.88–0.94`, Chainlink, `z>=1.3`, `edge>=2.5%`) + `R7` + `R46` + `C4 Vault` + `C10 DailyCap 12%` (`$10.00` start) |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **`M09_R7_R46_C4`**: `M09` (`0.88–0.94`, Chainlink, `z>=1.3`, `edge>=2.5%`) + `R7` + `R46` + `C4 Vault` (`$10.00` start) |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **`M09_R7_R46_C4_C08`**: `M09` (`0.88–0.94`, Chainlink, `z>=1.3`, `edge>=2.5%`) + `R7` + `R46` + `C4 Vault` + `C08 EMA20` (`$10.00` start) |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **24/7 Continuous Compact Recorder (`--max-hours 0`, autorestart)** + **Live Full-Bucket S3 Usage & Monthly Bill UI** + `00:00 IST` `--enable-prune --prune-hours 48` cron |
| **`polybot-telegram`** | Bot API (Long-Poll) | `.env.s3` (Isolated) | **Whitelisted Command Bot (`scripts/telegram_commander.py`)**: Apple-styled `/status`, `/pnl` (`M09·C4+10`, `M09·C4`, `M09·C4+08`), `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help` |

Recent commits on branch `feature/new-5m-strategy`:
- `97eb281` / `be9715a`: Expanded Day-7 `15 × 15 × 5` unhalted profit-first matrix and Day-7 audit in `7_DAY_RESEARCH_RULES.md`.
- `ccb313e`: Full `1,125`-combination evaluation and Top-3 committee finalists in `ULTIMATE_SYSTEM_SELECTION.md`.
- `0cb313e`: Live 5m fee calculation fix and `CFG_0934` (`M13 + R7 + C4 Vault`) implementation with dashboard/Telegram updates.
- `9309080`: Telegram `/status` feed health fallback to paper bots when recorder is stopped.
- `2e45ddc`: `CFG_0932` (`C2_Smooth10`) and `CFG_0935` (`C5_VolAdapt`) Top-3 finalists + dashboard/Telegram support.
- `cf800f7`: Post-latency upward price spike & edge erosion guard (`polybot/execution/paper.py`, `base.py`, `backtest/engine.py`) + WebSocket keepalive hardening (`tests/test_execution.py`).
- *(2026-12-14)*: `polybot/s3_billing.py`, continuous 24/7 recorder mode UI, `POST /api/recorder/s3/refresh`, full-bucket S3 prefix totals & `eu-west-1` cost estimator, plus Kaggle Research Architecture & `polybot/research/` Phases 1–2D pipeline (`05_unified_research_pipeline.ipynb`).

---

## 3. Critical Polymarket Mechanics Verified on Dec 2, 2026

1. **Markets Resolve on Chainlink 60s TWAP, Not Spot:**
   Live Gamma descriptions (`btc-updown-5m-*`) resolve to `"Up"` iff Chainlink's **60-second BTC/USD TWAP** (`eventMetadata.finalPrice`) is `>= eventMetadata.priceToBeat` (`K`) at the end of the 5-minute window.
2. **Legacy RTDS (`wss://ws-live-data.polymarket.com`) Is Deprecated (`statusCode 400`):**
   Polymarket moved Chainlink crypto feeds to authenticated **PolyBolt (`wss://ws-live-v2.polymarket.com/ws`)**.
   - `polybot/feeds/rtds.py` derives L2 CLOB credentials from `POLY_PRIVATE_KEY` (`derive_polybolt_credentials`), subscribes to `price.crypto` (`feed="chainlink"`) and `price.crypto.twap` (`window_seconds=60`, `feed="chainlink_twap"`), and keeps legacy RTDS message parsing for tests.
   - Read-only PolyBolt L2 credentials (`PAPER` simulation mode — no live order signing on paper bots) are configured across `.env.paper`, `.env.paper1`, and `.env.paper2`.

---

## 4. Repository Module Map

| Area | File | Responsibility |
| :--- | :--- | :--- |
| Config | `polybot/config.py` | Env/YAML config (`FeedsConfig`, `RecorderConfig`, `StrategyConfig`, `RiskConfig`, `LiveConfig`) |
| Feeds | `polybot/feeds/rtds.py` | PolyBolt WebSocket client (`price.crypto` + `price.crypto.twap`) + legacy RTDS compatibility |
| | `polybot/feeds/binance.py`, `clob_ws.py`, `health.py` | Binance trade stream, L2 CLOB orderbook reconstruction (`TokenOrderBook`), feed staleness/divergence |
| Gamma | `polybot/gamma.py` | Market discovery (`price_to_beat` when present) & resolution (`get_resolution_details`: `winner`, `priceToBeat`, `finalPrice`) |
| Strategy | `polybot/strategy.py` | `LegacyStrategy`, `EdgeStrategy` (Brownian + TWAP + filters), `ReversalStrategy`, `InitialRecoveryTracker` |
| Math & Risk | `polybot/model.py`, `filters.py`, `risk.py`, `tz.py` | `ProbabilityModel` (`compute_probability` & `compute_twap_probability`), `RollingEWMAVol`, `FilterEngine`, `RiskManager`, IST schedule |
| Recording | `polybot/recorder.py`, `s3_billing.py` | 24/7 compact JSONL writer (`WindowWriter`), 100ms Binance flow, active-token CLOB filter, live full-bucket S3 scanner & `eu-west-1` monthly cost estimator |
| S3 & Alerts | `scripts/s3_nightly_sync.py`, `telegram_commander.py`, `fetch_kaggle_results.py` | Nightly `00:00 IST` S3 archive sync, `tar`/`MD5` verification, `--enable-prune --prune-hours 48`, SQLite `.backup`, full-bucket usage + cost ledger, Apple HTML digests, Telegram bot (`M09·C4+10`, `M09·C4`, `M09·C4+08`) & Kaggle light result puller |
| Dashboards | `polybot/dashboard/server.py`, `recorder_server.py`, `auth.py`, `state.py` | Edge Quant Trading UI (`/`, `/paper/`, `/paper1/`, `/paper2/`) and 24/7 Recorder Monitor + Live S3 Space & Monthly Bill UI (`/recorder/`, `POST /api/recorder/s3/refresh`) |
| Backtesting | `polybot/backtest/loader.py`, `engine.py`, `sweep.py`, `report.py`, `calibrate.py` | Parses raw/tar windows, replays ticks via `PaperExecutionEngine` (`_NullLedger`), fits Platt `(a, b)` & evaluates Path-A hypotheses |
| Kaggle Research | `polybot/research/{ingestion,features,predictors,engine,search,validation,checkpoint,pipeline}`, `kaggle/notebooks/00..06` | Streaming S3→Parquet ETL, causal feature precomputation, `M01–M30` × `R01–R50` × `C01–C10` multi-core simulation, Two-Tier OOS validation, 10k block-bootstrap Monte Carlo, SQLite/S3 checkpointing, weekly pipeline (`05`) & head-to-head benchmark (`06`) |
| Runtime | `polybot/main.py`, `polybot/execution/paper.py`, `base.py`, `live.py` | Async loops, `resolve_btc_strike_k`, post-latency upward spike & edge erosion guard (`cf800f7`), UI state sync, `apply_initial_loss_protection`, execution engines & SQLite ledgers |
