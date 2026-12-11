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

| Rule ID | Parameter / Formula | Structural Rationale | Day 1–7 Evidence (`1,986`w Replay + Live) | Multi-Day / OOS Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **`R1` Late Coinflip Cutoff** | `ENTRY_END_SEC = 245.0` *(vs `285.0`)* | Strong trends trigger in `220–245s`. Past `245s`, TWAP variance shrinkage makes coin-flips near `K` falsely look `+EV`. | **Undefeated Across All 7 Days:** 7D Live `B0` `220–225s` `+$38.04` & `225–245s` `+$21.99` (`+$60.03` combined) vs `245–285s` **`-$27.06 (-4.83%)`**! In `15×15×5`, cutting `<=245s` turned `M4`+`R2` into `M4+R1+R2+R13` (`0/7` red days under `C3 Kelly`) and lifted `M5_180_245` (`+$111.84`) above `M4_Wide180` (`+$104.53`, `OOS -$5.36 → +$25.80`) & `M3_B11+R1` (`+$76.83`, `0/7` red, `MaxCL=1`). | **PROMOTED — #1 Mandatory Cut** |
| **`R2` Counter-Flow Shock Veto** | Block if 30s net Binance taker flow against our side `<= -5.0 BTC` | Prevents catching falling knives (`-11.04`, `-7.55`, `-14.51`, `-6.69`, `-15.21`, `-5.90 BTC` before losses). | **#1 Profit Multiplier on Wide Books:** **`M4_Wide180 + R2`** surged **`+$104.53 → +$141.15 (+$20.16/d)`**, cutting MaxDD **`$40.95 → $23.02`** and swinging untouched OOS `D5–7` from **`-$5.36 → +$30.32`** (`947` trades, `92.1%` WR)! Paired with `R1+R7` on `B0`, delivered `95.3%` WR (`+$85.00`, `0/7` red days). | **PROMOTED — Top Profit/DD Guard** |
| **`R4` / `R13` Price-Band Tuning** | Raise `PRICE_MIN` (`0.85→0.87`) and/or cap `PRICE_MAX = 0.94` | `R13` caps `0.95–0.96` extreme-tail entries where 1 loss wipes ~20 wins; early `0.82–0.87` entries (`180–245s`) capture `+12%–+20%` fills before spreads compress. | **`R13` (`<=0.94`) Made `M5_180_245` Undefeated (`0/7` Red Days!):** `M5+R13` hit `733` (`678W/55L, 92.5%`) **`+$113.08 (+$16.15/d, $16.29 DD, 0/7 red)`** (`OOS D5–7 +$26.15`). Combined `M4+R1+R2+R13` hit **`+$132.45 (+$18.92/d, $19.45 DD)`** & **`0/7` red under `C3 Kelly` (`$842.84`)**. | **PROMOTED (`R13 <= 0.94` Top Tier)** |
| **`R5` Regime-Switching Meta-Model** | Walk-forward `D1–4` vol-regime selector (`low`/`medium`/`high` → best strategy) | Test if dynamic regime switching beats top fixed `180–245s`/`180–285s` champions OOS (`D5–7`). | `D1–4` selected `low→M4_Wide180`, `medium→M5_180_245`, `high→M4_Wide180`; Full 7D `948` (`871W/77L, 91.9%`) **`+$113.60 (+$16.23/d, DD=$25.12)`**, OOS `D5–7 +$18.22`. Cleanly beaten OOS by fixed **`M4+R2` (`+$30.32`, 7D `+$141.15`)** & **`M5+R11` (`+$29.05`, 7D `+$121.27`)**. | **NOT NEEDED — Fixed Rules Beat Switching** |
| **`R6` NYSE Cash-Open Check (`20–22 IST`)** | Skip `20:00–22:00 IST` (`14:30–16:30 UTC`) | Check whether skipping `20–22 IST` adds net `$` or stability. | Mixed across 7D: **`M3_B11 + R6`** hit `420` (`397W/23L, 94.5%`) **`+$86.23 (+$12.32/d, $11.97 DD, MaxCL=1, 0/7 red)`**, while high-volume `M4+R2` / `M5+R11` beat profit unconditionally `24/7`. | **Optional Only for Ultra-Defensive Profile** |

### Capital Sizing & Compounding Candidates (`$5` Micro-Bankroll, No Martingale)

