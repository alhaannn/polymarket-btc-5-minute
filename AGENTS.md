# AGENTS.md — AI Agent Cold-Start & Codebase Index

> **Read this file first** after any session reset or context compaction.
> - Live/Paper fleet state, recent milestones & active priorities: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - Quantitative universe (`M01–M52 × R01–R68 × C01–C11`), Bots 1–6 & Kaggle Notebooks `05–10`: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Automated `POLY_SIG_TYPE=3` (`pUSD` → Bridge → Relayer V2 → BSC USDT) withdrawal spec & verified live receipt: [widhrawal.md](./widhrawal.md)
> - Audited research outputs (`6,501w` & `6,869w`): [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md) · [HIGH_WR_DEEP_AUDIT.md](./data/research_results/kaggle_high_wr_20261230/HIGH_WR_DEEP_AUDIT.md)
> - EC2 SSH, PM2, NGINX, cron & S3 ops: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored — do not modify unless asked)*

---

## 1. Current Production Truth Table (`2026-12-31 IST`)

| Item | Current Verified Reality |
|---|---|
| **Active Branch** | `feature/new-5m-strategy` |
| **Latest Kaggle Discovery (`kaggle_high_wr_20261230`, `6,869`w)** | **`WINNER_SELECTED` (`FINAL_PROMOTION_CERTIFIED`):** **`M39__R55_VR__Hold`** / **`M39__R55_VR__R62_TwapGuard`** (`75.07`, `288`t = `85.71%` of `M08`, **`97.22%` Full WR / `98.33%` OOS WR**, **`4.61` OOS PF**, `$185.24` Bot 6 30d MC wealth, **`0.02%` ruin**, **`0.00%` Bot 4 ruin**) · Rank #4 **`M38__R55_VR__Hold`** (`96.02%` Full WR, `0.05%` ruin). Live `M08_ER20_R46P50` degraded to `88.64%` late-Dec OOS (`29.16%` Bot 6 MC ruin), prompting `/paper2/` shadow testing. Audit: [HIGH_WR_DEEP_AUDIT.md](./data/research_results/kaggle_high_wr_20261230/HIGH_WR_DEEP_AUDIT.md). |
| **6-Bot & Withdrawal Study (`kaggle_six_bots_20261229`, `6,501`w)** | Proved **`1L_MidStop`** mandatory for split/sprint Bots (`0.64%` Bot 6 ruin vs `2.65%` `NoStop` / `11.45%` `2L_MidStop` on `M08`); certified **`Bot 6` (`33/67` `4w` Ratchet) + `W35`** (`$246.93` W0 / `$209.55` W35 22.6d wealth) and **`Bot 4` (`20/80` `4w` Ratchet) + `W35`** (`0.01%` ruin). Audit: [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md). |
| **EC2 Live (`polybot-live`, `/` `:8080`)** | Online (`LIVE_CELLS_ENABLED=true`, `PRIME_HOURS_ONLY=false` `24/7`, `M08_ER20_R46_P50`): `220–285s`, `[0.87, 0.95]`, `MIN_EDGE=0.025`, `Z>=1.3`, `MIN_ER_120S=0.20`, `R46 P<=0.50 (1.5s)`, **`MICRO_STAKE_CAP_USD=25.00`**. Atomic single-CLOB coordinator merging 3 isolated Cells in WAL `data/live_ledger.db` (`live_cells.py`) + `/` renders **`bot6_ratchet33`** (`$10.00` seed -> `33/67` Ratchet + `1L_MidStop` + `W35`). |
| **EC2 Cell Viewers (`:8081–8082`)** | `paper` (`:8081` `/paper/`): **`cell-viewer` `bot4_ratchet20`** (`$10.00` seed -> `20/80` Ratchet + `1L_MidStop` + `W35`, real money) · `paper1` (`:8082` `/paper1/`): **`cell-viewer` `baseline_m08`** (`$1.16` remainder `C11+C08` `$1+`, real money, `NoStop`). |
| **EC2 Shadow Runner (`polybot-paper2`, `:8083`)** | Online (`data/paper2_ledger.db`, **`PRIME_HOURS_ONLY=false` `24/7`**): **`M39__R55_VR__R62_TwapGuard`** (`220–285s`, `[0.90, 0.96]`, `MIN_EDGE=0.020`, `Z>=1.50`, `R55_AdaptiveER_TwapLock`, `R56` `MIN_VR_Q4=0.98`, `R62` `alpha>=0.20 & twap_z>=0.40`) seeded at **`$20.00`** simulated **Bot 6 (`33/67` `4w` Ratchet + `1L_MidStop` + `$25` cap + `[SIMULATED W35]`)**. |
| **Automated `W35` Payout (`widhrawal.md`)** | **`AUTO_WITHDRAW_ENABLED=true`** (`00:00 IST` merged `35%` profit skim on `bot6` + `bot4`, `$10` cell floor, `$2` min) -> Bridge + Relayer V2 (`POLY_SIG_TYPE=3` `DepositWallet`, `0.00 POL` gas) -> **BSC (`56`) BEP20 `USDT`**. First live payout verified `2026-12-31 00:00 IST` (`$2.23 pUSD` -> `~$2.20 USDT`, Binance receipt confirmed). |
| **Polymarket Fee & Oracle Physics** | Dynamic 5m fee: `shares * 0.05 * p * (1 - p)` (`POLYMARKET_5M_CRYPTO_FEE_COEFF=0.05`), maker `0%`. Settles `"Up"` iff `[240s, 300s]` Chainlink 60s TWAP `>= K`. Live feeds use authenticated PolyBolt (`wss://ws-live-v2.polymarket.com/ws`), auto-falling back to free `provider="pyth"` (`BTC/USD`) + rolling 60s TWAP + Gamma `priceToBeat`. |
| **Recorder & S3 (`polybot-recorder`, `:8084`)** | 24/7 continuous compact capture (`--max-hours 0 --min-free-gb 1.5`), `00:00 IST` cron `scripts/s3_nightly_sync.py --enable-prune --prune-hours 48`, `/recorder/` shows live bucket GB & AWS estimate (`polybot/s3_billing.py`). **Never interrupt `polybot-recorder`.** |
| **Live CLOB Execution (`live.py`)** | `py_clob_client_v2`, `POLY_SIG_TYPE=3`, `tick_size="0.01"` quantization, `+1¢` marketable `FAK` BUY clamped to `[price_min, price_max]` & `1.5%` slippage, `2.5¢` pre-submit crash guard (`<price_min` / `dropped>` latches shut; upward misses retry `3x`), non-blocking `asyncio.to_thread` balance sync, 3-step `R46` `FAK` SELL ladder. |

