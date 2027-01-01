# AGENTS.md — AI Agent Cold-Start & Codebase Index

> **Read this file first** after any session reset or context compaction.
> - Live/Paper fleet state, recent milestones & active priorities: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - Quantitative universe (`M01–M52 × R01–R68 × C01–C11`), Bots 1–6 & Kaggle Notebooks `05–10`: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Automated `POLY_SIG_TYPE=3` (`pUSD` → Bridge → Relayer V2 → BSC USDT) withdrawal spec & verified live receipt: [widhrawal.md](./widhrawal.md)
> - Audited research outputs (`6,501w`, `6,869w`, & `7,067w`): [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md) · [HIGH_WR_DEEP_AUDIT.md](./data/research_results/kaggle_high_wr_20261230/HIGH_WR_DEEP_AUDIT.md) · [PAPER2_UPGRADE_AUDIT.md](./data/research_results/kaggle_ultra_wr_20261231/PAPER2_UPGRADE_AUDIT.md)
> - Future scaling roadmap (`$150 -> $1,000` equity / `$333` cap + L2 slicing): [FUTURE_SCALING_150_TO_1000.md](./FUTURE_SCALING_150_TO_1000.md)
> - EC2 SSH, PM2, NGINX, cron & S3 ops: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored — do not modify unless asked)*

---

## 1. Current Production Truth Table (`2027-01-01 IST`)

| Item | Current Verified Reality |
|---|---|
| **Active Branch** | `feature/new-5m-strategy` |
| **Latest Kaggle Discovery (`kaggle_ultra_wr_20261231`, `7,067`w)** | **Top-Ranked Pure Hold Live Champion:** **`M39__R55_VR_DeepBook__Hold`** (`251`t = `85.1%` of `M39`, **`98.01%` Full WR (`246W:5L`) / `100.00%` OOS WR (`37W:0L`)**, **`99.00` OOS PF**, `21G:4R`, **`$182.25` `$50`-cap Bot 6 W35 wealth**, `$216.81` 30d MC median, **`0.00%` ruin**). Top non-`M39` challengers (`0.00%` MC ruin): **`M49__R55_VR__Hold`** (`96.97%` WR, `23G:3R`, `$51.22`) & **`M38__R55_VR_Basis__Hold`** (`95.90%` WR, `$122.65`). Incumbent `M08_ER20_R46P50` had `21.83%` NB10 ruin and was retired. Audit: [PAPER2_UPGRADE_AUDIT.md](./data/research_results/kaggle_ultra_wr_20261231/PAPER2_UPGRADE_AUDIT.md). |
| **6-Bot & Withdrawal Study (`kaggle_six_bots_20261229`, `6,501`w)** | Proved **`1L_MidStop`** mandatory for split/sprint Bots (`0.64%` Bot 6 ruin vs `2.65%` `NoStop` / `11.45%` `2L_MidStop` on `M08`); certified **`Bot 6` (`33/67` `4w` Ratchet) + `W35`** and **`Bot 4` (`20/80` `4w` Ratchet) + `W35`**. |
| **EC2 Live (`polybot-live`, `/` `:8080`)** | Online (`LIVE_CELLS_ENABLED=true`, `LIVE_CELLS_PROFILE=live_bot6_20`, `PRIME_HOURS_ONLY=false` `24/7`, **`M39__R55_VR_DeepBook__Hold`**): `220–285s`, `[0.90, 0.96]`, `MIN_EDGE=0.020`, `Z>=1.50`, `R55_ADAPTIVE_ER=true`, `MIN_VR_Q4=0.98`, **`R66_DeepBookSupport` (`Top2>=$25, OBI>=0.42, Spd<=2c`)**, **Pure Hold (`TRAILING_PROB_STOP=false`, `EARLY_EXIT=false`)**. 3-cell split was dismantled into 1 unified **`$20.00` Bot 6** cell (`33/67` `+40%` Ratchet, `1L_MidStop`, **`MICRO_STAKE_CAP_USD=50.00`**). |
| **EC2 Paper Bots (`:8081–8083`, `24/7`, `$20` Bot 6)** | `paper` (`:8081` `/paper/`, `paper_ledger.db`): **`M49__R55_VR__Hold`** (`220–285s`, `[0.875, 0.965]`, DualBand unlock, `$50` cap) · `paper1` (`:8082` `/paper1/`, `paper1_ledger.db`): **`M38__R55_VR_Basis__Hold`** (`225–285s`, `[0.88, 0.95]`, Kalman consensus + `R65` `$15` basis guard, `$50` cap) · `paper2` (`:8083` `/paper2/`, `paper2_ledger.db`): **`M39__R55_VR__R62_TwapGuard`** (`$25` cap, untouched shadow). All run simulated Bot 6 + `[SIMULATED W35]`. |
| **Automated `W35` Payout (`widhrawal.md`)** | **`AUTO_WITHDRAW_ENABLED=true`** (`00:00 IST` `35%` profit skim on `live_bot6_20`, **`$20.00` cell floor**, `$2.00` min) -> Bridge + Relayer V2 (`POLY_SIG_TYPE=3`, `0.00 POL` gas) -> **BSC (`56`) BEP20 `USDT`**. First live payout verified `2026-12-31 00:00 IST` (`$2.23 pUSD -> ~$2.20 USDT`). |
| **Polymarket Fee & Oracle Physics** | Dynamic 5m fee: `shares * 0.05 * p * (1 - p)` (`POLYMARKET_5M_CRYPTO_FEE_COEFF=0.05`), maker `0%`. Settles `"Up"` iff `[240s, 300s]` Chainlink 60s TWAP `>= K`. Live feeds use authenticated PolyBolt (`wss://ws-live-v2.polymarket.com/ws`), auto-falling back to free `provider="pyth"` (`BTC/USD`) + rolling 60s TWAP + Gamma `priceToBeat`. |
| **Recorder & S3 (`polybot-recorder`, `:8084`)** | 24/7 continuous compact capture (`--max-hours 0 --min-free-gb 1.5`), `00:00 IST` cron `scripts/s3_nightly_sync.py --enable-prune --prune-hours 48`, `/recorder/` shows live bucket GB & AWS estimate (`polybot/s3_billing.py`). **Never interrupt `polybot-recorder`.** |
| **Live CLOB Execution (`live.py`)** | `py_clob_client_v2`, `POLY_SIG_TYPE=3`, `tick_size="0.01"` quantization, `+1¢` marketable `FAK` BUY clamped to `[price_min, price_max]` & `1.5%` slippage, `2.5¢` pre-submit crash guard (`<price_min` / `dropped>` latches shut; upward misses retry `3x`), non-blocking `asyncio.to_thread` balance sync, 3-step `R46` `FAK` SELL ladder. |