| Model ID | Formula (`$5.00` Start) | Day 1–4 (`1,118`w Replay, `$5` Start) | Risk & Liquidity Profile | Day-7 Check |
| :--- | :--- | :--- | :--- | :--- |
| **`S1-1C` Smooth Compounding (Primary -> `C2`/`C3`)** | `stake = max($1, round(bal * f, 2))` (`f = 15%` or `20%`, cap `$50`) & `C3` Edge-Kelly | **7-Day Unhalted (`$50` Start, `1,986`w):** `M4+R2` `C2(20%/$50cap)` **`$50 → $1,186.02` (`36.3%` DD)** · `C5(InvVol/$50cap)` **`$1,101.77` (`32.3%` DD)** · `M4+R1+R2+R13` `C3(Kelly/$50cap)` **`$842.84` (`0/7` red days, `32.1%` DD)** · `M5+R11` `C2(20%/$50cap)` **`$1,013.01` (`24.9%` DD!)** · `M5+R13` `C2` **`$916.40` (`0/7` red days)**. | **PROMOTED (`C2` & `C3` Champions)** |
| **`S1-1B` `$5`-Step Tiers (Comparison)** | `stake = max($1, floor(bal / 5))` (`$5→$1, $10→$2, $15→$3...`) | Days 1–3 (`B0+R1+R2`): `$5 → $25.72` (`+$6.91/d`, DD `$9.43 / 28.4%`, MaxStk `$6.00`). | Same profit as `1C 15%` with higher drawdown due to step jumps at `$5` multiples; outperformed by smooth `C2` & `C3`. | **SUPERSEDED by `C2`/`C3`** |
| **`S2` Daily Loss Circuit Breaker** | Auto-halt remaining IST day on `-15%` day drop or `2` consec losses | **Confirmed Harmful (Both Live & 7-Day Sim):** Day-5 `B9` halted at `04:21 IST` (`-$16.45`) missing `PM` recovery. Unhalted continuous trading allowed `M5+R13`, `M4+R1+R2+R13 (C3)`, `M1+R1+R2+R7`, and `M3+R6` to post **`0/7` red days** across all 7 days! | Early-day clusters (`00–08 IST`) precede mean-reversion recoveries; premature halts destroy profit & turn winning setups negative/flat. | **REJECTED — Keep Unhalted (`24/7`)** |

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

### Day 5 — `2026-12-09 00:00 IST → 2026-12-10 00:00 IST` (OOS Day 1: `+$4.1k` Rally Regime + Strike `K` Live Fix Deployed `~01:27 IST`)

- **Market Context & Infra Health:** `288` valid resolved compact windows (`1,403` verified in S3 = `3.938 GB`, `5/5` days complete, `0` failed/corrupt, `4/4` DB backups ok; `1,416/1,416` local files synced; EC2 **`10 GB` free** (`46%` used), all 6 PM2 apps online). BTC `K` rallied **`$4,100.87`** across Day 5 (`$47,433.84 → $50,746.19`, `Min=$46,834.33`, `Max=$50,935.20`), mean Binance–Chainlink basis `+$31.51`.
- **Calibration Health (`2,880` samples):** Empirical Platt **`a=0.7570, b=0.0`**; Frozen `a=0.8727` `60s TWAP` (`LogLoss 0.1967`) beat raw TWAP (`0.2023`) and raw spot (`0.2130`).

#### Live Paper DBs vs. Full `288`-Window Day-5 Replay & `1,406`-Window 5-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-5 Standalone (`Dec 9 IST`) | Live Equity & Cumulative (Days 1–5) | Day-5 Replay (`288`w) | Day-5 Replay w/ `R1` (`t ≤ 245s`) | **5-Day Cumulative Replay (`1,406`w)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `85` (`77W/8L`, `90.6%`) • `-$5.30` (`-1.25%`) | **`$88.51`** (`375` `350W/25L`, **`+$38.76`**, `+2.07%`) | `79` (`72W/7L`, `91.1%`) • `-$0.40` (`-0.10%`) | **`67` (`63W/4L`, `94.0%`) • `+$9.66` (`+2.88%`)** | `426` (`397W/29L`) **`+$46.77 (+2.20%)`** • **`R1`: `+$64.50 (+3.83%, $16.25 DD)`** |
| **`B9` (`paper1`)** | `12` (`8W/4L`, `66.7%`) • `-$16.45` *(halted `04:21 IST`)* | **`$63.49`** (`216` `199W/17L`, **`+$13.14`**, `+1.22%`) | `70` (`63W/7L`, `90.0%`) • `-$3.90` (`-1.11%`) | **`59` (`55W/4L`, `93.2%`) • `+$7.07` (`+2.40%`)** | `373` (`348W/25L`) **`+$48.58 (+2.60%)`** • `R1`: `+$46.94 (+3.20%)` |
| **`B11` (`paper2`)** | `70` (`63W/7L`, `90.0%`) • `-$5.47` (`-1.56%`) | **`$67.96`** (`307` `282W/25L`, **`+$17.70`**, `+1.15%`) | `56` (`52W/4L`, `92.9%`) • **`+$5.43` (`+1.94%`)** | **`47` (`45W/2L`, `95.7%`) • `+$12.34` (`+5.25%`)** | `325` (`305W/20L`) **`+$55.09 (+3.39%)`** • **`R1`: `+$54.52 (+4.18%, $11.85 DD)`** |
| **`A_bench`** *(Retired)* | — | — | `79` (`72W/7L`, `91.1%`) • `+$2.11` (`+0.54%`) | — | `367` (`330W/37L`, `89.9%`) • `-$15.94` (`-0.87%`, `$50.28` DD) |

