# 7-Day Empirical Research & Candidate Rules Ledger (`2026-12-05` → `2026-12-12 IST`)

> **Purpose:** Track daily live performance, recorded-window replay findings, disproved hypotheses, and candidate rule refinements across all 7 days of compact data capture (`~2,016` windows). **No candidate rule is promoted to live trading until rigorously validated across the full multi-regime 7-day dataset.**

---

## Operating Protocol (During Days 1–7)

1. **Keep the Live Control Group Pure (With Day-5 Strike `K` Bugfix Exception):**  
   Leave `polybot-paper` (`B0`), `polybot-paper1` (`B9`), and `polybot-paper2` (`B11`) strategy/filter parameters unmodified at `$50` equity / `$5` flat stake across the full 7 days. On **`2026-12-09 ~01:25 IST` (Start of Day 5)**, deployed only the **Strike `K` (`priceToBeat`) infrastructure bugfix** (`resolve_btc_strike_k`: prioritizing `gamma_ptb` > `Chainlink 60s TWAP` at `t=0` over raw Chainlink Spot, which had drifted `-$13.26` to `+$8.60` in Days 1–4) so Days 5–7 live forward tests align with settlement `priceToBeat`.
2. **Zero Extra Load on EC2 + Nightly S3 Cloud Backup (`00:00 IST`):**  
   `scripts/s3_nightly_sync.py` runs on EC2 via cron (`30 18 * * *` UTC = `00:00 IST`) via IAM role `EC2-Polymarket-S3-Sync` -> `s3://alphora-polymarket-btc-archive` (`eu-west-1`) with bit-for-bit `tar` + `ContentMD5`/`ETag` verification, crash-safe SQLite DB backups (`PRAGMA integrity_check`), and Telegram daily/failure digests (`.env.s3`). Local EC2 pruning (`--enable-prune --prune-hours 48`) stays **OFF until Day 7 completes**; heavy multi-core replays run locally on laptop (`data/raw_24h/` or synced from S3).
3. **Exact Cost Realism Everywhere:**  
   Every backtest check uses `400ms` latency, `0.005` post-latency adverse-drop rejection, real `TokenOrderBook` depth, and Polymarket's exact `0.07 * p * (1 - p)` 5m taker fee.

---

## Candidate Rules Bank (Hypotheses to Validate on Day 7)

### Active Candidate Rules (Positive on Day 1)

