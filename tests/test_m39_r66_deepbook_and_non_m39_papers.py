"""Unit tests for M39+R66 DeepBook+Hold (Live), M49 DualBand+Hold (Paper), M38+R65 Basis+Hold (Paper 1), and $20/$50 Cap Bot 6 cells."""
from __future__ import annotations

import math
from pathlib import Path

from polybot.capital.live_cells import (
    LIVE_BOT6_20_CELLS,
    PAPER1_BOT6_20_CELLS,
    PAPER_BOT6_20_CELLS,
    LiveCellCoordinator,
    resolve_cell_specs_for_profile,
)
from polybot.config import StrategyConfig
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.filters import FilterEngine
from polybot.research.features.extractors import extract_side_book_metrics
from polybot.strategy import EdgeStrategy


def _make_l2_book(bids: list[tuple[float, float]], asks: list[tuple[float, float]]) -> TokenOrderBook:
    book = TokenOrderBook(token_id="tok-l2")
    book.apply_snapshot(
        [{"price": f"{p:.4f}", "size": f"{s:.4f}"} for p, s in bids],
        [{"price": f"{p:.4f}", "size": f"{s:.4f}"} for p, s in asks],
    )
    return book


def test_r66_metrics_match_research_extractor_parity() -> None:
    bids = [(0.91, 40.0), (0.90, 30.0), (0.89, 25.0), (0.85, 500.0)]
    asks = [(0.92, 20.0), (0.93, 18.0), (0.94, 15.0), (0.98, 500.0)]
    book = _make_l2_book(bids, asks)

    live_m = book.get_r66_metrics()
    res_m = extract_side_book_metrics(bids, asks, stake_usd=6.67)

    assert math.isclose(live_m["best_bid"], res_m.best_bid, abs_tol=1e-9)
    assert math.isclose(live_m["best_ask"], res_m.best_ask, abs_tol=1e-9)
    assert math.isclose(live_m["spread"], res_m.spread, abs_tol=1e-9)
    assert math.isclose(live_m["top2_ask_usd"], res_m.top2_ask_usd, abs_tol=1e-9)
    assert math.isclose(live_m["obi_top3"], res_m.obi_top3, abs_tol=1e-9)


def test_r66_deep_book_blocks_wide_thin_or_pulled_obi() -> None:
    cfg = StrategyConfig(
        enable_r66_deep_book=True,
        r66_max_spread=0.02,
        r66_min_top2_usd=25.0,
        r66_min_obi_top3=0.42,
    )
    flt = FilterEngine(cfg)

    # Strong deep book passes (top2_ask = 0.92*15 + 0.93*20 = $32.40; top3_bid = 0.91*40 + 0.90*20 = $54.40 -> OBI > 0.60)
    good_book = _make_l2_book([(0.91, 40.0), (0.90, 20.0)], [(0.92, 15.0), (0.93, 20.0)])
    assert flt.check_deep_book(good_book) is None

    # Wide spread (> 0.02) fails
    wide_book = _make_l2_book([(0.89, 50.0)], [(0.92, 40.0)])
    assert flt.check_deep_book(wide_book) is not None

    # Thin ask depth (< $25 across top 2 asks) fails
    thin_book = _make_l2_book([(0.91, 60.0)], [(0.92, 10.0), (0.93, 10.0)])  # $18.50 < $25
    assert flt.check_deep_book(thin_book) is not None

    # Pulled OBI (< 0.42) fails even when asks are deep
    pulled_book = _make_l2_book([(0.91, 5.0), (0.90, 5.0)], [(0.92, 30.0), (0.93, 30.0)])
    assert flt.check_deep_book(pulled_book) is not None


def test_r65_basis_divergence_blocks_close_strike_conflict() -> None:
    cfg = StrategyConfig(enable_r65_basis_block=True, r65_close_lead_usd=20.0)
    flt = FilterEngine(cfg)

    # |CL - K| = $12 <= $20 and Chainlink is Above K (+12) while Binance is Below K (-8) -> Blocked
    assert flt.check_basis_divergence("Up", cl_spot=50012.0, bn_spot=49992.0, strike_k=50000.0) is not None

    # Both agree Above K -> Allowed
    assert flt.check_basis_divergence("Up", cl_spot=50012.0, bn_spot=50018.0, strike_k=50000.0) is None

    # Far from strike (|CL - K| = $35 > $20) -> Allowed even with stale/opposite BN
    assert flt.check_basis_divergence("Up", cl_spot=50035.0, bn_spot=49995.0, strike_k=50000.0) is None