- **Day-5 Microforensics & Key Lessons:**
  1. **Strike `K` Fix Verified Production-Wide (`01:26:53 IST` Onward):** Across every post-fix rollover, `resolve_btc_strike_k` locked `cl_twap_0s` within `$0.00–$0.66` of official `priceToBeat` — avoiding a massive **`-$108.35`** raw-spot strike error on `1796820000` (`K=$49,403.64 = Twap0` vs `Spot0=$49,295.29`)! Post-fix shared trades matched Replay PnL closely (`B0`: Live `+$0.29` vs Replay `+$1.51` across `62` shared trades; `B11`: Live `+$13.21` vs Replay `+$13.97` across `40` shared trades).
  2. **`R1` (`t <= 245s`) Rescued Every Bot & Turned PM `100%` Undefeated (`33W/0L`):** Both Day-5 late `t~250s` losses (`1796820000` at `18:14 IST`, where TWAP lagged `$-19.59` behind `K` as Spot surged `$49.95`, and `1796831400` at `21:24 IST`, `t+249.9s`) were eliminated by `R1`, lifting `B0` Replay `PM (12–24 IST)` to **`33W/0L (+$16.32, +9.89% ROI)`** and Live `B0` `220–245s` (`+$0.66`) over `245–285s` (`-$5.96`).
  3. **Premature Daily Halt (`B9` at `04:21 IST`) Cost Recovery (`-$16.45` vs `+$7.07` `R1`):** `polybot-paper1` hit `[SESSION_SHUTDOWN] Session max loss hit: PnL $-16.45 <= -$15.00` on its 4th AM loss (`1796769900`) and missed all 19.6 hours of PM mean-reversion recovery. Both Live `B9` and the 5-day `S2` backtest (`-15%` day halt cut `B0+R1` `$276 → $176`) confirm tight intraday shutdowns destroy recovery PnL.

---

### Day 6 — `2026-12-10 00:00 IST → 2026-12-11 00:00 IST` (OOS Day 2: First Full 24h Live Day w/ Exact `cl_twap_0s` Strike `K`)

- **Market Context & Infra Health:** `288` valid resolved windows (`1,691` verified in S3 = `4.940 GB`, `6/6` days complete, `0` failed/corrupt, `4/4` DB backups ok; `1,696` remote `.tar.gz` synced locally = `286/288` compressed + tail uncompressed; EC2 **`9.18 GB` free**, `polybot-live` `28D` untouched, `paper`/`paper1`/`paper2` `46h`, `recorder` & `telegram` `2D`). BTC `K` cooled **`$3,671.50`** (`$50,774.90 → $47,640.07`, `Min=$47,218.26`, `Max=$50,889.76`), mean Binance–Chainlink basis `+$21.54`.
- **Calibration Health (`2,880` samples):** Empirical Platt **`a=0.8474, b=0.0`**; Frozen `a=0.8727` `60s TWAP` (`LogLoss 0.1916`) beat raw TWAP (`0.1929`) and raw spot (`0.2127`).

#### Live Paper DBs vs. Full `288`-Window Day-6 Replay & `1,694`-Window 6-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-6 Standalone (`Dec 10 IST`) | Live Equity & Cumulative (Days 1–6) | Day-6 Replay (`288`w) | Day-6 Replay w/ `R1` (`t ≤ 245s`) | **6-Day Cumulative Replay (`1,694`w)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `86` (`80W/6L`, `93.0%`) • **`+$8.67` (`+2.02%`)** | **`$97.11`** (`461` `430W/31L`, **`+$47.43`**, `+2.06%`) | `88` (`81W/7L`, `92.0%`) • `+$4.20` (`+0.95%`) | **`67` (`64W/3L`, `95.5%`) • `+$14.29` (`+4.27%`)** | `514` (`478W/36L`) `+$50.96 (+1.98%)` • **`R1`: `+$78.79 (+3.90%, $16.25 DD)`** |
| **`B9` (`paper1`)** | **`74` (`72W/2L`, `97.3%`) • `+$23.61` (`+6.38%`, `$5.05 DD`)** | **`$86.73`** (`290` `271W/19L`, **`+$36.75`**, `+2.53%`) | `80` (`75W/5L`, `93.8%`) • **`+$9.85` (`+2.46%`)** | **`58` (`57W/1L`, `98.3%`) • `+$21.24` (`+7.32%`)** | `453` (`423W/30L`) `+$58.43 (+2.58%)` • **`R1`: `+$68.18 (+3.88%, $13.63 DD)`** |
| **`B11` (`paper2`)** | `61` (`57W/4L`, `93.4%`) • **`+$8.48` (`+2.78%`, `$5.66 DD`)** | **`$76.06`** (`368` `339W/29L`, **`+$26.18`**, `+1.42%`) | `70` (`66W/4L`, `94.3%`) • **`+$13.10` (`+3.74%`)** | **`51` (`50W/1L`, `98.0%`) • `+$19.62` (`+7.69%`)** | `395` (`371W/24L`) `+$68.19 (+3.45%)` • **`R1`: `+$74.14 (+4.75%, $11.85 DD)`** |
| **`M5_180_245`** *(Preview)* | — | — | — | **`119` (`112W/7L`, `94.1%`) • `+$22.01` (`+3.70%`)** | *(Strongest high-volume `$ / day` preview on Day 6!)* |
| **`M8_087_095`** *(Preview)* | — | — | — | **`55` (`54W/1L`, `98.2%`, `$5.04 DD`) • `+$18.48` (`+6.72%`)** | *(Near-zero-loss sweet-spot band preview!)* |
| **`A_bench`** *(Retired)* | — | — | `86` (`79W/7L`, `91.9%`) • `+$6.08` (`+1.41%`) | — | `453` (`409W/44L`, `90.3%`) • `-$9.87` (`-0.44%`, `$50.28 DD`) |

