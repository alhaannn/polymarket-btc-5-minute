# Project State & Context Handoff

> **Read this file first** whenever starting a new session or after context compaction.  
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored)*  
> - Daily 7-day quantitative tracking & candidate rules (`R1`–`R6`, `S1`, `S2`): [7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)

---

## 1. Current Status & Roadmap (Updated `2026-12-12 IST` — 7-Day Test Complete & Validated)

We completed the **7-day forward paper test + compact market archive capture (`2026-12-05` → `2026-12-12 IST`, `1,986` valid resolved windows)** on AWS Ireland (`eu-west-1`) and ran the full **`15 Models × 15 Rules × 5 Unhalted Compounding`** walk-forward evaluation (`Days 1–4` tune → `Days 5–7` untouched OOS).

### What We Have Built & Deployed So Far
1. **Pure Control Group Paper Fleet + Compact 168h Recorder (`2026-12-05`):**
   - Running **`B0` (`paper`)**, **`B9` (`paper1`)**, and **`B11` (`paper2`)** side-by-side at `$50.00` reset equity / `$5.00` flat stake with live authenticated PolyBolt Chainlink + 60s TWAP feeds and exact `0.07 * p * (1 - p)` 5m taker fees.
   - Running **`polybot-recorder`** (`--max-hours 168 --min-free-gb 1.5 --no-autorestart --started-at-ts 1796418579`) capturing lossless Chainlink Spot/TWAP, `100ms` Binance flow (`buy_qty`/`sell_qty`), and active-token CLOB orderbooks/trades (`~690 MB/day`).
2. **Days 1–3 Full Local Replays & Forensics (`830` Valid Windows):**
   - Established **`B0 + R1 + R2`** (`220–245s` cutoff + `flow30 > -5.0 BTC`) as the #1 profit/low-loss setup (`+$56.31` 3-day at `$5` flat, `172W/6L`, `96.6%` WR, `$8.42` MaxDD).
   - Identified why unfiltered live `12 PM–12 AM IST` bled (late `t>245s` entries, `flow30` dumps, `18–24 IST` volatility & thinner top-of-book depth) while **`12–18 IST` London** is actually highest-profit once `R1+R2` is active; added **`R6` (`20–22 IST` NYSE open check)**, **`S1-1C` Smooth Compounding (no Martingale)**, and **`S2` Black-Swan Daily Loss Circuit Breakers** to the Day-7 test suite.
