# 7-Day Empirical Research & Candidate Rules Ledger (`2026-12-05` → `2026-12-12 IST`)

> **Purpose:** Track daily live performance, recorded-window replay findings, disproved hypotheses, and candidate rule refinements across all 7 days of compact data capture (`~2,016` windows). **No candidate rule is promoted to live trading until rigorously validated across the full multi-regime 7-day dataset.**

---

## Operating Protocol (During Days 1–7)

1. **Keep the Live Control Group Pure:**  
   Leave `polybot-paper` (`B0`), `polybot-paper1` (`B9`), and `polybot-paper2` (`B11`) running unmodified at `$50` equity / `$5` flat stake across the full 7 days (intervening only for infrastructure bugs such as Day-1's `.env.paper1` cleanup).
2. **Zero Extra Load on EC2:**  
   Download `.tar.gz` archives locally (`data/raw_24h` / daily syncs) and run multi-core local replays on laptop (`scratch/local_24h_orchestrate.py`), leaving EC2 dedicated to the 5 live processes.
3. **Exact Cost Realism Everywhere:**  
   Every backtest check uses `400ms` latency, `0.005` post-latency adverse-drop rejection, real `TokenOrderBook` depth, and Polymarket's exact `0.07 * p * (1 - p)` 5m taker fee.

---

## Candidate Rules Bank (Hypotheses to Validate on Day 7)

### Active Candidate Rules (Positive on Day 1)

| Rule ID | Parameter / Formula | Structural Rationale | Day 1–2 Evidence (`540`w Replay + Live) | Flat-Market / Multi-Day Status |
| :--- | :--- | :--- | :--- | :--- |
| **`R1` Late Coinflip Cutoff** | `ENTRY_END_SEC = 245.0` *(vs `285.0`)* | Strong trends trigger in `220–245s`. Past `245s`, TWAP variance shrinkage makes `$20–$60` coin-flips near `K` falsely look `+EV` in crash regimes. | **Mixed by regime:** Doubled `B0` ROI on Day 1 (`+2.67% → +6.52%`), **skipped `100%` WR (`36W/0L`) winners** on calm Day 2 Live (`+$6.13` to `+$7.72`). Still **`+$40.32` (`+6.50%`)** 2-day cumulative on `B0`. | Watch Days 3–7 carefully: may only belong as a high-vol conditional rule (`vol`-gated), not static. |
| **`R2` Counter-Flow Shock Veto** | Block if 30s net Binance taker flow against our side `<= -5.0 BTC` | Prevents catching falling knives / sudden exchange dumps (`-11.04`, `-7.55`, `-14.51`, `-6.69 BTC` before losses). | **Standout Cross-Regime Winner:** Boosted **Day-2 Live** on ALL 3 bots (`B0` `+$18.40 / +8.18%`, `B9` `+$20.91 / +8.90%`, `B11` `+$17.38 / +8.91%`). **2-Day `B0` Replay:** `+$44.77 (+6.17%)`; **`B0 + R1 + R2`:** **`106W/1L (99.1% WR) → +$48.59 (+9.08% ROI, $5.03 DD)`**. | **Top candidate rule so far** — worked cleanly in *both* `-15.2%` crash (Day 1) and calm rebound (Day 2). |
| **`R3` Adaptive Lead Floor** | `signed_lead >= $40` *or higher `Z_MIN` (`1.6`)* | `MIN_LEAD_USD=5.0` let `$20–$38` leads enter during crash volatility. Higher `Z_MIN` (`1.6`) adapts to vol without cutting calm volume. | **Fixed `$40` confirmed flat-market overfit:** Went `100%` WR (`0L`) on Day 2 Live & Replay, **but cut Day-2 Live trades 45–69% and halved `$` profit** (`B9` `$20.91 → $8.65`). Meanwhile `Z_MIN=1.6` (`Z1`) boosted `B0` Day-2 Replay (`+$23.48 → +$26.28`, `91` trades) with near-zero volume loss. | Replace fixed `$40` idea with volatility-scaled `Z_MIN` (`1.5–1.6`) testing over Days 3–7. |
| **`R4` Price-Band Tuning** | Raise `PRICE_MIN` to `0.87–0.88` *(vs `0.85`)* | Cut `[0.85, 0.88)` cheap traps (`14W/4L` Day 1 Live `B11`). | **Downgraded / Likely Rejected:** On Day 2 Live, `[0.85, 0.88)` was the **most profitable band** (`B0` `20W/0L +$15.78`, `B11` `18W/0L +$14.03`) while `0.88+` cratered Day-2 Live (`B0` `+0.73%`, `B11` `-3.73%`) and lowered 2-day total `$` across all 3 Replay bots. | Keep `0.85` floor unless Days 3–7 show chronic `[0.85, 0.88)` bleed. |
| **`R5` Regime-Switching Meta-Model** | High-confidence regime classifier (`Calm/Normal`, `Crash/High-Vol`, `Trendy`) → **Default Baseline Fallback** | Day 1 (`-15.2%` crash) favored `B0` + `220–245s`, while Day 2 (calm recovery) favored `B9`/`B11` + full `220–285s` + `0.85–0.88`. Only switch out of Default (`B9`/`B0` + `R2`) when multi-window vol/range/flow signals clear strict high-confidence thresholds. | **Proposed on Day 2:** Day-2 hardcoded `vol_regime=="high"` (`>=0.0003`) never fired, proving regime thresholds need empirical 7-day calibration across multiple cycles before coding. | **Day-7 Bake-Off Gate:** Compare 3-regime Meta-Model (`Calm`/`Crash`/`Trendy` → `Default`) directly against simpler single adaptive baseline (`B9`/`B0` + `R2` + `Z_MIN~1.6`) on untouched Days `5–7`; ship only if it clearly outperforms without transition whipsaw. |

### Disproved & Rejected Rules (Do Not Re-Apply)

| Rule ID | Rejected Idea | Why It Failed Empirically |
| :--- | :--- | :--- |
| **`R0` (Rejected)** | Block negative 30s Chainlink drift (`signed_drift_30s < -$20`) | `8/10` Day-1 losses actually had **positive** 30s run-ups (`median +$35.09` vs Wins `+$15.69`) and then mean-reverted. Blocking `< -$20` **cut** `B0` Replay ROI from `+2.67% → +1.06%` (`56W/5L`). |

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

### Day 3–Day 7 Log Placeholders
- **Day 3 (`2026-12-07`):** *Pending — check `B0` / `B9` / `B11` cumulative & test `R2` (`-5.0 BTC`) + `Z_MIN=1.6` consistency.*
- **Day 4 (`2026-12-08`):** *Pending.*
- **Day 5 (`2026-12-09`):** *Pending.*
- **Day 6 (`2026-12-10`):** *Pending.*
- **Day 7 Final Validation (`2026-12-11` → `2026-12-12`):** *Pending.*

---

## Day-7 Rigorous Evaluation & Promotion Checklist

Before modifying production configs or funding `polybot-live`, every candidate rule (`R1`, `R2`, `R3` vol-scaled vs fixed, `R4`, and `R5` dynamic regime-switching meta-model vs single adaptive baseline) must pass all 4 checks on the full `~2,016`-window archive:

1. **Chronological Walk-Forward Split:** Tune only on Days `1–4`, score strictly untouched on Days `5–7`.
2. **Regime Stratification:** Positive exact-fee ROI in **both** calm/flat quartiles AND high-volatility crash/rally quartiles (reject any rule that relies only on Day-1 crash losses or starves calm-day trade volume).
3. **Minimum Statistical Sample:** `>= 250` OOS trades over the week (`>= 35/day`) with exact-fee ROI `>= +3.0%` and lower MaxDD than `B0`/`B9`/`B11` baselines.
4. **Live-Paper Alignment:** Confirm live paper execution (`B0`/`B9`/`B11` DBs) matches deterministic replay slippage (`~0.8–1.1¢`) without hidden feed degradation.