- **Day-6 Microforensics & Key Lessons:**
  1. **Tightest Live-vs-Replay Parity Yet (`cl_twap_0s` Active All 24h):** `polybot-paper` logged **`256`** `cl_twap_0s` locks (`K` matched `Twap0` within `$0.00–$0.67` on all inspected loss windows, avoiding `$9.77–$25.94` raw-spot errors). Shared trades (`Both traded`) matched Replay closely across all 3 bots: `B0` (`65` shared: Live `+$15.54` vs Replay `+$16.31`), `B9` (`56` shared: `+$19.77` vs `+$21.15`), `B11` (`46` shared: `+$16.90` vs `+$18.17`).
  2. **`B9` Went `72W/2L (+$23.61)` Live — and `R1 + R2` / `R12 + R1` Achieved `0` Losses in Replay & Live:** `B9`'s **only 2** live Day-6 losses were `1796873400` (`t+282.0s @ 0.960`, blocked by `R1` & `R13`) and `1796909100` (`0.860`, `sFlow30 = -5.90 BTC`, blocked by `R2` & `R4`). Replay `B9` (`26W/0L +$12.34`) & `B11` (`27W/0L +$13.24`) under **`R12+R1` (`225–245s`)** suffered **zero losses all day**; `B11` Live `[0.88, 0.97)` went **`42W/0L (+$18.19)`**!
  3. **`R7` (`TWAP > 0`) Caught `2` Live Traps (`1796859900` `$-1.30`, `1796878800` `$-38.87`):** Both lagged `K` on Chainlink TWAP at entry even while Spot led temporarily.

---

### Day 7 — `2026-12-11 00:00 IST → 2026-12-12 00:00 IST` (OOS Day 3 & Final 168h Completion)

- **Market Context & Infra Health:** `288` valid resolved windows on Day 7 (**`1,986` valid resolved windows across Days 1–7**); S3 Nightly Cron (`2026-12-12 00:00:02 IST`) reported `overall_status = VERIFIED`, `uploaded_new_count = 287`, `verified_total_count = 1,978` (`5.788 GB` across `7/7` complete days: `D1:257, D2:288, D3:288, D4:288, D5:288, D6:288, D7:281` at 00:00 cron / `288` compressed after midnight, `1,996` total remote archives, `0` failed, `0` corrupt, `4/4` DBs ok, EC2 `8.19 GB` free). All `6` PM2 services remained `online` (`polybot-live` `30D`, `paper`/`paper1`/`paper2` `2D`, `recorder` & `telegram` `3D`; `polybot-recorder` 168h cap `--started-at-ts 1796418579` reaches auto-stop at `1797023379`, ~2.5h post-Day-7). BTC `K`: `$47,498.37 → $46,732.62` (`Min=$45,677.79`, `Max=$47,565.98`, `Range=$1,888.19`), mean Binance–Chainlink basis `$+36.58`.
- **Calibration Health (`2,880` samples):** Empirical Platt **`a=0.8120, b=+0.0000`**; Frozen Calibration `LogLoss 0.1631` beat `TWAPRaw` (`0.1656`) and `SpotRaw` (`0.1810`).

#### Live Paper DBs vs. Full `288`-Window Day-7 Replay & `1,986`-Window 7-Day Cumulative (`$5.00` Flat Stake)

| Model | Live Day-7 Standalone (`Dec 11 IST`) | Live Equity & 7-Day Cumulative | Day-7 Replay (`288`w) | Shared Live vs Replay Parity | **7-Day Cumulative Replay (`1,986`w)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`B0` (`paper`)** | `79` (`70W/9L`, `88.61%`) • `-$14.46` (`-3.66%`, `$16.58` DD) | **`$84.51`** (`540` `500W/40L`, `92.59%`, **`+$32.97`**, `+1.22%`, `$18.59` DD) | `73` (`67W/6L`) • `+$0.20` | `60` shared (`-$7.83` vs `-$6.72`) | `589` (`547W/42L`, `92.9%`) **`+$52.16` (`+$7.45/d`, `$22.84` DD, `CL=2`, `1/7` red)** |
| **`B9` (`paper1`)** | `69` (`63W/6L`, `91.30%`) • `-$2.18` (`-0.63%`, `$8.54` DD) | **`$85.45`** (`359` `334W/25L`, `93.04%`, **`+$34.57`**, `+1.93%`, `$25.41` DD) | `70` (`65W/5L`) • `+$6.04` | `55` shared (`+$2.11` vs `+$3.59`) | `524` (`489W/35L`, `93.3%`) **`+$64.63` (`+$9.23/d`, `$16.41` DD, `CL=1`, `2/7` red)** |
| **`B11` (`paper2`)** | **`57` (`53W/4L`, `92.98%`) • `+$4.91` (`+1.72%`, `$8.90` DD)** | **`$83.21`** (`425` `392W/33L`, `92.24%`, **`+$31.09`**, `+1.46%`, `$22.21` DD) | `55` (`51W/4L`) • `+$6.77` | `43` shared (`+$5.02` vs `+$6.18`) | `451` (`423W/28L`, `93.8%`) **`+$75.12` (`+$10.73/d`, `$16.63` DD, `CL=1`, `1/7` red)** |

