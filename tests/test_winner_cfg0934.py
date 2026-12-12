"""
Verification tests for Winning Configuration CFG_0934:
M13_BnLead + R7_TwapLead + C4_Vault (10% active, $1.00 min, $25 max, $5 milestone Vault sweep).
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from polybot.capital.manager import CapitalManager
from polybot.capital.models import TransactionType
from polybot.config import StrategyConfig
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.strategy import EdgeStrategy


def test_r7_twap_lead_blocks_lagging_twap_without_burning_reentry():
    cfg = StrategyConfig(
        strategy_name="edge",
        strategy_variant="CFG_0934",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.2,
        min_lead_usd=5.0,
        use_twap_model=True,
        prefer_binance_spot=True,
        require_twap_lead=True,
        platt_a=0.8727,
        platt_b=0.0,
        use_5m_crypto_fee=True,
        stake_usd=2.0,
    )
    strat = EdgeStrategy(cfg)
    strat.set_dynamic_budgets(2.0, 0.0)
    ws = 1_796_500_000
    k = 100_000.0
    strat.reset_window(ws, k)

    health = FeedHealthTracker()
    books = {"Up": TokenOrderBook("tok-up"), "Down": TokenOrderBook("tok-dn")}

    # Warm up EWMA vol smoothly (small calm steps so z >= 1.2)
    for i in range(40):
        t = ws + 180.0 + i
        px = k + 35.0 + (0.4 if i % 2 == 0 else -0.4)
        health.record_tick("chainlink", px, int(t * 1000), now_ts=t)
        health.record_tick("binance", px, int(t * 1000), now_ts=t)
        books["Up"].apply_snapshot(
            bids=[{"price": 0.88, "size": 50.0}],
            asks=[{"price": 0.89, "size": 50.0}],
            ts=t,
        )
        books["Down"].apply_snapshot(
            bids=[{"price": 0.10, "size": 50.0}],
            asks=[{"price": 0.11, "size": 50.0}],
            ts=t,
        )
        strat.on_tick(px, t, books, health)

    # Tick at t+225s: spot + Binance lead Up by +$65, BUT official 60s TWAP is still -$5 below K!
    t_lag = ws + 225.0
    health.record_tick("chainlink", k + 65.0, int(t_lag * 1000), now_ts=t_lag)
    health.record_tick("binance", k + 65.0, int(t_lag * 1000), now_ts=t_lag)
    health.record_twap_tick(k - 5.0, int(t_lag * 1000), now_ts=t_lag)
    books["Up"].apply_snapshot([{"price": 0.88, "size": 50.0}], [{"price": 0.89, "size": 50.0}], ts=t_lag)
    books["Down"].apply_snapshot([{"price": 0.10, "size": 50.0}], [{"price": 0.11, "size": 50.0}], ts=t_lag)

    sig_lag = strat.on_tick(k + 65.0, t_lag, books, health)
    assert sig_lag is None
    assert strat.has_traded is False  # Must NOT burn window eligibility

    telem = strat.snapshot_telemetry(k + 65.0, t_lag, books, health=health)
    assert telem["require_twap_lead"] is True
    assert telem["prefer_binance_spot"] is True
    assert "R7 TWAP lead" in telem["sides"]["Up"]["blocker"]

    # Tick at t+232s: official 60s TWAP crosses +$12 above K -> must now enter cleanly!
    t_ok = ws + 232.0
    health.record_tick("chainlink", k + 68.0, int(t_ok * 1000), now_ts=t_ok)
    health.record_tick("binance", k + 72.0, int((t_ok + 0.1) * 1000), now_ts=t_ok)
    health.record_twap_tick(k + 12.0, int(t_ok * 1000), now_ts=t_ok)
    books["Up"].apply_snapshot([{"price": 0.88, "size": 50.0}], [{"price": 0.89, "size": 50.0}], ts=t_ok)
    books["Down"].apply_snapshot([{"price": 0.10, "size": 50.0}], [{"price": 0.11, "size": 50.0}], ts=t_ok)

    sig_ok = strat.on_tick(k + 68.0, t_ok, books, health)
    assert sig_ok is not None
    assert sig_ok.side == "Up"
    assert sig_ok.cost_usd == pytest.approx(2.00, abs=0.02)
    assert strat.has_traded is True


def test_c4_vault_sizing_sweeps_losses_and_sqlite_persistence(tmp_path: Path):
    db_file = tmp_path / "vault_test.db"
    mgr = CapitalManager(
        db_path=db_file,
        starting_equity_usd=20.0,
        sizing_mode="vault_10",
        disable_daily_shutdown=True,
    )
    assert mgr.state.total_equity == pytest.approx(20.00)
    assert mgr.state.active_capital == pytest.approx(20.00)
    assert mgr.state.protected_capital == pytest.approx(0.00)
    assert mgr.state.vault_baseline_cents == 2000
    assert mgr.state.vault_next_milestone_cents == 2500
    assert mgr.get_vault_stake_usd() == pytest.approx(2.00)

    # Below $10 active still floors at $1.00; below $1.00 returns 0.0
    assert mgr.get_vault_stake_usd(active_capital_usd=9.50) == pytest.approx(1.00)
    assert mgr.get_vault_stake_usd(active_capital_usd=25.43) == pytest.approx(2.54)
    assert mgr.get_vault_stake_usd(active_capital_usd=300.00) == pytest.approx(25.00)
    assert mgr.get_vault_stake_usd(active_capital_usd=0.80) == pytest.approx(0.00)

    # Profit +$4.50 -> Active=$24.50 (< $25.00 milestone), Vault stays $0.00
    mgr.process_settlement("s1", net_pnl_usd=4.50, fee_usd=0.05, signal_type="EDGE")
    assert mgr.state.active_capital == pytest.approx(24.50)
    assert mgr.state.protected_capital == pytest.approx(0.00)

    # Profit +$0.80 -> Active hits $25.30 >= $25.00 milestone!
    # Skim = round(($25.30 - $20.00) * 0.0875, 2) = round(5.30 * 0.0875, 2) = $0.46
    mgr.process_settlement("s2", net_pnl_usd=0.80, fee_usd=0.02, signal_type="EDGE")
    assert mgr.state.protected_capital == pytest.approx(0.46)
    assert mgr.state.active_capital == pytest.approx(24.84)
    assert mgr.state.total_equity == pytest.approx(25.30)
    assert mgr.state.vault_next_milestone_cents == 2484 + 500

    # Loss -$2.00 deducts strictly from Active ($22.84), leaving Vault ($0.46) completely untouched
    mgr.process_settlement("s3", net_pnl_usd=-2.00, fee_usd=0.02, signal_type="EDGE")
    assert mgr.state.active_capital == pytest.approx(22.84)
    assert mgr.state.protected_capital == pytest.approx(0.46)
    assert mgr.state.total_equity == pytest.approx(23.30)
    assert mgr.get_vault_stake_usd() == pytest.approx(2.28)

    # Reload from SQLite and verify exact durability + VAULT_SWEEP audit row
    mgr_reloaded = CapitalManager(
        db_path=db_file,
        starting_equity_usd=20.0,
        sizing_mode="vault_10",
        disable_daily_shutdown=True,
    )
    assert mgr_reloaded.state.active_capital == pytest.approx(22.84)
    assert mgr_reloaded.state.protected_capital == pytest.approx(0.46)
    assert mgr_reloaded.state.vault_next_milestone_cents == 2984
    txs = mgr_reloaded.ledger.get_recent_transactions(limit=20)
    assert any(tx["event_type"] == TransactionType.VAULT_SWEEP.value for tx in txs)

    # Non-destructive equity reset to $20.00 resets Vault & milestone baseline cleanly
    mgr_reloaded.reset_equity_preserve_history(20.0)
    assert mgr_reloaded.state.total_equity == pytest.approx(20.00)
    assert mgr_reloaded.state.protected_capital == pytest.approx(0.00)
    assert mgr_reloaded.state.vault_baseline_cents == 2000
    assert mgr_reloaded.state.vault_next_milestone_cents == 2500


def test_dashboard_and_telegram_render_cfg0934_vault_and_r7(tmp_path: Path):
    import datetime
    import sqlite3
    from starlette.testclient import TestClient

    from polybot.dashboard.server import create_dashboard_app
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger
    from scripts.s3_nightly_sync import IST
    from scripts.telegram_commander import TelegramCommander

    db_file = tmp_path / "paper_ledger.db"
    mgr = CapitalManager(db_path=db_file, starting_equity_usd=20.0, sizing_mode="vault_10", disable_daily_shutdown=True)
    mgr.process_settlement("s-win", net_pnl_usd=5.40, fee_usd=0.05, signal_type="EDGE")
    ledger = TradeLedger(db_file)

    state = DashboardState()
    state.execution_mode = "paper"
    state.strategy_name = "edge"
    state.strategy_variant = "CFG_0934"
    state.bot_label = "PAPER • M13+R7 (C4 VAULT)"
    state.sizing_mode = "vault_10"
    state.starting_equity_usd = 20.0
    state.stake_usd = mgr.get_vault_stake_usd()
    state.update_capital(mgr.state.to_dict())

    app = create_dashboard_app(state, ledger, capital_mgr=mgr)
    client = TestClient(app)

    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "gate-twap-lead" in html_resp.text
    assert "strip-vault-progress" in html_resp.text
    assert "pill-edge-signal-src" in html_resp.text

    cap_resp = client.get("/api/capital").json()
    assert cap_resp["sizing_mode"] == "vault_10"
    assert cap_resp["protected_capital"] == pytest.approx(0.47)
    assert cap_resp["current_initial_budget"] == pytest.approx(round(cap_resp["active_capital"] * 0.10, 2))
    assert cap_resp["vault_next_milestone_usd"] > 25.0

    # Telegram /pnl renders M13 + Active + Vault + Next Sweep cleanly
    now_dt = datetime.datetime(2026, 12, 12, 14, 0, 0, tzinfo=IST)
    cmd = TelegramCommander(bot_token="tok", allowed_chat_id="1203757271", data_dir=tmp_path)
    msg = cmd.cmd_pnl(now_ts=now_dt.timestamp())
    assert "M13" in msg
    assert "Vault" in msg
    assert "Next Sweep" in msg


def test_top3_finalists_smooth10_and_vol_adapt(tmp_path: Path):
    import datetime
    from starlette.testclient import TestClient

    from polybot.dashboard.server import create_dashboard_app
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger
    from scripts.s3_nightly_sync import IST
    from scripts.telegram_commander import TelegramCommander

    # 1. C2_Smooth10 (CFG_0932): 10% active compounding, 0 Vault skim
    mgr_c2 = CapitalManager(db_path=tmp_path / "c2.db", starting_equity_usd=20.0, sizing_mode="smooth_10", disable_daily_shutdown=True)
    mgr_c2.process_settlement("c2-w1", net_pnl_usd=8.00, fee_usd=0.04, signal_type="EDGE")
    assert mgr_c2.state.active_capital == pytest.approx(28.00)
    assert mgr_c2.state.protected_capital == pytest.approx(0.00)
    assert mgr_c2.get_dynamic_edge_stake_usd() == pytest.approx(2.80)

    # 2. C5_VolAdapt (CFG_0935): 12% low / 9% medium / 5% high, 0 Vault skim
    mgr_c5 = CapitalManager(db_path=tmp_path / "c5.db", starting_equity_usd=20.0, sizing_mode="vol_adapt", disable_daily_shutdown=True)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="low") == pytest.approx(2.40)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="medium") == pytest.approx(1.80)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="high") == pytest.approx(1.00)
    mgr_c5.process_settlement("c5-w1", net_pnl_usd=6.00, fee_usd=0.04, signal_type="EDGE")
    assert mgr_c5.state.active_capital == pytest.approx(26.00)
    assert mgr_c5.state.protected_capital == pytest.approx(0.00)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="low") == pytest.approx(3.12)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="medium") == pytest.approx(2.34)
    assert mgr_c5.get_dynamic_edge_stake_usd(vol_regime="high") == pytest.approx(1.30)

    # Dashboard /api/capital reflects live vol_regime budget for vol_adapt
    state = DashboardState()
    state.execution_mode = "paper2"
    state.strategy_name = "edge"
    state.sizing_mode = "vol_adapt"
    state.edge_telemetry = {"vol_regime": "medium"}
    app = create_dashboard_app(state, TradeLedger(tmp_path / "c5.db"), capital_mgr=mgr_c5)
    cap_resp = TestClient(app).get("/api/capital").json()
    assert cap_resp["sizing_mode"] == "vol_adapt"
    assert cap_resp["current_initial_budget"] == pytest.approx(2.34)

    # Telegram resolves Top 3 labels dynamically when .env.paper* files exist
    root = tmp_path / "proj"
    data_d = root / "data"
    data_d.mkdir(parents=True)
    (root / ".env.paper").write_text("SIZING_MODE=vault_10\n", encoding="utf-8")
    (root / ".env.paper1").write_text("SIZING_MODE=smooth_10\n", encoding="utf-8")
    (root / ".env.paper2").write_text("SIZING_MODE=vol_adapt\n", encoding="utf-8")
    for dbn, sm in [("paper_ledger.db", "vault_10"), ("paper1_ledger.db", "smooth_10"), ("paper2_ledger.db", "vol_adapt")]:
        TradeLedger(data_d / dbn)
        CapitalManager(db_path=data_d / dbn, starting_equity_usd=20.0, sizing_mode=sm, disable_daily_shutdown=True)
    msg = TelegramCommander(bot_token="tok", allowed_chat_id="1", data_dir=data_d).cmd_pnl(
        now_ts=datetime.datetime(2026, 12, 12, 22, 0, 0, tzinfo=IST).timestamp()
    )
    assert "M13·C4" in msg and "M13·C2" in msg and "M13·C5" in msg


