"""Tests for automated W35 BSC USDT withdrawal pipeline & LiveCellCoordinator integration."""
from __future__ import annotations

import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from polybot.capital import LiveCellCoordinator
from polybot.execution.withdraw import (
    BSC_CHAIN_ID,
    BSC_USDT_ADDRESS,
    POLYGON_PUSD_ADDRESS,
    AutoWithdrawExecutor,
    BridgeDepositTicket,
    BridgeQuote,
    encode_erc20_transfer,
    validate_evm_address,
)
from polybot.tz import IST_TZ
from scripts.telegram_commander import TelegramCommander


def _ts_ist(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, tzinfo=IST_TZ).timestamp()


def test_erc20_encode_and_address_validation():
    dest = "0x12d67784764df96b4db9e7d5e55149e5c12a94ef"
    assert validate_evm_address(dest) == dest
    calldata = encode_erc20_transfer(dest, 2_500_000)  # $2.50 pUSD (6 dec)
    assert calldata.startswith("0xa9059cbb")
    assert len(calldata) == 138
    assert calldata.endswith(f"{2_500_000:064x}")
    assert dest[2:].lower() in calldata

    for bad in ("", "0x123", "0x0000000000000000000000000000000000000000", "0x000000000000000000000000000000000000dEaD"):
        with pytest.raises(ValueError):
            validate_evm_address(bad)


def test_w35_accrual_floor_merge_idempotency_and_rebalance(tmp_path: Path):
    db_path = tmp_path / "live_ledger.db"
    d1 = _ts_ist(2026, 12, 30, 15, 0)
    d2 = _ts_ist(2026, 12, 31, 15, 0)
    d3_mid = _ts_ist(2027, 1, 1, 0, 5)

    coord = LiveCellCoordinator(db_path)
    coord.ensure_initialized(total_wallet_usd=21.16, default_paused=False, current_ts=d1)

    # Day 1 wins: merged $6.25 trade makes +$3.20 net PnL across cells (~$1.68 Bot6, ~$1.01 Bot4, ~$0.51 Baseline)
    _, planned1 = coord.compute_combined_entry(er_120s=0.40, current_ts=d1)
    coord.record_entry_placed(
        order_id="ord-d1",
        slug="btc-updown-5m-1000",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=6.25,
        total_shares=9.45,
        avg_price=0.66,
        total_fee_usd=0.05,
        planned_alloc_cents=planned1,
        exec_ts=d1 + 10.0,
    )
    coord.settle_order(
        order_id="ord-d1",
        slug="btc-updown-5m-1000",
        winner="Up",
        total_payout_usd=9.45,
        total_pnl_usd=3.20,
        total_fee_usd=0.05,
        current_ts=d1 + 70.0,
    )

    # At midnight Day 1 -> Day 2: Bot6 W35 ~ $0.59, Bot4 W35 ~ $0.35 -> total ~$0.94 < $2.00 Bridge min
    plan_d1 = coord.accrue_and_plan_daily_withdrawal("2026-12-30", skim_pct=0.35, floor_usd=10.0, min_withdraw_usd=2.0, current_ts=d2)
    assert plan_d1["eligible"] is False
    assert plan_d1["reason"] == "below_min_checkout"
    assert "baseline_m08" not in plan_d1["cell_splits"]
    assert 85 <= plan_d1["total_cents"] <= 105

    # Re-evaluating Day 1 must be strictly idempotent (no duplicate accrual)
    plan_d1_dup = coord.accrue_and_plan_daily_withdrawal("2026-12-30", skim_pct=0.35, floor_usd=10.0, min_withdraw_usd=2.0, current_ts=d2 + 10.0)
    assert plan_d1_dup["total_cents"] == plan_d1["total_cents"]

    # Day 2 wins another +$5.00 net -> pushes carried + new W35 well above $2.00!
    c2_usd, planned2 = coord.compute_combined_entry(er_120s=0.40, current_ts=d2 + 60.0)
    coord.record_entry_placed(
        order_id="ord-d2",
        slug="btc-updown-5m-2000",
        side="Down",
        signal_type="INITIAL",
        actual_cost_usd=c2_usd,
        total_shares=c2_usd + 5.0,
        avg_price=0.60,
        total_fee_usd=0.05,
        planned_alloc_cents=planned2,
        exec_ts=d2 + 70.0,
    )
    coord.settle_order(
        order_id="ord-d2",
        slug="btc-updown-5m-2000",
        winner="Down",
        total_payout_usd=c2_usd + 5.0,
        total_pnl_usd=5.00,
        total_fee_usd=0.05,
        current_ts=d2 + 120.0,
    )

    plan_d2 = coord.accrue_and_plan_daily_withdrawal("2026-12-31", skim_pct=0.35, floor_usd=10.0, min_withdraw_usd=2.0, current_ts=d3_mid)
    assert plan_d2["eligible"] is True
    assert plan_d2["total_cents"] >= 200
    assert set(plan_d2["cell_splits"].keys()) == {"bot6_ratchet33", "bot4_ratchet20"}

    # Two-phase lock & finalization
    wd_id = coord.reserve_withdrawal_lock(
        ist_day="2026-12-31",
        total_cents=plan_d2["total_cents"],
        cell_splits=plan_d2["cell_splits"],
        to_chain_id=BSC_CHAIN_ID,
        to_token_address=BSC_USDT_ADDRESS,
        to_address="0x12d67784764df96b4db9e7d5e55149e5c12a94ef",
        dry_run=False,
        current_ts=d3_mid,
    )
    assert wd_id is not None
    # Duplicate lock attempt on same day returns None
    assert coord.reserve_withdrawal_lock(
        ist_day="2026-12-31",
        total_cents=plan_d2["total_cents"],
        cell_splits=plan_d2["cell_splits"],
        to_chain_id=BSC_CHAIN_ID,
        to_token_address=BSC_USDT_ADDRESS,
        to_address="0x12d67784764df96b4db9e7d5e55149e5c12a94ef",
        dry_run=False,
        current_ts=d3_mid + 5.0,
    ) is None

    coord.finalize_withdrawal(
        wd_id,
        status="CONFIRMED",
        est_output_usd=plan_d2["total_usd"] - 0.03,
        quote_impact_usd=0.03,
        bridge_deposit_addr="0x3259f1abc4ae0dc223f68cb9567d07122141bac9",
        relayer_tx_id="relay-123",
        relayer_tx_hash="0xabc123",
        current_ts=d3_mid + 10.0,
    )

    b6 = coord.get_cell("bot6_ratchet33")
    b4 = coord.get_cell("bot4_ratchet20")
    assert b6["total_cents"] >= 1000
    assert b4["total_cents"] >= 1000
    assert b6["active_cents"] + b6["protected_cents"] == b6["total_cents"]
    assert b4["active_cents"] + b4["protected_cents"] == b4["total_cents"]
    assert b6["withdrawn_cents"] == plan_d2["cell_splits"]["bot6_ratchet33"]
    assert b4["withdrawn_cents"] == plan_d2["cell_splits"]["bot4_ratchet20"]
    assert b6["pending_withdraw_cents"] == 0

    cap_b6 = coord.get_cell_capital_payload("bot6_ratchet33")
    assert cap_b6["live_cell_status"]["withdrawn_usd"] > 0.0

    cmdr = TelegramCommander("tok", "123", data_dir=tmp_path, pm2_provider=lambda: [], recorder_provider=lambda: None, paper_provider=lambda: None)
    wd_msg = cmdr.cmd_withdrawals(now_ts=d3_mid + 20.0)
    assert "Auto-Withdrawals (BSC USDT)" in wd_msg
    assert "CONFIRMED" in wd_msg