| Rule ID | Parameter / Formula | Structural Rationale | Day 1–4 Evidence (`1,118`w Replay + Live) | Flat-Market / Multi-Day Status |
| :--- | :--- | :--- | :--- | :--- |
| **`R1` Late Coinflip Cutoff** | `ENTRY_END_SEC = 245.0` *(vs `285.0`)* | Strong trends trigger in `220–245s`. Past `245s`, TWAP variance shrinkage makes coin-flips near `K` falsely look `+EV`. | **4-Day Live `B0`:** `220–245s` `218W/8L (+$61.71 / +5.46%)` vs `245–285s` `55W/9L (-$17.66)`. **4-Day `B0 + R1` Replay:** `270` (`256W/14L, 94.8%`) → `+$54.84 (+4.06% ROI, $10.10 DD)`. | **Tier-1 Candidate on `B0`** (dilutes volume on `B9`/`B11`). |
| **`R2` Counter-Flow Shock Veto** | Block if 30s net Binance taker flow against our side `<= -5.0 BTC` | Prevents catching falling knives (`-11.04`, `-7.55`, `-14.51`, `-6.69`, `-15.21 BTC` before losses). | **4-Day `B0 + R2` Replay:** `+$47.16 → +$56.60 (+3.69% ROI)`. **`B0 + R1 + R2`:** `239` (`228W/11L, 95.4%`) → `+$56.93 (+4.76% ROI, $10.95 DD)` *(stalled `+$0.62` on Day-4 chop because `[0.85,0.88)` traps leaked in)*. **`B9 + R2`:** `+$53.98 (+3.98%, $13.07 DD)`. | **Proven Crash/Dump Guard** across both `B0` & `B9`. |
| **`R4` Price-Band Tuning** | Raise `PRICE_MIN` to `0.88` *(vs `0.85`)* | Cut `[0.85, 0.88)` mean-reversion traps (`4/6` Replay `B0` Day-4 losses were `0.85–0.87`). | **Surge on Day 4 (`$1.9k` chop):** `B0+R4` jumped to `61W/2L (+$13.61, +4.32%)`, `B9+R4` `55W/1L (+$18.24, +6.51%)`, `B11+R4` `46W/1L (+$15.07, +6.41%)`! **4-Day `B0+R4`:** **`254` (`246W/8L, 96.9% WR`) → `+$57.02 (+4.49% ROI, $9.99 DD)`**! **`B0+R1+R4`:** **`196` (`191W/5L, 97.4%`) → `+$50.16 (+5.12%, $7.17 DD)`**! | **Promoted to Tier-1 Contender** (test `0.87` vs `0.88` with `R1` on Day 7). |
| **`R5` Regime-Switching Meta-Model** | High-confidence regime classifier (`Calm/Low-Vol`, `Crash/High-Vol`, `Trendy`) → **Default Baseline Fallback** | Day 1 (`-$7.4k` crash) favored `B0+R1+R2`; Day 2 (`$4.6k` recovery) favored `B9`/`B11+R2`; Day 3 (`$3k`) favored `B0+R1`; Day 4 (`$1.9k` tight chop) favored **`Z2` (`Z≥1.6`, `+$18.62 / +5.82%`)**, `B9` (`+$16.56`), & `B0+R4` (`+$13.61`) while `B0+R1+R2` stalled (`+$0.62`). | **Strong Case Emerging on Day 4:** Low-vol days punish `0.85–0.87` low-`Z` `B0` entries and strongly reward `Z≥1.5–1.6` or `p≥0.88` (`R4`), whereas volatile/trending days reward `B0+R1+R2`. | Build & walk-forward test on Days `1–4` → `5–7` at Day 7. |
| **`R6` NYSE Cash-Open Check (`20–22 IST`)** | Skip `20:00–22:00 IST` (`14:30–16:30 UTC` NYSE open) vs `24/7` | Tested to avoid Day-3 `20–22 IST` losses (`-$4.90`). | **OOS Warning — Failed Day-4 Check:** On Day 4, `20–22 IST` went **`8W/0L (+$4.25, +10.61%)`** in `B0` Replay (`7W/0L +$3.84` `R1+R2`) and **`3W/0L`** across all 3 Live bots (`+$0.92`, `+$2.17`, `+$1.81`). `B0+R1+R2+R6` turned negative on Day 4 (`-$3.22` vs `+$0.62`). | **Downgraded** (likely Day-3 noise; re-verify full week on Day 7 before keeping). |

### Capital Sizing & Compounding Candidates (`$5` Micro-Bankroll, No Martingale)

| Model ID | Formula (`$5.00` Start) | Day 1–4 (`1,118`w Replay, `$5` Start) | Risk & Liquidity Profile | Day-7 Check |
| :--- | :--- | :--- | :--- | :--- |
| **`S1-1C` Smooth Compounding (Primary)** | `stake = max($1, round(bal * f, 2))` (`f = 15%` or `20%`, optional cap `$10–$25`) | **4-Day `B0+R4`:** `15%` `$5 → $25.84` (`28.4%` DD) · `20%` **`$5 → $39.23` (`37.5%` DD, `mc=1`)**. **4-Day `B0+R1+R4`:** `20%` `$5 → $32.22` (**`28.4%` DD, `mc=1`**). **4-Day `B0+R1+R2`:** `15%` `$24.24` (`30.8%` DD, `mc=2`) · `20%` `$35.70` (`41.2%` DD, `mc=2`). | Day 4 proved why `15%` or `R4`/`R1+R4` matters: `B0+R1+R2` hit **`MaxConsecL = 2`** on Day 4 (`41.2%` DD at `20%`), whereas `B0+R4` and `B0+R1+R4` stayed `MaxConsecL = 1`. | Compare `15%` vs `20%` smooth + `$10–$25` caps on Day 7. |
| **`S1-1B` `$5`-Step Tiers (Comparison)** | `stake = max($1, floor(bal / 5))` (`$5→$1, $10→$2, $15→$3...`) | Days 1–3 (`B0+R1+R2`): `$5 → $25.72` (`+$6.91/d`, DD `$9.43 / 28.4%`, MaxStk `$6.00`). | Same profit as `1C 15%` with higher drawdown due to step jumps at `$5` multiples. | Benchmark alongside `S1-1C` on Day 7. |
| **`S2` Black-Swan Max-Loss Circuit Breaker** | **3-Guard Shield:** (1) Halt day after **`-25%` (`15%` stake)** or **`-30%` (`20%` stake)** drop from **Day-Start Equity**; (2) Halt day on **`2` consecutive losses**; (3) Halt day at **`4` total losses in one IST day** | **Tested on Day 4:** `B0+R1+R2` hit `MaxConsecL=2` on Day 4 (where Layer 2 would freeze day cleanly), while `B0+R4` and `B0+R1+R4` stayed `MaxConsecL=1` and live `B0+R1+R2` had `DropFromStart <= 19.6%`. | Caps any Black-Swan / bad-chop streak at `-25%` to `-36%`, recovering inside **`1–2` normal days** instead of compounding consecutive hits. | Stress-test on full 7-day sequence on Day 7. |