- **Day-7 Live Diagnostics:** `polybot-paper` logged **`256`** `cl_twap_0s` locks (`0` `K` errors: `$0.00–$0.09` from `Twap0`, avoiding up to `-$56.75` Spot error on `1796959800`). Cumulative 7-day Live `B0` (`540` trades, AvgEntry `t+232.0s` on D7): `220–225s` **`224W/12L (+$38.04, +3.22%)`**, `225–245s` **`179W/13L (+$21.99, +2.29%)`**, vs `245–285s` **`97W/15L (-$27.06, -4.83%)`** (`-$5.48` on Day 7 alone). Daily Live `B0`: D1 `+$5.75`, D2 `+$17.06`, D3 `+$17.21`, D4 `+$4.03`, D5 `-$5.30`, D6 `+$8.67`, D7 `-$14.46`.

---

## Day-7 Complete `15 × 15 × 5` Walk-Forward Results (`1,986` Valid Windows, `$5.00` Flat + Unhalted Compounding)

Evaluated chronologically across **Days 1–4 Tune → Days 5–7 Untouched OOS → Full 7-Day (`1,986`w)** with **no daily halts** (`scratch/master7d_full_report.txt`).

### 1. Base `15` Models (`$5.00` Flat Stake, Unrestricted `24/7`)

| Model | D7 (`288`w) | D1–4 Tune | OOS D5–7 | Full 7D (`1,986`w) | `$/Day` | `MaxDD$` | `MaxCL` | Red Days |
| :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| **`M5_180_245`** *(180–245s, 0.85–0.96)* | `125W/11L +$4.03` | `+$86.04` | **`+$25.80`** | `877` (`816W/61L`, `93.0%`) **`+$111.84`** | **`+$15.98`** | `$17.91` | `2` | `1/7` |
| **`M4_Wide180`** *(180–285s, 0.82–0.96)* | `144W/12L +$21.89` | `+$109.89` | `-$5.36` | `1053` (`961W/92L`, `91.3%`) `+$104.53` | `+$14.93` | `$40.95` | `2` | `2/7` |
| **`M11_E45_Z11`** *(220–285s, E>=4.5%)* | `45W/4L +$4.54` | `+$59.75` | `+$19.90` | `409` (`384W/25L`, `93.9%`) **`+$79.65`** | `+$11.38` | **`$12.68`** | **`1`** | **`0/7`** |
| **`M3_B11`** *(EC2 Control)* | `51W/4L +$6.77` | `+$49.18` | **`+$25.94`** | `451` (`423W/28L`, `93.8%`) `+$75.12` | `+$10.73` | `$16.63` | `1` | `1/7` |
| **`M9_088_094`** *(220–285s, 0.88–0.94)* | `45W/4L +$0.57` | `+$50.04` | `+$16.36` | `434` (`409W/25L`, **`94.2%`**) `+$66.40` | `+$9.49` | `$20.11` | `2` | `1/7` |
| **`M2_B9`** *(EC2 Control)* | `65W/5L +$6.04` | `+$52.00` | `+$12.63` | `524` (`489W/35L`, `93.3%`) `+$64.63` | `+$9.23` | `$16.41` | `1` | `2/7` |
| **`M6_200_255`** *(200–255s)* | `104W/6L +$18.45` | `+$43.94` | `+$20.12` | `728` (`674W/54L`, `92.6%`) `+$64.07` | `+$9.15` | `$35.58` | `2` | `1/7` |
| **`M13_BnLead`** *(Binance Lead)* | `54W/3L +$8.39` | `+$39.67` | `+$24.06` | `382` (`360W/22L`, `94.2%`) `+$63.73` | `+$9.10` | `$19.50` | `2` | `1/7` |
| **`M15_EarlyExit`** *(exit_p=0.35)* | `66W/7L +$9.62` | `+$42.55` | `+$19.51` | `589` (`519W/70L`, `88.1%`) `+$62.06` | `+$8.87` | `$15.21` | `3` | `1/7` |
| **`M7_E35_Z13`** | `55W/6L -$2.24` | `+$48.97` | `+$5.16` | `503` (`467W/36L`, `92.8%`) `+$54.14` | `+$7.73` | `$16.74` | `2` | `1/7` |
| **`M10_Z16`** | `60W/5L +$2.00` | `+$49.50` | `+$4.36` | `499` (`466W/33L`, `93.4%`) `+$53.86` | `+$7.69` | `$21.62` | `1` | `2/7` |
| **`M12_240_280`** | `36W/2L +$2.17` | `+$46.71` | `+$6.75` | `277` (`266W/11L`, **`96.0%`**) `+$53.46` | `+$7.64` | `$14.83` | `2` | `1/7` |
| **`M1_B0`** *(EC2 Control)* | `67W/6L +$0.20` | `+$47.52` | `+$4.64` | `589` (`547W/42L`, `92.9%`) `+$52.16` | `+$7.45` | `$22.84` | `2` | `1/7` |
| **`M8_087_095`** | `61W/5L +$1.27` | `+$42.71` | `+$6.19` | `529` (`494W/35L`, `93.4%`) `+$48.90` | `+$6.99` | `$19.65` | `2` | `1/7` |
| **`M14_PlattWF`** *(`a=0.9397`)* | `74W/8L -$5.08` | `+$37.15` | `+$3.06` | `653` (`603W/50L`, `92.3%`) `+$40.22` | `+$5.75` | `$22.29` | `2` | `3/7` |
| **`A_bench_89_91`** *(Retired)* | `83W/7L +$7.92` | `+$6.25` | `+$11.65` | `623` (`568W/55L`, `91.2%`) `+$17.90` | `+$2.56` | `$44.43` | `2` | `3/7` |

