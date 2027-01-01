# Future Scaling Plan: `$150 -> $1,000` Equity (`$50 -> $333` Cap + Orderbook Clip Slicing)

> **Status:** **Deferred Roadmap (DO NOT ACTIVATE YET)**  
> **Trigger Condition:** Revisit ONLY after Live (`live_bot6_20`, **`M39__R55_VR_DeepBook__Hold`**) exceeds **`$150.00` total equity** AND passes a 14–25 day live fill/slippage audit.  
> **Core Principle:** Today at `$20.02`, raising `MICRO_STAKE_CAP_USD` above `$50.00` changes zero trades for ~25 days while increasing future unvalidated slippage exposure. Stay on the `$50.00` cap until `$150.00` equity is earned cleanly in Live.

---

## 1. Empirical L2 Orderbook Liquidity Baseline (Measured `2027-01-01 IST`)

Scanned **`50` recorded EC2 BTC 5m windows** (`data/raw/*.tar.gz`), yielding **`31` windows** meeting Live **`R66 DeepBook`** rules (`220–285s`, `best_ask in [0.90, 0.96]`, `spread <= $0.02`, `top2_ask_usd >= $25`):

| L2 Ask Depth Metric | Worst 10% (`p10`) | `p25` | **Median** | `p75` | `p90` |
|---|---:|---:|---:|---:|---:|
| **L1 Best Ask (`USD`)** | `$37.4` | `$242.0` | **`$724.5`** | `$1,509.4` | `$2,944.6` |
| **Top-2 Ask Levels (`R66 >= $25`)** | `$140.2` | `$589.3` | **`$1,200.0`** | `$3,169.8` | `$5,016.8` |
| **Depth within `+1¢` (`<= min(0.96, best_ask + 0.01)`)** | **`$599.1`** | `$1,046.6` | **`$1,934.0`** | `$3,446.2` | `$5,663.7` |
| **All Ask Depth `<= $0.96`** | `$711.7` | `$1,200.0` | **`$2,883.3`** | `$5,663.7` | `$7,156.2` |

### Why Surpassing `$50` Works on `M39__R55_VR_DeepBook__Hold`
1. **Pure Hold Eliminates Exit-Book Slippage:** Previous `$25`/`$50` caps protected against `R46` emergency **SELL** dumps on thin bid books. Because `M39__R55_VR_DeepBook__Hold` settles at `$1.00` via Chainlink oracle (`0` sell orders), only entry ask liquidity matters.
2. **Plenty of `+1¢` Depth, Thin L1 Outliers:** `90%` (`p10`) of `R66`-qualifying windows already hold **`$599+`** within `+1¢` (`$1,934` median), so a `$333` Active leg (`33%` of `$1,000` equity) fits cleanly. However, `p10` L1 is only **`$37.4`** (`$140.2` Top-2), meaning a blind single `$333` `FAK` order risks partial fills or sweeping 2–3 levels (`-1¢` to `-2¢` edge loss).

---

## 2. Simulated Growth & Risk Comparison (`$20` Seed · Bot 6 · `W35` Above `$20` Floor)

`3,000`-path Bot 6 simulation using Notebook 10 (`kaggle_ultra_wr_20261231`) baseline (`98.01%` WR, `10` trades/day, `+6.79%` implied net ROI/win, `33/67` `+40%` ratchet, `98.5%` roll, `1L_MidStop`):

| Horizon | Stake Cap (`Eq Threshold`) | Median Bot Equity | Median `W35` Withdrawn | Median Total Wealth | `p95` DD | Ruin |
|---|---|---:|---:|---:|---:|---:|
| **30 Days** | `$50` (`$150` Eq) | `$199.99` | `$158.21` | `$356.24` | `57.9%` | `0.00%` |
| **30 Days** | `$333` (`$1,000` Eq) | `$191.72` | `$175.09` | `$373.50` | `57.9%` | `0.00%` |
| **45 Days** | `$50` (`$150` Eq) | `$377.95` | `$307.52` | `$684.00` | `57.8%` | `0.00%` |
| **45 Days** | **`$333` (`$1,000` Eq)** | `$597.78` | `$604.72` | **`$1,199.82`** | `57.8%` | `0.00%` |
| **60 Days** | `$50` (`$150` Eq) | `$549.78` | `$446.61` | `$994.22` | `58.3%` | `0.00%` |
| **60 Days** | **`$333` (`$1,000` Eq)** | **`$1,664.59`** | **`$1,441.79`** | **`$3,141.94`** | `58.3%` | `0.00%` |

### Critical Risk Warning Before Unlocking
- At `$1,000` equity under a `$333` cap, a **10-win Green Day** earns **`~$272`** (`~$95/day` sent to Binance via `W35`), **but a Red Day (`1L_MidStop`) loses `-$239` to `-$328` (`-24%` to `-33%`)**.
- At a `$50` cap, a Red Day at `$1,000` equity is fixed at **`-$49.25` (`< 5%` of total equity)**.
- **Sensitivity to Slippage:** Every `-1¢` of extra fill slippage drops net win ROI from `~+6.8%` to `~+5.6%`, raising break-even WR from `93.6%` to `94.7%`. Never increase the cap blindly without auditing live slippage first.

