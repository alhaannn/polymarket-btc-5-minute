# Strategy Forensic Audit & 3-Day Path A Profitability Plan

## 1. Empirical Baseline: Why Prior Rules Lost (`327` Settled Trades)

Auditing all persisted EC2 trades through `2026-12-02 22:35 IST` explains why every parameter variation (`0.88` vs `0.89`, `2/8` `4x`, prime hours, `1h`/`4h` cooldowns) still finished negative:

| Dataset | Settled | Wins / Losses | Win Rate | Avg Entry Price (BE WR) | Net PnL |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `live_ledger.db` (all) | `91` | `82W / 9L` | `90.11%` | `0.898` (`89.82%`) | `-$17.35` *(1 `$23` reversal lost `-$23`)* |
| `paper_ledger.db` (all) | `124` | `106W / 18L` | `85.48%` | `0.894` (`89.45%`) | `-$23.98` |
| `paper1_ledger.db` (all) | `112` | `92W / 20L` | `82.14%` | `0.893` (`89.28%`) | `-$45.33` |
| **Combined `INITIAL` (unique `(window, side)`)** | **`285`** | **`248W / 37L`** | **`87.02%`** | **`0.896` (`89.57%`)** | **`-$7.92` on flat `$1` (`-2.78%` ROI)** |

### Key Structural Findings From Those `285` Unique Windows
1. **Negative Mathematical EV on Blind `0.89–0.91` Asks:**
   `ReversalStrategy` only checks `180s <= elapsed < 210s` and `initial_prob_min <= best_ask <= initial_prob_max` (`0.89–0.91`). It ignores BTC lead (`|spot - K|`), volatility (`sigma`), adverse drift, and settlement TWAP. Paying `0.896` for an event realizing `87.02%` wins loses `~2.8¢` per dollar before variance.
2. **Martingale Amplifies Variance Without Creating Edge:**
   In `paper` since the `$50` reset (`70` trades, `88.57%` WR vs `89.58%` BE): `1x` (`$2`) trades netted `+$0.38`, `4x` (`$8`) trades netted `-$8.28`, total `-$7.90` — whereas flat `$2` across all `70` trades would have been `-$1.69`. Wait cooldowns (`1h`/`4h`) and sizing multipliers (`2x`/`4x`) cannot convert negative-EV entries into `+EV`.
3. **Adverse Selection & Spread Leaks (`-13.7%` to `-18.7%` ROI):**
   - **Fill-drop adverse selection (`avg_price < trigger_prob - 0.005`, `n=29`):** **`75.9%` WR** vs `87.9%` BE $\rightarrow$ **`-13.70%` ROI** (the ask dropped during the 400ms latency window because BTC was actively reversing).
   - **Wide low-mid books (`implied_mid < 0.875`, `n=18`):** **`72.2%` WR** vs `88.7%` BE $\rightarrow$ **`-18.70%` ROI**.
   - **Tight ceiling (`implied_mid >= 0.905`, `n=38`):** **`84.2%` WR** vs `90.9%` BE $\rightarrow$ **`-7.40%` ROI**.

---

## 2. The Positive-EV Formula & What We Will Test on Real Archives

Any replacement strategy must satisfy on **flat `$1` stakes**:

$$\text{EV} = \frac{P_{\text{true}}}{\text{FillPrice}} - 1 - \text{FeeRate} > +0.02\text{ (+2\% ROI min)}$$

Four concrete hypotheses enabled by the new PolyBolt Spot + 60s TWAP + Binance + CLOB dataset:

1. **60s TWAP Settlement Physics (`220s–285s` Late Window):**
   Since Polymarket resolves using the `[240s, 300s]` Chainlink 60s TWAP against `priceToBeat`, by `t = 255s–280s` a substantial share of `finalPrice` is already locked in. Model exact remaining-TWAP win probability $P_{\text{twap}}$ and test late-window entries where CLOB asks underprice TWAP certainty.
2. **Binance Spot Lead vs. PolyBolt/CLOB Repricing Lag (`0.65–0.85` Band):**
   Measure millisecond-level lead-lag between `binance.jsonl`, `chainlink.jsonl`, and `market.jsonl`. Test whether fast breakouts (`z_score >= threshold`, `vol_spike_ratio` normal, `adverse_drift` clear) create transient `+4%` to `+10%` edge in the `0.65–0.85` ask zone before market makers reprice above `0.88`.
3. **High-Confidence Late Band (`0.92–0.96`, `220s–275s`) + Anti-Adverse-Selection Guard:**
   Test strict `Z >= 2.0` late confirmation **plus** a hard check rejecting post-latency price drops (`avg_price < trigger_prob - 0.005`) and spread distortion.
4. **Execution Comparison (`Selective Taker` vs. `Dynamic Maker`):**
   Compare crossing asks (`taker` + fee) against posting zero-fee maker bids (`ORDER_STYLE=maker`) anchored below fair value and cancelled dynamically on any spot/TWAP reversal.

---

## 3. 72-Hour Execution Plan (`Dec 2 – Dec 5, 2026`)

