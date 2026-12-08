# 7-Day Empirical Research & Candidate Rules Ledger (`2026-12-05` → `2026-12-12 IST`)

> **Purpose:** Track daily live performance, recorded-window replay findings, disproved hypotheses, and candidate rule refinements across all 7 days of compact data capture (`~2,016` windows). **No candidate rule is promoted to live trading until rigorously validated across the full multi-regime 7-day dataset.**

---

## Operating Protocol (During Days 1–7)

1. **Keep the Live Control Group Pure:**  
   Leave `polybot-paper` (`B0`), `polybot-paper1` (`B9`), and `polybot-paper2` (`B11`) running unmodified at `$50` equity / `$5` flat stake across the full 7 days (intervening only for infrastructure bugs such as Day-1's `.env.paper1` cleanup).
2. **Zero Extra Load on EC2 + Nightly S3 Cloud Backup (`00:00 IST`):**  
   `scripts/s3_nightly_sync.py` runs on EC2 via cron (`30 18 * * *` UTC = `00:00 IST`) via IAM role `EC2-Polymarket-S3-Sync` -> `s3://alphora-polymarket-btc-archive` (`eu-west-1`) with bit-for-bit `tar` + `ContentMD5`/`ETag` verification, crash-safe SQLite DB backups (`PRAGMA integrity_check`), and Telegram daily/failure digests (`.env.s3`). Local EC2 pruning (`--enable-prune --prune-hours 48`) stays **OFF until Day 7 completes**; heavy multi-core replays run locally on laptop (`data/raw_24h/` or synced from S3).
3. **Exact Cost Realism Everywhere:**  
   Every backtest check uses `400ms` latency, `0.005` post-latency adverse-drop rejection, real `TokenOrderBook` depth, and Polymarket's exact `0.07 * p * (1 - p)` 5m taker fee.

---

## Candidate Rules Bank (Hypotheses to Validate on Day 7)

### Active Candidate Rules (Positive on Day 1)

| Rule ID | Parameter / Formula | Structural Rationale | Day 1–3 Evidence (`830`w Replay + Live) | Flat-Market / Multi-Day Status |
| :--- | :--- | :--- | :--- | :--- |
| **`R1` Late Coinflip Cutoff** | `ENTRY_END_SEC = 245.0` *(vs `285.0`)* | Strong trends trigger in `220–245s`. Past `245s`, TWAP variance shrinkage makes `$6–$24` coin-flips near `K` falsely look `+EV`. | **Rebounded Huge on Day 3:** Live Day-3 `245–285s` bled again across ALL 3 bots (`-$8.26`, `-$8.18`, `-$2.84`), bringing 3-day live `245–285s` to `-$28.00` vs `+$108.15` inside `220–245s`. **3-Day `B0 + R1` Replay:** `196W/9L (95.6%) → +$52.63 (+5.13% ROI, $8.42 DD)`. | **Promoted to Tier-1 Candidate on `B0`** (neutral/mixed on `B9`/`B11`). |
| **`R2` Counter-Flow Shock Veto** | Block if 30s net Binance taker flow against our side `<= -5.0 BTC` | Prevents catching falling knives / sudden exchange dumps (`-11.04`, `-7.55`, `-14.51`, `-6.69 BTC` before losses). | **3-Day `B0 + R2` Replay:** `+$42.34 → +$53.78 (+4.68% ROI)`. **`B0 + R1 + R2`:** **`172W/6L (96.6% WR) → +$56.31 (+6.33% ROI, $8.42 DD)`** vs `$42.34 (+3.20%, $15.18 DD)`! *(On Day 3 alone, fewer flow shocks occurred, so `R2` trimmed some benign trades while keeping `B0+R1+R2` Live at `98.1% WR / +$20.22`.)* | **Top Cross-Regime Combo (`B0 + R1 + R2`)** — #1 in total `$`, ROI, WR, and lowest DD over 830 windows. |
| **`R4` Price-Band Tuning** | Raise `PRICE_MIN` to `0.87–0.88` *(vs `0.85`)* | Cut `[0.85, 0.88)` traps (`14W/4L` Day 1 Live `B11`, `16W/3L` Day 3 `B9`). | **3-Day Replay (`B0`):** `+$43.42 (+4.55%, $9.99 DD)` — slightly higher WR (`96.9%`) but lower `$` on `B9`/`B11` and hurt Live Day 2 (`0.85–0.88` earned `+$15.78` `B0`). On `B11` Live 3-day, `[0.91, 0.97)` is **`68W / 0L (100% WR, +$23.26)`**. | Secondary check on Day 7 (`0.85` vs `0.87` inside `R1+R2`). |
| **`R5` Regime-Switching Meta-Model** | High-confidence regime classifier (`Calm/Normal`, `Crash/High-Vol`, `Trendy`) → **Default Baseline Fallback** | Day 1 favored `B0 + R1+R2`, Day 2 favored full `B9/B11 + R2`, Day 3 (`$3k` range) favored `B11` live (`+4.76%`) & `B0 + R1` replay (`+3.04%`). | **Open for Day-7 Bake-Off:** Notice static **`B0 + R1 + R2`** (`+$56.31, +6.33% ROI, $8.42 DD`) currently outperforms `B9`/`B11` across all 3 days combined — `R5` must beat static `B0+R1+R2` OOS on Days `5–7` to justify complexity. | Keep collecting regime features through Day 7 before coding. |
| **`R6` NYSE Cash-Open Check (`20–22 IST`)** | Skip `20:00–22:00 IST` (`14:30–16:30 UTC` NYSE open) vs `24/7` *(keep `12–18 IST` London open!)* | Live `12 PM–12 AM` bled due to `t>245s` (`6/11` `B0` PM losses = `-$20.26`), `flow30` dumps, and `18–24 IST` volatility (`$318` 5m range, half top-book depth `$234`, `10%–11.1%` late flips). | **Days 1–3 Forensics:** Under `B0 + R1 + R2`, **`12–18 IST` London is #1 (`55W/1L, 98.2%, +$21.81`)** and PM (`+$30.62`) beats AM (`+$25.68`). `20–22 IST` lost `-$3.52` (`20–21`) and `-$1.38` (`21–22`); skipping `20–22 IST` lifted 3-day `B0+R1+R2` to `165 (161W/4L, 97.6% WR)` (`+$45.67` net on `1C`, `+$27.76` on `1B`), while turning off all `12–24 IST` cut compounding profit `~78–81%`. | Test `20–22 IST` & `18–24 IST` OOS on Days `4–7` (guard against overfitting 2 Day-3 losses). |

### Capital Sizing & Compounding Candidates (`$5` Micro-Bankroll, No Martingale)

| Model ID | Formula (`$5.00` Start) | Day 1–3 (`178` Trades, `B0+R1+R2`) | Risk & Liquidity Profile | Day-7 Check |
| :--- | :--- | :--- | :--- | :--- |
| **`S1-1C` Smooth Compounding (Primary)** | `stake = max($1, round(bal * f, 2))` (`f = 15%` or `20%`, optional cap `$10–$25`) | **20% Uncapped:** `$5 → $39.61` (`+$11.54/d`, DD `$16.97 / 31.9%`, MaxStk `$10.63`). **20% Cap `$10`:** `$40.15` (`30.9%` DD). **15% Smooth:** `$25.52` (`+$6.84/d`, **DD `$7.66 / 24.3%`**). | No step-cliff drag; CLOB ask depth (`<=1.5%` slip) has median `$887` (`98%` of trades `>= $20`), easily clearing `$1–$15` stakes. Reject Martingale (`20% + 4x` risks `-84%` to `-100%` wipeout on any 2-loss streak). | Compare `15%` vs `20%` smooth + `$10`/`$15`/`$25` caps across full 7-day sequence & multi-loss streaks. |
| **`S1-1B` `$5`-Step Tiers (Comparison)** | `stake = max($1, floor(bal / 5))` (`$5→$1, $10→$2, $15→$3...`) | **`$5 → $25.72`** (`+$6.91/d`, DD `$9.43 / 28.4%`, MaxStk `$6.00`). | Same profit as `1C 15%` (`$25.72` vs `$25.52`) with higher drawdown (`28.4%` vs `24.3%`) due to step jumps at `$5` multiples. | Benchmark alongside `S1-1C` on Day 7. |
| **`S2` Black-Swan Max-Loss Circuit Breaker** | **3-Guard Shield for `B0+R1+R2+1C+R6`:** (1) Halt day after **`-25%` (`15%` stake)** or **`-30%` (`20%` stake)** drop from **Day-Start Equity**; (2) Halt day on **`2` consecutive losses**; (3) Halt day at **`4` total losses in one IST day** | **Zero False Trips on Days 1–3 (`B0+R1+R2+R6`):** `1C 20%` grew `+92.9%` (D1), `+209.9%` (D2), `+69.4%` (D3) with `MaxDropFromStart` of **`0.0%, 0.0%, 8.6%`**, `MaxConsecL = 1`, and daily losses `1, 0, 3`. (`1C 15%`: `MaxDropFromStart` `0.0%, 0.0%, 5.0%`.) | **1–2 Day Recovery Guarantee:** Stopping at `-25%` (`0.75x` left) requires `+33.3%` to recover; `-30%` (`0.70x`) requires `+42.9%`; `2` consecutive losses (`0.64x` at `20%` / `0.7225x` at `15%`) requires `+56.3%` / `+38.4%`. At normal `+51%–+93%/day` growth, any capped Black-Swan day recovers in **`1–2` normal days** instead of spiraling `-73.8%` (`6` losses). | Stress-test on full 7-day sequence & injected `3–5` loss Black-Swan bursts on Day 7. |

### Disproved & Rejected Rules (Do Not Re-Apply)

| Rule ID | Rejected Idea | Why It Failed Empirically |
| :--- | :--- | :--- |
| **`R0` (Rejected)** | Block negative 30s Chainlink drift (`signed_drift_30s < -$20`) | `8/10` Day-1 losses actually had **positive** 30s run-ups (`median +$35.09` vs Wins `+$15.69`) and then mean-reverted. Blocking `< -$20` **cut** `B0` Replay ROI from `+2.67% → +1.06%` (`56W/5L`). |
| **`R3` Fixed `$40` / `Z=1.6` (Rejected)** | Fixed `MIN_LEAD_USD=40.0` (`L1/L2`) or higher `Z_MIN=1.6` (`Z1/Z2`) | Tested across **Days 2 + 3 (`573`w):** Fixed `$40` slashed `B0` PnL **`+$32.21 → +$18.30`** and `B9` **`+$23.21 → +$12.34`** (losing `-$1.97` on Day 3). Raising `Z_MIN` to `1.6` also degraded both `B0` (`+$32.21 → +$25.36`, `-$0.92` Day 3) and `B9` (`+$23.21 → +$20.62`, `-$4.36` Day 3). Keep `Z_MIN=1.2` (`B0`) / `1.5` (`B9`/`B11`). |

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

### Day 4–Day 7 Log Placeholders
- **Day 4 (`2026-12-08 IST` — In Progress at `20:52 IST`, Pre-Midnight S3 Verified):**
  - **Infrastructure Milestone (`80cfcc3`):** Backfilled & verified **`1,065` `.tar.gz` windows (`2.833 GB`)** across Days 1–4 + `4/4` SQLite DBs into `s3://alphora-polymarket-btc-archive` (`0` failed, `0` corrupt), activated `00:00 IST` Telegram + S3 cron (`.env.s3`, local prune held through Day 7), and deployed the `/recorder/` S3 Cloud Backup & Multi-Day Archive Ledger UI.
  - **Mid-Day Live `B0` Spot Check (`63` settled trades `00:00 → 20:52 IST`):** Live `B0 Base` `59W/4L (93.7%) -> +$6.51 (+2.07% ROI, $9.22 DD)`. Re-filtering live `B0` entries: `B0+R1` `43W/2L (95.6%) -> +$7.81 (+3.47%, $5.03 DD)`; `B0+R1+R2` `41W/2L (95.3%) -> +$7.37`; `B0+R1+R2+R6` `40W/2L (95.2%) -> +$7.18`. Continuing Day-3 `S1-1C` compounding through Day 4: `20%` `$50.67 -> $63.98 (+26.3%, DropFromStart 19.6%)`; `15%` `$30.37 -> $36.57 (+20.4%, DropFromStart 14.7%)` — `S2` circuit breakers untripped. *(Full 24h Day-4 replay pending post-`00:00 IST` close.)*
- **Day 5 (`2026-12-09`):** *Pending.*
- **Day 6 (`2026-12-10`):** *Pending.*
- **Day 7 Final Validation (`2026-12-11` → `2026-12-12`):** *Pending.*

---

## Day-7 Rigorous Evaluation & Promotion Checklist

Before modifying production configs or funding `polybot-live`, every surviving candidate (`R1`, `R2`, `R4`, `R5` regime-switching, `R6` `20–22 IST` NYSE-open filter, `S1-1C` `15%`/`20%` smooth compounding vs `S1-1B`, and `S2` Black-Swan circuit breakers) must pass all 4 checks on the full `~2,016`-window archive:

1. **Chronological Walk-Forward Split:** Tune only on Days `1–4`, score strictly untouched on Days `5–7`.
2. **Regime Stratification:** Positive exact-fee ROI in **both** calm/flat quartiles AND high-volatility crash/rally quartiles (reject any rule that relies only on Day-1 crash losses or starves calm-day trade volume).
3. **Minimum Statistical Sample:** `>= 250` OOS trades over the week (`>= 35/day`) with exact-fee ROI `>= +3.0%` and lower MaxDD than `B0`/`B9`/`B11` baselines.
4. **Live-Paper Alignment:** Confirm live paper execution (`B0`/`B9`/`B11` DBs) matches deterministic replay slippage (`~0.8–1.1¢`) without hidden feed degradation.