### Disproved & Partially Disproved Rules (Do Not Blindly Hard-Code)

| Rule ID | Idea | Empirical Outcome Across Days 1–4 |
| :--- | :--- | :--- |
| **`R0` (Rejected)** | Block negative 30s Chainlink drift (`signed_drift_30s < -$20`) | `8/10` Day-1 losses actually had **positive** 30s run-ups (`median +$35.09` vs Wins `+$15.69`) and then mean-reverted. Blocking `< -$20` **cut** `B0` Replay ROI from `+2.67% → +1.06%` (`56W/5L`). |
| **`R3` Fixed `$40` Lead / Static `Z=1.6`** | Fixed `MIN_LEAD_USD=40.0` (`L1/L2`) or static `Z_MIN=1.6` (`Z1/Z2`) | **Fixed `$40` Rejected:** Failed again on Day 4 (`L1: 33W/3L -$4.03`, `L2: 26W/2L +$0.58`). **`Z=1.6` Regime-Only:** Hurt Day 3 (`-$0.92` / `-$4.36`), yet topped Day 4's tight chop (`Z2: 62W/2L +$18.62 / +5.82%`) — test dynamically inside **`R5`**, never as a blind Day-1-style static rule. |

---

## Daily Quantitative Log

### Day 1 — `2026-12-05 02:35 IST → 2026-12-06 00:00 IST` (Extreme `-15.2%` Crash Regime)

- **Market Context:** `257` valid resolved compact windows (`258` `.tar.gz` archives = `618.4 MB`; EC2 `data/raw` `876 MB`, `14 GB` free). BTC fell from `$48,503.77` to `$41,101.28` (ended `$44,024.37`), mean Binance–Chainlink basis `+$68.69`.
- **Calibration Health (`2,570` samples):** Frozen `a=0.8727, b=0.0` `60s TWAP` beat raw spot (`LogLoss 0.1777 vs 0.2097`, `Brier 0.0559 vs 0.0636`).

#### Live Paper DBs vs. Full `257`-Window Local Replay (`$5.00` Flat Stake)

| Model | Live DBs (`$50` Eq Start) | `257`-Window Replay Baseline | Replay w/ `R1+R2+R3` (`t≤245s, flw30>-5, lead≥$40`) | Live w/ `R1+R2+R3` |
| :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** `0.85–0.96, E≥2.5%, Z≥1.2` | `80` (`74W/6L`, `92.5%`) • **`+$5.75` (`+1.44%`)** • DD `$17.51` | `76` (`71W/5L`, `93.4%`) • **`+$10.13` (`+2.67%`)** • DD `$9.45` | **`46` (`45W/1L`, `97.8%`) • `+$17.56` (`+7.63%`) • DD `$5.03`** | **`52` (`51W/1L`, `98.1%`) • `+$19.51` (`+7.50%`)** |
| **`B9` (`paper1`)** `0.85–0.95, E≥3.0%, Z≥1.5` | `16` (`15W/1L`, `93.8%`) • `+$2.93` (`+3.66%`) *(halted 18h39m)* | **`68` (`64W/4L`, `94.1%`) • `+$12.71` (`+3.74%`)** • PF `1.63` | **`43` (`42W/1L`, `97.7%`) • `+$16.67` (`+7.75%`) • DD `$5.03`** | **`11` (`11W/0L`, `100%`) • `+$5.57` (`+10.13%`)** |
| **`B11` (`paper2`)** `0.85–0.96, E≥4.0%, Z≥1.5` | `65` (`58W/7L`, `89.2%`) • `-$4.76` (`-1.46%`) • DD `$22.21` | `63` (`59W/4L`, `93.7%`) • **`+$10.44` (`+3.31%`)** • DD `$11.55` | **`41` (`40W/1L`, `97.6%`) • `+$15.22` (`+7.42%`) • DD `$5.02`** | **`38` (`37W/1L`, `97.4%`) • `+$14.30` (`+7.53%`)** |
| **`A_bench`** *(Retired `180–210s`)* | — | `70` (`65W/5L`, `92.9%`) • `+$7.97` (`+2.28%`) | — | — |