### Day 1 (`Hours 0–24`: Dec 2 Night $\to$ Dec 3 Night, Target `~288` Windows)
- [x] Fix Gamma resolution timeout & deploy `polybot-recorder` (`a83b97a` $\to$ `eb76ccc`) with live PolyBolt Chainlink Spot + 60s TWAP + `priceToBeat`/`finalPrice`.
- [x] Fix simulated clock in `TokenOrderBook`, `FeedHealthTracker`, `FilterEngine`, and `EdgeStrategy` so `BacktestEngine` uses replay `ts` instead of `time.time()`.
- [x] Extend `BacktestEngine` + `EdgeStrategy` + `ProbabilityModel` for multi-feed Binance/Chainlink replay, 60s-TWAP lock-in probability, dynamic maker cancel, and post-latency adverse-drop filtering.
- [x] Build streaming low-RAM evaluator + `validity_index.json` cache (`dcccad1` $\to$ `6f486b2`), keeping EC2 peak RSS `< 390 MB`.
- [x] Check EC2 disk (`df -h` on Dec 3 19:44 IST): `data/raw` at `2.5G`, `/` at `35%` (`13G` free).

### Day 2 (`Hours 24–48`: Dec 3 Night $\to$ Dec 4 Night, Target `~576` Windows)
- [x] Audited first **`249`** valid resolved windows (`249/253` valid): calibrated `Platt a=0.8727, b=0.0000` (`OOS LogLoss` improved `0.2123` $\to$ `0.1744`).
- [x] Swept `19` variants strictly on the frozen first `249` windows (`train=174, val=75`; `Mean Binance - Chainlink basis = $+106.90`).
  - Benchmark `A_bench_89_91`: Train `73.9%` (`-18.01%`), Val `92.9%` (`+3.35%`).
  - Cheap bands (`0.75–0.84`), early Binance-led entries (`C1`/`C2`), and maker-at-bid (`E1–E3`) all lost `-1.45%` to `-14.18%` in choppy Train windows.
- [x] **Frozen Day-3 Candidates** (positive in *both* choppy Train and calm Val; pure Chainlink + 60s TWAP, `220–285s`, `reject_adverse_price_drop=0.005`):
  - **`B9_220_285_p85_95_e30_z15`**: `price 0.85–0.95`, `min_edge 0.030`, `z_min 1.5` (`Tr 100.0% / +10.89% | Val 92.6% / +2.06%`)
  - **`B11_220_285_p85_96_e40_z15`**: `price 0.85–0.96`, `min_edge 0.040`, `z_min 1.5` (`Tr 96.0% / +6.74% | Val 92.6% / +2.34%`)
  - **`B0_220_285_p85_96_e25_z12`**: `price 0.85–0.96`, `min_edge 0.025`, `z_min 1.2` (`Tr 93.9% / +4.00% | Val 92.9% / +2.64%`)
- [ ] Let `polybot-recorder` collect `~250+` completely untouched hold-out windows (`windows #250+`) overnight.

### Day 3 (`Hours 48–72`: Dec 4 Night $\to$ Dec 5 Night, Validated on `352` Untouched Windows)
- [x] Evaluated frozen candidates strictly out-of-sample on `352` untouched windows (`#250–#601` of `605` discovered) **with exact Polymarket 5m taker fee (`0.07 * p * (1 - p)`) + `400ms` latency + book depth**:
  - `A_bench_89_91`: `87` trades, `89.7%` WR vs `90.6%` BE $\to$ **`-$4.62` (`-1.06%` ROI)**
  - **`B11_220_285_p85_96_e40_z15`**: `109` trades, `92.7%` WR vs `90.4%` BE $\to$ **`+$13.29` (`+2.44%` ROI)** *(Cleared > +2% exact-fee gate)*
  - **`B9_220_285_p85_95_e30_z15`**: `113` trades, `92.9%` WR vs `90.8%` BE $\to$ **`+$12.69` (`+2.25%` ROI)** *(Cleared > +2% exact-fee gate)*
  - `B0_220_285_p85_96_e25_z12`: `127` trades, `92.9%` WR vs `91.2%` BE $\to$ **`+$11.45` (`+1.80%` ROI)**
- [x] Deployed all 3 Edge variants (`B0` in `paper`, `B9` in `paper1`, `B11` in `paper2`) with **`$50.00` starting equity**, **`$5.00` flat sizing**, authenticated PolyBolt Chainlink + 60s TWAP feeds, non-destructive history-preserving stats reset, and redesigned **Edge Quant Dashboard** (`/paper/`, `/paper1/`, `/paper2/`).
- [x] Cleared prior `5.3 GB` raw archives and started a **fresh 7-day compact archival session** (`--max-hours 168`, `--min-free-gb 1.5`, PM2 `--no-autorestart`) retaining Chainlink Spot/TWAP + 100ms Binance flow (`buy_qty`/`sell_qty`) + active-token CLOB books/deltas/`last_trade_price` prints for deep multi-day research.
- [ ] **Final Live Promotion Gate (After Paper Forward Check + 7-Day Replay):**
  - Keep `polybot-live` completely untouched until `B0`/`B9`/`B11` paper forward equity curves match backtest expectations and the 7-day compact archive (`~2,016` windows) confirms positive exact-fee ROI across a full week of market regimes.