def test_m39_r66_hold_strategy_enters_and_holds_to_settlement() -> None:
    cfg = StrategyConfig(
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.90,
        price_max=0.96,
        min_edge=0.020,
        z_min=1.50,
        spread_max=0.04,
        platt_a=0.8727,
        platt_b=0.0,
        use_twap_model=True,
        twap_window_sec=60.0,
        use_5m_crypto_fee=True,
        prefer_binance_spot=False,
        min_er_120s=0.20,
        r55_adaptive_er=True,
        min_vr_q4=0.98,
        enable_r66_deep_book=True,
        r66_max_spread=0.02,
        r66_min_top2_usd=25.0,
        r66_min_obi_top3=0.42,
        early_exit=False,
        trailing_prob_stop=False,
    )
    strat = EdgeStrategy(cfg)
    strat.set_dynamic_budgets(6.67, max_cap_usd=50.0)
    w0 = 1_798_700_000
    strat.reset_window(w0, 50_000.0)

    health = FeedHealthTracker()
    up_book = _make_l2_book([(0.90, 60.0), (0.89, 40.0)], [(0.91, 20.0), (0.92, 20.0)])
    dn_book = _make_l2_book([(0.08, 60.0)], [(0.09, 40.0)])
    books = {"Up": up_book, "Down": dn_book}

    sig = None
    for s in range(90, 260, 2):
        ts = w0 + s
        px = 50_010.0 + (s - 90) * 0.45
        health.record_tick("chainlink", px, int(ts * 1000), now_ts=float(ts))
        health.record_tick("binance", px + 2.0, int(ts * 1000), now_ts=float(ts))
        res = strat.on_tick(px, float(ts), books, health=health)
        if res is not None:
            sig = res
            break

    assert sig is not None
    assert sig.action == "BUY"
    assert sig.side == "Up"

    # Pure Hold: mid-window pullback must NOT emit SELL signal
    drop_book = _make_l2_book([(0.30, 50.0)], [(0.35, 50.0)])
    exit_sig = strat.on_tick(49_990.0, float(w0 + 275), {"Up": drop_book, "Down": dn_book}, health=health)
    assert exit_sig is None


def test_m49_dual_band_blocks_early_sub90_then_unlocks_late_twap() -> None:
    cfg = StrategyConfig(
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.875,
        price_max=0.965,
        min_edge=0.020,
        z_min=1.50,
        spread_max=0.04,
        platt_a=0.8727,
        platt_b=0.0,
        use_twap_model=True,
        twap_window_sec=60.0,
        use_5m_crypto_fee=True,
        prefer_binance_spot=False,
        min_er_120s=0.20,
        r55_adaptive_er=True,
        min_vr_q4=0.98,
        edge_predictor_mode="m49_dual_band",
        m49_early_price_min=0.90,
        m49_early_z_min=1.55,
        m49_unlock_elapsed=255.0,
        m49_unlock_alpha=0.25,
        m49_unlock_twap_z=0.70,
        early_exit=False,
        trailing_prob_stop=False,
    )
    strat = EdgeStrategy(cfg)
    strat.set_dynamic_budgets(6.67, max_cap_usd=50.0)
    w0 = 1_798_701_000
    strat.reset_window(w0, 50_000.0)

    health = FeedHealthTracker()
    sub90_book = _make_l2_book([(0.87, 50.0)], [(0.88, 60.0)])
    dn_book = _make_l2_book([(0.11, 50.0)], [(0.12, 50.0)])
    books = {"Up": sub90_book, "Down": dn_book}

    # Build clean monotonic upward path & partial TWAP lock from t=100..254s -> ask=0.88 must NOT fire early
    for s in range(100, 255, 2):
        ts = w0 + s
        px = 50_020.0 + (s - 100) * 0.50
        health.record_tick("chainlink", px, int(ts * 1000), now_ts=float(ts))
        health.record_tick("binance", px + 1.0, int(ts * 1000), now_ts=float(ts))
        sig = strat.on_tick(px, float(ts), books, health=health)
        assert sig is None

    # At t >= 255s with alpha >= 0.25, high twap_z, ER >= 0.20, VR >= 1.00, vel_15s >= 0 -> 0.88 unlocks!
    unlocked_sig = None
    for s in range(256, 276, 2):
        ts = w0 + s
        px = 50_098.0 + (s - 255) * 0.60
        health.record_tick("chainlink", px, int(ts * 1000), now_ts=float(ts))
        health.record_tick("binance", px + 1.0, int(ts * 1000), now_ts=float(ts))
        sig = strat.on_tick(px, float(ts), books, health=health)
        if sig is not None:
            unlocked_sig = sig
            break

    assert unlocked_sig is not None
    assert unlocked_sig.side == "Up"
    assert abs(unlocked_sig.price - 0.88) < 1e-6


