# Project State & Context Handoff

> **Current Snapshot (`2027-01-01 IST`)** — Keep this file compact and synced after deployments.
> - Cold-start rules & module index: [AGENTS.md](./AGENTS.md)
> - Research universe, Bots 1–6 & Kaggle guide: [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)
> - Auto-withdrawal on-chain spec & live receipt: [widhrawal.md](./widhrawal.md)
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, untouched)*

---

## 1. Active EC2 Fleet (`3.252.144.120`)

| PM2 Process | Route / Port | Ledger DB | Active Configuration (`2027-01-01 IST`) |
|---|---|---|---|
| **`polybot-live`** | `/` (`8080`) | `data/live_ledger.db` | **Online (`live_bot6_20`, `24/7`)** — **`M39__R55_VR_DeepBook__Hold`** (`220–285s`, `[0.90, 0.96]`, `MIN_EDGE=0.020`, `Z>=1.50`, `R55` adaptive ER, `R56` `VR>=0.98`, **`R66 DeepBook`** `Spd<=2c, Top2>=$25, OBI>=0.42`, **Pure Hold**). Single **`$20.00` Bot 6** cell (`33/67` `+40%` Ratchet, `98.5%` Roll, `1L_MidStop`, **`MICRO_STAKE_CAP_USD=50.00`**) + live **`W35` BSC BEP20 USDT** above `$20.00` floor. |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **Online (`paper_bot6_20`, `24/7`)** — **`M49__R55_VR__Hold`** (`220–285s`, `[0.875, 0.965]`, early `>=0.90 & Z>=1.55`, late `>=255s` TWAP/ER/VR/vel unlock, `R55+VR>=0.98`, **Pure Hold**). Standalone `$20.00` simulated Bot 6 (`$50` cap, `[SIMULATED W35]`). |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **Online (`paper1_bot6_20`, `24/7`)** — **`M38__R55_VR_Basis__Hold`** (`225–285s`, `[0.88, 0.95]`, `MIN_EDGE=0.025`, `Z>=1.40`, `M38` min(Chainlink, Kalman), `R55+VR>=0.98`, **`R65 Basis`** `$15`, **Pure Hold**). Standalone `$20.00` simulated Bot 6 (`$50` cap, `[SIMULATED W35]`). |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **Online (`paper2_bot6_20`, `24/7`)** — **`M39__R55_VR__R62_TwapGuard`** (`220–285s`, `[0.90, 0.96]`, `MIN_EDGE=0.020`, `Z>=1.50`, `R55+VR>=0.98`, `R62` guarded `R46 P<=0.50 (1.5s)`), `$20.00` simulated Bot 6 (`$25` cap, `[SIMULATED W35]`). |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **Online (`--max-hours 0`, Pyth `BTC/USD` + Gamma `K` + Binance + CLOB)** — 24/7 compact capture + S3 billing UI. **Do not interrupt.** *(Note: `2026-12-21 17:01 UTC -> 2026-12-22 06:35 UTC` outage windows lack Chainlink ticks.)* |
| **`polybot-telegram`** | Bot API | `.env.s3` | **Online** — Commands synced for Live (`live_bot6_20`) & standalone `M49`/`M38`/`M39` papers (`/pnl`, `/withdrawals`, `/config`, `/audit`, `/trades`, `/losses`, `/status`, `/recorder`, `/s3`, `/sync_now`, `/logs`). |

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
| **Dec 31** | **First Live `W35` Payout + Notebook 09 & 10 Benchmarks (`6c9bf0c`..`cf6d2bb`)** | First live payout **`$2.23 pUSD -> ~$2.2028 USDT`** (`wd-2026-12-30-7b04a136`) confirmed in Binance. Completed `7,067w` Notebook 10 (`kaggle_ultra_wr_20261231`), proving `M39__R55_VR_DeepBook__Hold` (`98.01%` Full WR, `100%` OOS WR, `0.00%` ruin) vs incumbent `M08` (`21.83%` NB10 ruin). |
| **Jan 1, 2027** | **Live Upgrade (`cee1d6f` — `M39+R66+Hold` `$20/$50` Cap & Non-`M39` Papers)** | **Reasoning:** Dismantled the 3-cell split (`$10+$10+$1.16`) because consolidating full `$20.00` into one Bot 6 cell (`$50` cap) compounds faster (`$182.25` vs `$167.20` 25d wealth) and clears the `$2.00` W35 payout threshold sooner; switched to **Pure Hold** (`M39__R55_VR_DeepBook__Hold`) to avoid thin-book early-exit slippage at larger stakes while filtering fragile thin books via `R66`. Converted `/paper/` & `/paper1/` back to standalone Bot 6 (`$20/$50` cap) testing `M49` & `M38` (`0.00%` MC ruin). |

---

## 3. Active Work & Next Priorities

1. **Live Bot 6 Milestone Trajectory (`M39__R55_VR_DeepBook__Hold`, `$20` -> `$150+` Cap):** At Notebook 10 realized `98.01%` WR, `~10` trades/day, and `+6.79%` avg net ROI/win (`5,000`-path Bot 6 MC): **`$30`** (~`3d` median), **`$50`** (~`9d`), **`$75`** (~`15d`), **`$100`** (~`19d`), **`$150` (`$50` Cap)** (~`25d`, `~$116` cumulative BSC USDT withdrawn), **`$200`** (~`30d`). Once equity crosses **`$150`**, see [FUTURE_SCALING_150_TO_1000.md](./FUTURE_SCALING_150_TO_1000.md) for the staged **`$100 -> $200 -> $333` (`$1,000` eq)** L2 clip-slicing plan.
2. **Monitor 4-Model Live vs Paper Matrix (`24/7`):** Compare Live `M39+R66+Hold` against Paper `M49 DualBand+Hold`, Paper 1 `M38+R65+Hold`, and Paper 2 `M39+R62` (`48–72h+` fill parity & slippage audit). *Forensic Note (`2027-01-02` `1798843800`):* `Paper 2` took a `-$8.79` (`1L_MidStop`) loss on a `Binance - Chainlink` (`+$22..+$102`) basis-divergence + TWAP-lag trap; `Live` missed try #1 (`253.5s` `FAK` unmatch) and blocked retry via `R66 DeepBook` (`obi=0.09..0.15 < 0.42`), while `M49` & `M38+R65` dodged cleanly — if Live ever loses on a similar `bn - cl` basis trap, test layering `R65_Basis` onto `M39 + R66_DeepBook` in Kaggle (logged in [RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)).
3. **Keep `1L_MidStop` Mandatory on Bot 6:** Protects the `67%` Vault against multi-loss chop clusters under Pure Hold.
4. **AWS Account Migration (Before March Expiry):** Sync `s3://alphora-polymarket-btc-archive` (`eu-west-1`) and migrate EC2, `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs (see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)).