3. **AWS S3 Automated Sync, Integrity Verification, Telegram Digests & `/recorder/` UI (`2026-12-08`, commit `80cfcc3`):**
   - **S3 Bucket:** `s3://alphora-polymarket-btc-archive` (`eu-west-1`, `$0` same-region EC2→S3 transfer) accessed exclusively via EC2 IAM role **`EC2-Polymarket-S3-Sync`** (`ListBucket`, `PutObject`, `GetObject` — no `DeleteObject`, zero AWS keys stored on EC2).
   - **Script & Nightly Schedule:** `scripts/s3_nightly_sync.py` runs via EC2 cron every **`00:00 IST` (`30 18 * * *` UTC)**, performing:
     - Pre-upload local `tar/gzip` stream integrity check (`>120s` completed archives only),
     - `ContentMD5` single-part PUT upload + `head_object` `ContentLength + ETag` bit-for-bit verification,
     - Crash-safe `sqlite3 .backup` + `PRAGMA integrity_check` for `paper_ledger.db`, `paper1_ledger.db`, `paper2_ledger.db`, and `live_ledger.db`,
     - Writes `data/s3_sync_status.json` + S3 `status/latest_sync.json`.
   - **S3 Nightly Verification (`Day 7 Final — 2026-12-12 00:00:02 IST`):** `1,978` `.tar.gz` windows verified (`5.788 GB` across Days 1–7, `7/7` days complete, `0` failed, `0` corrupt, `4/4` DBs ok, `8.19 GB` free on EC2; `288/288` Day-7 `.tar.gz` windows synced locally across `1,986` valid resolved windows). Note: `polybot-recorder`'s initial `168h` session (`--started-at-ts 1796418579`) reaches its auto-stop cap at `1797023379` (~2.5h post-Day-7) unless switched to continuous 30+ day pruned mode.
   - **Telegram Monitor & Bot Commander (`.env.s3`):** Isolated in untracked `.env.s3` (`chmod 600`) on EC2 (so paper/live bots do not send per-trade noise). Sends Apple-styled HTML daily `00:00 IST` digests, instant failure/corruption alerts, weekly Day-7 reminders, and runs standalone **`polybot-telegram`** (`scripts/telegram_commander.py`) whitelisted strictly to your `chat_id` for `/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, and `/help` (no trade execution controls).
   - **`/recorder/` Dashboard S3 Section:** Header **`S3: VERIFIED (Nd)`** pill + **S3 Cloud Backup & Multi-Day Archive Ledger** table powered by `MarketRecorder._get_s3_backup_status()` (`10s` mtime cache).

4. **Strike `K` (`priceToBeat`) Live Fix (`2026-12-09` — Early Day 5):**
   - **Root Cause Fixed:** During Days 1–4, live `run_paper` initialized `strike_price_K` using raw Chainlink Spot (`health.chainlink.last_price` at `t=0`), which drifted `-$13.26` to `+$8.60` away from Polymarket's official settlement `priceToBeat` (which equals Chainlink 60s TWAP at `t=0.0s`, while Gamma's open-window `eventMetadata.priceToBeat` is `None`).
   - **Day-5 → Day-7 OOS Replays (`1,986`w Full 7-Day, `cl_twap_0s` Active All Days 6–7):**
     - `cl_twap_0s` locked `K` cleanly (`256` Day-6 locks, `256` Day-7 locks within `$0.00–$0.09` of `Twap0`, `0` `K` errors) with tight shared Live vs Replay alignment across all 3 bots.
     - **7-Day Live Control DBs (`$50` start, `$5` flat):** `B0` `$84.51` (`540`: `500W/40L`, `92.59%`, `+$32.97`), `B9` `$85.45` (`359`: `334W/25L`, `93.04%`, `+$34.57`), `B11` `$83.21` (`425`: `392W/33L`, `92.24%`, `+$31.09`; Day-7 positive at `+$4.91`).
     - **Day-7 `15 × 15 × 5` Walk-Forward Winners (`$5` flat & `$50` unhalted compounding, `1,986`w):**
       - *Max Daily Profit:* **`M4_Wide180 + R2`** (`180–285s`, `0.82–0.96`, `E>=2.0%`, `Z>=1.1`, `flow30 > -5.0`): `947` trades (`92.1%`), **`+$141.15` (`+$20.16/d`, `OOS +$30.32`)**, `$23.02` DD; **`C2 (20%/$50cap)` `$50 → $1,186.02`**.
       - *Max Profit Zero-Red (`C3`):* **`M4_Wide180 + R1 + R2 + R13`** (`180–245s`, `0.82–0.94`, `flow30 > -5.0`): `732` trades (`91.4%`), **`+$132.45` (`+$18.92/d`, `OOS +$38.38`)**; **`C3 (Edge-Kelly 0.30/$50cap)` `$50 → $842.84` (`0/7` red days!)**.
       - *Best Profit/Drawdown Ratio:* **`M5_180_245 + R11`** (`180–245s`, `0.85–0.96`, `E>=2.5%`, `Z>=1.2`, `spread<=2c & depth>=$15`): `754` trades (**`93.9%` WR**), **`+$121.27` (`+$17.32/d`, `$16.96` DD, `Ratio=7.15`)**; **`C2 (20%/$50cap)` `$50 → $1,013.01` (`24.9%` DD!)**.
       - *All-Weather `0/7` Red Days:* **`M5_180_245 + R13`** (`180–245s`, `0.85–0.94`): `733` trades (`92.5%`), **`+$113.08` (`+$16.15/d`, `$16.29` DD, `0/7` red)**; `C2` **`$916.40` (`0/7` red)**, `C3` **`$773.66` (`0/7` red)**.

### What We Plan to Do Next (Post-Day-7 Options — Awaiting User Approval)
1. **Promote Validated Day-7 Champion(s) to EC2 Fleet (`paper`/`paper1`/`paper2` & Optional Live):**
   - Deploy `M4_Wide180 + R2`, `M5_180_245 + R11`, and `M4_Wide180 + R1 + R2 + R13` / `M5_180_245 + R13` (unhalted, with `C2`/`C3` smooth compounding once approved) cleanly onto paper slots before scaling real capital on `polybot-live`.
2. **Switch Recorder to Continuous 30+ Day Mode (`--enable-prune --prune-hours 48`):**
   - Enable `--enable-prune --prune-hours 48` on EC2's `00:00 IST` cron and restart `polybot-recorder` without a `168h` cap so EC2 runs indefinitely at `~1–2 GB` used while S3 holds the full multi-week archive.
3. **Before March Account Expiry (AWS Account Migration):**
   - Transfer `s3://alphora-polymarket-btc-archive` (same-region `eu-west-1` bucket sync) and cut over `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs to the new AWS account cleanly.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-12 IST` — Day 7 Complete)

