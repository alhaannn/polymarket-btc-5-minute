"""Tests for 3-Cell Live Capital Coordinator, scoped dashboards, and Telegram Live Cells."""
from __future__ import annotations

import datetime
import json
from pathlib import Path
from starlette.testclient import TestClient

from polybot.capital import LiveCellCoordinator
from polybot.dashboard.server import create_dashboard_app
from polybot.dashboard.state import DashboardState
from polybot.execution.ledger import TradeLedger
from polybot.tz import IST_TZ
from scripts.telegram_commander import TelegramCommander


def _ts_ist(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, tzinfo=IST_TZ).timestamp()


def test_live_cell_initial_split_and_invariants(tmp_path: Path):
    db_path = tmp_path / "live_ledger.db"
    t0 = _ts_ist(2026, 12, 30, 14, 0)
    coord = LiveCellCoordinator(db_path)
    cells = coord.ensure_initialized(total_wallet_usd=21.16, default_paused=True, current_ts=t0)
    assert len(cells) == 3

    by_id = {c["cell_id"]: c for c in cells}
    assert by_id["bot6_ratchet33"]["seed_cents"] == 1000
    assert by_id["bot6_ratchet33"]["active_cents"] == 333
    assert by_id["bot6_ratchet33"]["protected_cents"] == 667
    assert by_id["bot6_ratchet33"]["paused"] == 1

    assert by_id["bot4_ratchet20"]["seed_cents"] == 1000
    assert by_id["bot4_ratchet20"]["active_cents"] == 200
    assert by_id["bot4_ratchet20"]["protected_cents"] == 800
    assert by_id["bot4_ratchet20"]["paused"] == 1

    assert by_id["baseline_m08"]["seed_cents"] == 116
    assert by_id["baseline_m08"]["active_cents"] == 116
    assert by_id["baseline_m08"]["protected_cents"] == 0
    assert by_id["baseline_m08"]["paused"] == 1

    tot_c, act_c, prot_c = coord.get_totals_cents()
    assert tot_c == 2116
    assert act_c + prot_c == tot_c

    # When all paused, combined entry must be 0.0
    comb_paused, alloc_paused = coord.compute_combined_entry(er_120s=0.35, current_ts=t0)
    assert comb_paused == 0.0
    assert alloc_paused == {}


def test_atomic_merge_pro_rata_win_and_ratchet_sweep(tmp_path: Path):
    db_path = tmp_path / "live_ledger.db"
    t0 = _ts_ist(2026, 12, 30, 14, 0)
    coord = LiveCellCoordinator(db_path)
    coord.ensure_initialized(total_wallet_usd=21.16, default_paused=True, current_ts=t0)
    coord.set_all_paused(False, current_ts=t0)

    comb_usd, planned = coord.compute_combined_entry(er_120s=0.35, model_prob=0.95, entry_price=0.90, current_ts=t0)
    assert planned["bot6_ratchet33"] == 328
    assert planned["bot4_ratchet20"] == 197
    assert planned["baseline_m08"] == 100
    assert comb_usd == 6.25

    stakes = coord.record_entry_placed(
        order_id="ord-win-1",
        slug="btc-updown-5m-1000",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=6.25,
        total_shares=6.9444,
        avg_price=0.90,
        total_fee_usd=0.03,
        planned_alloc_cents=planned,
        exec_ts=t0 + 10.0,
    )
    assert sum(stakes.values()) == 625

    # Win payout $6.94 -> Net PnL +$0.66 after $0.03 fee
    coord.settle_order(
        order_id="ord-win-1",
        slug="btc-updown-5m-1000",
        winner="Up",
        total_payout_usd=6.94,
        total_pnl_usd=0.66,
        total_fee_usd=0.03,
        current_ts=t0 + 70.0,
    )
    tot_c, _, _ = coord.get_totals_cents()
    assert tot_c == 2116 + 66

    # Push Bot 6 over +40% cycle target (333 * 1.40 = 466 cents) across consecutive wins
    swept = False
    for idx in range(2, 10):
        t_i = t0 + idx * 300.0
        c_usd, p_map = coord.compute_combined_entry(er_120s=0.40, current_ts=t_i)
        oid = f"ord-win-{idx}"
        coord.record_entry_placed(
            order_id=oid,
            slug=f"btc-updown-5m-{1000 + idx * 300}",
            side="Up",
            signal_type="INITIAL",
            actual_cost_usd=c_usd,
            total_shares=c_usd / 0.88,
            avg_price=0.88,
            total_fee_usd=0.02,
            planned_alloc_cents=p_map,
            exec_ts=t_i + 10.0,
        )
        evts = coord.settle_order(
            order_id=oid,
            slug=f"btc-updown-5m-{1000 + idx * 300}",
            winner="Up",
            total_payout_usd=round(c_usd * 1.136, 2),
            total_pnl_usd=round(c_usd * 0.13, 2),
            total_fee_usd=0.02,
            current_ts=t_i + 70.0,
        )
        if any(e["event"] == "ratchet_sweep" and e["cell_id"] == "bot6_ratchet33" for e in evts):
            swept = True
            break

    assert swept is True
    b6 = coord.get_cell("bot6_ratchet33")
    assert b6 is not None
    assert b6["cycle_num"] == 2
    assert b6["active_cents"] + b6["protected_cents"] == b6["total_cents"]
    assert abs((b6["active_cents"] / b6["total_cents"]) - (1.0 / 3.0)) < 0.02