- **Key Day-1 Diagnostics & Action Taken:**
  1. **Ops Bug Fixed:** Removed leftover `TRAILING_ARM_USD=6.00` & `TRAILING_DROP_USD=5.00` from `.env.paper1` and restarted `polybot-paper1` (`$53.23` equity) cleanly so `B9` runs uninterrupted from Day 2 onward.
  2. **Why `B0` Beat `B11` Live:** `B11`'s `Edge >= 4.0%` excluded safe `0.92–0.97` favorites (`B0-only` went `24W/1L`, `+$5.11`) and forced concentration in `0.85–0.88` asks (`-$9.57` on `B11`) with `+1.07¢` live slippage.
  3. **True Unavoidable Loss Check:** Even under `R1+R2+R3`, genuine reversals remained (`1796465700` flash `-18.76 BTC` dump in Replay; `1796457900` in Live `B0`; `1796489400` in Live `B11`) — confirming `~2–4%` structural tail losses cannot be filtered to zero.

---

### Day 2 — `2026-12-06 00:00 IST → 2026-12-07 00:00 IST` (Calmer Recovery Regime; `B9` Unhalted Full Day)

- **Market Context:** `283` valid resolved compact windows (`540` total synced across Days 1–2 = `1,274.2 MB`; EC2 `data/raw` at **`1.5 GB`**, **`14 GB` free** after `45h`). BTC ranged `$42,525.74 – $47,132.34` (settled near `$46,402.44`), mean Binance–Chainlink basis `+$51.10`.
- **Calibration Health (`2,830` samples):** Empirical `a=0.9580, b=0.0`, Frozen `a=0.8727` `60s TWAP` (`LogLoss 0.1681`) beat raw spot (`0.1980`) with near-zero calibration loss vs refit (`0.1680`).

#### Live Paper DBs vs. Full `283`-Window Day-2 Replay & `540`-Window 2-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-2 Standalone (`Dec 6 IST`) | Live Equity & Cumulative (Days 1–2) | Day-2 Replay (`283`w) | **2-Day Cumulative Replay (`540`w)** | **2-Day Replay w/ `R2` (`flw30 > -5`)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `55` (`53W/2L`, `96.4%`) • **`+$17.06` (`+6.21%`)** • DD `$5.04` | **`$72.73`** (`135` `127W/8L`, **`+$22.82`**, `+3.38%`) | `92` (`88W/4L`, `95.7%`) • **`+$23.48` (`+5.10%`)** | `168` (`159W/9L`, `94.6%`) • **`+$33.61` (`+4.00%`)** | `145` (`140W/5L`, `96.6%`) • **`+$44.77` (`+6.17%`)** *(w/ `R1+R2`: `106W/1L`, **`+$48.59 / +9.08%`**)* |
| **`B9` (`paper1`)** | `54` (`52W/2L`, **`96.3%`**) • **`+$18.10` (`+6.70%`)** • DD `$5.05` | **`$71.00`** (`70` `67W/3L`, **`+$21.03`**, `+6.01%`) | `81` (`78W/3L`, `96.3%`) • **`+$26.51` (`+6.55%`)** | `149` (`142W/7L`, `95.3%`) • **`+$39.22` (`+5.26%`)** | `130` (`125W/5L`, `96.2%`) • **`+$40.96` (`+6.30%`)** *(w/ `R1+R2`: `97W/3L`, `+$35.99 / +7.20%`)* |
| **`B11` (`paper2`)** | `45` (`42W/3L`, `93.3%`) • **`+$8.99` (`+4.00%`)** • DD `$9.38` | **`$54.19`** (`110` `100W/10L`, **`+$4.23`**, `+0.77%`) | `70` (`68W/2L`, **`97.1%`**) • **`+$27.01` (`+7.72%`)** • PF `3.67` | `133` (`127W/6L`, `95.5%`) • **`+$37.45` (`+5.63%`)** | `116` (`111W/5L`, `95.7%`) • **`+$34.18` (`+5.89%`)** *(w/ `R1+R2`: `88W/3L`, `+$31.18 / +6.85%`)* |
| **`A_bench`** *(Retired)* | — | — | `70` (`64W/6L`, `91.4%`) • `+$3.00` (`+0.86%`) | `140` (`129W/11L`, `92.1%`) • `+$10.97` (`+1.57%`) | — |