Do **not** touch `polybot-live` (`id 0`) unless explicitly requested.

| PM2 Name | Route / Port | Ledger / Data | Status / Config Summary |
| :--- | :---: | :--- | :--- |
| `polybot-live` | `/` (`8080`) | `data/live_ledger.db` | Online (`30D` uptime), `$0.03` equity — **untouched** |
| **`polybot-paper`** | `/paper/` (`8081`) | `data/paper_ledger.db` | **`EdgeStrategy` (`B0`)**: `$50.00` reset equity, `$5.00` flat, `220–285s`, `0.85–0.96`, `Edge ≥ 2.5%`, `Z ≥ 1.2`, `TWAP` + exact `5m` fee + PolyBolt L2 |
| **`polybot-paper1`** | `/paper1/` (`8082`) | `data/paper1_ledger.db` | **`EdgeStrategy` (`B9`)**: `$50.00` reset equity, `$5.00` flat, `220–285s`, `0.85–0.95`, `Edge ≥ 3.0%`, `Z ≥ 1.5`, `TWAP` + exact `5m` fee + PolyBolt L2 |
| **`polybot-paper2`** | `/paper2/` (`8083`) | `data/paper2_ledger.db` | **`EdgeStrategy` (`B11`)**: `$50.00` reset equity, `$5.00` flat, `220–285s`, `0.85–0.96`, `Edge ≥ 4.0%`, `Z ≥ 1.5`, `TWAP` + exact `5m` fee + PolyBolt L2 |
| **`polybot-recorder`** | `/recorder/` (`8084`) | `data/raw/*.tar.gz` | **168h Compact Session (`--no-autorestart`, `started_at_ts=1796418579`)** + **S3 Cloud Backup Ledger UI** + `00:00 IST` S3/Telegram cron |
| **`polybot-telegram`** | Bot API (Long-Poll) | `.env.s3` (Isolated) | **Whitelisted Command Bot (`scripts/telegram_commander.py`)**: Apple-styled `/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, `/help` (read-only + S3 sync) |

Recent commits on branch `feature/new-5m-strategy`:
- `ca86eed`: Deploy `B0`/`B9`/`B11` Edge paper fleet (`$50` equity / `$5` flat), Edge Quant Dashboard, and history-preserving reset.
- `6dde8b2`: Compact 7-day recording (100ms Binance coalescing, active-token CLOB filtering), `168h` auto-stop & `1.5 GB` free-disk guard.
- `7f299ac` / `263ad3f`: Dedicated Recorder Web Dashboard (`127.0.0.1:8084`, NGINX `/recorder/`, isolated `recorder_session_id` cookie).
- `4697e7c`: Day 2 & Day 3 quantitative logs and `R1`–`R5` research updates in `7_DAY_RESEARCH_RULES.md`.
- `80cfcc3`: `scripts/s3_nightly_sync.py` (MD5/tar verification + SQLite backups + HTML Telegram digests), `/recorder/` S3 UI ledger, and `R6`/`S1`/`S2` research rules.
- `0a4b954`: Standalone `polybot-telegram` (`scripts/telegram_commander.py`) Apple-styled HTML command bot + `/telegram` docs.
- `2984cc6`: Full Day-4 `288`w (`1,118`w cumulative) replay & live audit (`B0`/`B9`/`B11`/`Z2`/`R4`) in `7_DAY_RESEARCH_RULES.md`.
- `89177b9`: Day-5 OOS `288`w (`1,406`w cumulative) microforensics & Strike `K` live alignment.
- `b53244e` / `97eb281`: `BacktestEngine` rejection callback parity (`on_order_rejected`) + expanded Day-7 **`15 × 15 × 5`** unhalted profit-first matrix in `7_DAY_RESEARCH_RULES.md`.

---

## 3. Critical Polymarket Mechanics Verified on Dec 2, 2026

1. **Markets Resolve on Chainlink 60s TWAP, Not Spot:**
   Live Gamma descriptions (`btc-updown-5m-*`) resolve to `"Up"` iff Chainlink's **60-second BTC/USD TWAP** (`eventMetadata.finalPrice`) is `>= eventMetadata.priceToBeat` (`K`) at the end of the 5-minute window.
2. **Legacy RTDS (`wss://ws-live-data.polymarket.com`) Is Deprecated (`statusCode 400`):**
   Polymarket moved Chainlink crypto feeds to authenticated **PolyBolt (`wss://ws-live-v2.polymarket.com/ws`)**.
   - `polybot/feeds/rtds.py` derives L2 CLOB credentials from `POLY_PRIVATE_KEY` (`derive_polybolt_credentials`), subscribes to `price.crypto` (`feed="chainlink"`) and `price.crypto.twap` (`window_seconds=60`, `feed="chainlink_twap"`), and keeps legacy RTDS message parsing for tests.
   - Read-only PolyBolt L2 credentials (`PAPER` simulation mode — no live order signing on paper bots) are configured across `.env.paper`, `.env.paper1`, and `.env.paper2`.