---

## 2. Fast Codebase Navigation Index

### Core Trading Runtime (`polybot/`)
- `polybot/main.py` (`main.py` entrypoint) — Event loop, market discovery, `resolve_btc_strike_k`, live/paper/cell-viewer/paper2 dispatch, `handle_order_rejected`, background balance sync, `00:00 IST` W35 rollover, settlement, Telegram hooks.
- `polybot/config.py` — Dataclasses loaded from `.env*`: `FeedsConfig`, `RecorderConfig`, `StrategyConfig` (`require_ofi_align`, `enable_r48_conf_tier`, `enable_r50_wr_throttle`, `min_er_120s`, `min_vr_q4`, `r55_*`, `r62_*`, `trailing_prob_stop`, `trailing_prob_persist_sec`, `trailing_prob_max_exit_prob`, `stop_loss_bid_*`, `enforce_post_latency_edge`, `entry_retry_*`), `RiskConfig`, `LiveConfig`, `AutoWithdrawConfig`, `DashboardConfig`.
- `polybot/strategy.py` — `LegacyStrategy`, `ReversalStrategy`, `EdgeStrategy` (`_effective_spot_and_twap`, `_effective_z_min` for `R50`, `R48` tier book re-walk, `R55` adaptive ER/TWAP lock, `R62` TWAP-guarded `R46` early exit, entry retries, telemetry).
- `polybot/model.py`, `polybot/filters.py`, `polybot/risk.py`, `polybot/tz.py`, `polybot/session.py`, `polybot/sizing.py` — Brownian/TWAP probability (`Platt` calibration), `RollingEWMAVol`, pre-trade filters (`R07`, `R18` `ER_120s`, `R22`, `R31` OFI, `R50`, `R55`, `R56` `VR_q4`), `RiskManager`, IST schedule/session helpers.
- `polybot/feeds/` — `rtds.py` (PolyBolt Spot + 60s TWAP + `CHAINLINK_API_KEY` / auto `pyth` fallback), `binance.py` (taker OFI), `clob_ws.py` (`TokenOrderBook` L2 + complement asks), `health.py` (`FeedHealthTracker`: divergence/gaps, `ER_120s`, `VR_q4`, 5s/30s OFI).
- `polybot/gamma.py`, `polybot/multi_market.py`, `polybot/recorder.py`, `polybot/s3_billing.py`, `polybot/monitor.py` — Gamma API discovery/settlement, paper multi-asset orchestrator, 5m `.tar.gz` capture, S3 billing, `TelegramAlerter`.