def test_1l_midnight_stop_persists_across_reload_and_resets_at_ist_midnight(tmp_path: Path):
    db_path = tmp_path / "live_ledger.db"
    t0 = _ts_ist(2026, 12, 30, 22, 0)
    coord = LiveCellCoordinator(db_path)
    coord.ensure_initialized(total_wallet_usd=21.16, default_paused=False, current_ts=t0)

    comb_usd, planned = coord.compute_combined_entry(er_120s=0.35, current_ts=t0)
    coord.record_entry_placed(
        order_id="ord-loss-r46",
        slug="btc-updown-5m-2000",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=comb_usd,
        total_shares=6.94,
        avg_price=0.90,
        total_fee_usd=0.02,
        planned_alloc_cents=planned,
        exec_ts=t0 + 10.0,
    )
    # R46 early exit partial loss: salvage $3.12 on $6.25 -> -$3.13 PnL
    events = coord.settle_order(
        order_id="ord-loss-r46",
        slug="btc-updown-5m-2000",
        winner="EXIT_EARLY",
        total_payout_usd=3.12,
        total_pnl_usd=-3.13,
        total_fee_usd=0.02,
        current_ts=t0 + 40.0,
    )
    stopped_ids = {e["cell_id"] for e in events if e["event"] == "daily_stop"}
    assert stopped_ids == {"bot6_ratchet33", "bot4_ratchet20"}

    # Bot 6 & Bot 4 Vaults remain completely untouched!
    b6 = coord.get_cell("bot6_ratchet33")
    b4 = coord.get_cell("bot4_ratchet20")
    assert b6["protected_cents"] == 667
    assert b4["protected_cents"] == 800
    assert b6["stopped_today"] == 1
    assert b4["stopped_today"] == 1

    # Reload coordinator from SQLite DB: 1L stop persists identically
    coord_reloaded = LiveCellCoordinator(db_path)
    comb_after, alloc_after = coord_reloaded.compute_combined_entry(er_120s=0.40, current_ts=t0 + 300.0)
    assert "bot6_ratchet33" not in alloc_after
    assert "bot4_ratchet20" not in alloc_after
    # Baseline M08 stopped only if equity < $1.00
    if coord_reloaded.get_cell("baseline_m08")["active_cents"] < 100:
        assert comb_after == 0.0

    # Sync balance back to >= $1.10 on baseline to ensure baseline trades freely while Ratchets stay halted
    coord_reloaded.sync_wallet_balance((coord_reloaded.get_totals_cents()[0] + 50) / 100.0, current_ts=t0 + 310.0)
    _, alloc_base = coord_reloaded.compute_combined_entry(er_120s=0.40, current_ts=t0 + 320.0)
    assert set(alloc_base.keys()) == {"baseline_m08"}

    # Next IST day 00:05 IST: daily lock resets cleanly and rebalances pools from Vault
    t_next_day = _ts_ist(2026, 12, 31, 0, 5)
    comb_next, alloc_next = coord_reloaded.compute_combined_entry(er_120s=0.40, current_ts=t_next_day)
    assert "bot6_ratchet33" in alloc_next
    assert "bot4_ratchet20" in alloc_next
    assert comb_next > 4.0