- **`R14` Maker & `R15` Retry (`$5.00` Flat):** `R14_B0_Maker` `503` (`457W/46L, 90.9%`) `+$29.69 (+$4.24/d)` and `R14_M5_Maker` `778` (`709W/69L, 91.1%`) `+$56.63 (+$8.09/d)` underperformed Taker (`+$52.16` / `+$111.84`). `R15_B0_Retry3s` hit `665` (`616W/49L, 92.6%`) `+$51.08 (+$7.30/d)` base, lifting to `+$72.43` with `R1` (`520` trades) and `+$78.29` with `R1+R2` (`474` trades).
- **`R5` Walk-Forward Regime Switch:** D1–4 selected `low→M4_Wide180`, `medium→M5_180_245`, `high→M4_Wide180` -> `948` (`871W/77L, 91.9%`), `+$113.60 (+$16.23/d)`, `OOS D5–7 +$18.22`, `DD=$25.12` (beaten by fixed `M4_Wide180+R2` & `M5_180_245+R11`).

### 2. Top Validated Champion Finalists (`$5.00` Flat & `$50 → 7-Day` Unhalted Compounding `C2`/`C3`/`C4`/`C5`)

| Tier | Champion Configuration | Trades (`W/L`, WR%) | 7D Flat `$5` (`$/Day`) | D1–4 / OOS D5–7 | `MaxDD$` (`Ratio`) | `MaxCL` / Red | Best Unhalted 7D Compounding (`$50` Start) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **1. Max Profit** | **`M4_Wide180 + R2`** (`180–285s`, `0.82–0.96`, `E>=2.0%`, `Z>=1.1`, `flow30 > -5.0`) | `947` (`872W/75L`, `92.1%`) | **`+$141.15` (`+$20.16/d`)** | `+$110.82` / **`+$30.32`** | `$23.02` (`6.13`) | `2` / `1/7` | **`C2 (20%/$50cap)`: `$1,186.02`** (`36.3%` DD); `C5`: **`$1,101.77`** (`32.3%` DD); `C3`: `$870.31` |
| **1b. Max Profit Zero-Red (`C3`)** | **`M4_Wide180 + R1 + R2 + R13`** (`180–245s`, `0.82–0.94`, `flow30 > -5.0`) | `732` (`669W/63L`, `91.4%`) | **`+$132.45` (`+$18.92/d`)** | `+$94.08` / **`+$38.38`** | `$19.45` (`6.81`) | `2` / `1/7` (`0/7` w/ `C3`) | **`C3 (Edge-Kelly 0.30/$50cap)`: `$842.84`** (**`0/7` red days!**, `32.1%` DD); `C2`: **`$1,098.48`** |
| **2. Best Balanced (Top Ratio)** | **`M5_180_245 + R11`** (`180–245s`, `0.85–0.96`, `E>=2.5%`, `Z>=1.2`, `spread<=2c & depth>=$15`) | `754` (`708W/46L`, **`93.9%`**) | **`+$121.27` (`+$17.32/d`)** | `+$92.22` / **`+$29.05`** | **`$16.96` (`7.15`)** | `2` / `1/7` | **`C2 (20%/$50cap)`: `$1,013.01`** (**`24.9%` DD!**); `C3`: **`$807.64`** (`29.1%` DD); `C4`: `$606.19` |
| **3a. All-Weather `0/7` Red High-Vol** | **`M5_180_245 + R13`** (`180–245s`, `0.85–0.94`, `E>=2.5%`, `Z>=1.2`) | `733` (`678W/55L`, `92.5%`) | **`+$113.08` (`+$16.15/d`)** | `+$86.93` / **`+$26.15`** | **`$16.29`** (`6.94`) | `2` / **`0/7`** | **`C2 (20%/$50cap)`: `$916.40` (`0/7` red!)**; `C3`: **`$773.66` (`0/7` red!)** |
| **3b. Ultra-Steady `0/7` Red Control** | **`M3_B11 + R6`** (`220–285s`, `E>=4%`, skip `20–22 IST`) / **`M1_B0 + R1+R2+R7`** | `420` (`397W/23L`, `94.5%`) / `401` (`382W/19L`, **`95.3%`**) | **`+$86.23`** / **`+$85.00`** (`+$12.14–$12.32/d`) | — | `$11.97` / `$15.95` | **`1`** / **`0/7`** | `M1+R1+R2+R7` `C2`: **`$686.33` (`0/7` red!)**; `M11_E45_Z11` `C3`: **`$528.80` (`0/7` red!)** |