- **Day-2 Loss Forensics (Only `3` Loss Windows Across Entire Fleet!):**
  1. `1796563200` (`B0+B9+B11`, `Up @ t+237s`): Lead was only `+$22.68` while **`sFlow30 = -14.51 BTC`** (`-18.60 BTC` at `t+220s`) — pure knife-catch blocked cleanly by **`R2`** across all 3 bots.
  2. `1796543100` (`B11`, `Down @ t+221.8s`): Entered into **`sFlow30 = -6.69 BTC`** counter-buying — blocked cleanly by **`R2`**.
  3. `1796540100` (`B0+B9+B11`, `Up @ t+220.9s`): Healthy `+$36.57` lead & `+4.22 BTC` flow that reversed gradually (`-$70.55` at `t+299s`) — normal `~2%` tail reversal.
- **Day-2 Live `R2` Impact (`flow30 > -5.0 BTC` Standalone):** Boosted both net dollars & ROI simultaneously across every live bot (`B0` `+$17.06 → +$18.40 / +8.18%`, `B9` `+$17.75 → +$20.91 / +8.90%`, `B11` `+$8.99 → +$17.38 / +8.91%`).

---

### Day 3 — `2026-12-07 00:00 IST → 2026-12-08 00:00 IST` (Tight Range Regime; All 3 Live Bots Strongly Positive Cumulative)

- **Market Context:** `290` valid resolved compact windows (`835` total synced across Days 1–3 = `2,066.2 MB`; EC2 `data/raw` at **`2.5 GB`**, **`13 GB` free** after `2D` uptime, `822 MB` RAM free). BTC ranged `$45,649.64 – $48,684.11` (`$3,034.47` tight range, ended near `$48,071.76`), mean Binance–Chainlink basis `+$31.39`.
- **Calibration Health (`2,900` samples):** Empirical Platt **`a=0.8715, b=0.0`** matched our frozen **`a=0.8727`** almost identically (`FrozenCal LogLoss 0.1711` vs `SpotRaw 0.1946`).

#### Live Paper DBs vs. Full `290`-Window Day-3 Replay & `830`-Window 3-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-3 Standalone (`Dec 7 IST`) | Live Equity & Cumulative (Days 1–3) | Day-3 Replay (`290`w) | **3-Day Cumulative Replay (`830`w)** | **3-Day Replay w/ `R1+R2` (`t≤245s, flw30>-5`)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `86` (`81W/5L`, `94.2%`) • **`+$12.34` (`+2.87%`)** | **`$85.04`** (`221` `208W/13L`, **`+$35.15`**, `+3.18%`) | `97` (`90W/7L`, `92.8%`) • **`+$8.73` (`+1.80%`)** | `265` (`249W/16L`, `94.0%`) • **`+$42.34` (`+3.20%`)** | **`178` (`172W/6L`, `96.6%`) • `+$56.31` (`+6.33%`, `$8.42` DD)** |
| **`B9` (`paper1`)** | `70` (`65W/5L`, `92.9%`) • **`+$4.96` (`+1.42%`)** | **`$75.99`** (`140` `132W/8L`, **`+$25.99`**, `+3.71%`) | `85` (`77W/8L`, `90.6%`) • `-$3.30` (`-0.78%`) | `234` (`219W/15L`, `93.6%`) • **`+$35.92` (`+3.07%`)** | `160` (`151W/9L`, `94.4%`) • `+$32.78` (`+4.10%`, `$13.63` DD) |
| **`B11` (`paper2`)** | `62` (`59W/3L`, **`95.2%`**) • **`+$14.77` (`+4.76%`)** | **`$68.93`** (`172` `159W/13L`, **`+$19.00`**, `+2.21%`) | `76` (`69W/7L`, `90.8%`) • `-$1.18` (`-0.31%`) | `209` (`196W/13L`, `93.8%`) • **`+$36.27` (`+3.47%`)** | `149` (`141W/8L`, `94.6%`) • `+$32.36` (`+4.34%`, `$9.71` DD) |
| **`A_bench`** *(Retired)* | — | — | `75` (`66W/9L`, `88.0%`) • `-$11.16` (`-2.98%`) | `215` (`195W/20L`, `90.7%`) • `-$0.19` (`-0.02%`) | — |