---

## 2. Fast Codebase Navigation Index

### Core Trading Runtime (`polybot/`)
- `polybot/main.py` (`main.py` entrypoint) — Event loop, market discovery, `resolve_btc_strike_k`, live/paper/cell-viewer/paper2 dispatch, `handle_order_rejected`, background balance sync, `00:00 IST` W35 rollover, settlement, Telegram hooks.
- `polybot/config.py` — Dataclasses loaded from `.env*`: `FeedsConfig`, `RecorderConfig`, `StrategyConfig` (`edge_predictor_mode`, `m49_*`, `enable_r66_deep_book`, `r66_*`, `enable_r65_basis_block`, `r65_*`, `require_ofi_align`, `enable_r48_conf_tier`, `enable_r50_wr_throttle`, `min_er_120s`, `min_vr_q4`, `r55_*`, `r62_*`, `trailing_prob_*`, `stop_loss_bid_*`, `enforce_post_latency_edge`, `entry_retry_*`), `RiskConfig`, `LiveConfig`, `AutoWithdrawConfig`, `DashboardConfig`.
- `polybot/strategy.py` — `LegacyStrategy`, `ReversalStrategy`, `EdgeStrategy` (causal 2-state `KalmanBasisFilter`, CUSUM changepoint vol, `vel_15s`, `M38` strict consensus, `M49` dual-band unlock, `R55`/`R62`, telemetry).
- `polybot/model.py`, `polybot/filters.py`, `polybot/risk.py`, `polybot/tz.py`, `polybot/session.py`, `polybot/sizing.py` — Brownian/TWAP probability (`Platt` calibration), `RollingEWMAVol`, pre-trade filters (`R07`, `R18` `ER_120s`, `R22`, `R31` OFI, `R50`, `R55`, `R56` `VR_q4`, `R65` Basis, `R66` DeepBook), `RiskManager`, IST helpers.
- `polybot/feeds/` — `rtds.py` (PolyBolt Spot + 60s TWAP + `CHAINLINK_API_KEY` / auto `pyth` fallback), `binance.py` (taker OFI), `clob_ws.py` (`TokenOrderBook` L2 + `get_r66_metrics()` + complement asks), `health.py` (`FeedHealthTracker`).
- `polybot/gamma.py`, `polybot/multi_market.py`, `polybot/recorder.py`, `polybot/s3_billing.py`, `polybot/monitor.py` — Gamma API discovery/settlement, paper multi-asset orchestrator, 5m `.tar.gz` capture, S3 billing, `TelegramAlerter`.

### Execution & Capital Accounting (`polybot/execution/`, `polybot/capital/`)
- `polybot/execution/base.py`, `fees.py`, `ledger.py`, `paper.py`, `live.py`, `withdraw.py` — Orders/Fills, `0.05 * p * (1 - p)` fee formula, SQLite `TradeLedger`, simulated live-parity fills, real CLOB `FAK` execution, and automated `pUSD -> BSC BEP20 USDT` withdrawals (`PolymarketBridgeClient`, `DepositWalletRelayerClient`, `AutoWithdrawExecutor`).
- `polybot/capital/live_cells.py`, `manager.py`, `ledger.py`, `reconciliation.py`, `cell.py`, `models.py`, `sizing.py`, `simulation.py`, `soak.py` — `LiveCellCoordinator` (`live_bot6_20`, `paper_bot6_20`, `paper1_bot6_20`, `paper2_bot6_20`, `+40%` ratchet sweeps, `1L_MidStop`, `W35` accrual & locks), `CapitalManager` (`C04_Vault`, `C07`, `C11`, `C08`, `C10`), wallet sync, reconciler.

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