def test_executor_guards_dry_run_and_live_execution():
    bridge = MagicMock()
    relayer = MagicMock()
    dest = "0x12d67784764df96b4db9e7d5e55149e5c12a94ef"
    funder = "0x5923CFc24AA6f876f27bc9257890126a8c3E72B6"

    # Below $2.00 fails cleanly without touching bridge
    ex_dry = AutoWithdrawExecutor(to_address=dest, funder_address=funder, dry_run=True, bridge=bridge, relayer=relayer)
    res_low = ex_dry.execute(1.50)
    assert res_low.status == "FAILED"
    bridge.get_quote.assert_not_called()

    # Excessive bridge slippage rejected
    bridge.get_quote.return_value = BridgeQuote(
        quote_id="q1", input_usd=2.50, est_output_usd=1.90, min_received_usd=1.80,
        total_impact_usd=0.60, app_fee_usd=0.0, gas_usd=0.01, est_checkout_ms=26000,
    )
    res_slip = ex_dry.execute(2.50)
    assert res_slip.status == "FAILED"
    assert "safety cap" in res_slip.error

    # Healthy quote in dry-run does NOT call create_withdrawal_address or relayer
    bridge.get_quote.return_value = BridgeQuote(
        quote_id="q2", input_usd=2.50, est_output_usd=2.47, min_received_usd=2.40,
        total_impact_usd=0.03, app_fee_usd=0.0, gas_usd=0.002, est_checkout_ms=26000,
    )
    res_dry = ex_dry.execute(2.50)
    assert res_dry.status == "DRY_RUN"
    bridge.create_withdrawal_address.assert_not_called()
    relayer.transfer_pusd.assert_not_called()

    # Live mode executes Bridge + Relayer end-to-end
    bridge.create_withdrawal_address.return_value = BridgeDepositTicket(
        evm_address="0x3259f1aBc4aE0dc223F68cB9567D07122141bAC9",
        raw_addresses={"evm": "0x3259f1aBc4aE0dc223F68cB9567D07122141bAC9"},
    )
    relayer.transfer_pusd.return_value = {
        "transaction_id": "relay-ok",
        "transaction_hash": "0xdeadbeef",
        "state": "STATE_CONFIRMED",
        "tx_broadcast": True,
    }
    bridge.get_status.return_value = {"transactions": [{"status": "COMPLETED"}]}

    ex_live = AutoWithdrawExecutor(to_address=dest, funder_address=funder, dry_run=False, bridge=bridge, relayer=relayer)
    res_live = ex_live.execute(2.50)
    assert res_live.status == "CONFIRMED"
    assert res_live.relayer_tx_hash == "0xdeadbeef"
    assert res_live.bridge_deposit_addr == "0x3259f1aBc4aE0dc223F68cB9567D07122141bAC9"
    relayer.transfer_pusd.assert_called_once()


