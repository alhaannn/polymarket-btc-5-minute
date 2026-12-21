"""
Verification tests for Live polybot-live M09__R07+R46__C04+C10 rollout:
- $10.00 seed, $1.00 base stake, $15.00 first vault sweep, C10 $2.05 floor (2nd trade after -$1.01)
- C4 vault preservation in sync_live_wallet_balance
- PAUSED state persistence & dashboard /api/capital + /api/control non-destructive behavior
- TelegramAlerter live HTML alerts + live_daily_digest.py + /pnl live block
"""
from __future__ import annotations

import datetime
import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from polybot.capital.manager import CapitalManager
from polybot.config import RiskConfig
from polybot.dashboard.server import create_dashboard_app
from polybot.dashboard.state import DashboardState
from polybot.execution.ledger import TradeLedger
from polybot.main import _load_live_paused_state, _save_live_paused_state
from polybot.monitor import TelegramAlerter
from scripts.live_daily_digest import run_live_digest
from scripts.s3_nightly_sync import IST
from scripts.telegram_commander import TelegramCommander


def test_live_m09_c4_c10_205_floor_and_vault_sync(tmp_path: Path):
    day1_ts = time.time()
    mgr = CapitalManager(
        db_path=tmp_path / "live_test.db",
        starting_equity_usd=10.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_daily_loss_pct=0.12,
        c10_min_daily_budget_usd=2.05,
        c10_floor_small_account_usd=0.0,
        disable_daily_shutdown=True,
    )
    assert mgr.state.total_equity == pytest.approx(10.00)
    assert mgr.state.active_capital == pytest.approx(10.00)
    assert mgr.state.protected_capital == pytest.approx(0.00)
    assert mgr.state.vault_next_milestone_usd == pytest.approx(15.00)
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(1.00)

    # Loss 1 (-$1.01) -> Active=$8.99 (<$10), rem C10 budget=$1.04 (>= $1.00) -> 2nd $1.00 trade allowed
    mgr.process_settlement("live-l1", net_pnl_usd=-1.01, fee_usd=0.01, signal_type="EDGE")
    assert mgr.state.active_capital == pytest.approx(8.99)
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(1.00)
    assert mgr.get_c10_status(current_ts=day1_ts)["daily_paused"] is False

    # Loss 2 (-$1.01) -> Active=$7.98, rem C10 budget=$0.03 (< $1.00) -> C10 daily pause triggers
    mgr.process_settlement("live-l2", net_pnl_usd=-1.01, fee_usd=0.01, signal_type="EDGE")
    st_c10 = mgr.get_c10_status(current_ts=day1_ts)
    assert st_c10["daily_paused"] is True
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(0.00)

    # Next UTC day resets C10 budget and $1.00 sub-$10 floor continues trading
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts + 86400.0) == pytest.approx(1.00)

    # C4 vault sweep at +$5.00 milestone ($15.00) locks 8.75% of gain & sync_live_wallet_balance preserves Vault
    mgr2 = CapitalManager(
        db_path=tmp_path / "live_vault.db",
        starting_equity_usd=10.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_min_daily_budget_usd=2.05,
        disable_daily_shutdown=True,
    )
    # Unfunded -> real $0.00 sync -> deposit $10.00 auto-calibrates $15.00 next sweep & $1.00 stake
    mgr2.sync_live_wallet_balance(0.0, auto_rebalance=True)
    assert mgr2.state.total_equity == pytest.approx(0.00)
    assert mgr2.get_dynamic_edge_stake_usd() == pytest.approx(0.00)
    mgr2.sync_live_wallet_balance(10.0, auto_rebalance=True)
    assert mgr2.state.total_equity == pytest.approx(10.00)
    assert mgr2.state.vault_next_milestone_usd == pytest.approx(15.00)
    assert mgr2.get_dynamic_edge_stake_usd() == pytest.approx(1.00)

    mgr2.process_settlement("live-w1", net_pnl_usd=5.20, fee_usd=0.02, signal_type="EDGE")
    assert mgr2.state.protected_capital > 0.0
    vault_before = mgr2.state.protected_capital
    mgr2.sync_live_wallet_balance(mgr2.state.total_equity + 1.00, auto_rebalance=True)
    assert mgr2.state.protected_capital == pytest.approx(vault_before)


def test_live_paused_persistence_and_dashboard_capital_endpoint(tmp_path: Path):
    ctrl_path = tmp_path / "live_control_state.json"
    assert _load_live_paused_state(ctrl_path) is None
    _save_live_paused_state(ctrl_path, True)
    assert _load_live_paused_state(ctrl_path) is True
    _save_live_paused_state(ctrl_path, False)
    assert _load_live_paused_state(ctrl_path) is False

    db_path = tmp_path / "live_dash.db"
    ledger = TradeLedger(db_path)
    mgr = CapitalManager(
        db_path=db_path,
        starting_equity_usd=10.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_min_daily_budget_usd=2.05,
        disable_daily_shutdown=True,
    )
    state = DashboardState()
    state.execution_mode = "live"
    state.strategy_name = "edge"
    state.strategy_variant = "M09_R7_R46_C4_C10"
    state.bot_label = "LIVE • M09+R7+R46 (C4+C10)"
    state.sizing_mode = "vault_10"
    state.starting_equity_usd = 10.0
    state.stake_usd = 1.0
    state.set_bot_status("PAUSED")

    app = create_dashboard_app(state, ledger, capital_mgr=mgr)
    client = TestClient(app)

    r_idx = client.get("/")
    assert r_idx.status_code == 200

    r_cap = client.get("/api/capital")
    assert r_cap.status_code == 200
    cap = r_cap.json()
    assert cap["total_equity"] == pytest.approx(10.0)
    assert cap["active_capital"] == pytest.approx(10.0)
    assert cap["protected_capital"] == pytest.approx(0.0)
    assert cap["vault_next_milestone_usd"] == pytest.approx(15.0)
    assert cap["current_initial_budget"] == pytest.approx(1.0)
    assert cap["risk_overlay"] == "c10_daily_cap"
    assert cap["c10_status"]["daily_budget_usd"] == pytest.approx(2.05)

    r_ctrl = client.post("/api/control", json={"action": "pause"})
    assert r_ctrl.status_code == 200
    assert state.pop_requested_action() == "PAUSE"
    assert client.get("/api/capital").json()["total_equity"] == pytest.approx(10.0)


