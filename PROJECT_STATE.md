# Project State & Context Handoff

> Read this file first whenever starting a new session or after context compaction. For SSH/hosting details, see [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md).

## 1. Current Objective (72-Hour Quant Sprint: Dec 2 – Dec 5, 2026)

We stopped guessing parameter tweaks on negative-EV entries and launched **Path A**:
1. Record tick-level **PolyBolt Chainlink (`price.crypto` + `price.crypto.twap` 60s)**, **Binance spot**, **CLOB L2 order books**, and **Gamma settlement metadata (`priceToBeat`, `finalPrice`, `winner`)** 24/7 on EC2.
2. Fix historical replay clock mismatches (`time.time()` in filters/health) so `BacktestEngine` faithfully evaluates strategies over recorded windows.
3. Calibrate fair probability (`ProbabilityModel` + 60s TWAP lock-in + Binance-vs-CLOB lag) and sweep candidate positive-EV rules out-of-sample.
4. Resume live risk **only** if untouched out-of-sample testing clears **`> +2–3%` ROI after fees and slippage** on flat sizing.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-02 23:08 IST`)

Do **not** modify `.env.paper`, `.env.paper1`, or `.env.live` unless explicitly requested.

| PM2 Name | ID | Port | Ledger DB | Status / Config Summary |
| :--- | :---: | :---: | :--- | :--- |
| `polybot-live` | `0` | `8080` | `data/live_ledger.db` | Online (20D uptime), `$0.03` equity, `91` settled (`-$17.35` net) — **untouched** |
| `polybot-paper1` | `3` | `8082` | `data/paper1_ledger.db` | Online (31h uptime), `PRIME_HOURS_ONLY=true`, `$5` flat `0.89`, exhausted to `$0.00` on `Dec 2 19:16 IST` (`112` settled, `-$45.33` cumulative) — **untouched** |
| `polybot-paper` | `4` | `8081` | `data/paper_ledger.db` | Online (14h uptime), `24/7`, reset to `$50.00` on `Dec 1 23:13 IST` (equity `$42.22` as of `22:20 IST`), `$2/$8` (`4x` x 2-win recovery), `0.89–0.91` (`PRICE_CEILING=0.910`), `INITIAL_LOSS_COOLDOWN_SEC=3600` (1h cooldown on any initial loss, no 4h halt) — **kept running per user instruction** |
| `polybot-recorder` | `5` | — | `data/raw/*.tar.gz` | Online (~65 MB RAM), deployed `eb76ccc`, recording PolyBolt `chainlink` + `chainlink_twap` (60s), Binance, CLOB WS, and Gamma metadata (~`7.62 MB`/5m window compressed $\approx$ `2.14 GB/day`; ~`15 GB` disk free) |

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

## 4. Day-1 Backtest & Calibration Readiness (Verified Dec 2)

All offline replay blockers are now resolved and covered by `tests/test_day1_calibration.py`:
1. **Simulated Event Clock Fix:** `TokenOrderBook`, `FeedHealthTracker`, `FilterEngine`, and `EdgeStrategy` accept simulated `current_ts` / `now_ts`, plus `dict` `event_type="book"` CLOB snapshots are applied cleanly.
2. **60s TWAP Settlement & Multi-Feed Support:** `ProbabilityModel.compute_twap_probability()`, `EdgeStrategy` (`use_twap_model`, `prefer_binance_spot`, `reject_adverse_price_drop`, `maker`/`taker` edge logic), `PaperExecutionEngine` post-latency price-drop guard, and `BacktestEngine` isolated `_NullLedger` (never touches `data/paper_ledger.db`) + dynamic maker cancellation.
3. **Empirical Calibration Tooling:** Run `python -m polybot.backtest.calibrate --data data/raw` to measure Binance–Chainlink basis, fit Platt `(a, b)` on the training split, and compare all 5 Path-A strategies out-of-sample.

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
