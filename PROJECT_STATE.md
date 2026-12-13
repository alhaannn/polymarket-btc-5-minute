# Project State & Context Handoff

> **Read this file first** whenever starting a new session or after context compaction.  
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored)*  
> - Daily 7-day quantitative tracking & candidate rules (`R1`–`R6`, `S1`, `S2`): [7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)

---

## 1. Current Status & Roadmap (Updated `2026-12-14 IST` — Top-3 Finalists, Latency Fix, Kaggle Pipeline & 24/7 Recorder)

We completed the initial **7-day forward paper test (`2026-12-05` → `2026-12-12 IST`, `1,986` valid resolved windows)**, evaluated all `1,125` combinations in [ULTIMATE_SYSTEM_SELECTION.md](./ULTIMATE_SYSTEM_SELECTION.md), deployed the Top-3 finalists to EC2 paper validation (`$20.00` starting equity), patched post-latency price spikes (`cf800f7`), expanded the research universe (`30 × 50 × 10`) for Kaggle execution, and upgraded `polybot-recorder` + `/recorder/` to **24/7 continuous capture with full-bucket S3 storage & monthly bill tracking**.

### What We Have Built & Deployed So Far
1. **Top-3 Finalists Deployed to EC2 Paper Fleet (`0cb313e`, `2e45ddc`, `$20.00` Start Balance):**
   - Replaced the `B0`/`B9`/`B11` Day-1–7 control group with the Top-3 finalists from `ULTIMATE_SYSTEM_SELECTION.md`:
     - **`polybot-paper` (`CFG_0934` — `M13 + R7 + C4 Vault`, `/paper/`):** TWAP lead filter (`R7`), vaulted drawdown protection (`C4`), plus live 5m fee correction (`0cb313e`).
     - **`polybot-paper1` (`CFG_0932` — `C2_Smooth10`, `/paper1/`):** Smooth fractional compounding finalist (`2e45ddc`).
     - **`polybot-paper2` (`CFG_0935` — `C5_VolAdapt`, `/paper2/`):** Volatility-adaptive sizing finalist (`2e45ddc`).
   - Updated dashboard & Telegram `/status` + `/pnl` cards to track vault/compounding telemetry across all three bots, and fell back `/status` feed health to paper bots whenever the recorder is stopped (`9309080`).
2. **Dec 13 Execution Latency & WebSocket Patch (`cf800f7`):**
   - **Root Cause Fixed:** Paper bots entered trades when a tick passed pre-latency guards, waited `400ms`, and filled blindly into a spiked ask price that erased net edge (exceeding `price_max` / minimum edge threshold).
   - **Fix Applied (`polybot/execution/paper.py`, `base.py`, `backtest/engine.py`):** Guarded post-latency fill prices against upward price spikes (`price_max` + minimum post-latency edge check) and tightened WebSocket keepalive handling (`feeds/binance.py`, `clob_ws.py`), verified by 3 new tests in `tests/test_execution.py`.
3. **Quantitative Research Universe Expansion & Kaggle Infrastructure (`polybot/research/`, `kaggle/`):**
   - Expanded from `15 × 15 × 5` to **`30 Models × 50 Rules × 10 Compounding Strategies`** ([RESEARCH_UNIVERSE_EXPANSION.md](./RESEARCH_UNIVERSE_EXPANSION.md)) with compatibility gating (`polybot/research/compatibility.py`, `composer.py`).
   - Designed & built the full Kaggle research stack ([KAGGLE_RESEARCH_ARCHITECTURE.md](./KAGGLE_RESEARCH_ARCHITECTURE.md)):
     - **`polybot/research/ingestion/` (`s3_client.py`, `archive_reader.py`, `parquet_etl.py`):** Streams S3 `.tar.gz` windows into flat `float32` L2 Parquet shards (`kaggle/notebooks/00_s3_etl_to_parquet.ipynb`).
     - **`polybot/research/features/` + `predictors/`:** Causal point-in-time feature extraction (with parallel chunked `precompute_window_feature_panels()`) and unified `M01–M30` predictors (`BLK-01`–`BLK-04` resolved inside research).
     - **`polybot/research/engine/` + `search/`:** Causal multi-rule `R01–R50` evaluator (`PostEntryExitMonitor` for `R44–R46`), L2 depth-walked `SimBroker`, multi-core `SessionRunner`, and Stage A–D beam/genetic rule search.
     - **`polybot/research/validation/` + `checkpoint/` + `pipeline/`:** Chronological Two-Tier OOS validation, `>= 10,000`-path block-bootstrap Monte Carlo (`auto` CPU/GPU), Top `10 → 5 → 3 → 1` committee selection, SQLite+S3 checkpointing, `kaggle/notebooks/01`–`05_unified_research_pipeline.ipynb`, and `scripts/fetch_kaggle_results.py` (`--light` default).