- **Day-3 Loss Forensics (`6` Fleet Loss Slugs):** `4` of the `5` traced loss windows entered late (`t+247.8s` to `t+280.8s`) on thin `$5.71–$23.63` leads and flipped by just `$1.01–$2.43` at settlement (`1796587800`, `1796623500`, `1796632800`, `1796664900`). Cutting `t > 245s` (`R1`) boosted all 3 Live Day-3 bots (`B0` `+$25.47 / +7.72%`, `B9` `+$17.91 / +7.31%`, `B11` `+$17.37 / +7.89%`). Meanwhile `B11`'s `[0.91, 0.97)` band remained **`68W / 0L` (`100.0%` WR, `+$23.26`)** across all 3 days live!

---

### Day 4 — `2026-12-08 00:00 IST → 2026-12-09 00:00 IST` (Ultra-Tight Low-Vol Chop Regime; Automated `00:00 IST` S3/Telegram Verified)

- **Market Context:** `288` valid resolved compact windows (`1,114` verified in S3 = `3.001 GB`, `4/4` days complete, `0` failed/corrupt; `1,123` local files synced; EC2 **`11.01 GB` free**, `polybot-telegram` live). BTC drifted gently inside a tight **`$1,898.79`** range (`$48,140.86 → $46,242.07 → $47,343.13`), mean Binance–Chainlink basis `+$29.26`.
- **Calibration Health (`2,880` samples):** Empirical Platt **`a=0.9056, b=0.0`**; Frozen `a=0.8727` `60s TWAP` (`LogLoss 0.1898`) strongly beat raw spot (`0.2211`).

#### Live Paper DBs vs. Full `288`-Window Day-4 Replay & `1,118`-Window 4-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-4 Standalone (`Dec 8 IST`) | Live Equity & Cumulative (Days 1–4) | Day-4 Replay (`288`w) | **4-Day Cumulative Replay (`1,118`w)** | **4-Day Replay w/ `R4` (`p ≥ 0.88`) / `R1+R4`** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `71` (`66W/5L`, `93.0%`) • **`+$4.03` (`+1.14%`)** | **`$94.39`** (`290` `273W/17L`, **`+$44.06`**, `+3.04%`) | `82` (`76W/6L`, `92.7%`) • **`+$4.82` (`+1.18%`)** | `347` (`325W/22L`, `93.7%`) • **`+$47.16` (`+2.72%`)** | `R4`: `246W/8L (96.9%)` **`+$57.02 (+4.49%)`** • `R1+R4`: `191W/5L (97.4%)` **`+$50.16 (+5.12%, $7.17 DD)`** |
| **`B9` (`paper1`)** | `66` (`60W/6L`, `90.9%`) • `-$1.17` (`-0.35%`) | **`$80.06`** (`204` `191W/13L`, **`+$29.59`**, `+2.90%`) | `69` (`66W/3L`, `95.7%`) • **`+$16.56` (`+4.80%`)** | `303` (`285W/18L`, `94.1%`) • **`+$52.48` (`+3.46%`)** | `R2`: `256W/15L (94.5%)` **`+$53.98 (+3.98%)`** • `R4`: `222W/9L (96.1%)` `+$49.94 (+4.32%)` |
| **`B11` (`paper2`)** | `66` (`61W/5L`, `92.4%`) • **`+$4.41` (`+1.34%`)** | **`$73.59`** (`237` `219W/18L`, **`+$23.17`**, `+1.96%`) | `60` (`57W/3L`, `95.0%`) • **`+$13.39` (`+4.46%`)** | `269` (`253W/16L`, `94.1%`) • **`+$49.66` (`+3.69%`)** | `R4`: `191W/8L (96.0%)` `+$42.65 (+4.29%, $9.44 DD)` |
| **`Z2` (`E≥3%, Z≥1.6`)** | — | — | `64` (`62W/2L`, **`96.9%`**) • **`+$18.62` (`+5.82%`)** | — | *(Proves `Z≥1.6` dominates ultra-tight low-vol chop!)* |
| **`A_bench`** *(Retired)* | — | — | `73` (`63W/10L`, `86.3%`) • `-$17.87` (`-4.90%`) | `288` (`258W/30L`, `89.6%`) • `-$18.06` (`-1.25%`) | — |