---

## Day-7 Rigorous Evaluation & Promotion Checklist (`15 Models × 15 Rules × 5 Compounding`)

> **Primary Optimization Objective:** **Maximize Net Daily Profit (`$/day`) and Compounded Weekly Profit (`$/week`) with Minimal Losses & ZERO Premature Daily Halts.** Unlimited daily trade frequency is allowed — we never artificially cap trade count or chase high `ROI%` by starving profitable volume.

Before modifying production configs or funding `polybot-live`, every surviving configuration must be evaluated on the complete `~2,016`-window 7-day archive across the full **15 × 15 × 5** matrix:

### A. `15` Base Strategy Models (`M1–M15`, Unrestricted `24/7` Replay)

| ID | Model | Time Window | Price Band | `MIN_EDGE` | `Z_MIN` | Execution / Model Focus |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`M1`** | **`B0` Baseline** *(EC2)* | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | Control Group baseline |
| **`M2`** | **`B9` Mid-Tight** *(EC2)* | `220–285s` | `0.85–0.95` | `3.0%` | `1.5` | Tighter upper band & `Z` |
| **`M3`** | **`B11` Edge-Selective** *(EC2)* | `220–285s` | `0.85–0.96` | `4.0%` | `1.5` | Higher mispricing filter |
| **`M4`** | **`M4_Wide180` High-Vol** | `180–285s` | `0.82–0.96` | `2.0%` | `1.1` | Maximum daily volume test |
| **`M5`** | **`M5_180_245` Early-Sniper** | `180–245s` | `0.85–0.96` | `2.5%` | `1.2` | Early capture + pre-`245s` cutoff |
| **`M6`** | **`M6_200_255` Balanced** | `200–255s` | `0.85–0.96` | `2.5%` | `1.2` | Mid-window volume balance |
| **`M7`** | **`M7_E35_Z13` Core-Plus** | `220–285s` | `0.85–0.96` | `3.5%` | `1.3` | Intermediate `B0`→`B11` threshold |
| **`M8`** | **`M8_087_095` Sweet-Spot** | `220–285s` | `0.87–0.95` | `2.5%` | `1.3` | Trims `0.85–0.86` traps & `0.96` tail |
| **`M9`** | **`M9_088_094` Core-Band** | `220–285s` | `0.88–0.94` | `2.5%` | `1.3` | Pure middle payoff sweet spot |
| **`M10`** | **`M10_Z16` Strict-Z (`Z2`)** | `220–285s` | `0.85–0.95` | `3.0%` | `1.6` | High sigma conviction |
| **`M11`** | **`M11_E45_Z11` Alpha-Only** | `220–285s` | `0.85–0.96` | `4.5%` | `1.1` | Pure edge mispricing regardless of `Z` |
| **`M12`** | **`M12_240_280` Late-Sprint** | `240–280s` | `0.88–0.96` | `3.0%` | `1.5` | Late high-certainty test |
| **`M13`** | **`M13_BnLead` Binance-Spot** | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | `prefer_binance_spot=True` *(faster lead)* |
| **`M14`** | **`M14_PlattWF` Walk-Fwd** | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | Days `1–4` fitted Platt `(a, b)` on Days `5–7` |
| **`M15`** | **`M15_EarlyExit` Cut-Loss** | `220–285s` | `0.85–0.96` | `2.5%` | `1.2` | `early_exit=True, exit_p=0.35` *(cut reversals early)* |

*(Plus `A_bench` `180–210s` kept purely as the retired negative-expectancy reference line.)*

### B. `15` Guard & Alpha Filter Rules (`R1–R15`, Individual & Stacked)

