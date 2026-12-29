# AGENTS.md — AI Agent Cold-Start & Codebase Index

> **Read this file first** after any session reset or context compaction.
> - Live/Paper fleet state & recent changes: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - Kaggle research engine, `M01–M36` (15 active search models) `× R01–R54 × C01–C11` specs & Notebook 05/06/07/08 guide: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - 6-Bot research & `6,501`-window empirical deep audit: [6bots.md](./6bots.md) · [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md)
> - Automated `POLY_SIG_TYPE=3` (`pUSD` → Bridge → Relayer V2) withdrawal blueprint: [widhrawal.md](./widhrawal.md)
> - EC2 SSH, PM2, NGINX, cron & S3 ops: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored — do not modify unless asked)*

---

## 1. Current Production Truth Table (`2026-12-30 IST`)

| Item | Current Verified Reality |
|---|---|
| **Active Branch** | `feature/new-5m-strategy` |
| **16.6-Day Exit & ER Audit (`kaggle_exit_er_20261221`)** | **`WINNER_SELECTED` (`FINAL_PROMOTION_CERTIFIED`, `4,222`w / `16.60`d):** #1 **`M10__R5x_e57c49__C07+C10`** (`67.66`, `2.14` OOS PF, `$47.81` Full `$10`, `22.31%` DD) · #2 **`M10__R01+R04+R46__C11+C10`** (`67.27`, `$39.04` MC) · #3 Max-Profit **`M05__R31+R46__C11+C08`** (`65.21`, **`$80.30`** Full `$10` / **`$143.90`** MC, `15G:3R`) · #4 Chop-Proof **`M08__R18+R46__C11+C08`** (`ER>=0.20`, `96.83%` WR, `2.80` PF, `14G:2R`). Full audit: [FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md](./data/research_results/kaggle_exit_er_20261221/FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md). |
| **EC2 Live (`polybot-live`, `/` `:8080`)** | Active (`LIVE_CELLS_ENABLED=true`, starts `PAUSED`, `M08_ER20_R46_P50`): `220–285s`, `[0.87, 0.95]`, `MIN_EDGE=0.025`, `Z>=1.3`, `MIN_ER_120S=0.20`, `R46 P<=0.50 (1.5s persist)`, **`MICRO_STAKE_CAP_USD=25.00`**. Atomic single-CLOB coordinator merging 3 isolated Cells in WAL `data/live_ledger.db` (`live_cells.py`) + `/` views **`bot6_ratchet33` (`$10.00` → `$3.33/$6.67` `33/67` Ratchet + `1L_MidStop`)**. |
| **EC2 Viewers & Paper Fleet (`:8081–8083`)** | `paper` (`:8081` `/paper/`): **`cell-viewer` `bot4_ratchet20`** (`$10.00` → `$2.00/$8.00` `20/80` Ratchet + `1L_MidStop`, real money) · `paper1` (`:8082` `/paper1/`): **`cell-viewer` `baseline_m08`** (`$1.16` remainder `C11+C08` `$1+`, real money) · `paper2` (`:8083` `/paper2/`): **`M05_R31_ER15_SpotAdv50`** (`$10` paper, untouched). |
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
- `polybot/execution/withdraw.py` — Automated `pUSD -> BSC BEP20 USDT` withdrawal engine (`PolymarketBridgeClient`, `DepositWalletRelayerClient` via `py-builder-relayer-client`, `AutoWithdrawExecutor`, `ensure_builder_api_creds`).
- `polybot/execution/paper.py` — Realistic simulated fill engine (`latency_ms`, `reject_adverse_price_drop`, optional `enforce_post_latency_edge`, `price_min`/`price_max`, `is_retryable_entry_miss`).
- `polybot/capital/live_cells.py`, `manager.py`, `ledger.py`, `reconciliation.py`, `cell.py`, `models.py`, `sizing.py`, `simulation.py`, `soak.py` — `LiveCellCoordinator` (multi-cell live WAL ledger, `+40%` ratchet sweeps, `1L_MidStop`), `CapitalManager` (`C04_Vault`, `C07_InverseRiskBudget`, `C11_RegimeFilteredKelly`, `C08_EquityEMAOverlay`, `C10_DailyRiskCapOverlay`), vault sweeps, wallet sync, reconciler.

### Web Dashboards (`polybot/dashboard/`)
- `polybot/dashboard/server.py`, `recorder_server.py`, `auth.py`, `state.py` — Workstation HTTP/API servers (`/` `:8080`, `/paper/` `:8081`, `/paper1/` `:8082`, `/paper2/` `:8083`, `/recorder/` `:8084`).
- `polybot/dashboard/static/` — `index.html`, `app.js`, `style.css`, `login.html`, `recorder.html`, `recorder.js`.

### Backtest, Ops Scripts & Kaggle Research
- `polybot/backtest/` (`backtest.py` CLI) — Legacy single-strategy replay (`engine.py`, `loader.py`, `calibrate.py`, `report.py`, `sweep.py`).
- `polybot/research/` — Kaggle research architecture: `models.py` (`M01–M36`, with `ACTIVE_MODEL_IDS_15` curated active search), `rules.py` (`R01–R54`), `compounding.py` (`C01–C11`), `compatibility.py`, `composer.py`, `ingestion/` (S3 streaming & flat `float32` Parquet ETL), `features/` (`CausalFeaturePipeline` & slotted `PrecomputedWindowPanel`), `predictors/` (`M01–M36` adapters), `engine/` (`rule_evaluator.py`, `sim_broker.py`, `session_runner.py`), `search/` (`generators.py`), `validation/` (`oos_validator.py`, `monte_carlo.py`, `committee.py`), `checkpoint/` (`ledger.py`, `exporter.py`), `pipeline/` (`unified_runner.py`, `incumbent_benchmark.py`, `exit_and_er_benchmark.py`, `six_bots_withdrawal_benchmark.py`, `progress_monitor.py`).
- `kaggle/notebooks/` — Primary zero-edit weekly discovery: `05_unified_research_pipeline.ipynb`; head-to-head tournament: `06_paper_vs_challengers_benchmark.ipynb`; Live/Paper exit & Kaufman `ER_120s` ablation: `07_live_paper_exit_and_er_ablation.ipynb`; 6 Capital-Splitting Bots + Daily Withdrawal & Milestone Schedule (~6,500+w): `08_six_bots_withdrawal_benchmark.ipynb`; modular ETL/stages: `00..04`.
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
