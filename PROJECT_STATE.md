# Project State & Context Handoff

> **Current Snapshot (`2026-12-21 IST`)** — Keep this file short and synced after deployments.
> - Codebase map & agent rules: [AGENTS.md](./AGENTS.md)
> - Research specs & Kaggle runbook: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, untouched)*

---

## 1. Active EC2 Fleet (`3.252.144.120`)

| PM2 Process | Route / Port | Ledger DB | Active Configuration (`2026-12-21 IST`) |
|---|---|---|---|
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | **Online (`M08_R46_C11_C08`, `$13.81` preserved equity)** — `M08_087_095` (`[0.87, 0.95]`, Chainlink, `220–285s`, `edge>=2.5%`, `z>=1.3`, `REQUIRE_TWAP_LEAD=false`), `R46 Persisted BidStop <= $0.30` (`2.0s` persist, `min_bid=$0.05`, `tau>=20s`, `max_exit_prob=0.50`), `C11_RegimeFilteredKelly` + `C08_EquityEMAOverlay`, **`MICRO_STAKE_CAP_USD=15.00`**, `0.05` taker fee. |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **Online (`M05_R31_R46_C11_C08`, `$10.00` reset)** — `M05_180_245` (`180–245s`, `[0.85, 0.96]`, `edge>=2.5%`, `z>=1.2`, **`R31` Binance OFI** `REQUIRE_OFI_ALIGN=true`), `R46 BidStop <= $0.30 (2s)`, `C11 + C08`, `$75` cap + Live-Parity Execution. |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **Online (`M10_R5x_C07_C10`, `$10.00` reset)** — Official 14-day #1 Winner (`M10_Z16` + `R01_End245` `220–245s` + `R04_Floor087` `[0.87, 0.95]`, `edge>=3.0%`, `z>=1.6`, **`R48` Tier** `ENABLE_R48_CONF_TIER=true`, **`R50` WR Throttle** `ENABLE_R50_WR_THROTTLE=true`), `R46 BidStop <= $0.30 (2s)`, **`C07_InverseRiskBudget` + `C10`** (`$2.05` min daily floor), `$75` cap + Live-Parity Execution. |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **Online (`M10_R01_R04_R46_C11_C10`, `$10.00` reset)** — `M10_Z16` (`220–245s`, `[0.87, 0.95]`, `edge>=3.0%`, `z>=1.6`), **`R46 Trailing Stop (TRAILING_PROB_MAX_EXIT_PROB=0.55)`** (`STOP_LOSS_BID_MAX` unset to test capped `R46` vs BidStop), `C11 + C10`, `$75` cap + Live-Parity Execution. |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **Online (`--max-hours 0`)** — 24/7 compact capture + live full-bucket S3 usage & monthly cost UI (`polybot/s3_billing.py`). **Do not interrupt.** |
| **`polybot-telegram`** | Bot API | `.env.s3` | **Online** — Apple-styled `/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help`. |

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
3. **Future Week-3 Research & Committee Upgrades:**
   - Add `R55_CappedTrailingProb` (`max_exit_prob=0.50–0.60` + persist) and per-signal-set Top-10 diversification in `committee.py` before Week-3 Kaggle run.
4. **AWS Account Migration (Before March Expiry):** Sync `s3://alphora-polymarket-btc-archive` (`eu-west-1`) and migrate EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs (see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)).