def test_m38_strict_consensus_and_r65_basis_filter() -> None:
    cfg = StrategyConfig(
        entry_start_sec=225.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.40,
        spread_max=0.04,
        platt_a=0.8727,
        platt_b=0.0,
        use_twap_model=True,
        twap_window_sec=60.0,
        use_5m_crypto_fee=True,
        prefer_binance_spot=False,
        min_er_120s=0.20,
        r55_adaptive_er=True,
        min_vr_q4=0.98,
        edge_predictor_mode="m38_strict_consensus",
        enable_r65_basis_block=True,
        r65_close_lead_usd=20.0,
        early_exit=False,
        trailing_prob_stop=False,
    )
    strat = EdgeStrategy(cfg)
    w0 = 1_798_702_000
    strat.reset_window(w0, 50_000.0)
    health = FeedHealthTracker()

    # Seed Kalman near 50008, then jump Chainlink slightly while Binance disagrees near strike -> R65 blocks
    for s in range(100, 232, 2):
        ts = w0 + s
        health.record_tick("chainlink", 50_008.0, int(ts * 1000), now_ts=float(ts))
        health.record_tick("binance", 50_008.0, int(ts * 1000), now_ts=float(ts))
        strat.on_tick(50_008.0, float(ts), {"Up": _make_l2_book([(0.88, 50.0)], [(0.89, 50.0)]), "Down": _make_l2_book([(0.10, 50.0)], [(0.11, 50.0)])}, health=health)

    health.record_tick("chainlink", 50_014.0, int((w0 + 234) * 1000), now_ts=float(w0 + 234))
    health.record_tick("binance", 49_990.0, int((w0 + 234) * 1000), now_ts=float(w0 + 234))
    snap = strat.snapshot_telemetry(
        50_014.0,
        float(w0 + 234),
        {"Up": _make_l2_book([(0.88, 50.0)], [(0.89, 50.0)]), "Down": _make_l2_book([(0.10, 50.0)], [(0.11, 50.0)])},
        health=health,
    )
    blocked = strat.on_tick(
        50_014.0,
        float(w0 + 234),
        {"Up": _make_l2_book([(0.88, 50.0)], [(0.89, 50.0)]), "Down": _make_l2_book([(0.10, 50.0)], [(0.11, 50.0)])},
        health=health,
    )
    assert blocked is None
    assert snap["enable_r65_basis_block"] is True


def test_single_cell_bot6_20_profiles_use_50_cap_and_20_floor(tmp_path: Path) -> None:
    from polybot.tz import ist_today_str

    assert resolve_cell_specs_for_profile("live_bot6_20") == LIVE_BOT6_20_CELLS
    assert resolve_cell_specs_for_profile("paper_bot6_20") == PAPER_BOT6_20_CELLS
    assert resolve_cell_specs_for_profile("paper1_bot6_20") == PAPER1_BOT6_20_CELLS

    db = tmp_path / "live_bot6.db"
    ts0 = 1_798_700_000.0
    coord = LiveCellCoordinator(db_path=db, specs=LIVE_BOT6_20_CELLS)
    coord.ensure_initialized(total_wallet_usd=20.00, default_paused=False, current_ts=ts0)

    cells = coord.get_all_cells()
    assert len(cells) == 1
    c = cells[0]
    assert c["cell_id"] == "live_bot6_20"
    assert c["total_cents"] == 2000
    assert c["cap_cents"] == 5000
    assert float(c["min_er_120s"]) == 0.0
    assert c["max_daily_losses"] == 1
    # 33% of $20 = $6.67 initial active stake (capped at $50.00 later as equity grows past $150)
    assert c["active_cents"] == 667
    assert c["protected_cents"] == 1333

    # Verify large equity scales past $25 old cap up to $50.00 cap
    with coord._conn() as conn:
        conn.execute(
            "UPDATE live_cells SET total_cents = 18000, active_cents = 5000, protected_cents = 13000 WHERE cell_id = 'live_bot6_20'"
        )
        conn.commit()
    stake_usd, alloc = coord.compute_combined_entry(current_ts=ts0 + 10.0)
    # roll_fraction=0.985 applies to the $50.00 capped active leg -> $49.25 (cleanly > $25 old cap)
    assert alloc.get("live_bot6_20") == 4925
    assert abs(stake_usd - 49.25) < 0.05

    # Verify W35 respects $20.00 cell floor via genuine settled trade profit (+$10.00 on $20 seed)
    coord_wd = LiveCellCoordinator(db_path=tmp_path / "live_wd.db", specs=LIVE_BOT6_20_CELLS)
    coord_wd.ensure_initialized(total_wallet_usd=20.00, default_paused=False, current_ts=ts0)
    _, alloc_wd = coord_wd.compute_combined_entry(current_ts=ts0 + 5.0)
    coord_wd.record_entry_placed(
        order_id="ord-wd-1",
        slug="btc-updown-5m-wd-1",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=float(alloc_wd["live_bot6_20"]) / 100.0,
        total_shares=7.0,
        avg_price=0.92,
        total_fee_usd=0.02,
        planned_alloc_cents=alloc_wd,
        exec_ts=ts0 + 10.0,
    )
    coord_wd.settle_order(
        order_id="ord-wd-1",
        slug="btc-updown-5m-wd-1",
        winner="Up",
        total_payout_usd=(float(alloc_wd["live_bot6_20"]) / 100.0) + 10.00,
        total_pnl_usd=10.00,
        total_fee_usd=0.02,
        current_ts=ts0 + 100.0,
    )
    # +$10 daily profit -> 35% skim = $3.50 >= $2.00 min, leaving $26.50 >= $20.00 floor
    plan = coord_wd.accrue_and_plan_daily_withdrawal(
        ist_today_str(ts0),
        skim_pct=0.35,
        floor_usd=20.00,
        min_withdraw_usd=2.00,
        current_ts=ts0 + 86400.0,
    )
    assert plan["eligible"] is True
    assert plan["total_cents"] == 350