- **Day-4 Loss Forensics & Key Lessons:**
  1. **Tight-Chop Flip (`0.85–0.87` Hurt `B0`, Helped `B9`/`B11`/`Z2`):** `4` of `B0`'s `6` replay losses occurred at `0.85–0.87` in low volatility (`1796700000`, `1796726100`, `1796727300`, `1796751900`), making `B0+R4` (`p>=0.88`, `+$13.61`), `B9` (`+$16.56`), and `Z2` (`+$18.62`) clear winners today while `B0+R1+R2` stalled (`+$0.62`).
  2. **`20–22 IST` (`R6`) Was `100%` Undefeated OOS:** Replay `B0` went `8W/0L (+$4.25)` in `20–22 IST` and all 3 Live bots went `3W/0L` — confirming `R6` must not be blindly hardcoded.
  3. **Live vs Replay Late-Night Divergence (`23:18 IST` + `-15.21 BTC` Dump):** `1796670000` (`00:33 IST`, `0.95–0.96`) had a `-15.21 BTC` flow dump hit at `t+230s` (blocking `B9` under `R2`); `1796672700` (`01:19 IST`, `t+262.5s`) and `1796718900` (`14:09 IST`, `t+248–250s`) hit all 3 live bots cleanly above `245s` (`R1`).

---

### Day 5–Day 7 Log Placeholders
- **Day 5 (`2026-12-09`):** **Strike `K` TWAP fix deployed (`resolve_btc_strike_k` at `~01:25 IST`)** — `polybot-paper`/`paper1`/`paper2` now lock `K` from `Chainlink 60s TWAP` at `t=0` (`gamma_ptb` > `cl_twap_0s` > `cl_twap_near` > `spot_fallback`), removing the `-$13` to `+$8` Day 1–4 live-vs-replay drift. Monitor `B0` (`$94.39`), `B9` (`$80.06`), `B11` (`$73.59`), and track live alignment + `B0+R4` vs `B0+R1+R2` vs `B9`.
- **Day 6 (`2026-12-10`):** *Pending.*
- **Day 7 Final Validation (`2026-12-11` → `2026-12-12`):** *Pending.*

---

## Day-7 Rigorous Evaluation & Promotion Checklist

Before modifying production configs or funding `polybot-live`, every surviving candidate (`R1`, `R2`, `R4`, `R5` regime-switching, `R6` `20–22 IST` NYSE-open filter, `S1-1C` `15%`/`20%` smooth compounding vs `S1-1B`, and `S2` Black-Swan circuit breakers) must pass all 4 checks on the full `~2,016`-window archive:

1. **Chronological Walk-Forward Split:** Tune only on Days `1–4`, score strictly untouched on Days `5–7`.
2. **Regime Stratification:** Positive exact-fee ROI in **both** calm/flat quartiles AND high-volatility crash/rally quartiles (reject any rule that relies only on Day-1 crash losses or starves calm-day trade volume).
3. **Minimum Statistical Sample:** `>= 250` OOS trades over the week (`>= 35/day`) with exact-fee ROI `>= +3.0%` and lower MaxDD than `B0`/`B9`/`B11` baselines.
4. **Live-Paper Alignment:** Confirm live paper execution (`B0`/`B9`/`B11` DBs) matches deterministic replay slippage (`~0.8–1.1¢`) without hidden feed degradation.