def test_dashboard_live_withdraw_preview_and_schedule_sync(tmp_path: Path, monkeypatch):
    import json
    from starlette.testclient import TestClient
    from polybot.dashboard.server import create_dashboard_app
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger
    from polybot.tz import now_ist

    monkeypatch.setenv("AUTO_WITHDRAW_ENABLED", "true")
    monkeypatch.setenv("AUTO_WITHDRAW_DRY_RUN", "false")
    monkeypatch.setenv("AUTO_WITHDRAW_CELL_FLOOR_USD", "10.00")
    monkeypatch.setenv("AUTO_WITHDRAW_SKIM_PCT", "0.35")
    monkeypatch.setenv("AUTO_WITHDRAW_MIN_USD", "2.00")
    monkeypatch.setenv("AUTO_WITHDRAW_TO_ADDRESS", "0x12d67784764df96b4db9e7d5e55149e5c12a94ef")

    now_ts = now_ist().timestamp()
    db_path = tmp_path / "live_ledger.db"
    snap_path = tmp_path / "live_market_snapshot.json"
    snap_path.write_text(
        json.dumps({"current_slug": "btc-updown-5m-1000", "prime_hours_only": False, "written_at_ts": now_ts}),
        encoding="utf-8",
    )

    coord = LiveCellCoordinator(db_path)
    coord.ensure_initialized(total_wallet_usd=21.16, default_paused=False, current_ts=now_ts - 60.0)
    _, planned = coord.compute_combined_entry(er_120s=0.40, current_ts=now_ts - 50.0)
    coord.record_entry_placed(
        order_id="ord-live-today",
        slug="btc-updown-5m-1000",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=6.25,
        total_shares=8.25,
        avg_price=0.76,
        total_fee_usd=0.04,
        planned_alloc_cents=planned,
        exec_ts=now_ts - 30.0,
    )
    coord.settle_order(
        order_id="ord-live-today",
        slug="btc-updown-5m-1000",
        winner="Up",
        total_payout_usd=8.25,
        total_pnl_usd=2.00,
        total_fee_usd=0.04,
        current_ts=now_ts - 5.0,
    )

    ledger = TradeLedger(db_path)
    st = DashboardState()
    st.execution_mode = "paper"
    st.prime_hours_only = True  # Should be overridden cleanly by snapshot's prime_hours_only=False
    app = create_dashboard_app(st, ledger, cell_coord=coord, viewer_cell_id="bot4_ratchet20", snapshot_path=snap_path)
    c = TestClient(app)

    state_res = c.get("/api/state").json()
    assert state_res["schedule"]["prime_hours_only"] is False
    assert state_res["schedule"]["is_working"] is True

    cap_res = c.get("/api/capital").json()
    lc = cap_res["live_cell_status"]
    assert lc["today_realized_pnl_usd"] > 0.0
    assert lc["today_est_skim_usd"] > 0.0
    assert lc["fleet_pending_plus_est_usd"] >= lc["today_est_skim_usd"]
    assert lc["withdraw_auto_live"] is True
    assert lc["withdraw_dest_masked"] == "0x12d6...94ef"

    wd_rows = c.get("/api/capital/withdrawals").json()
    assert isinstance(wd_rows, list)
