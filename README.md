# Polymarket BTC 5-Minute Bot (`polybot`)

Automated data recorder, historical backtester, and execution framework for Polymarket 5-minute BTC Up/Down prediction markets.

## Documentation Index

- **[PROJECT_STATE.md](./PROJECT_STATE.md)** — **Start here after any context reset.** Exact system state, live EC2 processes, verified Polymarket PolyBolt/TWAP mechanics, known code gaps, and module map.
- **[3_DAY_PROFITABILITY_PLAN.md](./3_DAY_PROFITABILITY_PLAN.md)** — Empirical forensic audit (`327` settled trades / `285` unique windows) and the 72-hour **Path A** quant calibration & validation roadmap.
- **[AWS_IRELAND_SETUP.md](./AWS_IRELAND_SETUP.md)** — Server setup, deployment, and operations guide *(kept unchanged)*.

## Core Commands

```bash
# 24/7 tick + orderbook recorder (PolyBolt Chainlink Spot & 60s TWAP + Binance + CLOB + Gamma)
python -m polybot.main recorder --data-dir data/raw

# Replay historical archives through backtester
python -m polybot.main backtest --data data/raw --strategy edge

# Paper trading with dashboard
python -m polybot.main paper --strategy reversal --port 8080
```