---

## 4. Repository Module Map

| Area | File | Responsibility |
| :--- | :--- | :--- |
| Config | `polybot/config.py` | Env/YAML config (`FeedsConfig`, `RecorderConfig`, `StrategyConfig`, `RiskConfig`, `LiveConfig`) |
| Feeds | `polybot/feeds/rtds.py` | PolyBolt WebSocket client (`price.crypto` + `price.crypto.twap`) + legacy RTDS compatibility |
| | `polybot/feeds/binance.py`, `clob_ws.py`, `health.py` | Binance trade stream, L2 CLOB orderbook reconstruction (`TokenOrderBook`), feed staleness/divergence |
| Gamma | `polybot/gamma.py` | Market discovery (`price_to_beat` when present) & resolution (`get_resolution_details`: `winner`, `priceToBeat`, `finalPrice`) |
| Strategy | `polybot/strategy.py` | `LegacyStrategy`, `EdgeStrategy` (Brownian + TWAP + filters), `ReversalStrategy`, `InitialRecoveryTracker` |
| Math & Risk | `polybot/model.py`, `filters.py`, `risk.py`, `tz.py` | `ProbabilityModel` (`compute_probability` & `compute_twap_probability`), `RollingEWMAVol`, `FilterEngine`, `RiskManager`, IST schedule |
| Recording | `polybot/recorder.py` | 24/7 compact JSONL writer (`WindowWriter`), 100ms Binance flow, active-token CLOB filter, auto-stop limits, telemetry & S3 status cache |
| S3 & Alerts | `scripts/s3_nightly_sync.py`, `telegram_commander.py` | Nightly `00:00 IST` S3 archive sync, `tar`/`MD5` verification, SQLite `.backup`, Apple HTML digests & whitelisted Telegram command bot (`tests/test_s3_sync.py`, `tests/test_telegram_commander.py`) |
| Dashboards | `polybot/dashboard/server.py`, `recorder_server.py`, `auth.py`, `state.py` | Edge Quant Trading UI (`/`, `/paper/`, `/paper1/`, `/paper2/`) and Recorder Monitor + S3 Ledger UI (`/recorder/`) |
| Backtesting | `polybot/backtest/loader.py`, `engine.py`, `sweep.py`, `report.py`, `calibrate.py` | Parses raw/tar windows, replays ticks via `PaperExecutionEngine` (`_NullLedger`), fits Platt `(a, b)` & evaluates Path-A hypotheses |
| Runtime | `polybot/main.py`, `polybot/execution/paper.py`, `live.py` | Async loops, `resolve_btc_strike_k`, UI state sync, `apply_initial_loss_protection`, execution engines & SQLite ledgers |
