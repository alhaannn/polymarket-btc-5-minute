# Project State & Context Handoff

> **Current Snapshot (`2026-12-25 IST`)** — Keep this file short and synced after deployments.
> - Codebase map & agent rules: [AGENTS.md](./AGENTS.md)
> - Research specs & Kaggle runbook: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, untouched)*

---

## 1. Active EC2 Fleet (`3.252.144.120`)

| PM2 Process | Route / Port | Ledger DB | Active Configuration (`2026-12-25 IST`) |
|---|---|---|---|
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | **Online (`M08_ER20_R46_P50_C11_C08`, wallet `$19.64`, `PAUSED` awaiting user Run)** — Promoted Option A (`74h` `36W/0L`, `100%` WR, `+$4.09`, `$0` DD): `220–285s`, `[0.87, 0.95]`, `edge>=2.5%`, `z>=1.3`, **`R18` (`MIN_ER_120S=0.20`)**, **`R46 P<=0.50 (1.5s)`**, **`C11 + C08`**, **`MICRO_STAKE_CAP_USD=25.00`**, **`AUTO_ANCHOR_TARGET_USD=20.0`** (auto-anchors stats/ROI/EMA cleanly at `$20.00`). |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **Online (`M05_R31_R46_C11_C08`, `$10.00` reset)** — Former Live (`74h` `+$3.26`, `4G:0R`): `180–245s`, `[0.85, 0.96]`, `edge>=2.5%`, `z>=1.2`, **`R31` Binance OFI**, **`R46_Pure_0s`**, **`C11 + C08`**, `$75` cap + Live-Parity Execution. |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **Online (`M08_ER20_Bid30_2s`, `$10.00` reset)** — Notebook 07 `#1` ER-Audit (`67.95`, `PF 2.42 OOS`): `220–285s`, `[0.87, 0.95]`, `edge>=2.5%`, `z>=1.3`, **`MIN_ER_120S=0.20`**, **`BidStop <= 0.30 (2.0s)`**, **`C11 + C08`**, `$75` cap + Live-Parity Execution. |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **Online (`M05_R31_ER15_SpotAdv50`, `$10.00` reset)** — Notebook 07 `gate=True` (`93.2%` OOS WR, `$78.40` MC `$20`, `0%` ruin): `180–245s`, `[0.85, 0.96]`, `edge>=2.5%`, `z>=1.2`, **`R31` OFI**, **`MIN_ER_120S=0.15`**, **`SpotAdv <= 0.50 (1.5s)`**, **`C11 + C08`**, `$75` cap + Live-Parity Execution. |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **Online (`--max-hours 0`, Pyth `BTC/USD` + Gamma `K` + Binance + CLOB)** — 24/7 compact capture + live full-bucket S3 usage & cost UI (`polybot/s3_billing.py`). **Do not interrupt.** *(Note: `2026-12-21 17:01 UTC -> 2026-12-22 06:35 UTC` outage windows lack Chainlink ticks.)* |
| **`polybot-telegram`** | Bot API | `.env.s3` | **Online** — Apple-styled `/status`, `/pnl`, `/losses`, `/compare`, `/audit`, `/config`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help`. |

---

## 2. Recent Milestones & Fixes (`Dec 14 – Dec 20, 2026`)
1. **Week-2 Research Audit (`unified_w2_2766_final`, Dec 17):** Audited `2,766` windows (`~46.8h` OOS recording gap included): `M08__R46__C11+C08` (`54.00`) and `M08__R46__C11` (`53.93`) passed `INTERIM_DISCOVERY_PASS` (`INCONCLUSIVE`), `M09__R22+R46__C11` scored `52.19`, `M09__R07+R46__C4+C08` showed strongest multi-day paper consistency, and `M31+R51` failed (`-$3.53` OOS, retired).
2. **Polymarket Nov 20, 2026 Fee Update (`1cda65c`, Dec 17):** Updated `POLYMARKET_5M_CRYPTO_FEE_COEFF` from `0.07` → **`0.05`** (`polybot/execution/fees.py`, dashboard templates, and Kaggle research engine).
3. **Live P0 Execution Fixes & `C04+C08` Upgrade (`1cda65c` → `e415c53`, Dec 17–18):**
   - Fixed `MarketOrderArgs` `FAK` quantization (`tick_size="0.01"`, `maker<=2` dec USDC, `taker<=4` dec shares), `actual_price` + actual fee accounting, `2.5¢` crash-fill floor guard, and 3-step `R46` `FAK` SELL ladder (`bid`, `bid-$0.02`, `bid-$0.05`).
   - Added `+1¢` marketable `FAK` BUY buffer, `3x` retry (`2.0s` cooldown) strictly on transient liquidity/upward misses (latching shut on downward crashes `<price_min` or `dropped>`), and non-blocking `asyncio.to_thread` balance polling.
   - Switched Live overlay from `C10` → **`C08_EquityEMAOverlay`** with temporary `MICRO_STAKE_CAP_USD=1.00` safety cap while verifying live fills.
4. **Paper Fleet Live-Parity Alignment (`4b05c03`, Dec 19):**
   - Added opt-in live-parity execution (`LATENCY_MS=200`, `REJECT_ADVERSE_PRICE_DROP=0.025`, `ENFORCE_POST_LATENCY_EDGE=false`, `ENTRY_RETRY_MAX_ATTEMPTS=3`, `ENTRY_RETRY_COOLDOWN_SEC=2.0`, plus `price_min` crash floor) across `polybot-paper`, `polybot-paper1`, and `polybot-paper2` so paper testing matches Live fill rates.
5. **Repo Cleanup & AI Context Indexing (`Dec 20`):** Removed ~6.34 GB of old local raw snapshots/DBs and consolidated conflicting `.md` files into `AGENTS.md`, `PROJECT_STATE.md`, `RESEARCH_GUIDE.md`, and `README.md` (preserving `AWS_IRELAND_SETUP.md`).
6. **`R46` `<= 0.50` Favorite-Hold Guard (`4487098`, Dec 20) → `R46` Persisted `BidStop <= $0.30 (2s)` Upgrade (Dec 20):**
   - Initial `4487098` added `TRAILING_PROB_MAX_EXIT_PROB=0.50` after `14/17` early exits cut winners.
   - However, `1797762600` (`16:04 IST`, Dec 20) still false-exited at `P=0.398` (`bid=0.470`, `-$0.51`) despite `[240s, t]` locked TWAP staying `+$5.28` ahead (`settled +$0.85` Up). Full 137-window Live archive replay proved instant `P_cal` exits underperform Pure Hold (`+$3.49` actual Live vs `+$6.59` Pure Hold, `15/18` false alarms = `83.3%`, with `15/15` false alarms having favorable locked TWAP `>= +$2.89`).
   - Replaced the noisy spot-probability trigger in production (`polybot/config.py`, `strategy.py`, `app.js`, `.env` + `.env.paper*`) with **`R46` Persisted BidStop**: exit only when `best_bid` holds in `[STOP_LOSS_BID_MIN=$0.05, STOP_LOSS_BID_MAX=$0.30]` continuously for `STOP_LOSS_BID_PERSIST_SEC=2.0s` with `tau >= 20s`. Counterfactual across all `137` live trades (`2.0s` latency): **`+$8.09` Net PnL**, **`6/7` true losses saved**, **`0/130` false alarms**, MaxDD `$2.39`.

---

## 3. Next Priorities & 14-Day Certification (`kaggle_run_weekly_20261220`, `2026-12-21 IST`)
1. **14-Day Research Certification Completed (`WINNER_SELECTED` / `FINAL_PROMOTION_CERTIFIED`):**
   - Ran `05_unified_research_pipeline.ipynb` across **`4,011` windows (`15.87` days, `4,009` valid: `Dev=2,806`, uninterrupted `OOS=1,203`)** with `0.05` fees (`29,593.6s` runtime). Results & deep audit saved in [ANTIGRAVITY_POST_RUN_AUDIT.md](./data/research_results/kaggle_run_weekly_20261220/ANTIGRAVITY_POST_RUN_AUDIT.md).
   - **Committee #1 Winner (`83.92`, `FINAL_PROMOTION_CERTIFIED`):** **`M10__R5x_e57c49__C07+C10`** (`M10_Z16 + R01_End245 + R04_Floor087 + R46 + R48 + R50` + `C07_InverseRiskBudget + C10`), `OOS +$22.83` (`54t`, `85.2%` WR, `4G:0R`, `PF 3.16`, `MaxDD 3.44%`), `$20` MC Median `$68.52` (`19.46%` DD, `0%` ruin), `$10` MC Median `$34.67` (`19.96%` DD, `0%` ruin).
   - **Top Non-M10 Green-Day / Profit Engine (`81.51`):** **`M05__R31+R46__C11+C08`** (`M05_180_245 + R31_OFIAlignment + R46` + `C11 + C08`), **`16G:1R (94.1%)`** (`11G:1R` Dev + `5G:0R` OOS), `OOS +$57.69` (`187t`, `PF 2.45`), `$10` MC Median **`$175.13`** (`p05 $95.57`, `18.67%` DD, `0%` ruin).
   - **Critical Finding on `R54_PersistedBidStop <= $0.30` vs `R46`:** All `R54` strategies failed the MC `<= 35%` DD gate (`39.8%–48.5%` DD due to `-$0.70` to `-$0.88` late exits), while `M08__R46__C11+C08` (`75.18`, `16G:1R`, `paper` live-shadow at **`$15.40`**) is the strongest 100%-ready live runtime candidate today.
2. **Week-3 Live Promotion & Paper Trio Deployed (`729011c`, Dec 21):**
   - Wired `R31_OFIAlignment` (`BinanceFeed` `qty`/`is_buyer_maker` -> `FeedHealthTracker` 5s/30s OFI -> `FilterEngine`), `R48_ConfidenceTierMultiplier`, `R50_RollingWinRateThrottle`, and `C07_InverseRiskBudget` (`sizing_mode="inverse_risk"`) cleanly into `polybot/` (`78 passed` local, `50 passed` EC2) and updated dashboard badges in `app.js`.
   - Promoted `polybot-live` to **`M08_R46_C11_C08`** with **`MICRO_STAKE_CAP_USD=15.00`** (`$13.81` preserved history) and deployed the 3 distinct Week-3 paper lab bots (`M05_R31_R46_C11_C08`, `M10_R5x_C07_C10`, and `M10_R01_R04_R46_C11_C10`) cleanly reset to `$10.00`.
3. **Notebook 07 Exit & Kaufman `ER_120s` Benchmark (`kaggle_exit_er_20261221`, `2026-12-21 IST`):**
   - Built [07_live_paper_exit_and_er_ablation.ipynb](./kaggle/notebooks/07_live_paper_exit_and_er_ablation.ipynb) + [exit_and_er_benchmark.py](./polybot/research/pipeline/exit_and_er_benchmark.py) and ran across **`4,222` windows (`4,220 COMPLETE`, `16.60` days)** (`8,144.9s`, `6.26 GB` flat RAM). Full analysis: [FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md](./data/research_results/kaggle_exit_er_20261221/FOUR_BOT_DEPLOYMENT_DEEP_AUDIT.md).
   - **Proved `ER=0.00` `SpotAdv`/`BidStop` Failed `35%` DD Gate (`44%–60%` MC DD95)** while **`R46_Pure_0s`** (`0s` uncapped trailing stop) passed cleanly across `M10` & `M05`, and **`ER_120s >= 0.20`** turned Block-3 chop on `M08` from `PF 1.02` → **`PF 5.05`** (`96.83%` WR, `14G:2R`).
   - Wired `MIN_ER_120S` (`R18` check in `filters.py`/`strategy.py`) & `TRAILING_PROB_PERSIST_SEC` (`R46` persistence timer) cleanly, updated Dashboard `app.js` & Telegram `/audit` + `/config` + `live_daily_digest.py`, and deployed **Live: `M05_R31_R46_C11_C08` (`$80.30` 16.6d / `$143.90` MC)**, **Paper: `M10_R5x_R46_C07_C10` (`#1 Winner 67.66`)**, **Paper1: `M10_R01_R04_R46_C11_C10` (`#2 67.27`)**, **Paper2: `M08_ER20_R46_P50_C11_C08` (`#4 67.45`)** for a 48h live comparison.
