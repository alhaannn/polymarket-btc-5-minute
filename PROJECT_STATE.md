# Project State & Context Handoff

> Read this file first whenever starting a new session or after context compaction. For SSH/hosting details, see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md).

## 1. Current Objective (Phase 2: Forward Paper Validation + 7-Day Compact Archival — Updated `2026-12-05 IST`)

Path-A Day-3 exact-fee validation succeeded on `352` untouched hold-out windows (`B11`: `+2.44%` ROI, `B9`: `+2.25%` ROI, `B0`: `+1.80%` ROI vs old `A_bench`: `-1.06%`). Current focus:
1. Forward-validate **`B0` (`paper`)**, **`B9` (`paper1`)**, and **`B11` (`paper2`)** side-by-side at **`$50.00` equity** and **`$5.00` flat stake** with live authenticated PolyBolt Chainlink + 60s TWAP feeds and exact `0.07 * p * (1 - p)` 5m taker fees.
2. Capture a fresh **7-day compact archive (`168h` auto-stop, `1.5 GB` free-disk floor, `--no-autorestart`)** preserving Chainlink Spot/TWAP, 100ms Binance flow (`buy_qty`/`sell_qty`), and active-token CLOB books/deltas/`last_trade_price` prints for deeper strategy R&D.
3. Promote to live trading **only** after live paper execution tracks empirical expectancy and 7-day backtesting clears exact-fee ROI gates.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-05 02:35 IST`)

Do **not** touch `polybot-live` (`id 0`) unless explicitly requested.

| PM2 Name | Route / Port | Ledger DB | Status / Config Summary |
| :--- | :---: | :--- | :--- |
| `polybot-live` | `/` (`8080`) | `data/live_ledger.db` | Online (`23D` uptime), `$0.03` equity — **untouched** |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **`EdgeStrategy` (`B0`)**: `$50.00` equity (stats reset, `222` historical rows kept), `$5.00` flat, `220–285s`, `0.85–0.96`, `Edge ≥ 2.5%`, `Z ≥ 1.2`, `TWAP` + exact `5m` fee + read-only PolyBolt L2 creds |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **`EdgeStrategy` (`B9`)**: `$50.00` equity (stats reset, `112` historical rows kept), `$5.00` flat, `220–285s`, `0.85–0.95`, `Edge ≥ 3.0%`, `Z ≥ 1.5`, `TWAP` + exact `5m` fee + read-only PolyBolt L2 creds |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **`EdgeStrategy` (`B11`)**: `$50.00` fresh equity, `$5.00` flat, `220–285s`, `0.85–0.96`, `Edge ≥ 4.0%`, `Z ≥ 1.5`, `TWAP` + exact `5m` fee + read-only PolyBolt L2 creds |
| **`polybot-recorder`** | — | `data/raw/*.tar.gz` | **Fresh 7-Day Compact Session (`--no-autorestart`)**: `--max-hours 168`, `--min-free-gb 1.5`, compact CLOB (`book`/`price_changes`/`last_trade_price` active tokens only) + 100ms Binance flow + lossless Chainlink/TWAP & Gamma resolution |

Latest commits on branch `feature/new-5m-strategy`:
- `ad9ef5f`: Add `INITIAL_LOSS_COOLDOWN_SEC` (1h pause on any initial loss, preserving `4x` x 2-win recovery; `apply_initial_loss_protection` helper in `polybot/main.py`).
- `a83b97a`: Non-blocking Gamma polling + 20-minute resolution timeout in `polybot/recorder.py`.
- `eb76ccc`: Migrate `RTDSFeed` to authenticated PolyBolt (`price.crypto` + `price.crypto.twap`), save Gamma `priceToBeat`/`finalPrice` in `resolution.json`, separate `chainlink_twap` in `WindowDataLoader`.

---

## 3. Critical Polymarket Mechanics Verified on Dec 2, 2026

1. **Markets Resolve on Chainlink 60s TWAP, Not Spot:**
   Live Gamma descriptions (`btc-updown-5m-*`) resolve to `"Up"` iff Chainlink's **60-second BTC/USD TWAP** (`eventMetadata.finalPrice`) is `>= eventMetadata.priceToBeat` (`K`) at the end of the 5-minute window.
2. **Legacy RTDS (`wss://ws-live-data.polymarket.com`) Is Deprecated (`statusCode 400`):**
   Polymarket moved Chainlink crypto feeds to authenticated **PolyBolt (`wss://ws-live-v2.polymarket.com/ws`)**.
   - `polybot/feeds/rtds.py` derives L2 CLOB credentials from `POLY_PRIVATE_KEY` (`derive_polybolt_credentials`), subscribes to `price.crypto` (`feed="chainlink"`) and `price.crypto.twap` (`window_seconds=60`, `feed="chainlink_twap"`), and keeps legacy RTDS message parsing for tests.
   - **Important:** `.env.paper` and `.env.paper1` do not contain `POLY_PRIVATE_KEY`, so bots running without PolyBolt credentials fall back to Binance spot at rollover for `strike_k` (`polybot/main.py:512`), which diverged by `$84.84` on `1796232300` (`$59,437.65` fallback vs `$59,352.81` `priceToBeat`). Any new calibrated live/paper engine must consume live PolyBolt Chainlink + TWAP.

---

## 4. Day-1, Day-2 & Day-3 Exact-Fee Validation (`2026-12-05 IST`)

1. **Streaming Calibration & Exact-Fee Gate:**
   - Wired exact Polymarket 5m taker fee (`shares * 0.07 * p * (1 - p)`) into `EdgeStrategy`, `PaperExecutionEngine`, and `build_day3_frozen_configs` (`USE_5M_CRYPTO_FEE=true`).
   - Verified strictly out-of-sample on **`352` untouched windows (`#250–#601` of `605` recorded)**:
     - `A_bench_89_91`: `N=87`, `89.7%` WR vs `90.6%` BE $\to$ **`-$4.62` (`-1.06%` ROI)**
     - **`B11_220_285_p85_96_e40_z15`**: `N=109`, `92.7%` WR vs `90.4%` BE $\to$ **`+$13.29` (`+2.44%` ROI)**
     - **`B9_220_285_p85_95_e30_z15`**: `N=113`, `92.9%` WR vs `90.8%` BE $\to$ **`+$12.69` (`+2.25%` ROI)**
     - `B0_220_285_p85_96_e25_z12`: `N=127`, `92.9%` WR vs `91.2%` BE $\to$ **`+$11.45` (`+1.80%` ROI)**
2. **Edge Quant Dashboard & Preserved History Reset:**
   - `DashboardState` / `EdgeStrategy.snapshot_telemetry()` streams live `Strike K`, `Chainlink Spot`, `PolyBolt 60s TWAP`, `TWAP Lock-In %`, `Binance–Chainlink Basis`, `EWMA Vol`, calibrated `P_cal`, `Net Edge`, `Z-Score`, and a 6-Gate filter checklist (`220–285s`).
   - `TradeLedger.get_performance_summary(min_ts=...)` scopes KPIs from the `$50` reset baseline while preserving all pre-reset historical rows (`PRE-RESET` badge + `All` / `Session ($50)` filter).

---

## 5. Repository Module Map

| Area | File | Responsibility |
| :--- | :--- | :--- |
| Config | `polybot/config.py` | Env/YAML config (`FeedsConfig`, `RecorderConfig`, `StrategyConfig`, `RiskConfig`, `LiveConfig`) |
| Feeds | `polybot/feeds/rtds.py` | PolyBolt WebSocket client (`price.crypto` + `price.crypto.twap`) + legacy RTDS compatibility |
| | `polybot/feeds/binance.py`, `clob_ws.py`, `health.py` | Binance trade stream, L2 CLOB orderbook reconstruction (`TokenOrderBook`), feed staleness/divergence |
| Gamma | `polybot/gamma.py` | Market discovery & resolution (`get_resolution_details` captures `winner`, `priceToBeat`, `finalPrice`) |
| Strategy | `polybot/strategy.py` | `LegacyStrategy`, `EdgeStrategy` (Brownian + TWAP + filters), `ReversalStrategy`, `InitialRecoveryTracker` |
| Math & Risk | `polybot/model.py`, `filters.py`, `risk.py`, `tz.py` | `ProbabilityModel` (`compute_probability` & `compute_twap_probability`), `RollingEWMAVol`, `FilterEngine`, `RiskManager`, IST schedule |
| Recording | `polybot/recorder.py` | 24/7 JSONL writer (`WindowWriter`), non-blocking Gamma resolution poller, `.tar.gz` archiving |
| Backtesting | `polybot/backtest/loader.py`, `engine.py`, `sweep.py`, `report.py`, `calibrate.py` | Parses raw/tar windows, replays ticks via `PaperExecutionEngine` (`_NullLedger`), fits Platt `(a, b)` & evaluates Path-A hypotheses |
| Runtime | `polybot/main.py`, `polybot/execution/paper.py`, `live.py` | Async loops, UI state sync, `apply_initial_loss_protection`, execution engines & SQLite ledgers |
