# Project State & Context Handoff

> **Current Snapshot (`2026-12-20 IST`)** — Keep this file short and synced after deployments.
> - Codebase map & agent rules: [AGENTS.md](./AGENTS.md)
> - Research specs & Kaggle runbook: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, untouched)*

---

## 1. Active EC2 Fleet (`3.252.144.120`)

| PM2 Process | Route / Port | Ledger DB | Active Configuration (`2026-12-20 IST`) |
|---|---|---|---|
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | **Online (`paused=False`)** — **`M09_R7_R46_C4_C08`** (`M09` `[0.88, 0.94]`, Chainlink Spot + 60s TWAP, `220–285s`, `edge>=2.5%`, `z>=1.3`, `R7_TwapLead`, `R46 Persisted BidStop <= $0.30` (`2.0s` persist, `min_bid=$0.05`, `tau>=20s`), `C4_Vault` + `C08_EquityEMAOverlay`, **`MICRO_STAKE_CAP_USD=1.00`**, Nov 20 `0.05` taker fee). |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **Online** — **`M08_R46_C11_C08`** (`0.87–0.95`, `C11` Regime-Kelly + `C08`, `R46 BidStop <= $0.30 (2s)`, `$10` seed, `$75` cap) + **Live-Parity Execution**. |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **Online** — **`M09_R22_R46_C11`** (`0.88–0.94`, `MAX_VWAP_Z=2.8`, `C11`, `R46 BidStop <= $0.30 (2s)`, `$10` seed, `$75` cap) + **Live-Parity Execution**. |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **Online** — **`M09_R7_R46_C4_C08`** (identical strategy to Live, `R46 BidStop <= $0.30 (2s)`, `$10` seed, `$75` cap) + **Live-Parity Execution**. |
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

## 3. Next Priorities
1. **Run Weekly Kaggle Notebook 05 (`>= 14` Days Certification):** S3 `raw/` reached `3,723` windows (`~12.9` days) on `2026-12-19 UTC`. Once `>= 4,032` windows (`14+` days) accumulate, run `kaggle/notebooks/05_unified_research_pipeline.ipynb` (`weekend_incremental`) with latest repo code + `0.05` fee and pull results via `scripts/fetch_kaggle_results.py`.
2. **REMINDER — Enable Live Compounding After 14-Day Notebook 05 Run:** Once the 14-day `05_unified_research_pipeline.ipynb` results are reviewed (and `R46` Persisted `BidStop <= $0.30` execution is verified), remind the user and raise `MICRO_STAKE_CAP_USD` on EC2 Live `.env` from `$1.00` (e.g., to `$5.00` or `$25.00`) so `C4+C08` compounding activates on Live (comparing `M09_R7_R46_C4_C08` vs `M08_R46_C11_C08` as well).
3. **AWS Account Migration (Before March Expiry):** Sync `s3://alphora-polymarket-btc-archive` (`eu-west-1`) and migrate EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs (see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)).