def test_er_gate_pause_isolation_dashboard_scoping_and_telegram(tmp_path: Path):
    db_path = tmp_path / "live_ledger.db"
    snap_path = tmp_path / "live_market_snapshot.json"
    t0 = _ts_ist(2026, 12, 30, 15, 0)

    coord = LiveCellCoordinator(db_path)
    coord.ensure_initialized(total_wallet_usd=21.16, default_paused=True, current_ts=t0)

    # Pause isolation: unpause only Bot 4 via Dashboard /paper/
    ledger = TradeLedger(db_path)
    state_b6 = DashboardState()
    state_b6.execution_mode = "live"
    state_b6.strategy_name = "edge"
    app_b6 = create_dashboard_app(
        state_b6, ledger, cell_coord=coord, viewer_cell_id="bot6_ratchet33"
    )
    snap_path.write_text(
        json.dumps({"current_slug": "btc-updown-5m-9999", "chainlink_spot": 95000.0, "written_at_ts": t0}),
        encoding="utf-8",
    )
    state_b4 = DashboardState()
    state_b4.execution_mode = "paper"
    state_b4.strategy_name = "edge"
    app_b4 = create_dashboard_app(
        state_b4, ledger, cell_coord=coord, viewer_cell_id="bot4_ratchet20", snapshot_path=snap_path
    )

    c6 = TestClient(app_b6)
    c4 = TestClient(app_b4)

    # Unpause Bot 4 only via POST /api/control
    res_ctrl = c4.post("/api/control", json={"action": "start"})
    assert res_ctrl.status_code == 200
    assert coord.get_cell("bot4_ratchet20")["paused"] == 0
    assert coord.get_cell("bot6_ratchet33")["paused"] == 1

    # ER < 0.20 blocks entry
    comb_chop, _ = coord.compute_combined_entry(er_120s=0.14, current_ts=t0)
    assert comb_chop == 0.0

    # ER >= 0.20 allows only unpaused Bot 4
    comb_ok, alloc_ok = coord.compute_combined_entry(er_120s=0.25, current_ts=t0)
    assert alloc_ok == {"bot4_ratchet20": 197}
    assert comb_ok == 1.97

    # Scoped /api/capital & /api/state snapshot on viewer
    cap6 = c6.get("/api/capital").json()
    cap4 = c4.get("/api/capital").json()
    assert cap6["live_cell_status"]["cell_id"] == "bot6_ratchet33"
    assert cap6["live_cell_status"]["paused"] is True
    assert cap4["live_cell_status"]["cell_id"] == "bot4_ratchet20"
    assert cap4["live_cell_status"]["paused"] is False

    st4 = c4.get("/api/state").json()
    assert st4["current_slug"] == "btc-updown-5m-9999"
    assert st4["capital"]["live_cell_status"]["cell_id"] == "bot4_ratchet20"

    # Trade executed by Bot 4 shows ONLY on /api/trades of Bot 4, NOT Bot 6
    ledger.record_trade(
        order_id="ord-b4-only",
        slug="btc-updown-5m-9999",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=1.97,
        shares=2.18,
        avg_price=0.90,
        fee_usd=0.01,
        exec_ts=t0 + 5.0,
        status="OPEN",
    )
    coord.record_entry_placed(
        order_id="ord-b4-only",
        slug="btc-updown-5m-9999",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=1.97,
        total_shares=2.18,
        avg_price=0.90,
        total_fee_usd=0.01,
        planned_alloc_cents=alloc_ok,
        exec_ts=t0 + 5.0,
    )
    assert len(c4.get("/api/trades").json()) == 1
    assert len(c6.get("/api/trades").json()) == 0
    assert c4.get("/api/performance").json()["lifetime"]["total_trades"] == 1
    assert c6.get("/api/performance").json()["lifetime"]["total_trades"] == 0

    # Telegram /pnl and /status include Live Cells cleanly
    cmdr = TelegramCommander(
        bot_token="tok",
        allowed_chat_id="123",
        data_dir=tmp_path,
        pm2_provider=lambda: [],
        recorder_provider=lambda: None,
        paper_provider=lambda: None,
    )
    pnl_msg = cmdr.cmd_pnl(now_ts=t0 + 10.0)
    st_msg = cmdr.cmd_status(now_ts=t0 + 10.0)
    assert "Bot6 33/67" in pnl_msg
    assert "Bot4 20/80" in pnl_msg
    assert "Init M08" in pnl_msg
    assert "Live Cells" in st_msg