### Execution & Capital Accounting (`polybot/execution/`, `polybot/capital/`)
- `polybot/execution/base.py`, `fees.py`, `ledger.py`, `paper.py`, `live.py`, `withdraw.py` — Orders/Fills, `0.05 * p * (1 - p)` fee formula, SQLite `TradeLedger`, simulated live-parity fills, real CLOB `FAK` execution, and automated `pUSD -> BSC BEP20 USDT` withdrawals (`PolymarketBridgeClient`, `DepositWalletRelayerClient`, `AutoWithdrawExecutor`).
- `polybot/capital/live_cells.py`, `manager.py`, `ledger.py`, `reconciliation.py`, `cell.py`, `models.py`, `sizing.py`, `simulation.py`, `soak.py` — `LiveCellCoordinator` (3-Cell WAL ledger, `+40%` ratchet sweeps, `1L_MidStop`, `W35` accrual & locks, also powers `paper2` simulated Bot 6), `CapitalManager` (`C04_Vault`, `C07`, `C11`, `C08`, `C10`), wallet sync, reconciler.

### Web Dashboards, Research & Ops
- `polybot/dashboard/` — `server.py`, `recorder_server.py`, `auth.py`, `state.py`, `static/{index.html, app.js, style.css, login.html, recorder.html, recorder.js}` (`/` `:8080`, `/paper/` `:8081`, `/paper1/` `:8082`, `/paper2/` `:8083`, `/recorder/` `:8084`).
- `polybot/research/` — `models.py` (`M01–M52`), `rules.py` (`R01–R68`), `compounding.py` (`C01–C11`), `compatibility.py`, `composer.py`, `ingestion/`, `features/` (multi-core `precompute` + `175s` L2 skip), `predictors/`, `engine/`, `search/`, `validation/`, `checkpoint/`, `pipeline/{unified_runner.py, incumbent_benchmark.py, exit_and_er_benchmark.py, six_bots_withdrawal_benchmark.py, high_wr_upgrade_benchmark.py, ultra_wr_benchmark.py, progress_monitor.py}`.
- `kaggle/notebooks/` — `05_unified_research_pipeline.ipynb`, `06_paper_vs_challengers_benchmark.ipynb`, `07_live_paper_exit_and_er_ablation.ipynb`, `08_six_bots_withdrawal_benchmark.ipynb`, `09_high_wr_volume_upgrade.ipynb`, `10_ultra_wr_fast_benchmark.ipynb`, modular `00..04`.
- `scripts/` — `s3_nightly_sync.py`, `telegram_commander.py`, `live_daily_digest.py`, `fetch_kaggle_results.py` (`--light` default).
- `tests/` — Pytest suite (`pytest.ini` configured; run `python -m pytest -q` or targeted modules).

---

## 3. Agent Rules & Environment Gotchas
1. **Never Expose Secrets:** Never read/print/commit `.env*`, private keys, CLOB/Builder credentials, or AWS keys (`BypassSandbox: true` still runs locally — never echo secrets).
2. **Windows Shell / Git Rules:**
   - Local shell is **Windows PowerShell 5.1** (use `;`, never `&&` or `||`; avoid `rg`, `head`, `tail`).
   - Run `git` and `ssh` with **`BypassSandbox: true`** (sandbox blocks OneDrive `index.lock` and network).
   - Pipe multi-line remote Python via `@' ... '@ | ssh -i "..." -o ConnectTimeout=8 -o BatchMode=yes ubuntu@... "./venv/bin/python3 -"` to avoid PowerShell quote stripping.
3. **Never Modify Untested Live Paths Silently:** Keep `StrategyConfig` defaults backwards-compatible for unit tests, verify targeted `pytest` locally AND on EC2, and only restart the intended PM2 process (`--update-env`).