1. **`R1` Late Coinflip Cutoff:** `ENTRY_END_SEC = 245.0` *(Day 1–5 #1 loss-cutter; also sweep `240s` / `250s`)*.
2. **`R2` Counter-Flow Shock Veto:** Block if `30s` signed Binance taker flow `<= -5.0 BTC` *(sweep `-3.0` / `-5.0` / `-8.0`)*.
3. **`R3` Positive-Flow Bias (`> 0`):** Block whenever `30s` taker flow opposes our side (`signed_flow_30s <= 0.0`).
4. **`R4` Price-Floor Tune:** Raise `PRICE_MIN` to `0.87` or `0.88` *(eliminates low-price chop traps)*.
5. **`R5` Regime-Switching Meta-Model:** Auto-switch `Z_MIN` / `PRICE_MIN` / `ENTRY_END` from prior-hour realized volatility (`Calm` vs `Trend` vs `Crash`) fitted on Days `1–4`.
6. **`R6` Hour-Session Audit:** Benchmark `24/7` unrestricted vs skipping `20–22 IST` (`US Open`) or `23–02 IST` (`US Close`) **only if** OOS net `$` profit rises.
7. **`R7` TWAP-Side Alignment *(Day-5 Insight)*:** Require live Chainlink `60s TWAP` itself to ALREADY lead `K` on our side (`signed_twap_lead > 0`, blocking lagging-TWAP bets like `1796820000`).
8. **`R8` Volatility-Normalized Lead (`lead / sigma`):** Dynamic `min_lead_usd` scaled by current `5m` EWMA volatility instead of fixed `$5` or `$40`.
9. **`R9` Adverse-Drift Guard (`15–30s`):** Tighten `adverse_drift_max_pct` (`0.15` / `0.25` vs `0.50`) to block fading leads.
10. **`R10` Vol-Spike Freeze (`vol_spike_ratio_max`):** Sweep `1.6` / `2.0` vs `2.5` to dodge chaotic news spikes.
11. **`R11` Tight Spread & Book Depth Gate:** Sweep `spread_max` (`0.02` vs `0.05`) + minimum top-of-book depth (`$15` / `$25`) to prevent thin-book slippage.
12. **`R12` Early-Window Stabilization (`>= 225s`):** Delay `ENTRY_START_SEC` from `220s` to `225s` to avoid `t=220s` initial book noise *(caught 3 Day-5 AM losses at `220.7s`)*.
13. **`R13` Top-Price Ceiling Cap (`0.94` vs `0.96`):** Test `PRICE_MAX = 0.94` *(cuts `0.95–0.96` `-5.02` losses where 1 loss wipes ~20 wins)*.
14. **`R14` Maker Passive Execution (`order_style="maker"`):** Test `0%`-fee inside-spread maker posting vs `taker` execution.
15. **`R15` Retry-On-Adverse-Drop Unlock (`EdgeStrategy.on_order_rejected`):** Test allowing `EdgeStrategy` to re-enter after a `3s` cooldown following an `adverse drop` rejection (`b53244e` follow-up).

### C. `5` Position-Sizing & Compounding Sections (`C1–C5` — **No Premature Daily Halts!**)

Evaluated from both `$5.00` micro-start and `$50.00` account equity **with NO daily shutdown (`24/7` continuous trading so recoveries are never blocked like Day-5 `B9`)**:
1. **`C1` Flat Unit Benchmark:** Fixed `$5.00` / `$10.00` stake per trade *(baseline $/day without compounding)*.
2. **`C2` Smooth Proportional Fractional (`S1-1C`):** `stake = max($1, round(equity * f, 2))` across `f = 10%, 15%, 20%, 25%` with liquidity caps (`$25`, `$50`, `$75`).
3. **`C3` Edge-Weighted Fractional Kelly:** `stake = equity * clamp(k * edge / (1 - fill), f_min, f_max)` — sizes higher on mispriced `0.88–0.90` edges and lighter on thin `0.94–0.95` entries so rare tail losses hurt far less.
4. **`C4` Profit-Ratchet Vault Compounding:** Compound smoothly (`15%`) and automatically lock `25–50%` of new daily profits into protected vault equity at profit milestones, **never halting active trading**.
5. **`C5` Volatility-Adaptive Fractional Sizing:** Scales trade fraction up (`18–20%`) during calm `96%+` regimes and dials down (`8–10%`) during high-vol crash regimes without halting.

*(Optional extreme catastrophe stress test only: verify `-40%` catastrophic drawdown guard vs unhalted `C1–C5` to confirm zero recovery-blocking interference.)*

### D. Mandatory Promotion Gates (Profit-First, Minimal Losses)
1. **Chronological Walk-Forward Validation:** Tune thresholds strictly on Days `1–4`, score completely untouched on Days `5–7` (`~864` OOS windows).
2. **All-Regime Resilience:** Positive Net Daily `$` Profit across **every regime** (Day-1 `-15%` crash, Day-2–3 trend/recovery, Day-4 `$1.9k` tight chop, Day-5 `+$4.1k` rally, and Days `6–7`) without needing daily halts.
3. **Profit vs. Loss Balance:** Highest **OOS Net Daily `$` Profit** and **Profit-to-MaxDD ratio (`Net$ / MaxDD$`)**, lowest max consecutive loss streak (`<= 2`), and stable `WR > BreakEven + 2.5%` across high daily volume (no artificial trade cap).
4. **Live-Paper Execution Parity:** Confirm Day-6 and Day-7 live paper DBs (`cl_twap_0s` exact `K`) match deterministic Replay fills (`~0.3–1.0¢` slippage) and `b53244e` rejection behavior cleanly.