4. **Total Equity Snapshot, CTF Lag Sync & Test DB Isolation (`7c839eb` → `4d29666`, Dec 21):**
   - Added `_recover_open_trades_on_startup()` in `polybot/main.py` (settles past-window `OPEN` ledger rows and hydrates live/paper active trades across restarts), preserved configured `starting_equity_usd` (`$10.00`), and added a `90s` post-settlement cooldown before `sync_live_wallet_balance()` to stop `-$1.00 / +$1.07` Polygon CTF redemption oscillations.
   - Updated `/api/capital` and `app.js` to render dynamic `C11` (`regime_kelly`) & `C07` (`inverse_risk`) budgets and live `open_exposure`/`spendable_active_funds`; isolated default `data/paper_ledger.db` inside `tests/conftest.py` (`78 passed`) and removed 7 test rows from EC2 `data/paper_ledger.db`.
5. **PolyBolt Free `Pyth` (`BTC/USD`) Oracle Fallback (`06a1b14`, Dec 22):**
   - Polymarket enforced `chainlink_key_required` (`status: 4010`, `$2,500/mo` Data Streams tier) on `ws-live-v2` starting `2026-12-21 17:01 UTC`. Updated `polybot/feeds/rtds.py` to pass `CHAINLINK_API_KEY` when present or automatically subscribe to free `provider="pyth"` (`BTC/USD`, within `~$1–5` of Chainlink TWAP) with rolling 60s TWAP synthesis (`Gamma priceToBeat` retains official `K`). Verified (`38 passed`) and restarted all 4 bots + `polybot-recorder`.
