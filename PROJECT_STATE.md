# Project State & Context Handoff

> **Read this file first** whenever starting a new session or after context compaction.  
> - Hosting/SSH/S3 ops details: [AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md) *(local-only, gitignored)*  
> - Daily 7-day quantitative tracking & candidate rules (`R1`–`R6`, `S1`, `S2`): [7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)

---

## 1. Current Status & Roadmap (Updated `2026-12-11 00:35 IST` — Day 6 Complete)

We are mid-way through a **7-day forward paper test + compact market archive capture (`2026-12-05` → `2026-12-12 IST`)** on AWS Ireland (`eu-west-1`).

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
   - **S3 Nightly Verification (`Day 6 — 2026-12-11 00:00 IST`):** `1,691` `.tar.gz` windows verified (`4.940 GB` across Days 1–6, `6/6` days complete, `0` failed, `0` corrupt, `4/4` DBs ok, `9.18 GB` free on EC2); `1,696` compressed windows synced locally (`286/288` Day-6 `.tar.gz` + tail resolved).
   - **Telegram Monitor & Bot Commander (`.env.s3`):** Isolated in untracked `.env.s3` (`chmod 600`) on EC2 (so paper/live bots do not send per-trade noise). Sends Apple-styled HTML daily `00:00 IST` digests, instant failure/corruption alerts, weekly Day-7 reminders, and runs standalone **`polybot-telegram`** (`scripts/telegram_commander.py`) whitelisted strictly to your `chat_id` for `/status`, `/pnl`, `/losses`, `/compare`, `/recorder`, `/s3`, `/sync_now`, `/logs`, and `/help` (no trade execution controls).
   - **`/recorder/` Dashboard S3 Section:** Header **`S3: VERIFIED (Nd)`** pill + **S3 Cloud Backup & Multi-Day Archive Ledger** table powered by `MarketRecorder._get_s3_backup_status()` (`10s` mtime cache).

4. **Strike `K` (`priceToBeat`) Live Fix (`2026-12-09` — Early Day 5):**
   - **Root Cause Fixed:** During Days 1–4, live `run_paper` initialized `strike_price_K` using raw Chainlink Spot (`health.chainlink.last_price` at `t=0`), which drifted `-$13.26` to `+$8.60` away from Polymarket's official settlement `priceToBeat` (which equals Chainlink 60s TWAP at `t=0.0s`, while Gamma's open-window `eventMetadata.priceToBeat` is `None`).
   - **Day-5 & Day-6 OOS Replays (`1,694`w 6-Day Cumulative, Full 24h `cl_twap_0s` Active):**
     - `cl_twap_0s` locked `K` cleanly (`256` Day-6 locks, `$0.00–$0.67` from `priceToBeat`) and delivered tight shared Live vs Replay alignment across all 3 bots (`B0` `+$15.54` vs `+$16.31`, `B9` `+$19.77` vs `+$21.15`, `B11` `+$16.90` vs `+$18.17`).
     - Day-6 Live **all 3 profitable**: `B0` `$97.11` (`+$8.67`), **`B9` `72W/2L (97.3%) +$23.61`** (`$86.73`), `B11` `$76.06` (`+$8.48`). **`R1` (`t <= 245s`)** raised Replay `B0` `+$14.29`, `B9` `+$21.24`, `B11` `+$19.62` (6D `B0+R1` **`+$78.79`**, `B11+R1` **`+$74.14`**), while previews **`M5_180_245` (`112W/7L +$22.01`)** and **`M8_087_095` (`54W/1L, 98.2% +$18.48`)** demonstrated huge unhalted daily `$` & WR upside for Day 7's **`15 × 15 × 5`** evaluation.

### What We Plan to Do Next (Roadmap)
1. **Through Day 7 (`2026-12-12 IST`) — Keep Collection & Control Group Pure:**
   - Leave `polybot-live`, `polybot-paper`, `polybot-paper1`, `polybot-paper2`, and `polybot-recorder` running undisturbed.
   - Keep **`prune_enabled = false`** on EC2 through Day 7 so all 7 days stay locally on EC2 (`~10.99 GB` free) as well as backed up nightly in S3.
   - Run daily `00:00 IST` digest monitoring & local/EC2 diagnostics for Days 4–7.
2. **Day 7 Full Validation (`~2,016` Windows):**
   - **Day 7 Full Validation (`~2,016` Windows):** Pull complete 7-day archive and run the full **`15 Models × 15 Rules × 5 Unhalted Compounding`** chronological walk-forward (`Days 1–4` tune → `Days 5–7` untouched OOS) evaluation optimizing for **maximum Net Daily Profit (`$/day`) with minimal losses & zero premature halts** (see `7_DAY_RESEARCH_RULES.md`).
3. **Post-Day-7 30+ Day Continuous Mode & Live Promotion:**
   - Enable `--enable-prune --prune-hours 48` on EC2's `00:00 IST` cron so EC2 runs 30+ days indefinitely at `~1–2 GB` used while S3 holds full multi-week/month history (`~$0.30–$0.53/mo` per 21 GB).
   - Promote winning validated strategy/sizing config to `polybot-live` only after all Day-7 OOS gates pass.
4. **Before March Account Expiry (AWS Account Migration):**
   - Transfer `s3://alphora-polymarket-btc-archive` (same-region `eu-west-1` bucket sync) and cut over `alphora.duckdns.org`, `.env*`, TLS certs, and SQLite DBs to the new AWS account cleanly.

---

## 2. Live EC2 PM2 Fleet Snapshot (`2026-12-08 IST`)

Do **not** touch `polybot-live` (`id 0`) unless explicitly requested.

| PM2 Name | Route / Port | Ledger / Data | Status / Config Summary |
| :--- | :---: | :--- | :--- |
| `polybot-live` | `/` (`8080`) | `data/live_ledger.db` | Online (`26D` uptime), `$0.03` equity — **untouched** |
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
