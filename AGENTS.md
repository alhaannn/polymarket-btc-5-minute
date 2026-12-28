# AGENTS.md — AI Agent Cold-Start & Codebase Index

> **Read this file first** after any session reset or context compaction.
> - Live/Paper fleet state & recent changes: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - Kaggle research engine, `M01–M36` (15 active search models) `× R01–R54 × C01–C11` specs & Notebook 05/06 guide: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - EC2 SSH, PM2, NGINX, cron & S3 ops: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored — do not modify unless asked)*

---

## 1. Current Production Truth Table (`2026-12-28 IST`)

| Item | Current Verified Reality |
|---|---|
| **Active Branch** | `feature/new-5m-strategy` |
| **16.6-Day Exit & ER Audit (`kaggle_exit_er_20261221`)** | **`WINNER_SELECTED` (`FINAL_PROMOTION_CERTIFIED`, `4,222`w / `16.60`d):** #1 **`M10__R5x_e57c49__C07+C10`** (`67.66`, `2.14` OOS PF, `$47.81` Full `$10`, `22.31%` DD) · #2 **`M10__R01+R04+R46__C11+C10`** (`67.27`, `$39.04` MC) · #3 Max-Profit **`M05__R31+R46__C11+C08`** (`65.21`, **`$80.30`** Full `$10` / **`$143.90`** MC, `15G:3R`) · #4 Chop-Proof **`M08__R18+R46__C11+C08`** (`ER>=0.20`, `96.83%` WR, `2.80` PF, `14G:2R`). Full audit: [FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md](./data/research_results/kaggle_exit_er_20261221/FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md). |
| **EC2 Live (`polybot-live`, `/` `:8080`)** | Active (`online`), **`M08_ER20_R46_P50_C11_C08`**: `220–285s`, `[0.87, 0.95]`, `MIN_EDGE=0.025`, `Z>=1.3`, **`MIN_ER_120S=0.20`**, **`R46 P<=0.50 (1.5s persist)`**, **`C11 + C08`**, **`MICRO_STAKE_CAP_USD=25.00`**, **`AUTO_ANCHOR_TARGET_USD=20.0`**, **`SPRINT_ENABLED=true` (`sprint_20261228_10_to_20`)**: Bullet 1 splits `$21.46` → `Active=$10.00` + `Protected=$11.46`, rolling `98.5%` toward `$20.00` (with 1 auto reserve Bullet 2 fallback) and auto-reverts to `C11+C08`. |
| **EC2 Paper Fleet (`:8081–8083`)** | `paper`: **`M05_R31_R46_C11_C08`** (`180–245s`, `0.85–0.96`, `Z>=1.2`, `R31` OFI, `R46_Pure_0s`, `C11+C08`) · `paper1`: **`M08_ER20_Bid30_2s`** (`220–285s`, `0.87–0.95`, `ER>=0.20`, `BidStop<=0.30 (2.0s)`, `C11+C08`) · `paper2`: **`M05_R31_ER15_SpotAdv50`** (`180–245s`, `0.85–0.96`, `R31` OFI, `ER>=0.15`, `SpotAdv<=0.50 (1.5s)`, `C11+C08`). All 3 run `$10` reset / `$1` floor and **Live-Parity Execution**. |
| **Polymarket Fee Policy (Nov 20, 2026)** | Dynamic 5m crypto taker fee: `shares * 0.05 * p * (1 - p)` (`POLYMARKET_5M_CRYPTO_FEE_COEFF=0.05`), maker `0%`, rebates `0%` (`< $200k` 30d vol). |
| **Settlement Physics & Feeds** | Markets settle `"Up"` iff final `[240s, 300s]` Chainlink 60s TWAP `>= priceToBeat (K)`. Legacy RTDS (`ws-live-data.polymarket.com`) is dead (`400`); live feeds use authenticated PolyBolt (`wss://ws-live-v2.polymarket.com/ws`), passing `CHAINLINK_API_KEY` if set or automatically falling back to free `provider="pyth"` (`BTC/USD`) with rolling 60s TWAP synthesis + official Gamma `priceToBeat`. |
| **Recorder & S3 (`polybot-recorder`, `:8084`)** | 24/7 continuous compact capture (`--max-hours 0 --min-free-gb 1.5`), `00:00 IST` cron `scripts/s3_nightly_sync.py --enable-prune --prune-hours 48`, `/recorder/` shows live bucket GB & monthly AWS estimate (`polybot/s3_billing.py`). Never interrupt `polybot-recorder` without explicit user instruction. |
| **Live CLOB Execution Guardrails** | `live.py` uses `py_clob_client_v2`, `POLY_SIG_TYPE=3`, `position_id` token routing, `tick_size="0.01"` quantization (`maker<=2` dec USDC, `taker<=4` dec shares), `+1¢` marketable `FAK` BUY buffer clamped to `[price_min, price_max]` & `1.5%` slippage, `2.5¢` pre-submit crash guard (`<price_min` / `dropped>` latches shut; `FAK` no-match / upward spikes retry `3x`), non-blocking `asyncio.to_thread` balance sync, and 3-step `R46` `FAK` SELL ladder (`bid`, `bid-$0.02`, `bid-$0.05`). |

