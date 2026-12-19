# Polymarket BTC 5-Minute Bot (`polybot`)

Automated market recorder, quantitative Kaggle research pipeline, and live/paper execution system for Polymarket 5-minute BTC Up/Down prediction markets.

## Documentation Index

- **[AGENTS.md](./AGENTS.md)** — **Start here after any context reset.** System truth table, full file-by-file module index, and agent guardrails.
- **[PROJECT_STATE.md](./PROJECT_STATE.md)** — Current EC2 PM2 fleet status (`polybot-live`, `paper*`, `recorder`, `telegram`), recent deployment history, and next priorities.
- **[RESEARCH_GUIDE.md](./RESEARCH_GUIDE.md)** — Consolidated quantitative research universe (`M01–M31 × R01–R53 × C01–C11`), Polymarket `0.05` fee policy, Two-Tier OOS + 10k MC + Committee rubric, and Kaggle Notebook `05`/`06` guide.
- **[AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)** *(local-only, gitignored)* — Production EC2 Ireland operations, NGINX, PM2, cron, and AWS migration guide.

## Core Commands

```bash
# Run targeted unit tests
python -m pytest tests/test_live.py tests/test_execution.py tests/test_strategy.py -q

# Continuous 24/7 compact tick + orderbook recorder with 1.5 GB disk floor & monitor (:8084)
python -m polybot.main recorder --data-dir data/raw --max-hours 0 --min-free-gb 1.5 --port 8084

# Trading engine (edge strategy; configured via .env / .env.paper*)
python -m polybot.main paper --strategy edge --port 8081

# Nightly S3 archive sync + tar/MD5 check + SQLite backups + 48h pruning + Telegram digest
python -u scripts/s3_nightly_sync.py --env-file .env.s3 --enable-prune --prune-hours 48

# Fetch lightweight (<5 MB) Kaggle research reports locally
python scripts/fetch_kaggle_results.py --run-id <export_run_id>

# Whitelisted Apple-styled Telegram command bot
python -u scripts/telegram_commander.py
```