def test_telegram_commander_renders_single_cell_live_bot6_and_standalone_papers(tmp_path: Path) -> None:
    import sqlite3
    from scripts.telegram_commander import TelegramCommander

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    ts0 = 1_798_741_800.0

    # Minimal .env & .env.paper & .env.paper1
    (tmp_path / ".env").write_text(
        "STRATEGY_VARIANT=M39_R55_VR_DeepBook\nMICRO_STAKE_CAP_USD=50.00\n"
        "AUTO_WITHDRAW_CELL_FLOOR_USD=20.00\nPRICE_MIN=0.90\nPRICE_MAX=0.96\n"
        "ENABLE_R66_DEEP_BOOK=true\nR55_ADAPTIVE_ER=true\nMIN_VR_Q4=0.98\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.paper").write_text(
        "STRATEGY_VARIANT=M49_R55_VR\nSTARTING_EQUITY_USD=20.00\nMICRO_STAKE_CAP_USD=50.00\n"
        "PRICE_MIN=0.875\nPRICE_MAX=0.965\nEDGE_PREDICTOR_MODE=m49_dual_band\nR55_ADAPTIVE_ER=true\nMIN_VR_Q4=0.98\n",
        encoding="utf-8",
    )

    coord = LiveCellCoordinator(db_path=data_dir / "live_ledger.db", specs=LIVE_BOT6_20_CELLS)
    coord.ensure_initialized(total_wallet_usd=20.00, default_paused=False, current_ts=ts0)

    # Seed paper_ledger.db so standalone Paper M49 appears in /pnl alongside Live Bot6
    pconn = sqlite3.connect(str(data_dir / "paper_ledger.db"))
    pconn.execute("CREATE TABLE capital_state (id INTEGER PRIMARY KEY, total_equity_cents INTEGER, active_capital_cents INTEGER, protected_capital_cents INTEGER, daily_shutdown_status TEXT)")
    pconn.execute("INSERT INTO capital_state VALUES (1, 2000, 667, 1333, 'NONE')")
    pconn.execute("CREATE TABLE capital_transactions (idempotency_key TEXT, total_after_cents INTEGER, created_at_ts REAL)")
    pconn.execute("CREATE TABLE paper_trades (slug TEXT, side TEXT, winner TEXT, trigger_prob REAL, avg_price REAL, stake_usd REAL, pnl_usd REAL, fee_usd REAL, status TEXT, exec_ts REAL)")
    pconn.commit()
    pconn.close()

    cmdr = TelegramCommander(
        bot_token="tok",
        allowed_chat_id="123",
        data_dir=data_dir,
        pm2_provider=lambda: [],
        recorder_provider=lambda: None,
        paper_provider=lambda: None,
    )
    pnl = cmdr.cmd_pnl(now_ts=ts0 + 60.0)
    wd = cmdr.cmd_withdrawals(now_ts=ts0 + 60.0)
    cfg = cmdr.cmd_config(now_ts=ts0 + 60.0)
    aud = cmdr.cmd_audit(now_ts=ts0 + 60.0)

    assert "Live Bot 6" in pnl and "Live Bot6" in pnl
    assert "Paper" in pnl and "M49_R55_VR" in pnl
    assert "$20 Floor" in wd and "Live Bot6" in wd
    assert "R66 DeepBook" in cfg and "M49 DualBand" in cfg
    assert "NB10 Ultra-WR Audit" in aud and "M39+Deep" in aud