4. **Continuous 24/7 Pruned Recorder, Live S3 Usage & Cost Estimator (`polybot/s3_billing.py`, `2026-12-14`):**
   - Switched `polybot-recorder` from its expired `168h` `--no-autorestart` mission (`started_at_ts=1796418579`, stopped cleanly on Dec 11 `21:09 UTC` after 168.00h) to **24/7 continuous capture** (`--max-hours 0 --min-free-gb 1.5`) paired with cron **`--enable-prune --prune-hours 48`** so EC2 retains only the recent 48h locally after S3 `MD5+Size` verification.
   - Added `polybot/s3_billing.py` (`summarize_s3_objects`, `estimate_s3_monthly_bill`, `scan_s3_bucket_usage`): scans **all** S3 prefixes (`raw/`, `dbs/`, `research/`, `status/`) and estimates AWS S3 `eu-west-1` monthly charges (`$0.023/GB-mo` + PUT/LIST/GET + intra-region/100GB free-tier egress + 30-day growth projection).
   - Updated `MarketRecorder` (`300s` background live S3 refresh + `POST /api/recorder/s3/refresh`) and `/recorder/` UI (`24/7 Continuous Capture`, **S3 Total Space** prefix breakdown, **Est. S3 Monthly Bill** KPI card, and **Refresh S3** button), plus fixed `polybot/main.py` `--data-dir .../data/raw` so `data_dir` resolves cleanly to its parent `data/`.

### What Remains / Next Priorities
1. **Complete Kaggle Unified Pipeline Run (`05_unified_research_pipeline.ipynb`):**
   - Finish Stage B2/B3 + Stage C/D + 10k Monte Carlo + Top-10→1 Committee export to `s3://alphora-polymarket-btc-archive/research/runs/<run_id>/`, then pull lightweight artifacts locally via `scripts/fetch_kaggle_results.py --light`.
2. **Accumulate ≥ 14–30 Days of S3 Windows & Monitor Top-3 Paper Bots:**
   - Observe `CFG_0934` / `CFG_0932` / `CFG_0935` post-`cf800f7` forward alignment on EC2 and re-run Final Promotion Tier OOS checks once ≥ 14–30 days accumulate.
3. **Before March AWS Account Expiry (Migration):**
   - Sync `s3://alphora-polymarket-btc-archive` inside `eu-west-1` and cut over EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs to the new AWS account.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-14 IST` — Top-3 Finalists + 24/7 Recorder)

Do **not** touch `polybot-live` (`id 0`) unless explicitly requested.

| PM2 Name | Route / Port | Ledger / Data | Status / Config Summary |
| :--- | :---: | :--- | :--- |
| `polybot-live` | `/` (`8080`) | `data/live_ledger.db` | Online (`31D+` uptime), `$0.03` equity — **untouched** |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **`CFG_0934` (`M13 + R7 + C4 Vault`)**: `$20.00` paper validation + post-latency spike/edge guard (`cf800f7`) |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **`CFG_0932` (`C2_Smooth10`)**: `$20.00` paper validation + post-latency spike/edge guard (`cf800f7`) |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **`CFG_0935` (`C5_VolAdapt`)**: `$20.00` paper validation + post-latency spike/edge guard (`cf800f7`) |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **24/7 Continuous Compact Recorder (`--max-hours 0`, autorestart)** + **Live Full-Bucket S3 Usage & Monthly Bill UI** + `00:00 IST` `--enable-prune --prune-hours 48` cron |
| **`polybot-telegram`** | Bot API (Long-Poll) | `.env.s3` (Isolated) | **Whitelisted Command Bot (`scripts/telegram_commander.py`)**: Apple-styled `/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help` (paper feed fallback when recorder stopped) |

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
| S3 & Alerts | `scripts/s3_nightly_sync.py`, `telegram_commander.py`, `fetch_kaggle_results.py` | Nightly `00:00 IST` S3 archive sync, `tar`/`MD5` verification, `--enable-prune --prune-hours 48`, SQLite `.backup`, full-bucket usage + cost ledger, Apple HTML digests, Telegram bot & Kaggle light result puller |
| Dashboards | `polybot/dashboard/server.py`, `recorder_server.py`, `auth.py`, `state.py` | Edge Quant Trading UI (`/`, `/paper/`, `/paper1/`, `/paper2/`) and 24/7 Recorder Monitor + Live S3 Space & Monthly Bill UI (`/recorder/`, `POST /api/recorder/s3/refresh`) |
| Backtesting | `polybot/backtest/loader.py`, `engine.py`, `sweep.py`, `report.py`, `calibrate.py` | Parses raw/tar windows, replays ticks via `PaperExecutionEngine` (`_NullLedger`), fits Platt `(a, b)` & evaluates Path-A hypotheses |
| Kaggle Research | `polybot/research/{ingestion,features,predictors,engine,search,validation,checkpoint,pipeline}`, `kaggle/notebooks/00..05` | Streaming S3→Parquet ETL, causal feature precomputation, `M01–M30` × `R01–R50` × `C01–C10` multi-core simulation, Two-Tier OOS validation, 10k block-bootstrap Monte Carlo, SQLite/S3 checkpointing & unified pipeline |
| Runtime | `polybot/main.py`, `polybot/execution/paper.py`, `base.py`, `live.py` | Async loops, `resolve_btc_strike_k`, post-latency upward spike & edge erosion guard (`cf800f7`), UI state sync, `apply_initial_loss_protection`, execution engines & SQLite ledgers |
