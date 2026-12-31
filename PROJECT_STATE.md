# Project State & Context Handoff

> **Current Snapshot (`2026-12-31 IST`)** — Keep this file compact and synced after deployments.
> - Cold-start rules & module index: [AGENTS.md](./AGENTS.md)
> - Research universe, Bots 1–6 & Kaggle guide: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Auto-withdrawal on-chain spec & live receipt: [widhrawal.md](./widhrawal.md)
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, untouched)*

---

## 1. Active EC2 Fleet (`3.252.144.120`)

| PM2 Process | Route / Port | Ledger DB | Active Configuration (`2026-12-31 IST`) |
|---|---|---|---|
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | **Online (`3-Cell Atomic Live Portfolio`, `PRIME_HOURS_ONLY=false` `24/7`)** — `M08_ER20_R46_P50` (`220–285s`, `[0.87, 0.95]`, `edge>=2.5%`, `z>=1.3`, `MIN_ER_120S=0.20`, `R46 P<=0.50 (1.5s)`, `MICRO_STAKE_CAP_USD=25.00`, `AUTO_WITHDRAW_ENABLED=true` `W35 -> BSC USDT`). `/` displays **Cell #1 (`bot6_ratchet33`, `$10.00` seed → `33/67` Ratchet `+40%` Sweep, `98.5%` Roll, `1L_MidStop`, `$25` cap)** while merging unpaused Cells into 1 atomic `FAK` CLOB order and splitting fills/settlements pro-rata in SQLite WAL. |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/live_ledger.db` *(shared WAL)* | **Online (`cell-viewer` → Cell #2 `bot4_ratchet20`)** — Scoped real-money view for **`Bot 4 · 20/80 4w Ratchet` (`$10.00` seed → `20/80` Ratchet `+40%` Sweep, `98.5%` Roll, `1L_MidStop`, `ER>=0.20`, `W35`, `$25` cap)** with independent Run/Pause control. |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/live_ledger.db` *(shared WAL)* | **Online (`cell-viewer` → Cell #3 `baseline_m08`)** — Scoped real-money view for **`Initial Live · M08 C11+C08 ($1+)`** (`$1.16` seed remainder, continuous `C11+C08`, `ER>=0.20`, `$1` floor, `$25` cap, `NoStop`). |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **Online (`M39__R55_VR__R62_TwapGuard` Shadow · `PRIME_HOURS_ONLY=false` `24/7`, `$20.00` reset)** — Notebook 09 `#1` Tier-A Champion (`97.22%` Full WR / `98.33%` OOS WR, `4.61` OOS PF, `0.02%` Bot 6 MC ruin): `220–285s`, `[0.90, 0.96]`, `MIN_EDGE=0.020`, `Z>=1.50`, `R55_AdaptiveER_TwapLock`, `R56` (`MIN_VR_Q4=0.98`), `R62` (`alpha>=0.20 & twap_z>=0.40`), running simulated **Bot 6 (`33/67` Ratchet + `1L_MidStop` + `$25` cap + `[SIMULATED W35]`)** with live-parity fills (`200ms` delay). |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **Online (`--max-hours 0`, Pyth `BTC/USD` + Gamma `K` + Binance + CLOB)** — 24/7 compact capture + full-bucket S3 usage & cost UI (`polybot/s3_billing.py`). **Do not interrupt.** *(Note: `2026-12-21 17:01 UTC -> 2026-12-22 06:35 UTC` outage windows lack Chainlink ticks.)* |
| **`polybot-telegram`** | Bot API | `.env.s3` | **Online** — Commands: `/status`, `/pnl`, `/losses`, `/compare`, `/withdrawals`, `/audit`, `/config`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help`. |

---

## 2. Verified Engineering & Research Milestones (`Dec 17 – Dec 31, 2026`)

| Date | Milestone / Deployment | Key Verified Outcome |
|---|---|---|
| **Dec 17–19** | **`0.05` Fee + Live `FAK` Guardrails (`1cda65c`..`4b05c03`)** | Updated `POLYMARKET_5M_CRYPTO_FEE_COEFF=0.05`; fixed `tick_size="0.01"` `FAK` quantization, `2.5¢` crash-fill floor, `+1¢` marketable BUY buffer with `3x` upward-miss retries, non-blocking `to_thread` balance polling, 3-step `R46` SELL ladder, and live-parity `paper.py` latency/rejection alignment. |
| **Dec 21** | **Filters, Overlays & Notebook 07 (`729011c`..`4d29666`)** | Wired `R18` (`ER_120s`), `R31` (`Binance` OFI), `R48`, `R50`, `C07_InverseRiskBudget`, startup open-trade recovery, and `90s` post-settlement CTF balance-sync cooldown. Proved `ER >= 0.20` + `R46 P<=0.50` superiority in `4,222`-window Notebook 07. |
| **Dec 22** | **PolyBolt Free `Pyth` Oracle Fallback (`06a1b14`)** | Polymarket gated Chainlink `ws-live-v2` behind `chainlink_key_required` (`4010`); added automatic free `provider="pyth"` (`BTC/USD`) + rolling 60s TWAP fallback alongside Gamma `priceToBeat`. |
| **Dec 25** | **Option A Migration & `$20` Anchor (`52a2dc6`)** | After `Paper2` (`M08_ER20_R46_P50`) hit `36W/0L` (`100%` WR), promoted it to `polybot-live` (`$19.64` -> `$20.00` auto-anchor ROI baseline via `CapitalManager.ensure_equity_milestone_anchor()`). |
| **Dec 29** | **6-Bot `6,501w` Audit (`kaggle_six_bots_20261229`)** | Proved **`1L_MidStop`** essential (`0.64%` Bot 6 ruin vs `2.65%` `NoStop` / `11.45%` `2L` on `M08`) and selected **Bot 6 (`33/67`) + `W35`** & **Bot 4 (`20/80`) + `W35`**. |
| **Dec 30** | **3-Cell Atomic Live + `W35` Auto-Withdraw** | Replaced temporary single-pool sprint with **`LiveCellCoordinator`** (`bot6_ratchet33`, `bot4_ratchet20`, `baseline_m08` sharing 1 atomic CLOB order in `live_ledger.db`) and deployed zero-touch `00:00 IST` `W35` payouts (`pUSD` -> Bridge -> Relayer V2 -> `BSC BEP20 USDT`). |
| **Dec 31** | **First Live `W35` Payout + Notebook 09 `/paper2/` Shadow (`6c9bf0c`..`cf6d2bb`)** | First live payout **`$2.23 pUSD -> ~$2.2028 USDT`** (`wd-2026-12-30-7b04a136`) confirmed received in Binance. Audited `6,869`-window Notebook 09 (`kaggle_high_wr_20261230`), wired `M39 + R55 + R56 + R62`, and deployed **`M39__R55_VR__R62_TwapGuard`** (`$20` Bot 6, `24/7`) to `/paper2/`. |

---

## 3. Active Work & Next Priorities

1. **48–72h `/paper2/` Shadow Verification (`M39__R55_VR__R62_TwapGuard`):** Monitor live-parity fills, VR/adaptive-ER trade count (`~86%` of `M08`), `R62` TWAP guard behavior, and simulated Bot 6 equity against Live `M08_ER20_R46_P50` before considering Live promotion.
2. **Keep `1L_MidStop` on Bot 6 & Bot 4:** Confirmed explicitly (`2026-12-31`): even though `baseline_m08` catches post-loss runs (e.g. `7` wins after the `04:48 IST` loss on Dec 31), `1L_MidStop` protects the Vault against multi-loss chop clusters.
3. **Notebook 10 Ultra-WR & Fast-Scale Upgrade Built (`M47–M52 × R63–R68`):** Fixed `R60`/`M45` `obi_top3` `[0, 1]` scale bug, fixed `precompute.py` multi-core fallback (`threading.active_count()`), added `175s` L2-skip + `10`-worker parallel S3 ETL + `1,200`-window chunked streaming (`< 3 GB` RAM for `30k+` windows), and built `10_ultra_wr_fast_benchmark.ipynb` (`>= 98.5%` WR target vs `/paper2/` `M39`).
4. **AWS Account Migration (Before March Expiry):** Sync `s3://alphora-polymarket-btc-archive` (`eu-west-1`) and migrate EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs (see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)).
