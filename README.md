# Polymarket BTC 5-Minute Bot (`polybot`)

Automated data recorder, historical backtester, and execution framework for Polymarket 5-minute BTC Up/Down prediction markets.

## Documentation Index

- **[PROJECT_STATE.md](./PROJECT_STATE.md)** — **Start here after any context reset.** Current status (`2026-12-15`), live EC2 Top-3 `M09+R7+R46` paper fleet (`C4+C10`, `C4`, `C4+C08`), Kaggle tournament results (`paper_vs_challengers_w1` & `kaggle_run_phase2_final`), continuous 24/7 recorder + S3 bill estimator, and module map.
- **[ULTIMATE_SYSTEM_SELECTION.md](./ULTIMATE_SYSTEM_SELECTION.md)** — Full `15 × 15 × 5 = 1,125` configuration walk-forward bake-off, Monte Carlo validation, and earlier legacy finalists (`CFG_0934`, `CFG_0932`, `CFG_0935`).
- **[RESEARCH_UNIVERSE_EXPANSION.md](./RESEARCH_UNIVERSE_EXPANSION.md)** — Expanded `30 Models × 50 Rules × 10 Compounding Strategies` mathematical & compatibility inventory.
- **[KAGGLE_RESEARCH_ARCHITECTURE.md](./KAGGLE_RESEARCH_ARCHITECTURE.md)** — Blueprint for the Kaggle S3-to-Parquet ETL, `polybot/research/` causal execution engine, OOS validation, 10k-path block-bootstrap Monte Carlo, and S3 result export pipeline.
- **[7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)** — **Daily 7-day empirical ledger & rulebook** tracking live paper DB results, replay benchmarks, `R1`–`R6` + `S1`/`S2` rules, loss forensics, and Day-7 promotion gates.
- **[3_DAY_PROFITABILITY_PLAN.md](./3_DAY_PROFITABILITY_PLAN.md)** — Forensic audit (`327` settled trades), Day-1/2/3 Path-A calibration & exact-fee out-of-sample validation results.
- **[AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)** *(local-only)* — Production EC2 Ireland operations guide (6-process PM2 fleet, NGINX routes, `/recorder/` S3 total size & cost ledger, `00:00 IST` S3/prune/Telegram cron & March migration checklist).

## Core Commands

```bash
# Continuous 24/7 compact tick + orderbook recorder with 1.5 GB disk floor & web monitor (:8084)
python -m polybot.main recorder --data-dir data/raw --max-hours 0 --min-free-gb 1.5 --port 8084

# Run Path-A calibration, Day-2 sweep, or frozen Day-3 exact-fee evaluation
python -m polybot.backtest.calibrate --data data/raw --mode frozen --skip-windows 249 --train-ratio 0.0 --platt-a 0.8727 --platt-b 0.0

# Paper trading with Edge Quant Dashboard (M09+R7+R46 Top-3 finalists via .env.paper*)
python -m polybot.main paper --strategy edge --port 8081

# S3 archive sync + tar/MD5 verification + SQLite backups + full-bucket usage/cost + 48h pruning + Telegram digest
python -u scripts/s3_nightly_sync.py --env-file .env.s3 --enable-prune --prune-hours 48

# Fetch verified Kaggle research results (--light default <5 MB; use --full for Parquet/JSONL dumps)
python scripts/fetch_kaggle_results.py --run-id paper_vs_challengers_w1

# Whitelisted Apple-styled Telegram command bot (/status, /pnl, /losses, /compare, /recorder, /s3, /sync_now, /logs)
python -u scripts/telegram_commander.py
```
