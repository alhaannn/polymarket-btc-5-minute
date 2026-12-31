# Polymarket BTC 5-Minute Bot (`polybot`)

Automated market recorder, quantitative Kaggle research pipeline, and live/paper execution system for Polymarket 5-minute BTC Up/Down prediction markets.

## Documentation Index

- **[AGENTS.md](./AGENTS.md)** — **Start here after any context reset.** Cold-start truth table, file-by-file module index, and agent rules.
- **[PROJECT_STATE.md](./PROJECT_STATE.md)** — Active EC2 fleet (`polybot-live`, `paper`, `paper1`, `paper2`, `recorder`, `telegram`), recent milestones, and next priorities.
- **[RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)** — Quantitative universe (`M01–M52 × R01–R68 × C01–C11`), Bots 1–6 capital framework, Polymarket `0.05` fee policy, and Kaggle Notebooks `05–10`.
- **[widhrawal.md](./widhrawal.md)** — Automated zero-touch `pUSD → Bridge → Relayer V2 → BSC BEP20 USDT` `W35` payout architecture & verified live receipt.
- **[AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)** *(local-only, gitignored)* — Production EC2 Ireland operations, NGINX, PM2, cron, and AWS migration guide.

## Core Commands

```bash
# Run test suite
python -m pytest -q

# Continuous 24/7 compact tick + orderbook recorder with 1.5 GB disk floor & monitor (:8084)
python -m polybot.main recorder --data-dir data/raw --max-hours 0 --min-free-gb 1.5 --port 8084

# Trading / Cell-viewer engine (configured via .env / .env.paper*)
python -m polybot.main paper --strategy edge --port 8083

# Nightly S3 archive sync + tar/MD5 check + SQLite backups + 48h pruning + Telegram digest
python -u scripts/s3_nightly_sync.py --env-file .env.s3 --enable-prune --prune-hours 48

# Fetch lightweight (<5 MB) Kaggle research reports locally
python scripts/fetch_kaggle_results.py --run-id <export_run_id>

# Whitelisted Telegram command bot
python -u scripts/telegram_commander.py
```