---

## 2. Fast Codebase Navigation Index

### Core Trading Runtime (`polybot/`)
- `polybot/main.py` (`main.py` entrypoint) — Async event loop, market discovery, `resolve_btc_strike_k`, live/paper tick dispatch, `handle_order_rejected` retry hooks, background live balance sync, settlement, Telegram triggers.
- `polybot/config.py` — Dataclasses loaded from `.env*`: `FeedsConfig`, `RecorderConfig`, `StrategyConfig` (`require_ofi_align`, `enable_r48_conf_tier`, `enable_r50_wr_throttle`, `min_er_120s`, `r48_max_stake_usd`, `trailing_prob_stop`, `trailing_prob_persist_sec`, `trailing_prob_max_exit_prob`, `stop_loss_bid_max`, `stop_loss_bid_min`, `stop_loss_bid_persist_sec`, `stop_loss_require_adverse_spot`, `enforce_post_latency_edge`, `entry_retry_*`), `RiskConfig` (`sizing_mode`, `risk_overlay`, `c10_*`, `c08_*`), `LiveConfig` (`micro_stake_cap_usd`, `live_pre_submit_adverse_drop`, `live_entry_*`), `DashboardConfig`.
- `polybot/strategy.py` — `LegacyStrategy`, `ReversalStrategy`, `EdgeStrategy` (`_effective_spot_and_twap`, `_effective_z_min` for `R50`, `R48` confidence tier book re-walk, `_check_early_exit` for `R46`/`BidStop`, `configure_entry_retries`, `on_live_entry_retry_eligible`, `snapshot_telemetry`).
- `polybot/model.py`, `polybot/filters.py`, `polybot/risk.py`, `polybot/tz.py`, `polybot/session.py`, `polybot/sizing.py` — Brownian/TWAP probability (`Platt` calibration), `RollingEWMAVol`, pre-trade filters (`R07`, `R22`, `R31_OFIAlignment`, `R50_RollingWinRateThrottle` Z-override, spread/depth/slippage), `RiskManager`, IST trading day & session PnL helpers.
- `polybot/feeds/` — `rtds.py` (PolyBolt Spot + 60s TWAP + `CHAINLINK_API_KEY` / auto `pyth` fallback + L2 credential derivation), `binance.py` (`qty` & `is_buyer_maker` taker flow), `clob_ws.py` (`TokenOrderBook` L2 reconstruction + complement asks + REST fallback), `health.py` (`FeedHealthTracker` divergence/gap/TWAP + 5s/30s Binance OFI tracking).
- `polybot/gamma.py` — Gamma API market discovery (`price_to_beat`) and settlement lookup (`get_resolution_details`).
- `polybot/multi_market.py` — Paper multi-asset orchestrator and slot arbiter (`arbiter.acquire/release`).
- `polybot/recorder.py`, `polybot/s3_billing.py` — Compact 5-minute `.tar.gz` tick/orderbook capture & full S3 bucket storage/bill estimator.
- `polybot/monitor.py` — `TelegramAlerter` (live entry, settlement, `R46` exit, `C04` vault sweep, `C10` pause alerts).