6. **Option A 4-Bot Migration & `$20.00` Auto-Anchor Milestone (`52a2dc6`, Dec 25):**
   - **74h Audit Winner:** `Paper2` (`M08_ER20_R46_P50_C11_C08`) finished **`36W/0L` (`100%` WR, `+$4.09`, `MaxDD $0.00`, `4G:0R`)**, followed by `Live` (`M05`, `179t`, `+$3.26`, `4G:0R`), while both `M10` paper bots finished red (`-$1.21`, `-$1.24`).
   - **Deployed Fleet Switch:** Migrated `polybot-live` to **`M08_ER20_R46_P50_C11_C08`** (`$19.64` wallet synced, `PAUSED` preserved), `polybot-paper` to **`M05_R31_R46_C11_C08`**, `polybot-paper1` to **`M08_ER20_Bid30_2s`**, and `polybot-paper2` to **`M05_R31_ER15_SpotAdv50`** (`$10.00` fresh resets on paper DBs only).
   - **Auto-Anchor Feature (`AUTO_ANCHOR_TARGET_USD=20.0`):** `CapitalManager.ensure_equity_milestone_anchor()` + `_maybe_activate_equity_anchor()` automatically write an idempotent `equity-reset-anchor-2000` transaction once Live reaches `$20.00`, snapping Dashboard ROI/Performance Ledger, `C08` EMA, Telegram `/pnl` & Daily Digest cleanly to **`$20.00`** (`62 passed` locally & on EC2).
7. **AWS Account Migration (Before March Expiry):** Sync `s3://alphora-polymarket-btc-archive` (`eu-west-1`) and migrate EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs (see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)).