@patch("polybot.monitor.requests.post")
def test_live_telegram_alerts_and_daily_digest(mock_post, tmp_path: Path):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_post.return_value = mock_resp

    alerter = TelegramAlerter(bot_token="tok", chat_id="12345")
    assert alerter.send_live_entry_alert("btc-updown-5m-1", "Up", 0.90, 1.11, 1.00, p_cal=0.93, z_score=1.45, edge=0.03)
    assert alerter.send_live_settlement_alert("btc-updown-5m-1", "Up", "Up", 1.11, 0.10, 10.0, 10.10, 10.10, 0.0, 15.0, {"active": True, "day_loss_usd": 0.0, "daily_budget_usd": 2.05, "remaining_budget_usd": 2.05})
    assert alerter.send_live_r46_exit_alert("btc-updown-5m-2", "Up", 0.72, 1.11, 0.80, -0.21, 10.0, 9.89, 9.89, 0.0, 15.0)
    assert alerter.send_live_vault_sweep_alert(0.45, 0.45, 14.75, 19.75)
    assert alerter.send_live_c10_pause_alert(2.02, 2.05, 0.03, 7.98, 0.0)
    assert mock_post.call_count == 5

    # Verify M09·C4+10 HTML formatting in daily digest & TelegramCommander /pnl
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "live_ledger.db"
    mgr = CapitalManager(
        db_path=db_path,
        starting_equity_usd=10.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_min_daily_budget_usd=2.05,
        disable_daily_shutdown=True,
    )
    mgr.reset_equity_preserve_history(10.0)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "STRATEGY_VARIANT=M09_R7_R46_C4_C10\n"
        "SIZING_MODE=vault_10\n"
        "RISK_OVERLAY=c10_daily_cap\n"
        "TRAILING_PROB_STOP=true\n"
        "STARTING_EQUITY_USD=10.0\n"
        "C10_DAILY_LOSS_PCT=0.12\n"
        "C10_MIN_DAILY_BUDGET_USD=2.05\n"
        "PAUSED=true\n",
        encoding="utf-8",
    )
    (data_dir / "live_control_state.json").write_text(json.dumps({"paused": True}), encoding="utf-8")

    ok, status, digest_html = run_live_digest(
        data_dir=data_dir,
        env_file=env_file,
        s3_env_file=tmp_path / ".env.s3",
        dry_run=True,
        now_ts=datetime.datetime(2026, 12, 16, 0, 5, 0, tzinfo=IST).timestamp(),
    )
    assert ok and status == "dry-run"
    assert "M09·C4+10" in digest_html
    assert "$10.00" in digest_html
    assert "Next Sweep $15.00" in digest_html
    assert "C10 DailyCap 12%" in digest_html

    cmd = TelegramCommander(bot_token="tok", allowed_chat_id="1203757271", data_dir=data_dir)
    pnl_msg = cmd.handle_text("1203757271", "/pnl")
    assert "Live · M09_R7_R46_C4_C10 (PAUSED)" in pnl_msg
    assert "Next Sweep" in pnl_msg and "C10 Cap12%" in pnl_msg


def test_risk_config_reads_c10_floor_small_account(monkeypatch):
    monkeypatch.setenv("C10_FLOOR_SMALL_ACCOUNT_USD", "10.0")
    rc = RiskConfig.from_env()
    assert rc.c10_floor_small_account_usd == pytest.approx(10.0)


@patch("polybot.monitor.requests.post")
def test_main_settlement_uses_position_shares_not_total_shares(mock_post):
    from polybot.execution.base import Position
    from polybot.strategy import EdgeStrategy
    from polybot.config import StrategyConfig

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_post.return_value = mock_resp

    src = Path("polybot/main.py").read_text(encoding="utf-8")
    assert ".total_shares" not in src

    pos = Position(
        slug="btc-updown-5m-1797836100",
        side="Up",
        shares=1.344085,
        avg_entry_price=0.93,
        total_cost_usd=1.25,
        total_fees_usd=0.004,
        opened_at_ts=1797836320.0,
        status="SETTLED",
        settle_winner="Up",
        payout_usd=1.344085,
        realized_pnl_usd=0.09,
    )
    strat = EdgeStrategy(StrategyConfig())
    strat.record_settled_trade(
        won=pos.realized_pnl_usd > 0.0,
        avg_entry_price=pos.avg_entry_price,
        fee_usd=pos.total_fees_usd,
        shares=pos.shares,
    )
    alerter = TelegramAlerter(bot_token="tok", chat_id="12345")
    assert alerter.send_live_settlement_alert(
        slug=pos.slug,
        side=pos.side,
        winner=pos.settle_winner or "Up",
        payout_usd=pos.payout_usd,
        pnl_usd=pos.realized_pnl_usd,
        seed_equity_usd=10.0,
        total_equity_usd=13.08,
        active_usd=13.08,
        vault_usd=0.0,
        next_sweep_usd=15.0,
        label="M08_R46_C11_C08",
    )
    payload = mock_post.call_args.kwargs["json"]
    assert "M08_R46_C11_C08" in payload["text"]
    assert "Position Settled" in payload["text"]