---

## 3. Unlock Gate & Staged Rollout Plan

### Gate Checks (Required When Live Hits `$150.00`)
1. Audit actual `data/live_ledger.db` fills (`avg_price - trigger_prob` slippage `<= 0.5¢`, realized live `WR >= 96.5%`).
2. Run a Kaggle/local **L2 VWAP Walk + Clip Slicing Backtest** across the full `.tar.gz` / Parquet archive at `cap_usd in {100, 150, 200, 333}` to verify OOS PF, slipped WR, and Monte Carlo `0.00%` ruin.

### Three-Stage Cap Progression
| Stage | Equity Range | Active Cap (`cap_usd` & `MICRO_STAKE_CAP_USD`) | Execution Style |
|---|---|---|---|
| **Stage 0 (Current)** | `$20 – $150` | **`$50.00`** | Single `FAK` BUY (`+1¢` buffer, `1.5%` slip cap) |
| **Stage 1** | `$150 – $300` | **`$100.00`** | Single `FAK` BUY + **Liquidity-Bounded Safe Cap** (Median L1 is `$724.5`, so `$100` usually fills cleanly in 1 shot) |
| **Stage 2** | `$300 – $600` | **`$200.00`** | **2-Clip Micro-Slicing** (`$100` max per clip, `1.5s–2.0s` cooldown) |
| **Stage 3** | `$600 – $1,000+` | **`$333.00`** | **3–4 Clip Micro-Slicing** (`$85–$110` max per clip, `1.5s–2.0s` cooldown, `<= 70%` safe book depth) |

---

## 4. Technical Implementation Spec (When Ready)

1. **Orderbook Edge-Safe Depth Helper (`polybot/feeds/clob_ws.py`):**
   - Add `TokenOrderBook.get_edge_safe_depth_usd(max_ask_price: float) -> float` iterating `get_sorted_asks()` up to `max_ask_price` (set to `min(PRICE_MAX, best_ask + 0.01, p_cal - fee_per_share - MIN_EDGE)`) and returning total ask USD resting at qualifying prices.
   - Apply a **`0.70` safety multiplier** (`max_trade_usd = 0.70 * edge_safe_depth_usd`) so we never consume 100% of resting quotes or chase thin sweeps.
2. **Pre-Trade & Slicing State (`polybot/config.py`, `polybot/strategy.py`):**
   - Add config fields: `enable_liquidity_slicing: bool = False`, `slice_clip_max_usd: float = 100.0`, `slice_cooldown_sec: float = 1.5`, `slice_book_depth_fraction: float = 0.70`, `slice_max_walk_cents: float = 0.01`.
   - Instead of latching `has_traded = True` on clip #1 inside `EdgeStrategy.on_tick()`, track per-window target budget (`target_window_usd = min(active_stake, cap_usd, 0.70 * edge_safe_depth)`), filled total (`filled_window_usd`), and clip cooldown (`_next_slice_ts`).
   - Re-evaluate **every** live gate (`M39`, `Z >= 1.50`, `R55`, `R56`, `R66 DeepBook`, `[0.90, 0.96]`, `Edge >= 2.0%`) before emitting clip #2, #3, or #4 (`elapsed <= entry_end_sec = 285s`). Any remaining unfilled Active cash stays safely idle in the Active pool for that trade.
3. **Position Aggregation & Cell Accounting (`polybot/execution/live.py`, `polybot/main.py`, `polybot/capital/live_cells.py`):**
   - Ensure multiple `BUY` fills within the same `btc-updown-5m-<ts>` slug aggregate cleanly into one settled position (weighted average `avg_price`, summed `shares`, `cost_usd`, `fee_usd`) and settle together cleanly without double-counting `daily_losses` under `1L_MidStop`.
   - Enforce `LiveExecutionEngine` pre-submit checks (`live_pre_submit_adverse_drop = 0.025`, `max_slippage = 0.015`) per clip.
   - Update `LIVE_BOT6_20_CELLS.cap_usd` in `polybot/capital/live_cells.py` alongside `MICRO_STAKE_CAP_USD` in `.env` cleanly. *(Note: `AUTO_WITHDRAW_MAX_DAILY_USD=250.00` already covers `W35` payouts cleanly up through `$1,000+` equity.)*
4. **Tests (`tests/`):**
   - Verify liquidity depth clamping (`0.70 * safe_depth`), multi-clip pausing when price/spread/edge degrades mid-slice, aggregated single-window `LiveCellCoordinator` settlement & `1L_MidStop` invariant, and backwards compatibility (`enable_liquidity_slicing=False` default).
