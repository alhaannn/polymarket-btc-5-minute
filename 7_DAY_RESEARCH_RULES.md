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

| Rule ID | Parameter / Formula | Structural Rationale | Day-1 Evidence (`257`w Replay + Live) | Flat-Market Overfit Watch |
| :--- | :--- | :--- | :--- | :--- |
| **`R1` Late Coinflip Cutoff** | `ENTRY_END_SEC = 245.0` *(vs `285.0`)* | Strong trends trigger in `220–245s`. Past `245s`, TWAP variance shrinkage makes `$20–$60` coin-flips near `K` falsely look `+EV`. | `B0` Replay: `+2.67% → +6.52%` ROI (`55W/2L`, DD `$9.45 → $6.04`). Live `[220,240s)` `+4.44%` vs `[240,285s)` `-11.42%`. | Verify on calm days whether `245s` vs `255s`/`260s` trims too much healthy volume. |
| **`R2` Counter-Flow Shock Veto** | Block if 30s net Binance taker flow against our side `<= -5.0 BTC` | Prevents catching falling knives / sudden exchange dumps (`-11.04`, `-7.55`, `-5.86`, `-31.17 BTC` before losses). | Sleeps during quiet flat markets (`±1–2 BTC`), stops heavy selloffs cleanly. Test `-3`, `-5`, `-8 BTC` & USD-scaled thresholds on Day 7. | Low overfit risk (only fires on sharp flow shocks). Confirm threshold across calm regimes. |
| **`R3` Adaptive Lead Floor** | `signed_lead >= $40` *or volatility-scaled `Z_MIN` / `k * sigma`* | `MIN_LEAD_USD=5.0` let `$20–$38` leads enter during a `-15%` crash (`1796456400` `$20.3`, `1796455200` `$32.0`, `1796457900` `$37.4`). | `R1 + R2 + lead >= $40` lifted ALL 3 variants to **`97.4%–98.1%` WR** & **`+7.42%–+7.75%` ROI** in both Live & Replay. | **High risk if fixed `$40`:** calm markets have `$35–$50` candles where `$25–$35` (`1.5–2.0σ`) wins. Prefer vol-scaled / `Z_MIN` test on Day 7! |
| **`R4` Price-Band Tuning** | Floor `0.87` or `0.88` *(vs `0.85`)*; **do not** raise to `0.89+` | `[0.85, 0.88)` lost on every bot Live (`-$5.06` `B0`, `-$9.57` `B11`). Raising to `0.89+` hurt Replay (`+0.36%–+1.22%` ROI) by forcing `92.4%` BE. | Replay sweet spot across `B0`/`B9`/`B11` was `[0.88, 0.91)` (`+5.3%–+6.7%` ROI). Compare `0.85` vs `0.87` vs `0.88` over 7 days. | Must test across flat/mixed days before raising `PRICE_MIN` above `0.85`. |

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

### Day 2–Day 7 Log Placeholders
- **Day 2 (`2026-12-06`):** *Pending — check `B0` / unhalted `B9` / `B11` equity + calm/volatile breakdown.*
- **Day 3 (`2026-12-07`):** *Pending.*
- **Day 4 (`2026-12-08`):** *Pending.*
- **Day 5 (`2026-12-09`):** *Pending.*
- **Day 6 (`2026-12-10`):** *Pending.*
- **Day 7 Final Validation (`2026-12-11` → `2026-12-12`):** *Pending.*

---

## Day-7 Rigorous Evaluation & Promotion Checklist

Before modifying production configs or funding `polybot-live`, every candidate rule (`R1`, `R2`, `R3` vol-scaled vs fixed, `R4`) must pass all 4 checks on the full `~2,016`-window archive:

1. **Chronological Walk-Forward Split:** Tune only on Days `1–4`, score strictly untouched on Days `5–7`.
2. **Regime Stratification:** Positive exact-fee ROI in **both** calm/flat quartiles AND high-volatility crash/rally quartiles (reject any rule that relies only on Day-1 crash losses or starves calm-day trade volume).
3. **Minimum Statistical Sample:** `>= 250` OOS trades over the week (`>= 35/day`) with exact-fee ROI `>= +3.0%` and lower MaxDD than `B0`/`B9`/`B11` baselines.
4. **Live-Paper Alignment:** Confirm live paper execution (`B0`/`B9`/`B11` DBs) matches deterministic replay slippage (`~0.8–1.1¢`) without hidden feed degradation.
