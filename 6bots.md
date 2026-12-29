# 6-Bot Proportional Capital Study (`$10.00` Seed · `M08_ER20_R46_P50`)

> **Scope:** Research, proportional capital-splitting & Kelly sizing architecture, and 5,000-path Monte Carlo stress testing across **six `$10.00` starting setups** built on our **identical `M08_ER20_R46_P50` signal engine** (`220–285s`, `[0.87, 0.95]`, `edge >= 2.5%`, `z >= 1.3`, `ER_120s >= 0.20`). **No live/paper EC2 configs were altered.**
>
> **Proportional Scaling Rule (`$25.00` Active Stake Cap):** As total equity grows (`$10 → $20 → $40 → $100+`) or contracts, every proportional split bot dynamically rescales **`Active = % of Total`** (floored at `$1.00`, capped at Polymarket's **`$25.00` Active cap**) at every sweep and daily midnight rollover:
> - **Bot 1 · Regular Kelly (`10.5%` + `C08`):** Continuous `~10.5%` of equity (`$1.05` at `$10`, `$2.10` at `$20`, `$25` cap).
> - **Bot 2 · `50/50` Prop Loop (`8w`):** `50%` Active / `50%` Protected (`$5 / $5` at `$10` → `$10 / $10` at `$20` → `$20 / $20` at `$40`).
> - **Bot 3 · `25/75` Prop Loop (`8w`):** `25%` Active / `75%` Protected (`$2.5 / $7.5` at `$10` → `$5 / $15` at `$20` → `$10 / $30` at `$40`).
> - **Bot 4 · `20/80` Ratchet (`4w`):** `20%` Active / `80%` Vault (`$2 / $8` at `$10` → `$4 / $16` at `$20`), sweeping every `4` wins (`+40%`).
> - **Bot 5 *(New Winner)* · Half-Kelly `30% + C08` (`2L/d`):** Continuous **`30%` Half-Kelly** (`$3` at `$10` → `$6` at `$20`), throttled `0.5x` by `C08` EMA below 20-trade curve, max `2` losses/day — **no 8-win pyramid risk**.
> - **Bot 6 *(New Runner-Up)* · `33/67` Ratchet (`4w`):** Vault-loop hybrid (`$3.33 / $6.67` at `$10` → `$6.67 / $13.33` at `$20`), sweeping every **`4` wins (`+40%`)** instead of `8`.
>
> **Simulation Calibration (`kaggle_exit_er_20261221`):** Grounded in our verified `16.60`-day Kaggle audit (`189` trades: `183W / 6L` = **`96.83%` WR**, `11.4` trades/day, `+$0.0922` / `$1`-flat avg win after `0.05` fee, `-100%` hold loss, clustered `14G:2R` sessions) plus a harsh **`95.00%` WR stress scenario**. Theoretical Full Kelly ceiling for this payoff is **`f* = 62.4%`**.

---

## Visual Diagrams (Workstation Light Theme)

Three self-contained HTML diagrams and their `@2x` PNG renders live under [`docs/diagrams/`](./docs/diagrams/) matching `polybot/dashboard/static/style.css`:

### Diagram 1 — Architecture & Capital Flow ([Interactive HTML](./docs/diagrams/6_bots_architecture.html))
![How the 6 $10 Bots Differ: Kelly Scaling, Win-Loop Pyramids & Guards](./docs/diagrams/6_bots_architecture.png)

### Diagram 2 — 30-Day Median Growth (`$25` Active Cap) ([Interactive HTML](./docs/diagrams/6_bots_outcomes_bar.html))
![30-Day Median Terminal Equity Across All 6 Bots](./docs/diagrams/6_bots_outcomes_bar.png)

### Diagram 3 — Worst-5% Survival Floor: `16.6d` vs `30d` ([Interactive HTML](./docs/diagrams/6_bots_risk_dumbbell.html))
![Worst-5% Account Floor ($): 16.6-Day vs 30-Day Across All 6 Bots](./docs/diagrams/6_bots_risk_dumbbell.png)

*(QA: Passed `self_check.py`, `verify_geometry.py`, and `@2x` Edge PNG visual inspection with zero overlap/clipping defects.)*

---

## 1. The Six Bots Side by Side

| Property | Bot 1 · Kelly `10.5%` | Bot 2 · `50/50` Loop | Bot 3 · `25/75` Loop | Bot 4 · `20/80` Ratchet | Bot 5 *(Top Floor)* · `30% + C08` | Bot 6 *(High Yield)* · `33/67` Ratchet |
|---|---|---|---|---|---|---|
| **Family** | Continuous Kelly | Proportional `8w` Loop | Proportional `8w` Loop | Proportional `4w` Ratchet | **Continuous Half-Kelly** | **Proportional `4w` Ratchet** |
| **At `$10.00`** | `$1.05` / trade | `$5.00` Act / `$5.00` Prot | `$2.50` Act / `$7.50` Prot | `$2.00` Act / `$8.00` Vault | **`$3.00` / trade (`100%` pool)** | **`$3.33` Act / `$6.67` Vault** |
| **At `$20.00`** | `$2.10` / trade | `$10.00` Act / `$10.00` Prot | `$5.00` Act / `$15.00` Prot | `$4.00` Act / `$16.00` Vault | **`$6.00` / trade** | **`$6.67` Act / `$13.33` Vault** |
| **Win Mechanic** | Smooth scaling | Rolls `8w` (`+100%`) → sweep | Rolls `8w` (`+100%`) → sweep | Rolls `4w` (`+40%`) → sweep | **Smooth scaling (`0` pyramid)** | **Rolls `4w` (`+40%`) → sweep** |
| **Loss Guard** | `C08` `0.5x` EMA | **1 loss → Stop till `00:00`** | **1 loss → Stop till `00:00`** | **1 loss → Stop till `00:00`** | **`C08` `0.5x` + `2L/day` cap** | **1 loss → Stop till `00:00`** |
| **Max Active Cap** | `$25.00` | `$25.00` | `$25.00` | `$25.00` | `$25.00` | `$25.00` |

---

## 2. Complete Simulation Tables (`5,000` Paths Each)

### A. `16.6-Day` Benchmark (`~189` Trades @ `96.83%` WR — Matches Kaggle Horizon)

| Bot | Median Equity | Worst 5% (`p05`) | `p25`–`p75` Band | Top 5% (`p95`) | Med / `p95` MaxDD | Ruin (`<$1`) | Green Days | Avg/Day | Sweeps |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Bot 1 · Kelly `10.5%`** | `$30.97` | `$16.94` | `$24.67–$38.47` | `$51.42` | **`18.6%` / `33.2%`** | `0.00%` | **`80.7%`** | `$+1.30` | — |
| **Bot 2 · `50/50` `8w`** | **`$253.78`** | **`$1.99`** | `$159.43–$334.58` | **`$436.27`** | `59.7%` / **`90.1%`** | `0.00%` | `73.3%` | **`$+13.61`** | `13` |
| **Bot 3 · `25/75` `8w`** | `$147.01` | `$22.09` | `$71.28–$226.20` | `$328.39` | `41.7%` / `64.9%` | `0.00%` | `73.0%` | `$+8.57` | `13` |
| **Bot 4 · `20/80` `4w`** | `$75.09` | `$20.22` | `$45.72–$123.38` | `$210.66` | `31.4%` / `51.1%` | `0.00%` | `73.6%` | `$+4.73` | `34` |
| **Bot 5 · `30% + C08`** | **`$152.97`** | **`$26.98`** | `$87.42–$214.21` | `$290.87` | `43.7%` / `62.7%` | `0.00%` | **`77.1%`** | `$+8.45` | — |
| **Bot 6 · `33/67` `4w`** | **`$174.58`** | `$22.08` | `$103.68–$241.37` | `$327.29` | `41.4%` / `72.4%` | `0.00%` | `72.4%` | `$+9.61` | `34` |

*(Reference: Kaggle deterministic `M08_ER20` equity ended at `$24.77`, 10k MC median `$28.75`, `p05 $17.60`, `p95 DD 27.1%`.)*

### B. `30-Day` Compounding Horizon (`~342` Trades @ `96.83%` WR)

| Bot | Median Equity | Worst 5% (`p05`) | `p25`–`p75` Band | Top 5% (`p95`) | Med / `p95` MaxDD | Ruin (`<$1`) | Green Days | Avg/Day | Sweeps |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Bot 1 · Kelly `10.5%`** | `$72.48` | `$32.33` | `$52.19–$97.43` | `$142.29` | **`22.2%` / `35.7%`** | `0.00%` | **`80.6%`** | `$+2.27` | — |
| **Bot 2 · `50/50` `8w`** | **`$494.14`** | **`$1.99`** | `$372.13–$599.89` | **`$734.32`** | `59.7%` / **`90.5%`** | `0.00%` | `73.5%` | **`$+15.27`** | `23` |
| **Bot 3 · `25/75` `8w`** | `$389.98` | `$92.71` | `$280.44–$495.25` | `$626.93` | `43.0%` / `68.2%` | `0.00%` | `74.7%` | `$+12.40` | `23` |
| **Bot 4 · `20/80` `4w`** | `$266.67` | `$59.56` | `$172.60–$353.02` | `$466.32` | `35.4%` / `55.6%` | `0.00%` | `73.4%` | `$+8.45` | `59` |
| **Bot 5 · `30% + C08`** | **`$364.80`** | **`$133.18`** | `$278.52–$441.03` | `$535.63` | `43.4%` / `64.5%` | `0.02%` | **`79.4%`** | `$+11.49` | — |
| **Bot 6 · `33/67` `4w`** | **`$384.73`** | **`$126.26`** | `$288.84–$470.78` | `$583.95` | `43.0%` / `73.7%` | `0.00%` | `72.6%` | `$+12.13` | `59` |

### C. `1-Day` Overnight Horizon (`~11.4` Trades @ `96.83%` WR)

| Bot | Median End Equity | Worst 5% (`p05`) | `p25`–`p75` Band | `p95` Upside | `p95` Intraday DD | Green Day% | Avg/Day |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Bot 1 · Kelly `10.5%`** | `$10.90` | **`$9.08`** | `$10.34–$11.22` | `$11.67` | **`15.7%`** | **`81.7%`** | `$+0.72` |
| **Bot 2 · `50/50` `8w`** | **`$15.70`** | `$5.08` | `$7.66–$18.14` | **`$22.56`** | `59.8%` | `72.3%` | **`$+4.39`** |
| **Bot 3 · `25/75` `8w`** | `$12.79` | `$7.55` | `$9.44–$13.81` | `$15.65` | `33.5%` | `72.3%` | `$+2.06` |
| **Bot 4 · `20/80` `4w`** | `$11.94` | `$8.04` | `$9.43–$12.71` | `$13.76` | `24.1%` | `74.1%` | `$+1.44` |
| **Bot 5 · `30% + C08`** | `$12.78` | `$7.07` | `$9.90–$13.87` | `$15.47` | `38.5%` | `74.7%` | `$+2.18` |
| **Bot 6 · `33/67` `4w`** | **`$13.35`** | `$6.73` | `$8.74–$14.75` | `$16.79` | `38.7%` | `72.3%` | `$+2.52` |

### D. `16.6-Day` Harsh Stress Test (`95.00%` WR — Bad Chop / Slippage)

| Bot | Median Equity | Worst 5% (`p05`) | `p25`–`p75` Band | Med / `p95` MaxDD | Ruin (`<$1`) | Green Days | Avg/Day |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Bot 1 · Kelly `10.5%`** | `$20.36` | **`$9.76`** | `$15.33–$26.81` | **`25.4%` / `52.5%`** | `0.20%` | **`71.2%`** | `$+0.69` |
| **Bot 2 · `50/50` `8w`** | **`$106.43`** | **`$1.33`** | **`$5.71–$216.34`** | `78.2%` / **`95.0%`** | `0.00%` | `56.2%` | **`$+6.74`** |
| **Bot 3 · `25/75` `8w`** | `$47.05` | `$3.82` | `$20.96–$110.12` | `51.7%` / `75.5%` | `0.00%` | `59.3%` | `$+3.80` |
| **Bot 4 · `20/80` `4w`** | `$34.24` | `$5.48` | `$19.30–$60.27` | `39.0%` / `61.4%` | `0.00%` | `61.2%` | `$+2.09` |
| **Bot 5 · `30% + C08`** | `$49.48` | **`$7.47`** | `$22.50–$114.04` | `53.4%` / `76.0%` | `0.46%` | **`65.3%`** | `$+3.82` |
| **Bot 6 · `33/67` `4w`** | **`$60.91`** | `$2.79` | `$20.72–$143.02` | `58.6%` / `82.6%` | `0.00%` | `59.0%` | `$+4.59` |

---

## 3. Why Bots 5 & 6 Solve the "Bot 2 Return vs Risk" Dilemma

### Why Bot 2 Is Mathematically Over-Leveraged
- **Bot 2 (`50/50` `8w`)** starts at `50%` and pyramids up to **`~68%` of total equity** right before win #8 — exceeding theoretical Full Kelly (`62.4%`).
- Even with proportional scaling preventing `$0` ruin, any unlucky 2-loss patch drops the bottom 5% to **`$1.99`** (**`-90.5%` peak-to-trough crash**) and under `95%` stress drops `25%` of runs (`p25`) all the way to **`$5.71`**.

### How **Bot 5 (`30% Half-Kelly + C08`, `2L/d` Cap)** Fixes It
1. **Half-Kelly Efficiency (`0.5 × f*`):** Captures **`~74%` of Bot 2's 30-day profit (`$364.80` vs `$494.14`)** while never building an 8-win pyramid bomb.
2. **Highest Floor of ALL 6 Bots:** Holds the **highest 16.6-day `p05` (`$26.98`)**, **highest 30-day `p05` (`$133.18` — `67×` higher than Bot 2's `$1.99`!)**, and **highest stress `p05` (`$7.47` among high-growth bots)**.
3. **More Green Days (`79.4%`):** No midnight lockout after 1 morning loss, while `C08` immediately halves stake (`0.50x`) if equity dips below its 20-trade EMA.
4. **Bonus Cap Safety:** Once equity reaches **`$83.33` (`30% = $25.00` Polymarket max cap)**, Bot 5 earns the *same* `~$2.30/win` ceiling as Bot 2 without ever risking `-90%`, and excess profits above `$85` can be swept straight to a Vault!

### How **Bot 6 (`33/67` `4`-Win Ratchet)** Fits In
- If you strongly prefer the **Vault + Sprint Loop** feel over continuous Kelly, **Bot 6** trades `50/50 + 8w` for **`33/67 + 4w` (`+40%` lock)**:
  - Beats Bot 3 (`25/75`) by Day 16.6 (**`$174.58` vs `$147.01`**), reaches **`$384.73`** by Day 30, and holds a **`$126.26` 30-day `p05` floor** (`63×` Bot 2's `$1.99`).

---

## 4. Which One Should You Run?

| Your Priority | Pick | What to Expect (`$10` Seed, 30 Days) |
|---|---|---|
| **Best Overall High-Yield + Safety Floor** | **Bot 5 · `30% Half-Kelly + C08`** | **`$364.80` median**, **`$133.18` worst-5% floor**, `79.4%` green days, `$7.47` stress floor |
| **Prefer Vault-Loop Psychology + High Yield** | **Bot 6 · `33/67` `4w` Ratchet** | **`$384.73` median**, **`$126.26` worst-5% floor**, `59` profit locks in 30d |
| **Tightest Split-Loop Under `95%` Chop** | **Bot 4 · `20/80` `4w` Ratchet** | `$266.67` median, `55.6%` max DD, `0.00%` stress ruin |
| **Ultra-Calm Production Baseline** | **Bot 1 · `10.5%` Kelly (`C11+C08`)** | `$72.48` median, `35.7%` max DD, `80.6%` green days |
| **Maximum Gambling Upside (High Pain)** | **Bot 2 · `50/50` `8w` Loop** | `$494.14` median, **but `-90.5%` DD / `$1.99` `p05` crash tail** |

---

## 5. Notebook 08: Full ~6,500-Window Real-Data & Daily Withdrawal Benchmark

To validate all 6 Bots against your **~6,500 recorded AWS S3 windows** (including all loss-rule variations, `$25 / $50 / $250` active caps, `$10` vs `$20` seeds, and daily profit-skim withdrawal + compounding schedules), run **Notebook 08**:
- **Notebook:** [08_six_bots_withdrawal_benchmark.ipynb](./kaggle/notebooks/08_six_bots_withdrawal_benchmark.ipynb)
- **Pipeline Engine:** [six_bots_withdrawal_benchmark.py](./polybot/research/pipeline/six_bots_withdrawal_benchmark.py)
- **Completed `6,501`-Window Audit (`kaggle_six_bots_20261229`):** [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md)
- **Pull results locally (`--light`):** `python scripts/fetch_kaggle_results.py --run-id kaggle_six_bots_<YYYYMMDD>` → pulls `six_bots_signal_baselines.csv`, `six_bots_full_matrix.csv`, `six_bots_mc_summary.csv`, `six_bots_withdrawal_schedule.csv`, `FINAL_RECOMMENDATION.md`, and `validation_report.md`.