### Execution & Capital Accounting (`polybot/execution/`, `polybot/capital/`)
- `polybot/execution/base.py`, `fees.py`, `ledger.py` — `Order`/`Fill`/`Position` dataclasses, exact `0.05 * p * (1 - p)` 5m fee formula, SQLite `TradeLedger`.
- `polybot/execution/live.py` — Real Polymarket CLOB order execution, precision quantization, pre-submit adverse guard, `is_retryable_live_entry_miss`, 3-step `R46` SELL ladder, wallet & Polygon RPC balance check.
- `polybot/execution/paper.py` — Realistic simulated fill engine (`latency_ms`, `reject_adverse_price_drop`, optional `enforce_post_latency_edge`, `price_min`/`price_max`, `is_retryable_entry_miss`).
- `polybot/capital/manager.py`, `ledger.py`, `reconciliation.py`, `cell.py`, `models.py`, `sizing.py`, `simulation.py`, `soak.py` — `CapitalManager` (`C04_Vault`, `C07_InverseRiskBudget`, `C11_RegimeFilteredKelly`, `C08_EquityEMAOverlay`, `C10_DailyRiskCapOverlay`, plus idempotent 2-bullet `Sprint` reserve compounding `ensure_sprint_initialized` / `evaluate_sprint_after_settlement`), vault sweeps, wallet sync, reconciler.

### Web Dashboards (`polybot/dashboard/`)
- `polybot/dashboard/server.py`, `recorder_server.py`, `auth.py`, `state.py` — Workstation HTTP/API servers (`/` `:8080`, `/paper/` `:8081`, `/paper1/` `:8082`, `/paper2/` `:8083`, `/recorder/` `:8084`).
- `polybot/dashboard/static/` — `index.html`, `app.js`, `style.css`, `login.html`, `recorder.html`, `recorder.js`.

### Backtest, Ops Scripts & Kaggle Research
- `polybot/backtest/` (`backtest.py` CLI) — Legacy single-strategy replay (`engine.py`, `loader.py`, `calibrate.py`, `report.py`, `sweep.py`).
- `polybot/research/` — Kaggle research architecture: `models.py` (`M01–M36`, with `ACTIVE_MODEL_IDS_15` curated active search), `rules.py` (`R01–R54`), `compounding.py` (`C01–C11`), `compatibility.py`, `composer.py`, `ingestion/` (S3 streaming & flat `float32` Parquet ETL), `features/` (`CausalFeaturePipeline` & slotted `PrecomputedWindowPanel`), `predictors/` (`M01–M36` adapters), `engine/` (`rule_evaluator.py`, `sim_broker.py`, `session_runner.py`), `search/` (`generators.py`), `validation/` (`oos_validator.py`, `monte_carlo.py`, `committee.py`), `checkpoint/` (`ledger.py`, `exporter.py`), `pipeline/` (`unified_runner.py`, `incumbent_benchmark.py`, `progress_monitor.py`).
- `kaggle/notebooks/` — Primary zero-edit weekly discovery: `05_unified_research_pipeline.ipynb`; head-to-head tournament: `06_paper_vs_challengers_benchmark.ipynb`; Live/Paper exit & Kaufman `ER_120s` ablation: `07_live_paper_exit_and_er_ablation.ipynb`; modular ETL/stages: `00..04`.
- `scripts/` — `s3_nightly_sync.py` (00:00 IST backup + prune + digest), `telegram_commander.py` (`/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`), `live_daily_digest.py`, `fetch_kaggle_results.py` (`--light` default).
- `tests/` — Pytest suite (`pytest.ini` configured; run targeted modules e.g. `python -m pytest tests/test_live.py tests/test_execution.py -q`).

---

## 3. Agent Rules & Environment Gotchas
1. **Never Expose Secrets:** Never read/print/commit `.env*`, private keys, CLOB API credentials, or AWS keys (`BypassSandbox: true` still runs locally — never echo secrets).
2. **Windows Shell / Git Rules:**
   - Local shell is **Windows PowerShell 5.1** (use `;`, never `&&` or `||`; avoid `rg`, `head`, `tail`).
   - Run `git add`/`git commit`/`git push` and `ssh` with **`BypassSandbox: true`** (sandbox blocks OneDrive `index.lock` and network).
   - For multi-line remote Python over SSH, pipe `@' ... '@ | ssh ... "bash -s"` or `./venv/bin/python -` to avoid PowerShell quote stripping, and pass `-o ConnectTimeout=8 -o BatchMode=yes` cleanly.
3. **Never Modify Untested Live Paths Silently:** Whenever editing `polybot/strategy.py`, `polybot/execution/live.py`, `polybot/execution/paper.py`, or `polybot/main.py`, keep existing `StrategyConfig` defaults backwards-compatible for unit tests, verify targeted `pytest` locally AND on EC2, and only restart the intended PM2 process (`--update-env`).
