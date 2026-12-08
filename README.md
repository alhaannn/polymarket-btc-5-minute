# Polymarket BTC 5-Minute Bot (`polybot`)

Automated data recorder, historical backtester, and execution framework for Polymarket 5-minute BTC Up/Down prediction markets.

## Documentation Index

- **[PROJECT_STATE.md](./PROJECT_STATE.md)** — **Start here after any context reset.** Current status (`2026-12-08`), live EC2 fleet (`B0`, `B9`, `B11`, `polybot-recorder`, `polybot-live`), S3 backup + Telegram digest automation, module map, and Day-7 / 30+ day roadmap.
- **[7_DAY_RESEARCH_RULES.md](./7_DAY_RESEARCH_RULES.md)** — **Daily 7-day empirical ledger & rulebook** tracking live paper DB results, 830+ window replay benchmarks, `R1`–`R6` + `S1`/`S2` rules, loss forensics, and Day-7 promotion gates.
- **[3_DAY_PROFITABILITY_PLAN.md](./3_DAY_PROFITABILITY_PLAN.md)** — Forensic audit (`327` settled trades), Day-1/2/3 Path-A calibration & exact-fee out-of-sample validation results (`B11` `+2.44%`, `B9` `+2.25%`, `B0` `+1.80%` on `352` untouched windows).
- **[AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)** *(local-only)* — Production EC2 Ireland operations guide (5-process PM2 fleet, NGINX routes, `/recorder/` S3 ledger, `00:00 IST` S3/Telegram cron & March migration checklist).

## Core Commands

```bash
# Compact 7-day tick + orderbook recorder with 168h auto-stop, 1.5 GB disk floor & web monitor (:8084)
python -m polybot.main recorder --data-dir data/raw --max-hours 168 --min-free-gb 1.5 --port 8084

# Run Path-A calibration, Day-2 sweep, or frozen Day-3 exact-fee evaluation
python -m polybot.backtest.calibrate --data data/raw --mode frozen --skip-windows 249 --train-ratio 0.0 --platt-a 0.8727 --platt-b 0.0

# Paper trading with Edge Quant Dashboard (B0/B9/B11 via .env.paper*)
python -m polybot.main paper --strategy edge --port 8081

# S3 archive sync + tar/MD5 verification + SQLite backups + Telegram digest
python -u scripts/s3_nightly_sync.py --env-file .env.s3

# Whitelisted Apple-styled Telegram command bot (/status, /pnl, /losses, /compare, /recorder, /s3, /sync_now, /logs)
python -u scripts/telegram_commander.py
```
